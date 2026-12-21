"""Send one test notice through the configured Telegram bot."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from phone_agent import config as C, notify
print("sent" if notify.send(C.load(), "<b>تلفن ایجنت صوتی:</b>\nاین یه پیام آزمایشیه از منشی خط خونه. پیغام تماس‌ها همین‌جوری میاد.") else "failed")
