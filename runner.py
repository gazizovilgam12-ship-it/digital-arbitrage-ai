import os
import sys
import time
import runpy
import traceback

import requests


def notify(text):
    try:
        token = os.environ.get("BOT_TOKEN")
        chat = os.environ.get("ADMIN_CHAT_ID")
        if token and chat:
            requests.post(
                "https://api.telegram.org/bot" + token + "/sendMessage",
                data={"chat_id": chat, "text": text[:3900]},
                timeout=15,
            )
    except Exception:
        pass


try:
    runpy.run_path("bot.py", run_name="__main__")
except BaseException:
    err = traceback.format_exc()
    print(err, flush=True)
    notify("🚨 Ошибка запуска:\n" + err[-3500:])
    time.sleep(3)
    sys.exit(1)
