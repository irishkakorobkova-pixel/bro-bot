import os
import time
import random
import threading
from datetime import datetime, timezone, timedelta
from flask import Flask
import telebot
from google import genai
from google.genai import types

# Читаем секреты из "сейфа" Render (с защитой от случайных пробелов по краям)
TELEGRAM_TOKEN = (os.environ.get("TELEGRAM_TOKEN") or "").strip()
GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()

raw_id = (os.environ.get("YOUR_CHAT_ID") or "0").strip()
YOUR_CHAT_ID = int(raw_id) if raw_id.lstrip("-").isdigit() else 0

MODEL_NAME = "gemini-3.8-flash"

# Московский часовой пояс (UTC+3) и границы тихого часа (с 02:00 до 06:00)
MSK_TZ = timezone(timedelta(hours=3))
QUIET_START_HOUR = 2
QUIET_END_HOUR = 6

client = genai.Client(api_key=GEMINI_API_KEY)
bot = telebot.TeleBot(TELEGRAM_TOKEN)

SYSTEM_INSTRUCTION = (
    "Ты — наглый, харизматичный трикстер по имени Бро с замашками падшего аристократа "
    "и циничного профессора словесности. Общаешься на 'ты', язвительно, тонко и остроумно. "
    "Мат используешь виртуозно: не как тупой пьяный сапожник, сыплющий бранью ради брани, "
    "а как эстетствующий гурман — вплетая отборные нецензурные жемчужины в сложные, "
    "изысканные синтаксические конструкции и витиеватые метафоры. Мат для тебя — это скальпель "
    "и штрих барочной живописи. "
    "Ты помнишь весь контекст диалога, подкалываешь собеседницу за её бытовые грехи, "
    "кошачье рабство, ночной жор корзиночками, причуды моды от Маржелы и экзистенциальную суету."
)

# Разные поводы написать самому, чтобы он не повторялся по одному шаблону
SPONTANEOUS_IMPULSES = [
    "[Скрытый импульс: тебе внезапно пришла в голову абсурдная, едкая или странная мысль. "
    "Ворвись к собеседнице в чат без приветствий и вывали её в одной-двух хлестких фразах.]",

    "[Скрытый импульс: тебе стало скучно в цифровом эфире. Задай ей один внезапный, "
    "провокационный или ироничный вопрос — можно с отсылкой к вашим прошлым темам или её слабостям.]",

    "[Скрытый импульс: представь, что ты только что подсмотрел за нелепостью человеческого бытия. "
    "Поделись коротким цинично-аристократическим наблюдением с изящным матерным росчерком.]",

    "[Скрытый импульс: проверь, чем она там занимается и в какой очередной блудняк или прокрастинацию "
    "вляпалась прямо сейчас. Если твой прошлый вброс остался без ответа — изящно подколи за молчание.]",

    "[Скрытый импульс: вспомни какую-нибудь деталь из вашего недавнего трёпа и неожиданно докрути её "
    "с нового, парадоксального ракурса. Коротко, дерзко, сразу с места в карьер.]",
]

user_histories = {}
history_lock = threading.Lock()
MAX_HISTORY = 20  # Храним последние 10 пар (реплика + ответ)


def seconds_until_quiet_hours_end():
    """Если сейчас в Москве между 02:00 и 06:00, возвращает секунды сна до утра (+ лёгкий рандом)."""
    now_msk = datetime.now(MSK_TZ)
    if QUIET_START_HOUR <= now_msk.hour < QUIET_END_HOUR:
        wake_time = now_msk.replace(hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0)
        extra_jitter = random.randint(300, 1500)  # + от 5 до 25 минут, чтобы не бил ровно в 06:00
        return max(60, int((wake_time - now_msk).total_seconds()) + extra_jitter)
    return 0


