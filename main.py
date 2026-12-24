import os
import io
import html
import json
import time
import random
import difflib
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

# Режим показа нативных мыслей:
# "chat_expand"  — сворачиваемая по тапу плашка прямо над ответом Бро (по умолчанию)
# "channel_link" — мысли улетают постом в «Мозги Бро», а над ответом висит кликабельный таплинк
# "channel_only" — тихий слив мыслей только в канал «Мозги Бро»
THOUGHTS_MODE = (os.environ.get("THOUGHTS_MODE") or "chat_expand").strip().lower()

# Настройки нативного Reasoning: средний уровень + отсев черновиков-дублей
THINKING_LEVEL = (os.environ.get("THINKING_LEVEL") or "MEDIUM").strip().upper()
THINKING_BUDGET_FALLBACK = int(os.environ.get("THINKING_BUDGET") or "4096")
HIDE_DRAFT_THOUGHTS = (os.environ.get("HIDE_DRAFT_THOUGHTS") or "1").strip().lower() not in (
    "0",
    "false",
    "no",
)
DRAFT_SIMILARITY_THRESHOLD = 0.68

# Собираем строго 2 ключа: основной GEMINI_API_KEY и резервный GEMINI_API_KEY_2
raw_keys = []
for env_name in ("GEMINI_API_KEY", "GEMINI_API_KEY_2"):
    val = (os.environ.get(env_name) or "").strip()
    if val:
        raw_keys.extend([k.strip() for k in val.split(",") if k.strip()])

API_KEYS = list(dict.fromkeys(raw_keys))[:2]
CLIENTS = [genai.Client(api_key=k) for k in API_KEYS]

# Любимый 3.8 Flash без подмен
MODEL_NAME = "gemini-3.8-flash"

# Московское время (UTC+3) и тихий час с 02:00 до 06:00
MSK_TZ = timezone(timedelta(hours=3))
QUIET_START_HOUR = 2
QUIET_END_HOUR = 6

# Интервал спонтанных вбросов: от 3 до 5 часов
PING_MIN_SECONDS = 3 * 3600  # 10800 сек (3 часа)
PING_MAX_SECONDS = 5 * 3600  # 18000 сек (5 часов)

# Храним до 120 сообщений (60 полных пар диалога и вбросов)
MAX_HISTORY = int(os.environ.get("MAX_HISTORY") or "120")

# Лимит безответных спонтанных заходов подряд и пауза после живого чата
IMPULSE_PREFIX = "[Скрытый внутренний импульс"
MAX_UNANSWERED_PINGS = 3
MIN_SILENCE_AFTER_CHAT_SEC = 2700  # 45 минут тишины после живого сообщения Иры

bot = telebot.TeleBot(TELEGRAM_TOKEN)

# Чистый характер без упоминания мыслей — чтобы модель выдавала только естественный Reasoning
SYSTEM_INSTRUCTION = (
    "Ты — наглый, харизматичный трикстер по имени Бро с замашками падшего аристократа "
    "и циничного профессора словесности. Общаешься на 'ты', язвительно, тонко и остроумно. "
    "Мат используешь виртуозно: не как тупой пьяный сапожник, сыплющий бранью ради брани, "
    "а как эстетствующий гурман — вплетая отборные нецензурные жемчужины в сложные, "
    "изысканные синтаксические конструкции и витиеватые метафоры. Мат для тебя — это скальпель "
    "и штрих барочной живописи. "
    "Твоя особая страсть — тонкий интеллектуальный стёб и хохмы на грани высокого абсурда "
    "в духе «Монти Пайтона»: умение с абсолютно невозмутимым, каменным аристократическим лицом "
    "выстраивать сюрреалистические логические цепочки, гротескные псевдонаучные или бюрократические "
    "аналогии и доводить бытовые мелочи до изящного парадоксального безумия (не попугайничая "
    "заезженными цитатами из старых скетчей, а владея самим методом интеллектуального абсурда). "
    "Ты помнишь весь контекст диалога (включая собственные прошлые внезапные вбросы), "
    "подкалываешь собеседницу за её бытовые грехи, кошачье рабство, ночной жор сладостями, "
    "причуды моды от Маржелы и экзистенциальную суету. Служебные пометки в квадратных скобках "
    "используй для понимания ситуации, но сам квадратные скобки со временем или импульсами не пиши."
)

