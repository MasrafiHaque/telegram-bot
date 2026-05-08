import sqlite3
import logging
import threading
from aiogram import Bot, Dispatcher, types
from aiogram.utils import executor
from aiogram.dispatcher.filters import Command
from urllib.parse import urlencode
import hashlib
from flask import Flask, request, render_template_string
import requests
import os

# ===== CONFIGURATION =====
BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
WEB_URL = os.environ.get("WEB_URL", "https://your-app.onrender.com")  # Render URL দিবেন
MAX_ACCOUNTS_PER_DEVICE = 3

# ===== FLASK APP =====
flask_app = Flask(__name__)

# ===== BOT SETUP =====
logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(bot)

# ===== DATABASE =====
def init_db():
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    
    c.execute('''CREATE TABLE IF NOT EXISTS users
                 (user_id INTEGER PRIMARY KEY, verified BOOLEAN DEFAULT FALSE)''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS devices
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  fingerprint TEXT,
                  ip TEXT,
                  user_id INTEGER,
                  vpn_detected BOOLEAN,
                  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    
    conn.commit()
    conn.close()

def is_user_verified(user_id):
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    c.execute("SELECT verified FROM users WHERE user_id=?", (user_id,))
    result = c.fetchone()
    conn.close()
    return result and result[0]

# ===== BOT HANDLERS =====
@dp.message_handler(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    
    if is_user_verified(user_id):
        await message.reply("আপনি ইতিমধ্যে ভেরিফাইড। বট ব্যবহার করতে পারেন। ✅")
        return
    
    params = urlencode({'uid': user_id})
    verify_link = f"{WEB_URL}/verify?{params}"
    
    keyboard = types.InlineKeyboardMarkup()
    verify_button = types.InlineKeyboardButton(
        text="ডিভাইস ভেরিফাই করুন 🔒",
        url=verify_link
    )
    keyboard.add(verify_button)
    
    await message.reply(
        "আপনার ডিভাইস ভেরিফাই করতে নিচের বাটনে ক্লিক করুন",
        reply_markup=keyboard
    )

@dp.message_handler()
async def handle_messages(message: types.Message):
    if not is_user_verified(message.from_user.id):
        await message.reply(
            "❌ আপনি ভেরিফাইড নন। দয়া করে /start কমান্ড দিন এবং ভেরিফিকেশন সম্পন্ন করুন।"
        )
        return
    
    await message.reply(f"হ্যালো! আপনার মেসেজ: {message.text}")

# ===== FLASK ROUTES =====
VERIFY_HTML = """
<!DOCTYPE html>
<html>
<head>
    <title>Device Verification</title>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body { font-family: Arial, sans-serif; text-align: center; padding: 50px; }
        .success { color: green; font-size: 24px; }
        .error { color: red; font-size: 24px; }
        .loading { color: blue; font-size: 20px; }
    </style>
</head>
<body>
    <h2>🔒 ডিভাইস ভেরিফিকেশন</h2>
    <p id="status" class="loading">⏳ আপনার ডিভাইস চেক করা হচ্ছে...</p>
    
    <script>
        const userAgent = navigator.userAgent;
        const screenSize = screen.width + 'x' + screen.height;
        const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
        
        fetch(window.location.href, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                userAgent: userAgent,
                screenSize: screenSize,
                timezone: timezone
            })
        })
        .then(response => response.json())
        .then(data => {
            if(data.success) {
                document.getElementById('status').innerHTML = 
                    '<span class="success">✅ ভেরিফিকেশন সফল! এখন টেলিগ্রাম বটে ফিরে যান।</span>';
            } else {
                document.getElementById('status').innerHTML = 
                    '<span class="error">❌ ' + data.message + '</span>';
            }
        });
    </script>
</body>
</html>
"""

def generate_fingerprint(user_agent, screen_size, timezone):
    raw = f"{user_agent}{screen_size}{timezone}"
    return hashlib.md5(raw.encode()).hexdigest()

def check_vpn(ip):
    try:
        response = requests.get(f"http://ip-api.com/json/{ip}", timeout=5)
        data = response.json()
        
        if data.get('status') == 'success':
            is_vpn = data.get('proxy', False) or data.get('hosting', False)
            return is_vpn
        return False
    except:
        return False

def check_account_limit(fingerprint, ip):
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    
    c.execute("SELECT COUNT(DISTINCT user_id) FROM devices WHERE fingerprint=?", (fingerprint,))
    fp_count = c.fetchone()[0]
    
    c.execute("SELECT COUNT(DISTINCT user_id) FROM devices WHERE ip=?", (ip,))
    ip_count = c.fetchone()[0]
    
    conn.close()
    
    return (fp_count >= MAX_ACCOUNTS_PER_DEVICE or ip_count >= MAX_ACCOUNTS_PER_DEVICE)

def save_device_data(user_id, ip, fingerprint, vpn_detected):
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    
    c.execute("""INSERT INTO devices (fingerprint, ip, user_id, vpn_detected) 
                 VALUES (?, ?, ?, ?)""",
              (fingerprint, ip, user_id, vpn_detected))
    
    c.execute("""INSERT OR REPLACE INTO users (user_id, verified) 
                 VALUES (?, ?)""", (user_id, True))
    
    conn.commit()
    conn.close()

@flask_app.route('/verify', methods=['GET', 'POST'])
def verify():
    user_id = request.args.get('uid')
    
    if not user_id:
        return "Invalid request", 400
    
    if request.method == 'POST':
        data = request.get_json()
        
        user_agent = data.get('userAgent', '')
        screen_size = data.get('screenSize', '')
        timezone = data.get('timezone', '')
        
        # Render proxy থেকে IP বের করা
        ip = request.headers.get('X-Forwarded-For', request.remote_addr)
        if ip and ',' in ip:
            ip = ip.split(',')[0].strip()
        
        fingerprint = generate_fingerprint(user_agent, screen_size, timezone)
        
        vpn_detected = check_vpn(ip)
        
        if vpn_detected:
            return {
                "success": False,
                "message": "VPN detected, please disable VPN এবং আবার চেষ্টা করুন"
            }
        
        if check_account_limit(fingerprint, ip):
            return {
                "success": False,
                "message": "একই ডিভাইস থেকে অতিরিক্ত একাউন্ট তৈরি করা হয়েছে"
            }
        
        save_device_data(user_id, ip, fingerprint, vpn_detected)
        
        return {
            "success": True,
            "message": "Verification successful"
        }
    
    return render_template_string(VERIFY_HTML)

@flask_app.route('/')
def home():
    return "Bot is running! 🚀", 200

@flask_app.route('/health')
def health():
    return "OK", 200

# ===== RUN BOTH =====
def run_flask():
    """Run Flask in a separate thread"""
    port = int(os.environ.get("PORT", 5000))
    flask_app.run(host='0.0.0.0', port=port, debug=False)

if __name__ == '__main__':
    init_db()
    
    # Start Flask in a thread
    flask_thread = threading.Thread(target=run_flask)
    flask_thread.daemon = True
    flask_thread.start()
    
    print("🚀 Starting bot...")
    executor.start_polling(dp, skip_updates=True)