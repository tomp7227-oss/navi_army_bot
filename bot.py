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
import subprocess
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
# (название, адрес)
FEEDS = [
    ("Sports.ru Кибер", "https://cyber.sports.ru/rss/topnews.xml"),
    ("Google Новости", "https://news.google.com/rss/search?q=NAVI+CS2+when%3A2d&hl=ru&gl=RU&ceid=RU%3Aru"),
]
NAVI_RE = re.compile(r"\b(navi|нави)\b|natus vincere|натус винсере", re.IGNORECASE)
RUMOR_WORDS = ["слух", "инсайд", "может перейти", "может покинуть", "может уйти",
               "интересуется", "интересовал", "близок к", "по информации", "ведёт переговоры",
               "ведет переговоры", "рассматривает"]
# Прогнозы на ставки и реклама букмекеров нам не нужны
SPAM_WORDS = ["прогноз", "кэф", "коэффициент", "ставк", "букмек", "betting", "olimp", "1xbet", "фрибет"]
MAX_AGE_HOURS = 48   # старше этого возраста новости не берём
MAX_PER_RUN = 3      # не больше столько черновиков за один запуск
COLLECT_EVERY_MIN = 8  # искать новости не чаще раза в столько минут (кнопки проверяются при каждом запуске)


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
    """Текст поста (уже в HTML) + подпись со ссылкой на канал."""
    return f"{text}\n\n{SIGNATURE}"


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
        send_draft(html.escape("Тестовый пост: проверка кнопок «Одобрить» и «Отклонить»."))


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


def resolve_url(link):
    """Ссылки Google Новостей — переадресации; получаем адрес настоящей статьи."""
    if "news.google.com" not in link:
        return link
    try:
        from googlenewsdecoder import gnewsdecoder
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "googlenewsdecoder"], check=False)
        try:
            from googlenewsdecoder import gnewsdecoder
        except ImportError:
            return None
    try:
        res = gnewsdecoder(link, interval=1)
        if res.get("status") and res.get("decoded_url"):
            return res["decoded_url"]
    except Exception as e:
        print("Не удалось получить адрес статьи:", e)
    return None


def paragraphs(fragment):
    found = re.findall(r"<p[^>]*>(.*?)</p>", fragment, re.S | re.I)
    return [clean_text(x) for x in found if clean_text(x)]


def fetch_article(url):
    """Открывает статью и достаёт вводный абзац, цитаты и картинку."""
    try:
        r = requests.get(url, timeout=20, headers=HEADERS)
        r.raise_for_status()
        page = r.text
    except Exception as e:
        print("Статья не открылась:", e)
        return None
    image = None
    for pattern in (r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
                    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']'):
        m = re.search(pattern, page, re.I)
        if m:
            image = html.unescape(m.group(1))
            break
    paras = paragraphs(page)
    lead = next((p for p in paras if len(p) > 80 and "cookie" not in p.lower()), "")
    quotes = []
    for block in re.findall(r"<blockquote[^>]*>(.*?)</blockquote>", page, re.S | re.I):
        inner = paragraphs(block) or [clean_text(block)]
        quotes += [q for q in inner if len(q) >= 30]
    if not quotes:  # цитаты в кавычках внутри обычных абзацев
        for p in paras:
            quotes += re.findall(r"«([^»]{40,400})»", p)
    return {"lead": lead, "quotes": quotes[:2], "image": image}


def trim(text, limit):
    """Обрезает текст по границе предложения или слова, добавляя «…»."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end > limit * 0.5:
        return cut[:end + 1]
    return cut.rsplit(" ", 1)[0] + "…"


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


def make_text(item, source, article, url):
    """Собирает пост в формате HTML: заголовок, суть, цитаты, источник."""
    esc = html.escape
    rumor = is_rumor(f"{item['title']} {item['description']}")
    head = "🔄 СЛУХИ" if rumor else "⚡ НОВОСТЬ"
    parts = [f"<b>{head}: {esc(item['title'])}</b>"]
    lead = (article or {}).get("lead") or item["description"]
    quotes = (article or {}).get("quotes") or []
    if lead and not lead.startswith(item["title"]):
        parts.append(esc(trim(lead, 250)))
    budget = 450
    for q in quotes:
        if budget < 80:
            break
        q = trim(q, budget)
        parts.append(f"💬 «{esc(q)}»")
        budget -= len(q)
    if rumor:
        parts.append("<i>Информация неподтверждённая.</i>")
    name = item.get("source") or source
    parts.append(f'Источник: <a href="{esc(url, quote=True)}">{esc(name)}</a>')
    return "\n\n".join(parts)


def collect():
    """Ищет в лентах новости про NAVI и присылает их владельцу черновиками."""
    drafts = load_drafts()
    seen_list = drafts.get("_seen2", [])
    seen = set(seen_list)
    titles = drafts.get("_titles2", [])
    now = datetime.datetime.now(datetime.timezone.utc)
    last = drafts.get("_last_collect")
    if last:
        try:
            age = (now - datetime.datetime.fromisoformat(last)).total_seconds()
            if age < COLLECT_EVERY_MIN * 60:
                return  # новости искали совсем недавно
        except ValueError:
            pass
    sent = 0
    for source, url in FEEDS:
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
            full = f"{item['title']} {item['description']} {item.get('source', '')}"
            about_navi = NAVI_RE.search(full)
            spam = any(w in full.lower() for w in SPAM_WORDS)
            fresh = (item["date"] is None or
                     now - item["date"] < datetime.timedelta(hours=MAX_AGE_HOURS))
            if not (about_navi and fresh) or spam or is_duplicate(item["title"], titles):
                seen.add(key)
                seen_list.append(key)
                continue
            matched += 1
            if sent >= MAX_PER_RUN:
                continue  # дождётся следующего запуска
            real_url = resolve_url(item["link"])
            article = fetch_article(real_url) if real_url else None
            has_text = (article and (article["lead"] or article["quotes"])) or (
                item["description"] and not item["description"].startswith(item["title"]))
            if not (real_url and has_text):
                print("Пропущено (не удалось прочитать статью):", item["title"])
                seen.add(key)
                seen_list.append(key)
                continue
            photo = item["image"] or (article or {}).get("image")
            text = make_text(item, source, article, real_url or item["link"])
            send_draft(text, photo)
            seen.add(key)
            seen_list.append(key)
            titles.append(item["title"])
            sent += 1
        print(f"Лента {source}: записей {len(items)}, про NAVI {matched}")
    drafts = load_drafts()  # send_draft мог изменить файл
    drafts["_seen2"] = seen_list[-1000:]
    drafts["_titles2"] = titles[-100:]
    drafts["_last_collect"] = now.isoformat()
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
