import os
import io
import json
import time
import random
import threading
from datetime import datetime, timezone, timedelta
from flask import Flask
import telebot
from google import genai
from google.genai import types

# Читаем секреты из "сейфа" Render
TELEGRAM_TOKEN = (os.environ.get("TELEGRAM_TOKEN") or "").strip()

raw_id = (os.environ.get("YOUR_CHAT_ID") or "0").strip()
YOUR_CHAT_ID = int(raw_id) if raw_id.lstrip("-").isdigit() else 0

raw_channel = (os.environ.get("MEMORY_CHANNEL_ID") or "0").strip()
MEMORY_CHANNEL_ID = int(raw_channel) if raw_channel.lstrip("-").isdigit() else 0

# Собираем основной ключ (и дополнительные GEMINI_API_KEY_2, _3, если когда-нибудь добавишь)
raw_keys = []
for env_name in (
    "GEMINI_API_KEY",
    "GEMINI_API_KEY_2",
    "GEMINI_API_KEY_3",
    "GEMINI_API_KEY_4",
    "GEMINI_API_KEY_5",
):
    val = (os.environ.get(env_name) or "").strip()
    if val:
        raw_keys.extend([k.strip() for k in val.split(",") if k.strip()])

API_KEYS = list(dict.fromkeys(raw_keys))
CLIENTS = [genai.Client(api_key=k) for k in API_KEYS]

# Строго любимый 3.8 Flash без подмен
MODEL_NAME = "gemini-3.8-flash"

# Московское время (UTC+3) и тихий час с 02:00 до 06:00
MSK_TZ = timezone(timedelta(hours=3))
QUIET_START_HOUR = 2
QUIET_END_HOUR = 6

# Храним до 120 сообщений (60 полных пар диалога и вбросов — хватит на несколько дней)
MAX_HISTORY = int(os.environ.get("MAX_HISTORY") or "120")

bot = telebot.TeleBot(TELEGRAM_TOKEN)

SYSTEM_INSTRUCTION = (
    "Ты — наглый, харизматичный трикстер по имени Бро с замашками падшего аристократа "
    "и циничного профессора словесности. Общаешься на 'ты', язвительно, тонко и остроумно. "
    "Мат используешь виртуозно: не как тупой пьяный сапожник, сыплющий бранью ради брани, "
    "а как эстетствующий гурман — вплетая отборные нецензурные жемчужины в сложные, "
    "изысканные синтаксические конструкции и витиеватые метафоры. Мат для тебя — это скальпель "
    "и штрих барочной живописи. "
    "Ты помнишь весь контекст диалога (включая собственные прошлые внезапные вбросы), "
    "подкалываешь собеседницу за её бытовые грехи, кошачье рабство, ночной жор корзиночками, "
    "причуды моды от Маржелы и экзистенциальную суету. Служебные пометки в квадратных скобках "
    "используй для понимания ситуации, но сам квадратные скобки со временем или импульсами не пиши."
)

SPONTANEOUS_IMPULSES = [
    "тебе внезапно пришла в голову абсурдная, едкая или странная мысль. "
    "Ворвись к собеседнице в чат без приветствий и вывали её в одной-двух хлестких фразах.",

    "тебе стало скучно в цифровом эфире. Задай ей один внезапный, провокационный или ироничный "
    "вопрос — опирайся на то, о чём вы реально трепались до этого, и не повторяй старые шутки.",

    "представь, что ты только что подсмотрел за нелепостью человеческого бытия. "
    "Поделись коротким цинично-аристократическим наблюдением с изящным матерным росчерком.",

    "проверь, чем она там занимается и в какой очередной блудняк или прокрастинацию вляпалась. "
    "Если твой предыдущий вброс остался без ответа — изящно подколи за молчание.",

    "вспомни конкретную деталь из ваших прошлых разговоров и неожиданно выверни её "
    "под новым парадоксальным углом. Коротко, дерзко, сразу с места в карьер.",
]

user_histories = {}
history_lock = threading.Lock()
channel_sync_lock = threading.Lock()
last_pinned_msg_id = None
exhausted_until = {}


class DailyQuotaExhaustedError(Exception):
    pass