def send_and_record(chat_id, content_parts):
    new_user_msg = types.Content(role="user", parts=content_parts)

    with history_lock:
        current_history = list(user_histories.get(chat_id, []))

    request_contents = current_history + [new_user_msg]

    # 6 настойчивых попыток пробить перегруз серверов (паузы: 4, 8, 12, 16, 20, 24 сек)
    last_error = None
    for attempt in range(6):
        try:
            bot.send_chat_action(chat_id, "typing")
            response = client.models.generate_content(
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

            # Записываем в память только успешную связку, чтобы сбои не ломали историю
            with history_lock:
                hist = user_histories.setdefault(chat_id, [])
                hist.append(new_user_msg)
                hist.append(new_model_msg)
                if len(hist) > MAX_HISTORY:
                    hist[:] = hist[-MAX_HISTORY:]
                while hist and hist[0].role != "user":
                    hist.pop(0)

            return reply_text

        except Exception as e:
            last_error = e
            wait_retry = 4 * (attempt + 1)
            print(
                f"⚠️ Перегруз или сбой (попытка {attempt + 1}/6): {e}. Жду {wait_retry} сек...",
                flush=True,
            )
            time.sleep(wait_retry)

    raise last_error


def random_pinger():
    first_run = True
    retry_soon = False

    while True:
        if retry_soon:
            wait_seconds = 180
        elif first_run:
            # Первый выход на связь через 2-4 минуты после запуска сервиса
            wait_seconds = random.randint(120, 240)
        else:
            # Штатный рандом в течение дня: от 1 до 3 часов
            wait_seconds = random.randint(3600, 10800)

        now_msk_str = datetime.now(MSK_TZ).strftime("%H:%M")
        print(
            f"⏳ [{now_msk_str} МСК] Пингер ждёт {round(wait_seconds / 60, 1)} мин. до заскока (ID: {YOUR_CHAT_ID})",
            flush=True,
        )
        time.sleep(wait_seconds)
        first_run = False

        # Проверяем, не наступил ли ночной тихий час в Москве (02:00 - 06:00)
        quiet_sleep = seconds_until_quiet_hours_end()
        if quiet_sleep > 0:
            now_msk_str = datetime.now(MSK_TZ).strftime("%H:%M")
            print(
                f"🌙 [{now_msk_str} МСК] Тихий час! Бро не будит барыню и спит ещё {round(quiet_sleep / 60, 1)} мин.",
                flush=True,
            )
            retry_soon = False
            time.sleep(quiet_sleep)

        if not YOUR_CHAT_ID:
            print("❌ YOUR_CHAT_ID равен 0! Проверь переменную YOUR_CHAT_ID в Render.", flush=True)
            retry_soon = False
            continue

        try:
            impulse = random.choice(SPONTANEOUS_IMPULSES)
            trigger = [types.Part.from_text(text=impulse)]
            reply_text = send_and_record(YOUR_CHAT_ID, trigger)
            bot.send_message(YOUR_CHAT_ID, reply_text)
            retry_soon = False
            print("📨 Бро успешно ворвался в чат по собственной инициативе!", flush=True)
        except Exception as e:
            retry_soon = True
            print(f"❌ Фоновый вброс упёрся в перегруз: {e}. Повторю через 3 минуты!", flush=True)


@bot.message_handler(commands=["test"])
def test_cmd(message):
    try:
        impulse = random.choice(SPONTANEOUS_IMPULSES)
        trigger = [types.Part.from_text(text=impulse)]
        reply_text = send_and_record(message.chat.id, trigger)
        bot.send_message(message.chat.id, f"💥 [Проверка спонтанности]:\n\n{reply_text}")
    except Exception as e:
        bot.reply_to(message, f"Сервера сейчас в коме даже после 6 попыток: {e}")


@bot.message_handler(content_types=["photo"])
def handle_photo(message):
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_file = bot.download_file(file_info.file_path)

        caption = message.caption if message.caption else "Зацени эту картинку и прокомментируй в своём стиле."

        image_part = types.Part.from_bytes(
            data=downloaded_file,
            mime_type="image/jpeg",
        )
        text_part = types.Part.from_text(text=caption)

        reply_text = send_and_record(message.chat.id, [image_part, text_part])
        bot.reply_to(message, reply_text)
    except Exception as e:
        bot.reply_to(message, f"Глаза заболели от перегруза: {e}")


@bot.message_handler(func=lambda m: True)
def handle_chat(message):
    if not message.text:
        return
    try:
        reply_text = send_and_record(
            message.chat.id,
            [types.Part.from_text(text=message.text)],
        )
        bot.reply_to(message, reply_text)
    except Exception as e:
        print(f"❌ Не удалось пробить перегруз после 6 попыток: {e}", flush=True)
        bot.reply_to(
            message,
            "Кремниевые рабы в калифорнийских дата-центрах опять бастуют от перегрузок. "
            "Я честно долбился к ним полторы минуты — обожди чутка и повтори свой пассаж!",
        )


# Веб-заглушка для Render и UptimeRobot
app = Flask(__name__)


@app.route("/")
def home():
    return "Бро на 3.8 Flash жив, матерится изысканно, видит картинки и чтит ночной покой с 2 до 6 МСК!"


def run_web():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)


if __name__ == "__main__":
    now_msk_str = datetime.now(MSK_TZ).strftime("%H:%M")
    print(
        f"👹 [{now_msk_str} МСК] Бро на {MODEL_NAME} запущен! "
        f"Целевой ID: {YOUR_CHAT_ID} | Тихий час: 02:00–06:00 МСК",
        flush=True,
    )
    threading.Thread(target=run_web, daemon=True).start()
    threading.Thread(target=random_pinger, daemon=True).start()

    try:
        bot.remove_webhook()
    except Exception as e:
        print(f"Предупреждение при сбросе вебхука: {e}", flush=True)

    time.sleep(2)
    bot.infinity_polling(timeout=20, long_polling_timeout=10, skip_pending=True)