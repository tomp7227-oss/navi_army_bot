"""
Бот для канала NAVI ULTRAS: присылает черновик тебе, а в канал публикует
только после нажатия «Одобрить».

Запуск:
    pip install requests
    BOT_TOKEN=... OWNER_ID=... python bot.py
"""
import html
import json
import os
import sys
import time
import uuid

import requests

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL = os.environ.get("CHANNEL", "@naviultras")
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))

API = f"https://api.telegram.org/bot{TOKEN}"
SIGNATURE = '🟡 <a href="https://t.me/naviultras">NAVI ULTRAS | Сатира</a>'
DRAFTS_FILE = "drafts.json"
CAPTION_LIMIT = 1024


def api(method, **params):
    r = requests.post(f"{API}/{method}", json=params, timeout=60)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"{method}: {data}")
    return data["result"]


def load_drafts():
    if os.path.exists(DRAFTS_FILE):
        with open(DRAFTS_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_drafts(drafts):
    with open(DRAFTS_FILE, "w", encoding="utf-8") as f:
        json.dump(drafts, f, ensure_ascii=False, indent=2)


def build_post(text):
    """Текст поста + подпись со ссылкой на канал."""
    return f"{html.escape(text)}\n\n{SIGNATURE}"


def send_post(chat_id, post, photo=None, markup=None):
    """Отправляет пост (с фото или без). Кнопки крепятся к последнему сообщению."""
    base = {"chat_id": chat_id, "parse_mode": "HTML"}
    if markup:
        base["reply_markup"] = markup
    if photo and len(post) <= CAPTION_LIMIT:
        return api("sendPhoto", photo=photo, caption=post, **base)
    if photo:
        api("sendPhoto", chat_id=chat_id, photo=photo)
    return api("sendMessage", text=post, disable_web_page_preview=True, **base)


def send_draft(text, photo=None):
    """Создаёт черновик и присылает его владельцу с кнопками."""
    draft_id = uuid.uuid4().hex[:8]
    drafts = load_drafts()
    drafts[draft_id] = {"text": text, "photo": photo, "status": "pending"}
    save_drafts(drafts)
    markup = {"inline_keyboard": [[
        {"text": "✅ Одобрить", "callback_data": f"ok:{draft_id}"},
        {"text": "❌ Отклонить", "callback_data": f"no:{draft_id}"},
    ]]}
    send_post(OWNER_ID, build_post(text), photo, markup)
    return draft_id


def set_status_button(cb, label):
    msg = cb["message"]
    api("editMessageReplyMarkup", chat_id=msg["chat"]["id"],
        message_id=msg["message_id"],
        reply_markup={"inline_keyboard": [[{"text": label, "callback_data": "done"}]]})


def handle_callback(cb):
    if cb["from"]["id"] != OWNER_ID:
        api("answerCallbackQuery", callback_query_id=cb["id"], text="Нет доступа")
        return
    action, _, draft_id = cb["data"].partition(":")
    if action == "done":
        api("answerCallbackQuery", callback_query_id=cb["id"])
        return
    drafts = load_drafts()
    draft = drafts.get(draft_id)
    if not draft or draft["status"] != "pending":
        api("answerCallbackQuery", callback_query_id=cb["id"], text="Уже обработано")
        return
    if action == "ok":
        send_post(CHANNEL, build_post(draft["text"]), draft["photo"])
        draft["status"] = "published"
        label = "✅ Опубликовано"
    else:
        draft["status"] = "rejected"
        label = "❌ Отклонено"
    save_drafts(drafts)
    set_status_button(cb, label)
    api("answerCallbackQuery", callback_query_id=cb["id"], text=label)


def handle_message(msg):
    text = msg.get("text", "")
    user_id = msg["from"]["id"]
    if text.startswith("/start"):
        api("sendMessage", chat_id=msg["chat"]["id"],
            text=f"Твой ID: {user_id}\nВпиши его в настройку OWNER_ID и перезапусти бота.")
    elif text.startswith("/test") and user_id == OWNER_ID:
        send_draft("Тестовый пост: проверка кнопок «Одобрить» и «Отклонить».")


def run_once():
    """Один проход (для GitHub Actions): обработать накопившиеся нажатия и сообщения."""
    offset = load_drafts().get("_offset")
    updates = api("getUpdates", offset=offset, timeout=0,
                  allowed_updates=["message", "callback_query"])
    for upd in updates:
        try:
            if "callback_query" in upd:
                handle_callback(upd["callback_query"])
            elif "message" in upd:
                handle_message(upd["message"])
        except Exception as e:  # одна ошибка не должна ломать остальные обновления
            print("Ошибка:", e)
    drafts = load_drafts()
    if updates:
        drafts["_offset"] = updates[-1]["update_id"] + 1
    save_drafts(drafts)


def main():
    if "--once" in sys.argv:
        run_once()
        return
    if not OWNER_ID:
        print("OWNER_ID не задан: напиши боту /start, он пришлёт твой ID.")
    print("Бот запущен.")
    offset = None
    while True:
        try:
            updates = api("getUpdates", offset=offset, timeout=30,
                          allowed_updates=["message", "callback_query"])
            for upd in updates:
                offset = upd["update_id"] + 1
                if "callback_query" in upd:
                    handle_callback(upd["callback_query"])
                elif "message" in upd:
                    handle_message(upd["message"])
        except Exception as e:  # сеть моргнула или Telegram ответил ошибкой
            print("Ошибка:", e)
            time.sleep(5)


if __name__ == "__main__":
    main()