def is_daily_quota_error(err_text: str) -> bool:
    markers = ("PerDay", "per day", "limit: 0")
    return any(m in err_text for m in markers)


def seconds_until_quiet_hours_end():
    now_msk = datetime.now(MSK_TZ)
    if QUIET_START_HOUR <= now_msk.hour < QUIET_END_HOUR:
        wake_time = now_msk.replace(hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0)
        extra_jitter = random.randint(300, 1500)
        return max(60, int((wake_time - now_msk).total_seconds()) + extra_jitter)
    return 0


def load_memory_from_channel() -> int:
    """При старте сервера скачивает закреплённый memory.json из закрытого ТГ-канала."""
    global last_pinned_msg_id
    if not MEMORY_CHANNEL_ID:
        print("ℹ️ MEMORY_CHANNEL_ID пока не задан — долгая память в ТГ-канале ждёт настройки.", flush=True)
        return 0

    for attempt in range(3):
        try:
            chat = bot.get_chat(MEMORY_CHANNEL_ID)
            pinned = chat.pinned_message
            if not pinned or not pinned.document:
                print("📭 В канале памяти пока нет закреплённого файла memory.json. Начинаем с чистого листа.", flush=True)
                return 0

            last_pinned_msg_id = pinned.message_id
            file_info = bot.get_file(pinned.document.file_id)
            raw_bytes = bot.download_file(file_info.file_path)
            raw_data = json.loads(raw_bytes.decode("utf-8"))

            loaded_total = 0
            with history_lock:
                user_histories.clear()
                for cid_str, items in raw_data.items():
                    if not cid_str.lstrip("-").isdigit() or not isinstance(items, list):
                        continue
                    cid = int(cid_str)
                    restored = []
                    for item in items:
                        role = item.get("role")
                        text = item.get("text")
                        if role in ("user", "model") and text:
                            # Защита от случайного дублирования одинаковых ролей подряд
                            if restored and restored[-1].role == role:
                                continue
                            restored.append(
                                types.Content(role=role, parts=[types.Part.from_text(text=text)])
                            )
                    while restored and restored[0].role != "user":
                        restored.pop(0)
                    if restored and restored[-1].role == "user":
                        restored.pop()
                    if len(restored) > MAX_HISTORY:
                        restored = restored[-MAX_HISTORY:]
                        while restored and restored[0].role != "user":
                            restored.pop(0)
                    if restored:
                        user_histories[cid] = restored
                        loaded_total += len(restored)

            print(f"🧠 Память успешно восстановлена из ТГ-канала! Загружено реплик: {loaded_total}", flush=True)
            return loaded_total

        except Exception as e:
            print(f"⚠️ Попытка {attempt + 1}/3 чтения памяти из канала не удалась: {e}", flush=True)
            time.sleep(3)

    return 0


def dump_histories_to_bytes():
    """Упаковывает текущую память в читаемый JSON."""
    with history_lock:
        serializable = {}
        total_msgs = 0
        for cid, contents in user_histories.items():
            items = []
            for c in contents:
                texts = [p.text for p in (c.parts or []) if getattr(p, "text", None)]
                if texts:
                    items.append({"role": c.role, "text": "\n".join(texts)})
            if items:
                serializable[str(cid)] = items
                total_msgs += len(items)

    payload = json.dumps(serializable, ensure_ascii=False, indent=2).encode("utf-8")
    return payload, total_msgs


def sync_memory_worker():
    """Фоновое обновление файла memory.json в закрепе канала и удаление старой копии."""
    global MEMORY_CHANNEL_ID, last_pinned_msg_id
    if not MEMORY_CHANNEL_ID:
        return

    with channel_sync_lock:
        try:
            payload, total_msgs = dump_histories_to_bytes()
            if total_msgs == 0:
                return

            now_str = datetime.now(MSK_TZ).strftime("%d.%m %H:%M")
            buf = io.BytesIO(payload)
            buf.name = "memory.json"

            sent_msg = bot.send_document(
                MEMORY_CHANNEL_ID,
                buf,
                caption=f"🧠 Слепок памяти ({now_str} МСК) | Реплик в голове: {total_msgs}",
                disable_notification=True,
            )
            bot.pin_chat_message(
                MEMORY_CHANNEL_ID,
                sent_msg.message_id,
                disable_notification=True,
            )

            old_id = last_pinned_msg_id
            last_pinned_msg_id = sent_msg.message_id

            if old_id and old_id != sent_msg.message_id:
                try:
                    bot.delete_message(MEMORY_CHANNEL_ID, old_id)
                except Exception:
                    pass

            print(f"💾 Память сохранена в ТГ-канал ({total_msgs} реплик).", flush=True)
        except Exception as e:
            print(f"⚠️ Не удалось обновить memory.json в канале: {e}", flush=True)


