"""
Бот для канала NAVI ULTRAS: присылает черновик тебе, а в канал публикует
только после нажатия «Одобрить».

Запуск:
    pip install requests
    BOT_TOKEN=... OWNER_ID=... python bot.py
"""
import datetime
import email.utils
import html
import json
import os
import re
import sys
import time
import uuid
import xml.etree.ElementTree as ET

import requests

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL = os.environ.get("CHANNEL", "@naviultras")
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))

API = f"https://api.telegram.org/bot{TOKEN}"
SIGNATURE = '🟡 <a href="https://t.me/naviultras">NAVI ULTRAS | Сатира</a>'
DRAFTS_FILE = "drafts.json"
CAPTION_LIMIT = 1024

# ---- Источники новостей (RSS). Сюда можно добавлять новые ленты. ----
# (название, адрес, брать ли картинку со страницы новости)
FEEDS = [
    ("Sports.ru Кибер", "https://cyber.sports.ru/rss/topnews.xml", True),
    ("Google Новости", "https://news.google.com/rss/search?q=NAVI+CS2+when%3A2d&hl=ru&gl=RU&ceid=RU%3Aru", False),
]
NAVI_RE = re.compile(r"\b(navi|нави)\b|natus vincere|натус винсере", re.IGNORECASE)
RUMOR_WORDS = ["слух", "инсайд", "может перейти", "может покинуть", "может уйти",
               "интересуется", "интересовал", "близок к", "по информации", "ведёт переговоры",
               "ведет переговоры", "рассматривает"]
MAX_AGE_HOURS = 48   # старше этого возраста новости не берём
MAX_PER_RUN = 3      # не больше столько черновиков за один запуск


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
    ids = []
    if photo and len(post) <= CAPTION_LIMIT:
        ids.append(api("sendPhoto", photo=photo, caption=post, **base)["message_id"])
        return ids
    if photo:
        ids.append(api("sendPhoto", chat_id=chat_id, photo=photo)["message_id"])
    ids.append(api("sendMessage", text=post, disable_web_page_preview=True, **base)["message_id"])
    return ids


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
    post = build_post(text)
    try:
        ids = send_post(OWNER_ID, post, photo, markup)
    except Exception as e:
        if not photo:
            raise
        print("Фото не отправилось, шлю без фото:", e)
        photo = None
        ids = send_post(OWNER_ID, post, None, markup)
    drafts = load_drafts()
    drafts[draft_id]["owner_msgs"] = ids
    drafts[draft_id]["photo"] = photo
    save_drafts(drafts)
    return draft_id


def set_status_button(cb, label):
    msg = cb["message"]
    api("editMessageReplyMarkup", chat_id=msg["chat"]["id"],
        message_id=msg["message_id"],
        reply_markup={"inline_keyboard": [[{"text": label, "callback_data": "done"}]]})


def safe_answer(cb, text=None):
    """Ответ на нажатие кнопки. Ошибки игнорируем: пост уже обработан."""
    try:
        params = {"callback_query_id": cb["id"]}
        if text:
            params["text"] = text
        api("answerCallbackQuery", **params)
    except Exception as e:
        print("answerCallbackQuery:", e)


def handle_callback(cb):
    if cb["from"]["id"] != OWNER_ID:
        safe_answer(cb, "Нет доступа")
        return
    action, _, draft_id = cb["data"].partition(":")
    if action == "done":
        safe_answer(cb)
        return
    drafts = load_drafts()
    draft = drafts.get(draft_id)
    if not draft or draft["status"] != "pending":
        safe_answer(cb, "Уже обработано")
        return
    chat_id = cb["message"]["chat"]["id"]
    if action == "ok":
        send_post(CHANNEL, build_post(draft["text"]), draft["photo"])
        draft["status"] = "published"
        save_drafts(drafts)
        set_status_button(cb, "✅ Опубликовано")
        safe_answer(cb, "Опубликовано")
    else:
        draft["status"] = "rejected"
        save_drafts(drafts)
        # удаляем черновик из чата с ботом
        for message_id in draft.get("owner_msgs") or [cb["message"]["message_id"]]:
            try:
                api("deleteMessage", chat_id=chat_id, message_id=message_id)
            except Exception as e:
                print("deleteMessage:", e)
        safe_answer(cb, "Отклонено")


def handle_message(msg):
    text = msg.get("text", "")
    user_id = msg["from"]["id"]
    if text.startswith("/start"):
        api("sendMessage", chat_id=msg["chat"]["id"],
            text=f"Твой ID: {user_id}\nВпиши его в настройку OWNER_ID и перезапусти бота.")
    elif text.startswith("/test") and user_id == OWNER_ID:
        send_draft("Тестовый пост: проверка кнопок «Одобрить» и «Отклонить».")


# ======================= Сбор новостей =======================

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; NaviUltrasBot/1.0)"}


def clean_text(raw):
    text = re.sub(r"<[^>]+>", " ", html.unescape(raw or ""))
    return re.sub(r"\s+", " ", text).strip()