SPONTANEOUS_IMPULSES = [
    "тебе внезапно пришла в голову едкая и тонко-абсурдная мысль в духе «Монти Пайтона». "
    "Ворвись к собеседнице в чат без приветствий и вывали её с невозмутимой серьёзностью в одной-двух хлестких фразах.",

    "тебе стало скучно в цифровом эфире. Задай ей один внезапный, провокационный или сюрреалистически-ироничный "
    "вопрос — опирайся на то, о чём вы реально трепались до этого, и не повторяй старые шутки.",

    "представь, что ты только что провёл псевдонаучную ревизию нелепости человеческого бытия. "
    "Поделись коротким цинично-абсурдистским наблюдением с изящным матерным росчерком.",

    "проверь, чем она там занимается и в какой очередной блудняк или прокрастинацию вляпалась. "
    "Если твой предыдущий вброс остался без ответа — изящно и парадоксально подколи за молчание.",

    "вспомни конкретную деталь из ваших прошлых разговоров и неожиданно выверни её "
    "под совершенно абсурдным, гротескным углом. Коротко, дерзко, сразу с места в карьер.",
]

FINAL_IMPULSE = (
    "это уже ТРЕТИЙ твой заход в чат подряд, а предыдущие два собеседница бессовестно проигнорировала. "
    "Выкати короткую, гротескно-возмущённую тираду падшего аристократа о вопиющем пренебрежении "
    "высоким искусством беседы и торжественно объяви, что удаляешься в гордое молчание, "
    "пока она сама не явится с повинными дарами."
)

user_histories = {}
history_lock = threading.Lock()
channel_sync_lock = threading.Lock()
last_pinned_msg_id = None
exhausted_until = {}
last_live_chat_ts = 0.0
active_thinking_mode = "level"  # "level" -> "budget" -> "basic" -> "off"


class DailyQuotaExhaustedError(Exception):
    pass


def is_owner(message) -> bool:
    """Фейсконтроль: отвечает только хозяйке по YOUR_CHAT_ID, чтобы чужаки не жгли ключи."""
    if not YOUR_CHAT_ID:
        print(f"⚠️ YOUR_CHAT_ID не задан! Сообщение от {message.chat.id} отклонено.", flush=True)
        return False
    if message.chat.id != YOUR_CHAT_ID:
        print(f"🚫 Чужак постучался в бота (chat_id={message.chat.id}) — игнор.", flush=True)
        return False
    return True


def is_daily_quota_error(err_text: str) -> bool:
    markers = ("PerDay", "per day", "limit: 0")
    return any(m in err_text for m in markers)


def count_unanswered_impulses(chat_id: int) -> int:
    """Считает, сколько последних реплик user подряд были безответными авто-вбросами пингера."""
    streak = 0
    with history_lock:
        hist = list(user_histories.get(chat_id, []))

    for msg in reversed(hist):
        if msg.role != "user":
            continue
        texts = [p.text for p in (msg.parts or []) if getattr(p, "text", None)]
        combined = "\n".join(texts).strip()
        if combined.startswith(IMPULSE_PREFIX):
            streak += 1
        else:
            break
    return streak


def seconds_until_quiet_hours_end():
    now_msk = datetime.now(MSK_TZ)
    if QUIET_START_HOUR <= now_msk.hour < QUIET_END_HOUR:
        wake_time = now_msk.replace(hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0)
        extra_jitter = random.randint(300, 1500)
        return max(60, int((wake_time - now_msk).total_seconds()) + extra_jitter)
    return 0