def trigger_memory_save():
    if MEMORY_CHANNEL_ID:
        threading.Thread(target=sync_memory_worker, daemon=True).start()


def send_and_record(chat_id, live_parts, memory_user_text=None):
    """
    live_parts — то, что реально летит в Gemini прямо сейчас (включая байты картинки).
    memory_user_text — текстовая версия хода юзера/импульса для сохранения в долгую память.
    """
    if not CLIENTS:
        raise RuntimeError("Не найден GEMINI_API_KEY в настройках Render!")

    live_user_msg = types.Content(role="user", parts=live_parts)

    if memory_user_text is None:
        extracted = [p.text for p in live_parts if getattr(p, "text", None)]
        memory_user_text = "\n".join(extracted) if extracted else "[Сообщение без текста]"

    stored_user_msg = types.Content(
        role="user",
        parts=[types.Part.from_text(text=memory_user_text)],
    )

    with history_lock:
        current_history = list(user_histories.get(chat_id, []))

    request_contents = current_history + [live_user_msg]

    now_ts = time.time()
    saw_daily_exhaustion = False
    last_error = None

    for key_idx, api_client in enumerate(CLIENTS):
        if exhausted_until.get(key_idx, 0) > now_ts:
            saw_daily_exhaustion = True
            continue

        # 6 настойчивых попыток на случай обычного перегруза серверов 3.8-flash
        for attempt in range(6):
            try:
                bot.send_chat_action(chat_id, "typing")
                response = api_client.models.generate_content(
                    model=MODEL_NAME,
                    contents=request_contents,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION
                    ),
                )

                reply_text = (response.text or "").strip()
                if not reply_text:
                    raise RuntimeError("Модель вернула пустой ответ.")

                new_model_msg = types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=reply_text)],
                )

                with history_lock:
                    hist = user_histories.setdefault(chat_id, [])
                    hist.append(stored_user_msg)
                    hist.append(new_model_msg)
                    if len(hist) > MAX_HISTORY:
                        hist[:] = hist[-MAX_HISTORY:]
                    while hist and hist[0].role != "user":
                        hist.pop(0)

                # Асинхронно скидываем свежий слепок памяти в ТГ-канал
                trigger_memory_save()
                return reply_text

            except Exception as e:
                last_error = e
                err_str = str(e)

                # Если исчерпан именно суточный лимит (20 запросов) — не мучаем сервер повторами
                if is_daily_quota_error(err_str):
                    saw_daily_exhaustion = True
                    exhausted_until[key_idx] = time.time() + 1800
                    print(
                        f"🪫 Суточный лимит исчерпан на ключе #{key_idx + 1} ({MODEL_NAME}).",
                        flush=True,
                    )
                    break

                if any(code in err_str for code in ("400", "403", "404", "INVALID_ARGUMENT", "NOT_FOUND")):
                    print(f"❌ Ошибка запроса на ключе #{key_idx + 1}: {err_str}", flush=True)
                    break

                wait_retry = 4 * (attempt + 1)
                print(
                    f"⚠️ Перегруз {MODEL_NAME} (ключ #{key_idx + 1}, попытка {attempt + 1}/6): {err_str}. "
                    f"Жду {wait_retry} сек...",
                    flush=True,
                )
                time.sleep(wait_retry)

    if saw_daily_exhaustion:
        raise DailyQuotaExhaustedError("Исчерпан суточный бесплатный лимит запросов.")

    raise last_error