def parse_feed(xml_bytes):
    """Разбирает RSS и возвращает список записей."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        # частая причина: одиночный "&" в адресах; экранируем и пробуем ещё раз
        text = xml_bytes.decode("utf-8", errors="replace")
        text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", text)
        root = ET.fromstring(text.encode("utf-8"))
    items = []
    for it in root.iter("item"):
        image = None
        enc = it.find("enclosure")
        if enc is not None and enc.get("url"):
            if enc.get("type", "").startswith("image") or re.search(r"\.(jpe?g|png|webp)", enc.get("url"), re.I):
                image = enc.get("url")
        for el in it:
            if (el.tag.endswith("}content") or el.tag.endswith("}thumbnail")) and el.get("url"):
                image = image or el.get("url")
        date = None
        if it.findtext("pubDate"):
            try:
                date = email.utils.parsedate_to_datetime(it.findtext("pubDate"))
                if date.tzinfo is None:
                    date = date.replace(tzinfo=datetime.timezone.utc)
            except Exception:
                date = None
        source_name = clean_text(it.findtext("source"))
        title = clean_text(it.findtext("title"))
        if source_name and title.endswith(" - " + source_name):
            title = title[: -len(" - " + source_name)]
        items.append({
            "source": source_name,
            "title": title,
            "link": (it.findtext("link") or "").strip(),
            "description": clean_text(it.findtext("description")),
            "date": date,
            "image": image,
        })
    return items


def find_og_image(url):
    """Если в ленте нет картинки, пробуем взять её со страницы новости."""
    try:
        page = requests.get(url, timeout=20, headers=HEADERS).text[:200000]
    except Exception:
        return None
    for pattern in (r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
                    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']'):
        m = re.search(pattern, page, re.I)
        if m:
            return html.unescape(m.group(1))
    return None


def is_rumor(text):
    low = text.lower()
    return any(w in low for w in RUMOR_WORDS)


def is_duplicate(title, recent_titles):
    """Та же новость, уже присланная из другого источника (похожий заголовок)."""
    words = set(re.findall(r"\w+", title.lower()))
    for old_title in recent_titles:
        old_words = set(re.findall(r"\w+", old_title.lower()))
        if words and old_words and len(words & old_words) / len(words | old_words) >= 0.6:
            return True
    return False


def make_text(item, source):
    rumor = is_rumor(f"{item['title']} {item['description']}")
    head = "🔄 СЛУХИ" if rumor else "⚡ НОВОСТЬ"
    parts = [f"{head}: {item['title']}"]
    desc = item["description"]
    if desc and not desc.startswith(item["title"]):
        parts.append(desc[:300] + ("…" if len(desc) > 300 else ""))
    if rumor:
        parts.append("Информация неподтверждённая.")
    parts.append(f"Источник: {item.get('source') or source}\n{item['link']}")
    return "\n\n".join(parts)


def collect():
    """Ищет в лентах новости про NAVI и присылает их владельцу черновиками."""
    drafts = load_drafts()
    seen_list = drafts.get("_seen", [])
    seen = set(seen_list)
    now = datetime.datetime.now(datetime.timezone.utc)
    sent = 0
    titles = drafts.get("_titles", [])
    for source, url, use_og in FEEDS:
        r = None
        try:
            r = requests.get(url, timeout=30, headers=HEADERS)
            r.raise_for_status()
            items = parse_feed(r.content)
        except Exception as e:
            print(f"Лента {source}: ошибка {e}")
            if r is not None:
                head = re.sub(r"\s+", " ", r.text[:300])
                print(f"  ответ сайта: код {r.status_code}, тип {r.headers.get('content-type')}, начало: {head}")
            continue
        matched = 0
        for item in items:
            key = item["link"] or item["title"]
            if not key or key in seen:
                continue
            about_navi = NAVI_RE.search(f"{item['title']} {item['description']}")
            fresh = (item["date"] is None or
                     now - item["date"] < datetime.timedelta(hours=MAX_AGE_HOURS))
            if not (about_navi and fresh):
                seen.add(key)
                seen_list.append(key)
                continue
            if is_duplicate(item["title"], titles):
                seen.add(key)
                seen_list.append(key)
                continue
            matched += 1
            if sent >= MAX_PER_RUN:
                continue  # дождётся следующего запуска
            photo = item["image"] or (find_og_image(item["link"]) if use_og else None)
            send_draft(make_text(item, source), photo)
            seen.add(key)
            seen_list.append(key)
            titles.append(item["title"])
            sent += 1
        print(f"Лента {source}: записей {len(items)}, про NAVI {matched}")
    drafts = load_drafts()  # send_draft мог изменить файл
    drafts["_seen"] = seen_list[-1000:]
    drafts["_titles"] = titles[-100:]
    save_drafts(drafts)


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
    if OWNER_ID:
        try:
            collect()
        except Exception as e:
            print("Ошибка сбора новостей:", e)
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