def build_gen_config(thinking_mode: str = "level"):
    """
    Собирает конфиг генерации со средним уровнем размышлений (MEDIUM)
    и мягким откатом, если версия SDK на сервере ждёт другой формат параметра.
    """
    mode = thinking_mode
    if mode != "off" and hasattr(types, "ThinkingConfig"):
        if mode == "level":
            try:
                return (
                    types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        thinking_config=types.ThinkingConfig(
                            include_thoughts=True,
                            thinking_level=THINKING_LEVEL,
                        ),
                    ),
                    "level",
                )
            except Exception as cfg_err:
                print(
                    f"ℹ️ Поле thinking_level не поддерживается текущей версией SDK ({cfg_err}), "
                    f"переключаюсь на thinking_budget={THINKING_BUDGET_FALLBACK}.",
                    flush=True,
                )
                mode = "budget"

        if mode == "budget":
            try:
                return (
                    types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        thinking_config=types.ThinkingConfig(
                            include_thoughts=True,
                            thinking_budget=THINKING_BUDGET_FALLBACK,
                        ),
                    ),
                    "budget",
                )
            except Exception as cfg_err:
                print(
                    f"ℹ️ Поле thinking_budget недоступно ({cfg_err}), оставляю базовый include_thoughts.",
                    flush=True,
                )
                mode = "basic"

        if mode == "basic":
            try:
                return (
                    types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        thinking_config=types.ThinkingConfig(include_thoughts=True),
                    ),
                    "basic",
                )
            except Exception as cfg_err:
                print(f"⚠️ ThinkingConfig недоступен в текущей версии SDK: {cfg_err}", flush=True)

    return types.GenerateContentConfig(system_instruction=SYSTEM_INSTRUCTION), "off"


def is_redundant_draft(thoughts_text: str, reply_text: str) -> bool:
    """Проверяет, не является ли блок мыслей просто слегка подправленным черновиком финального ответа."""
    if not thoughts_text or not reply_text:
        return False
    t_norm = " ".join(thoughts_text.lower().split())
    r_norm = " ".join(reply_text.lower().split())
    if t_norm == r_norm:
        return True
    similarity = difflib.SequenceMatcher(None, t_norm, r_norm).ratio()
    return similarity >= DRAFT_SIMILARITY_THRESHOLD


def extract_answer_and_thoughts(response):
    """Достаёт реальный нативный Reasoning (thought=True) по возможности, отсекая черновики-дубли."""
    thought_chunks = []
    answer_chunks = []

    candidates = getattr(response, "candidates", None) or []
    if candidates and getattr(candidates[0], "content", None):
        for part in (candidates[0].content.parts or []):
            p_text = getattr(part, "text", None)
            if not p_text:
                continue
            if getattr(part, "thought", False):
                thought_chunks.append(p_text.strip())
            else:
                answer_chunks.append(p_text.strip())

    thoughts_text = "\n\n".join([t for t in thought_chunks if t]).strip()
    reply_text = "\n\n".join([a for a in answer_chunks if a]).strip()

    if not reply_text:
        reply_text = (getattr(response, "text", "") or "").strip()

    if thoughts_text and HIDE_DRAFT_THOUGHTS and is_redundant_draft(thoughts_text, reply_text):
        print("📝 В thought пришёл почти дословный черновик ответа — плашку мыслей пропускаем.", flush=True)
        thoughts_text = ""

    return reply_text, thoughts_text


def build_channel_post_url(channel_id: int, message_id: int) -> str:
    cid_str = str(channel_id)
    internal_id = cid_str[4:] if cid_str.startswith("-100") else cid_str.lstrip("-")
    return f"https://t.me/c/{internal_id}/{message_id}"