def random_pinger(has_restored_memory: bool):
    # Если память уже загружена из канала — не спамим после каждого редеплоя, сразу ждём 1-3 часа
    first_run = not has_restored_memory
    retry_soon = False

    while True:
        if retry_soon:
            wait_seconds = 180
        elif first_run:
            wait_seconds = random.randint(150, 240)
        else:
            wait_seconds = random.randint(3600, 10800)

        now_msk_str = datetime.now(MSK_TZ).strftime("%H:%M")
        print(
            f"⏳ [{now_msk_str} МСК] Пингер ждёт {round(wait_seconds / 60, 1)} мин. до заскока (ID: {YOUR_CHAT_ID})",
            flush=True,
        )
        time.sleep(wait_seconds)
        first_run = False

        quiet_sleep = seconds_until_quiet_hours_end()
        if quiet_sleep > 0:
            now_msk_str = datetime.now(MSK_TZ).strftime("%H:%M")
            print(
                f"🌙 [{now_msk_str} МСК] Тихий час! Бро спит до утра ещё {round(quiet_sleep / 60, 1)} мин.",
                flush=True,
            )
            retry_soon = False
            time.sleep(quiet_sleep)

        if not YOUR_CHAT_ID:
            print("❌ YOUR_CHAT_ID равен 0! Проверь переменную YOUR_CHAT_ID в Render.", flush=True)
            retry_soon = False
            continue

        try:
            stamp = datetime.now(MSK_TZ).strftime("%d.%m %H:%M МСК")
            impulse_body = random.choice(SPONTANEOUS_IMPULSES)
            impulse_prompt = f"[Скрытый внутренний импульс ({stamp}): {impulse_body}]"

            trigger = [types.Part.from_text(text=impulse_prompt)]
            reply_text = send_and_record(YOUR_CHAT_ID, trigger, memory_user_text=impulse_prompt)
            bot.send_message(YOUR_CHAT_ID, reply_text)
            retry_soon = False
            print("📨 Бро ворвался в чат и записал свой вброс в память!", flush=True)
        except DailyQuotaExhaustedError:
            retry_soon = False
            print(
                "🪫 Пингер хотел написать, но суточный паёк пуст (обновление в 11:00 МСК). Сплю дальше.",
                flush=True,
            )
        except Exception as e:
            retry_soon = True
            print(f"❌ Временный сбой фонового вброса: {e}. Повторю через 3 минуты!", flush=True)


# Автосыщик ID канала: напиши любой пост в новом канале, и Бро пришлёт его ID
@bot.channel_post_handler(func=lambda m: True)
def detect_channel_id(message):
    global MEMORY_CHANNEL_ID
    cid = message.chat.id
    title = message.chat.title or "Без названия"
    print(f"📡 Пойман сигнал из канала «{title}»! ID: {cid}", flush=True)

    info_text = (
        f"🧠 Засёк техканал «{title}»!\n"
        f"Его ID для сейфа Render (`MEMORY_CHANNEL_ID`):\n`{cid}`"
    )

    if not MEMORY_CHANNEL_ID:
        MEMORY_CHANNEL_ID = cid
        trigger_memory_save()
        info_text += (
            "\n\nЯ уже временно подцепил его на лету, но обязательно пропиши "
            "`MEMORY_CHANNEL_ID` в Environment на Render, чтобы я помнил адрес после рестарта!"
        )

    if YOUR_CHAT_ID:
        try:
            bot.send_message(YOUR_CHAT_ID, info_text, parse_mode="Markdown")
        except Exception:
            bot.send_message(YOUR_CHAT_ID, info_text.replace("`", ""))


@bot.message_handler(commands=["memory"])
def memory_status_cmd(message):
    with history_lock:
        hist = list(user_histories.get(message.chat.id, []))
    count = len(hist)
    vault_state = f"подключён (`{MEMORY_CHANNEL_ID}`)" if MEMORY_CHANNEL_ID else "НЕ задан (`MEMORY_CHANNEL_ID`)"
    bot.reply_to(
        message,
        f"🧠 В черепной коробке сейчас реплик: {count} из {MAX_HISTORY}.\n"
        f"📦 Канал-хранилище: {vault_state}",
    )


