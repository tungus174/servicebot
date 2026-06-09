1. pip install -r requirements.txt

2. Откройте файл bot.py и укажите:
BOT_TOKEN - токен вашего бота от BotFather
ADMIN_IDS - список Telegram ID администраторов

3. python bot.py

При первом запуске автоматически создадутся:
Файл базы данных service_center.db
Папка reports для хранения PDF-отчетов

aiogram >= 3.0.0 
aiosqlite >= 0.19.0 
reportlab >= 4.0.0 
pytz >= 2023.0 