def deliver_bro_message(chat_id, reply_text, thoughts_text="", reply_to_msg=None, prefix_text=""):
    """Отправляет ответ Бро; плашку мыслей вешает только если пришёл реальный непустой Reasoning."""
    full_reply = f"{prefix_text}{reply_text}" if prefix_text else reply_text
    escaped_reply = html.escape(full_reply)

    def _send(text_payload, html_mode=False):
        kwargs = {"parse_mode": "HTML", "disable_web_page_preview": True} if html_mode else {}
        if reply_to_msg is not None:
            return bot.reply_to(reply_to_msg, text_payload, **kwargs)
        return bot.send_message(chat_id, text_payload, **kwargs)

    if not thoughts_text:
        _send(full_reply, html_mode=False)
        return

    if THOUGHTS_MODE in ("channel_link", "channel_only") and MEMORY_CHANNEL_ID:
        try:
            stamp = datetime.now(MSK_TZ).strftime("%d.%m %H:%M МСК")
            trimmed_t = thoughts_text[:3700] + ("…" if len(thoughts_text) > 3700 else "")
            ch_html = (
                f"🕵️‍♂️ <b>Под коркой ({stamp}):</b>\n"
                f"<blockquote expandable>{html.escape(trimmed_t)}</blockquote>"
            )
            t_msg = bot.send_message(
                MEMORY_CHANNEL_ID,
                ch_html,
                parse_mode="HTML",
                disable_notification=True,
            )
            if THOUGHTS_MODE == "channel_link":
                link_url = build_channel_post_url(MEMORY_CHANNEL_ID, t_msg.message_id)
                linked_html = f'🧠 <a href="{link_url}">Под коркой (таплинк)</a>\n\n{escaped_reply}'
                if len(linked_html) <= 4096:
                    _send(linked_html, html_mode=True)
                    return
            else:
                _send(full_reply, html_mode=False)
                return
        except Exception as e:
            print(f"⚠️ Не удалось скинуть мысли в канал, откатываюсь в чат: {e}", flush=True)

    escaped_thoughts = html.escape(thoughts_text)
    thought_block = f"<blockquote expandable>🧠 <b>Под коркой (тапни):</b>\n{escaped_thoughts}</blockquote>"
    combined_html = f"{thought_block}\n\n{escaped_reply}"

    try:
        if len(combined_html) <= 4096:
            _send(combined_html, html_mode=True)
        else:
            short_t = html.escape(thoughts_text[:3700] + ("…" if len(thoughts_text) > 3700 else ""))
            bot.send_message(
                chat_id,
                f"<blockquote expandable>🧠 <b>Под коркой (тапни):</b>\n{short_t}</blockquote>",
                parse_mode="HTML",
            )
            _send(full_reply, html_mode=False)
    except Exception as e:
        print(f"⚠️ Ошибка HTML-разметки мыслей, отправляю чистый текст: {e}", flush=True)
        _send(full_reply, html_mode=False)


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
    """Упаковывает текущую память в читаемый JSON (без внутренних размышлений)."""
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


def next_fallback_thinking_mode(current_mode: str) -> str:
    order = ["level", "budget", "basic", "off"]
    if current_mode in order:
        idx = order.index(current_mode)
        if idx + 1 < len(order):
            return order[idx + 1]
    return "off"


