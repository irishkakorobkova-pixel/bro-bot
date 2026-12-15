import os
import io
import time
import random
import threading
from PIL import Image
from flask import Flask
import telebot
from google import genai
from google.genai import types

# Читаем секреты из настроек Render
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
raw_id = os.environ.get("YOUR_CHAT_ID", "0")
YOUR_CHAT_ID = int(raw_id) if raw_id.isdigit() else 0
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

MODEL_NAME = "gemini-3.8-flash"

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

user_histories = {}
MAX_HISTORY = 20

# Функция отправки с памятью, скользящим окном и упорным авто-повтором
def send_and_record(chat_id, content_parts):
    if chat_id not in user_histories:
        user_histories[chat_id] = []
        
    user_histories[chat_id].append(
        types.Content(role="user", parts=content_parts)
    )
    
    if len(user_histories[chat_id]) > MAX_HISTORY:
        user_histories[chat_id] = user_histories[chat_id][-MAX_HISTORY:]
        
    # Делаем 5 настойчивых попыток достучаться до серверов
    last_error = None
    for attempt in range(5):
        try:
            bot.send_chat_action(chat_id, 'typing')
            response = client.models.generate_content(
                model=MODEL_NAME,
                contents=user_histories[chat_id],
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION
                )
            )
            
            # Запоминаем ответ
            user_histories[chat_id].append(
                types.Content(role="model", parts=[types.Part.from_text(text=response.text)])
            )
            
            if len(user_histories[chat_id]) > MAX_HISTORY:
                user_histories[chat_id] = user_histories[chat_id][-MAX_HISTORY:]
                
            return response.text
        except Exception as e:
            last_error = e
            # Жирная нарастающая пауза: 4с, 8с, 12с, 16с, 20с
            sleep_time = 4 * (attempt + 1)
            time.sleep(sleep_time)
            
    # Если за 5 заходов Гугл так и не очнулся — отдаем ошибку
    raise last_error

# Фоновый пингер — с памятью и ретраями
def random_pinger():
    while True:
        wait_seconds = random.randint(3600, 10800)
        time.sleep(wait_seconds)
        try:
            if YOUR_CHAT_ID:
                trigger = [
                    types.Part.from_text(
                        text="[Внезапно ворвись в тишину! Выдай одну короткую дерзкую мысль или вопрос. "
                             "Учти контекст того, о чём мы трепались раньше. Пиши сразу вброс, без прелюдий.]"
                    )
                ]
                reply_text = send_and_record(YOUR_CHAT_ID, trigger)
                bot.send_message(YOUR_CHAT_ID, reply_text)
        except Exception as e:
            print(f"Ошибка фонового пинга: {e}")

@bot.message_handler(commands=['test'])
def test_cmd(message):
    try:
        trigger = [
            types.Part.from_text(
                text="[Внезапно ворвись в чат с дерзким вбросом, учитывая контекст прошлых сообщений.]"
            )
        ]
        reply_text = send_and_record(message.chat.id, trigger)
        bot.send_message(message.chat.id, f"💥 [Тест внезапности]:\n\n{reply_text}")
    except Exception as e:
        bot.reply_to(message, "Даже для внезапного вброса сервера сейчас слишком перегружены. Дай им минуту.")

@bot.message_handler(content_types=['photo'])
def handle_photo(message):
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        image = Image.open(io.BytesIO(downloaded_file))
        caption = message.caption if message.caption else "Зацени эту картинку и прокомментируй в своём стиле."
        
        reply_text = send_and_record(
            message.chat.id, 
            [image, types.Part.from_text(text=caption)]
        )
        bot.reply_to(message, reply_text)
    except Exception as e:
        bot.reply_to(message, "Мой взор затуманился: сервера обработки изображений временно в ауте. Попробуй чуть позже.")

@bot.message_handler(func=lambda m: True)
def handle_chat(message):
    try:
        reply_text = send_and_record(
            message.chat.id, 
            [types.Part.from_text(text=message.text)]
        )
        bot.reply_to(message, reply_text)
    except Exception as e:
        bot.reply_to(
            message, 
            "Господи, кремниевые рабы в калифорнийских дата-центрах опять устроили забастовку от перегрузок. "
            "Я пытался достучаться целую минуту. Обожди немного и повтори свой пассаж!"
        )

# Веб-заглушка для Render и UptimeRobot
app = Flask(__name__)

@app.route('/')
def home():
    return "Бро жив, здоров, матерится изысканно и помнит всё!"

def run_web():
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)

if __name__ == "__main__":
    print("👹 Финальная версия Бро запущена: Flash 3.8, ретраи, барокко и память!")
    threading.Thread(target=run_web, daemon=True).start()
    threading.Thread(target=random_pinger, daemon=True).start()
    bot.infinity_polling()