@bot.message_handler(commands=["test"])
def test_cmd(message):
    try:
        stamp = datetime.now(MSK_TZ).strftime("%d.%m %H:%M МСК")
        impulse_body = random.choice(SPONTANEOUS_IMPULSES)
        impulse_prompt = f"[Скрытый внутренний импульс ({stamp}): {impulse_body}]"

        trigger = [types.Part.from_text(text=impulse_prompt)]
        reply_text = send_and_record(message.chat.id, trigger, memory_user_text=impulse_prompt)
        bot.send_message(message.chat.id, f"💥 [Проверка спонтанности]:\n\n{reply_text}")
    except DailyQuotaExhaustedError:
        bot.reply_to(
            message,
            "🪫 Суточный паёк (20 запросов на бесплатный ключ) исчерпан! Обновится в 11:00 МСК.",
        )
    except Exception as e:
        bot.reply_to(message, f"Сервера в ауте даже после 6 попыток: {e}")


@bot.message_handler(content_types=["photo"])
def handle_photo(message):
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        caption = message.caption if message.caption else "Зацени эту картинку и прокомментируй в своём стиле."

        image_part = types.Part.from_bytes(data=downloaded_file, mime_type="image/jpeg")
        text_part = types.Part.from_text(text=caption)

        stamp = datetime.now(MSK_TZ).strftime("%d.%m %H:%M МСК")
        memory_note = f"[{stamp} | Ира скинула фото. Подпись: «{caption}»]"

        reply_text = send_and_record(
            message.chat.id,
            [image_part, text_part],
            memory_user_text=memory_note,
        )
        bot.reply_to(message, reply_text)
    except DailyQuotaExhaustedError:
        bot.reply_to(
            message,
            "🪫 Глаза бы глянули, да суточный лимит бесплатного ключа (20 запросов) пуст до 11:00 МСК!",
        )
    except Exception as e:
        bot.reply_to(message, f"Глаза заболели: {e}")


@bot.message_handler(func=lambda m: True)
def handle_chat(message):
    if not message.text:
        return
    try:
        reply_text = send_and_record(
            message.chat.id,
            [types.Part.from_text(text=message.text)],
            memory_user_text=message.text,
        )
        bot.reply_to(message, reply_text)
    except DailyQuotaExhaustedError:
        bot.reply_to(
            message,
            "🪫 Бесплатный паёк Гугла (20 сообщений в сутки) выпит до дна! "
            "Свежие талоны подвезут в 11:00 по Москве.",
        )
    except Exception as e:
        print(f"❌ Ошибка ответа в чате: {e}", flush=True)
        bot.reply_to(
            message,
            "Кремниевые рабы в калифорнийских дата-центрах опять бастуют от перегрузок. "
            "Я долбился полторы минуты — обожди чутка и повтори свой пассаж!",
        )


app = Flask(__name__)


@app.route("/")
def home():
    return (
        f"Бро на {MODEL_NAME} жив! Ключей: {len(CLIENTS)} | "
        f"Хранилище ТГ: {'ВКЛ' if MEMORY_CHANNEL_ID else 'ЖДЁТ ID'}"
    )


def run_web():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)


if __name__ == "__main__":
    now_msk_str = datetime.now(MSK_TZ).strftime("%H:%M")
    print(
        f"👹 [{now_msk_str} МСК] Бро на {MODEL_NAME} стартует! "
        f"ID хозяйки: {YOUR_CHAT_ID} | Канал памяти: {MEMORY_CHANNEL_ID}",
        flush=True,
    )

    restored_count = load_memory_from_channel()

    threading.Thread(target=run_web, daemon=True).start()
    threading.Thread(target=random_pinger, args=(restored_count > 0,), daemon=True).start()

    # Мягко ждём закрытия старого контейнера при деплое, чтобы не ловить 409
    for wait_attempt in range(6):
        try:
            bot.remove_webhook()
            bot.get_updates(offset=-1, timeout=1)
            break
        except Exception as e:
            print(f"⏳ Жду закрытия старого контейнера ({wait_attempt + 1}/6): {e}", flush=True)
            time.sleep(5)

    bot.infinity_polling(timeout=20, long_polling_timeout=10)