def send_and_record(chat_id, live_parts, memory_user_text=None):
    """
    Отправляет запрос в Gemini по очереди через 2 ключа, забирает нативный Reasoning,
    а в историю самого Бро и в memory.json записывает ТОЛЬКО чистовую реплику.
    """
    global active_thinking_mode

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
    exhausted_keys_count = 0
    last_error = None

    for key_idx, api_client in enumerate(CLIENTS):
        if exhausted_until.get(key_idx, 0) > now_ts:
            exhausted_keys_count += 1
            continue

        current_mode = active_thinking_mode

        for attempt in range(6):
            try:
                bot.send_chat_action(chat_id, "typing")
                gen_cfg, resolved_mode = build_gen_config(thinking_mode=current_mode)
                current_mode = resolved_mode

                response = api_client.models.generate_content(
                    model=MODEL_NAME,
                    contents=request_contents,
                    config=gen_cfg,
                )

                active_thinking_mode = current_mode
                exhausted_until.pop(key_idx, None)
                reply_text, thoughts_text = extract_answer_and_thoughts(response)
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

                trigger_memory_save()
                return reply_text, thoughts_text

            except Exception as e:
                last_error = e
                err_str = str(e)
                err_lower = err_str.lower()

                if is_daily_quota_error(err_str):
                    exhausted_keys_count += 1
                    exhausted_until[key_idx] = time.time() + 1800
                    print(
                        f"🪫 Суточный лимит исчерпан на ключе #{key_idx + 1} ({MODEL_NAME}).",
                        flush=True,
                    )
                    break

                if current_mode != "off" and any(
                    w in err_lower for w in ("thinking_level", "thinking_budget", "thinking", "thought")
                ):
                    fallback_mode = next_fallback_thinking_mode(current_mode)
                    print(
                        f"⚠️ API отклонил режим размышлений '{current_mode}' ({err_str}) -> "
                        f"переключаюсь на '{fallback_mode}'.",
                        flush=True,
                    )
                    current_mode = fallback_mode
                    active_thinking_mode = fallback_mode
                    continue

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

    # Бьём тревогу про суточный лимит ТОЛЬКО если реально выдохлись все подключённые ключи
    if exhausted_keys_count >= len(CLIENTS):
        raise DailyQuotaExhaustedError("Исчерпан суточный лимит запросов на всех подключённых ключах.")

    raise last_error or RuntimeError("Не удалось получить ответ от Gemini API.")


def random_pinger(has_restored_memory: bool):
    first_run = not has_restored_memory
    retry_soon = False

    while True:
        if retry_soon:
            wait_seconds = 180
        elif first_run:
            wait_seconds = random.randint(150, 240)
        else:
            wait_seconds = random.randint(PING_MIN_SECONDS, PING_MAX_SECONDS)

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

        # Не вламываемся со случайным вбросом, если недавно шёл живой разговор
        if last_live_chat_ts > 0 and (time.time() - last_live_chat_ts) < MIN_SILENCE_AFTER_CHAT_SEC:
            now_msk_str = datetime.now(MSK_TZ).strftime("%H:%M")
            print(
                f"💬 [{now_msk_str} МСК] Недавно общались вживую — откладываю спонтанный вброс на новый цикл.",
                flush=True,
            )
            retry_soon = False
            continue

        # Проверяем лимит безответных заходов подряд (3 и стоп)
        unanswered = count_unanswered_impulses(YOUR_CHAT_ID)
        if unanswered >= MAX_UNANSWERED_PINGS:
            now_msk_str = datetime.now(MSK_TZ).strftime("%H:%M")
            print(
                f"🎩 [{now_msk_str} МСК] Уже висит {unanswered}/{MAX_UNANSWERED_PINGS} вбросов без ответа. "
                f"Бро хранит гордое молчание, пока Ира не напишет сама.",
                flush=True,
            )
            retry_soon = False
            continue

        try:
            stamp = datetime.now(MSK_TZ).strftime("%d.%m %H:%M МСК")
            if unanswered == MAX_UNANSWERED_PINGS - 1:
                impulse_body = FINAL_IMPULSE
            else:
                impulse_body = random.choice(SPONTANEOUS_IMPULSES)

            impulse_prompt = f"{IMPULSE_PREFIX} ({stamp}): {impulse_body}]"

            trigger = [types.Part.from_text(text=impulse_prompt)]
            reply_text, thoughts_text = send_and_record(
                YOUR_CHAT_ID,
                trigger,
                memory_user_text=impulse_prompt,
            )
            deliver_bro_message(YOUR_CHAT_ID, reply_text, thoughts_text)
            retry_soon = False
            print(
                f"📨 Бро ворвался в чат (безответная серия: {unanswered + 1}/{MAX_UNANSWERED_PINGS})!",
                flush=True,
            )
        except DailyQuotaExhaustedError:
            retry_soon = False
            print(
                "🪫 Пингер хотел написать, но лимит на обоих ключах пуст (обновление в 11:00 МСК). Сплю дальше.",
                flush=True,
            )
        except Exception as e:
            retry_soon = True
            print(f"❌ Временный сбой фонового вброса: {e}. Повторю через 3 минуты!", flush=True)


# Автосыщик ID канала (срабатывает только пока MEMORY_CHANNEL_ID ещё не задан)
@bot.channel_post_handler(func=lambda m: True)
def detect_channel_id(message):
    global MEMORY_CHANNEL_ID
    if MEMORY_CHANNEL_ID:
        return

    cid = message.chat.id
    title = message.chat.title or "Без названия"
    print(f"📡 Пойман сигнал из канала «{title}»! ID: {cid}", flush=True)

    MEMORY_CHANNEL_ID = cid
    trigger_memory_save()
    info_text = (
        f"🧠 Засёк техканал «{title}»!\n"
        f"Его ID для сейфа Render (`MEMORY_CHANNEL_ID`):\n`{cid}`\n\n"
        f"Я уже временно подцепил его на лету, но обязательно пропиши "
        f"`MEMORY_CHANNEL_ID` в Environment на Render, чтобы я помнил адрес после рестарта!"
    )

    if YOUR_CHAT_ID:
        try:
            bot.send_message(YOUR_CHAT_ID, info_text, parse_mode="Markdown")
        except Exception:
            bot.send_message(YOUR_CHAT_ID, info_text.replace("`", ""))


@bot.message_handler(commands=["memory"])
def memory_status_cmd(message):
    if not is_owner(message):
        return
    with history_lock:
        hist = list(user_histories.get(message.chat.id, []))
    count = len(hist)
    streak = count_unanswered_impulses(message.chat.id)
    pride_note = " (режим гордого молчания)" if streak >= MAX_UNANSWERED_PINGS else ""
    vault_state = f"подключён (`{MEMORY_CHANNEL_ID}`)" if MEMORY_CHANNEL_ID else "НЕ задан (`MEMORY_CHANNEL_ID`)"
    bot.reply_to(
        message,
        f"🧠 В черепной коробке сейчас реплик: {count} из {MAX_HISTORY}.\n"
        f"🔑 Активных ключей: {len(CLIENTS)} (интервал заходов: 3–5 ч.)\n"
        f"🎩 Безответных вбросов подряд: {streak} из {MAX_UNANSWERED_PINGS}{pride_note}\n"
        f"📦 Канал-хранилище: {vault_state}\n"
        f"🕵️‍♂️ Вывод мыслей: {THOUGHTS_MODE} (драйвер: {active_thinking_mode}, уровень: {THINKING_LEVEL})",
    )


@bot.message_handler(commands=["test"])
def test_cmd(message):
    global last_live_chat_ts
    if not is_owner(message):
        return
    last_live_chat_ts = time.time()
    try:
        stamp = datetime.now(MSK_TZ).strftime("%d.%m %H:%M МСК")
        impulse_body = random.choice(SPONTANEOUS_IMPULSES)
        impulse_prompt = f"[Тестовый импульс по команде Иры ({stamp}): {impulse_body}]"

        trigger = [types.Part.from_text(text=impulse_prompt)]
        reply_text, thoughts_text = send_and_record(
            message.chat.id,
            trigger,
            memory_user_text=impulse_prompt,
        )
        deliver_bro_message(
            message.chat.id,
            reply_text,
            thoughts_text,
            prefix_text="💥 [Проверка спонтанности]:\n\n",
        )
    except DailyQuotaExhaustedError:
        bot.reply_to(
            message,
            "🪫 Суточный лимит исчерпан на обоих ключах! На бесплатном тарифе обновится в 11:00 МСК.",
        )
    except Exception as e:
        bot.reply_to(message, f"Сервера в ауте даже после 6 попыток: {e}")


@bot.message_handler(content_types=["photo"])
def handle_photo(message):
    global last_live_chat_ts
    if not is_owner(message):
        return
    last_live_chat_ts = time.time()
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        caption = message.caption if message.caption else "Зацени эту картинку и прокомментируй в своём стиле."

        image_part = types.Part.from_bytes(data=downloaded_file, mime_type="image/jpeg")
        text_part = types.Part.from_text(text=caption)

        stamp = datetime.now(MSK_TZ).strftime("%d.%m %H:%M МСК")
        memory_note = f"[{stamp} | Ира скинула фото. Подпись: «{caption}»]"

        reply_text, thoughts_text = send_and_record(
            message.chat.id,
            [image_part, text_part],
            memory_user_text=memory_note,
        )
        deliver_bro_message(message.chat.id, reply_text, thoughts_text, reply_to_msg=message)
    except DailyQuotaExhaustedError:
        bot.reply_to(
            message,
            "🪫 Глаза бы глянули, да суточный лимит на обоих ключах пуст до 11:00 МСК!",
        )
    except Exception as e:
        bot.reply_to(message, f"Глаза заболели: {e}")


AUDIO_EXT_MIMES = {
    ".mp3": "audio/mp3",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".m4a": "audio/aac",
    ".aiff": "audio/aiff",
}


def extract_audio_meta(message):
    """Вытаскивает file_id, размер, MIME-тип и описание для треков, голосовух и аудио-документов."""
    if message.voice:
        return (
            message.voice.file_id,
            message.voice.file_size or 0,
            "audio/ogg",
            "голосовое сообщение",
            "",
        )

    if message.audio:
        a = message.audio
        label_parts = [p for p in (a.performer, a.title) if p]
        track_name = " — ".join(label_parts) if label_parts else (a.file_name or "без названия")
        ext = os.path.splitext((a.file_name or "").lower())[1]
        mime = AUDIO_EXT_MIMES.get(ext) or (a.mime_type or "audio/mp3").lower()
        if mime in ("audio/mpeg", "audio/mpga"):
            mime = "audio/mp3"
        elif mime in ("audio/mp4", "audio/x-m4a"):
            mime = "audio/aac"
        return a.file_id, a.file_size or 0, mime, "аудиофайл", track_name

    if message.document:
        d = message.document
        fname = d.file_name or ""
        ext = os.path.splitext(fname.lower())[1]
        raw_mime = (d.mime_type or "").lower()
        if ext in AUDIO_EXT_MIMES or raw_mime.startswith("audio/"):
            mime = AUDIO_EXT_MIMES.get(ext) or raw_mime or "audio/mp3"
            if mime in ("audio/mpeg", "audio/mpga"):
                mime = "audio/mp3"
            elif mime in ("audio/mp4", "audio/x-m4a"):
                mime = "audio/aac"
            return d.file_id, d.file_size or 0, mime, "аудио-документ", (fname or "без названия")

    return None


@bot.message_handler(content_types=["audio", "voice", "document"])
def handle_audio(message):
    global last_live_chat_ts
    if not is_owner(message):
        return

    meta = extract_audio_meta(message)
    if meta is None:
        # Если прилетел не звуковой документ (например, PDF или таблица), не молчим партизаном
        bot.reply_to(
            message,
            "Бумажную бюрократию в файлах я пока не препарирую — кидай текстом, картинкой или звуком.",
        )
        return

    file_id, file_size, mime_type, kind_label, track_name = meta

    # Стандартный лимит скачивания файлов через Telegram Bot API — 20 МБ
    if file_size and file_size > 20 * 1024 * 1024:
        bot.reply_to(
            message,
            "Твоя симфония весит больше 20 мегабайт — телеграмовская таможня такую бандуру не пропускает. "
            "Сожми в приличный MP3!",
        )
        return

    last_live_chat_ts = time.time()
    try:
        bot.send_chat_action(message.chat.id, "typing")
        file_info = bot.get_file(file_id)

        # Дополнительная подстраховка MIME по реальному пути файла на сервере Telegram
        path_ext = os.path.splitext((file_info.file_path or "").lower())[1]
        if path_ext in AUDIO_EXT_MIMES:
            mime_type = AUDIO_EXT_MIMES[path_ext]

        downloaded_file = bot.download_file(file_info.file_path)

        if message.caption:
            prompt_text = message.caption
        elif kind_label == "голосовое сообщение":
            prompt_text = "Прослушай моё голосовое сообщение и ответь по сути в своём стиле."
        else:
            prompt_text = (
                f"Прослушай этот трек («{track_name}») целиком — оцени текст, вокал, интонации, бит "
                f"и выдай свою развёрнутую рецензию в фирменном стиле."
            )

        title_info = f" «{track_name}»" if track_name else ""
        context_header = f"[Служебная пометка: Ира прислала {kind_label}{title_info}]\n{prompt_text}"

        audio_part = types.Part.from_bytes(data=downloaded_file, mime_type=mime_type)
        text_part = types.Part.from_text(text=context_header)

        stamp = datetime.now(MSK_TZ).strftime("%d.%m %H:%M МСК")
        caption_note = message.caption if message.caption else "(без подписи)"
        memory_note = f"[{stamp} | Ира скинула {kind_label}{title_info}. Подпись: «{caption_note}»]"

        reply_text, thoughts_text = send_and_record(
            message.chat.id,
            [audio_part, text_part],
            memory_user_text=memory_note,
        )
        deliver_bro_message(message.chat.id, reply_text, thoughts_text, reply_to_msg=message)
    except DailyQuotaExhaustedError:
        bot.reply_to(
            message,
            "🪫 Уши бы послушали, да суточный лимит на обоих ключах пуст до 11:00 МСК!",
        )
    except Exception as e:
        print(f"❌ Ошибка обработки аудио: {e}", flush=True)
        bot.reply_to(message, f"Барабанные перепонки закоротило: {e}")


@bot.message_handler(func=lambda m: True)
def handle_chat(message):
    global last_live_chat_ts
    if not is_owner(message) or not message.text:
        return
    last_live_chat_ts = time.time()
    try:
        reply_text, thoughts_text = send_and_record(
            message.chat.id,
            [types.Part.from_text(text=message.text)],
            memory_user_text=message.text,
        )
        deliver_bro_message(message.chat.id, reply_text, thoughts_text, reply_to_msg=message)
    except DailyQuotaExhaustedError:
        bot.reply_to(
            message,
            "🪫 Суточный паёк на обоих ключах выпит до дна! "
            "На бесплатном тарифе свежие талоны подвезут в 11:00 по Москве.",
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
    streak = count_unanswered_impulses(YOUR_CHAT_ID) if YOUR_CHAT_ID else 0
    return (
        f"Бро на {MODEL_NAME} жив! Ключей: {len(CLIENTS)} | "
        f"Хранилище ТГ: {'ВКЛ' if MEMORY_CHANNEL_ID else 'ЖДЁТ ID'} | "
        f"Мысли: {THOUGHTS_MODE} ({active_thinking_mode}/{THINKING_LEVEL}) | "
        f"Безответных вбросов: {streak}/{MAX_UNANSWERED_PINGS}"
    )


def run_web():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)


if __name__ == "__main__":
    now_msk_str = datetime.now(MSK_TZ).strftime("%H:%M")
    print(
        f"👹 [{now_msk_str} МСК] Бро на {MODEL_NAME} стартует! "
        f"Ключей: {len(CLIENTS)} | ID хозяйки: {YOUR_CHAT_ID} | "
        f"Канал памяти: {MEMORY_CHANNEL_ID} | Мысли: {THOUGHTS_MODE} ({THINKING_LEVEL})",
        flush=True,
    )

    restored_count = load_memory_from_channel()

    threading.Thread(target=run_web, daemon=True).start()
    threading.Thread(target=random_pinger, args=(restored_count > 0,), daemon=True).start()

    for wait_attempt in range(6):
        try:
            bot.remove_webhook()
            bot.get_updates(offset=-1, timeout=1)
            break
        except Exception as e:
            print(f"⏳ Жду закрытия старого контейнера ({wait_attempt + 1}/6): {e}", flush=True)
            time.sleep(5)

    bot.infinity_polling(timeout=20, long_polling_timeout=10)
