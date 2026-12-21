# -*- coding: utf-8 -*-
"""Telegram-бот «Графік відключень світла» (Херсонський енерговузол).

Один файл містить:
  * логіку відповідей на команди / кнопки (чисті функції + робота з Telegram API);
  * webhook-обробник для Vercel (``handler`` внизу файлу).

Дані про графік і планові відключення беруться з опублікованої сторінки
(``SITE_URL``, за замовчуванням GitHub Pages цього репозиторію), а якщо вона
недоступна — з локальних ``data/schedule.json`` і ``data/telegram.json``.
Токен бота НІКОЛИ не зберігається в коді: тільки змінна оточення ``BOT_TOKEN``.

Локальний запуск (long polling):
    set BOT_TOKEN=...        (PowerShell: $env:BOT_TOKEN="...")
    py -3 -m bot.cli poll
"""
from __future__ import annotations

import hmac
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KYIV = ZoneInfo("Europe/Kyiv")

DEFAULT_SITE_URL = "https://ngl3s1.github.io/power-cut-schedule/"
DATA_CACHE_TTL = float(os.environ.get("DATA_CACHE_TTL", "120") or "120")

BOT_COMMANDS = [
    {"command": "start", "description": "Обрати чергу та підчергу"},
    {"command": "status", "description": "Стан черги, напр. /status 3.2"},
    {"command": "address", "description": "Пошук адреси, напр. /address Соборна"},
    {"command": "help", "description": "Довідка"},
]


# --------------------------------------------------------------------------- #
#  Налаштування / завантаження даних
# --------------------------------------------------------------------------- #
def site_base() -> str:
    """Базова адреса сайту без слеша в кінці (для посилань і читання даних)."""
    return (os.environ.get("SITE_URL") or DEFAULT_SITE_URL).strip().rstrip("/")


def site_url(q: int | None = None, sub: str | None = None) -> str:
    base = site_base()
    if not base.endswith(".html"):
        base += "/"
    if q is not None:
        url = f"{base}?q={q}"
        if sub:
            url += f"&sub={urllib.parse.quote(sub)}"
        return url
    return base


def _local_data() -> tuple[dict, dict]:
    with open(os.path.join(ROOT, "data", "schedule.json"), "r", encoding="utf-8") as f:
        schedule = json.load(f)
    with open(os.path.join(ROOT, "data", "telegram.json"), "r", encoding="utf-8") as f:
        telegram = json.load(f)
    return schedule, telegram


def _http_get(url: str, timeout: float = 12) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "PowerCutScheduleBot/1.0 (+https://github.com/ngl3s1/power-cut-schedule)",
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _parse_site_page(page: str) -> tuple[dict, dict]:
    """Витягує вбудовані JSON-и з index.html (script#schedule-data / #telegram-data)."""
    scripts = {}
    for sid in ("schedule-data", "telegram-data"):
        m = re.search(
            r'<script[^>]*\bid=["\']' + re.escape(sid) + r'["\'][^>]*>(.*?)</script>',
            page,
            re.DOTALL | re.IGNORECASE,
        )
        if not m:
            raise ValueError(f"у сторінці немає script#{sid}")
        scripts[sid] = json.loads(m.group(1))
    return scripts["schedule-data"], scripts["telegram-data"]


_data_cache: dict = {"key": None, "at": 0.0, "data": None}


def get_data(force_refresh: bool = False) -> tuple[dict, dict]:
    """Повертає (schedule, telegram). Спершу з сайту (з кешем), потім локально."""
    if os.environ.get("BOT_LOCAL_DATA") == "1":
        return _local_data()

    base = site_base()
    page_url = base if base.endswith(".html") else base + "/"
    cache_key = (page_url, os.environ.get("BOT_LOCAL_DATA", ""))
    now_ts = time.time()
    cached = _data_cache.get("data")
    if (
        not force_refresh
        and cached is not None
        and _data_cache.get("key") == cache_key
        and now_ts - float(_data_cache.get("at") or 0) < DATA_CACHE_TTL
    ):
        return cached

    try:
        page = _http_get(page_url)
        data = _parse_site_page(page)
        _data_cache.update({"key": cache_key, "at": now_ts, "data": data})
        return data
    except Exception as e:  # noqa: BLE001
        print(f"Дані з сайту {page_url} недоступні ({e}); беру локальні/кеш", file=sys.stderr, flush=True)
        if cached is not None:
            return cached
        return _local_data()


# --------------------------------------------------------------------------- #
#  Графік: час і стан черги (дзеркало логіки src/app.js)
# --------------------------------------------------------------------------- #
def to_min(value: str) -> int:
    parts = str(value).strip().split(":")
    return int(parts[0]) * 60 + int(parts[1])


def fmt_hm(minutes: float) -> str:
    m = int(round(minutes)) % 1440
    if m < 0:
        m += 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def plural_uk(n: int, one: str, few: str, many: str) -> str:
    a = abs(int(n)) % 10
    b = abs(int(n)) % 100
    if a == 1 and b != 11:
        return one
    if 2 <= a <= 4 and (b < 12 or b > 14):
        return few
    return many


def addr_word(n: int) -> str:
    return plural_uk(n, "адреса", "адреси", "адрес")


def dur_text(minutes: float) -> str:
    total = max(0, int(round(minutes)))
    if total == 0:
        return "менше хвилини"
    h, m = divmod(total, 60)
    if h and m:
        return f"{h} год {m} хв"
    if h:
        return f"{h} год"
    return f"{m} хв"


def parse_ranges(queue: dict) -> list[dict]:
    out = []
    for raw in queue.get("times") or []:
        a_s, b_s = str(raw).split("-", 1)
        a = to_min(a_s)
        b = to_min(b_s)
        if b <= a:
            b += 1440
        out.append(
            {
                "a": a,
                "b": b,
                "start": a % 1440,
                "end": b % 1440,
                "label": str(raw).replace("-", "–"),
                "txt": str(raw),
            }
        )
    return out


def status_at(queue: dict, t: float) -> dict:
    """Стан черги на хвилині доби t (0..1440), як statusAt() у src/app.js."""
    t = ((t % 1440) + 1440) % 1440
    ranges = parse_ranges(queue)
    for r in ranges:
        in_today = r["a"] <= t < r["b"]
        in_tail = r["a"] <= t + 1440 < r["b"]
        if in_today or in_tail:
            used = t if in_today else t + 1440
            return {"off": True, "start": r["start"], "end": r["end"], "rem": r["b"] - used, "range": r}
    best = None
    for r in ranges:
        d = (r["a"] - t) % 1440
        if best is None or d < best["rem"]:
            best = {"off": False, "start": r["start"], "end": None, "rem": d, "range": r}
    if best is None:
        return {"off": False, "start": 0, "end": None, "rem": 1440, "range": None}
    return best


def find_queue(schedule: dict, qn: int) -> dict | None:
    for q in schedule.get("queues") or []:
        if int(q.get("n")) == qn:
            return q
    return None


def find_sub(schedule: dict, sub_id: str) -> tuple[dict, dict] | None:
    for q in schedule.get("queues") or []:
        for sub in q.get("subs") or []:
            if str(sub.get("id")) == str(sub_id):
                return q, sub
    return None


def sub_count(sub: dict) -> int:
    return sum(len(g.get("s") or []) for g in sub.get("groups") or [])


def sub_ids_for(queue: dict) -> list[str]:
    return [str(s.get("id")) for s in queue.get("subs") or []]


# --------------------------------------------------------------------------- #
#  Планові відключення з Telegram
# --------------------------------------------------------------------------- #
def msg_applies(msg: dict, qn: int, sub: str | None = None) -> bool:
    for q in msg.get("queues") or []:
        try:
            q_num = int(q.get("n"))
        except (TypeError, ValueError):
            continue
        if q_num != qn:
            continue
        if sub is None:
            return True
        subs = [str(x) for x in (q.get("subs") or [])]
        if not subs or str(sub) in subs:
            return True
    return False


def msg_queues_key(msg: dict) -> str:
    parts = []
    for q in msg.get("queues") or []:
        subs = ",".join(sorted(str(x) for x in (q.get("subs") or [])))
        parts.append(f"{int(q.get('n'))}:{subs}")
    return ";".join(sorted(parts))


def plan_key(msg: dict) -> str:
    return f"{msg.get('date')}|{msg.get('start')}|{msg.get('end')}|{msg_queues_key(msg)}"


def plan_status(msg: dict, today: str, now_min: float) -> str:
    date = str(msg.get("date") or "")
    if date > today:
        return "future"
    if date < today:
        return "past"
    try:
        a = to_min(msg.get("start") or "00:00")
        b = to_min(msg.get("end") or "00:00")
    except (ValueError, IndexError):
        return "past"
    if b <= a:
        b += 1440
    if now_min >= b:
        return "past"
    if now_min >= a:
        return "now"
    return "next"


def channel_titles(telegram: dict) -> dict[str, str]:
    out = {}
    for ch in telegram.get("channels") or []:
        username = ch.get("username")
        if username:
            out[username] = ch.get("title") or username
    return out


def short_channel_title(title: str, username: str) -> str:
    t = str(title or username).replace(" - ", " – ")
    return t.split(" – ")[0] or username


def group_planned(messages: list[dict], date: str, qn: int, sub: str | None) -> list[dict]:
    """Групує однакові вікна з різних каналів (як groupPlanned() на сайті)."""
    picked = [m for m in messages if m.get("date") == date and msg_applies(m, qn, sub)]
    picked.sort(key=lambda m: (to_min(m.get("start") or "00:00"), str(m.get("channel") or ""), int(m.get("id") or 0)))
    groups: list[dict] = []
    by_key: dict[str, dict] = {}
    for m in picked:
        key = plan_key(m)
        g = by_key.get(key)
        if g is None:
            g = {"key": key, "msg": m, "sources": []}
            by_key[key] = g
            groups.append(g)
        if not any(s.get("channel") == m.get("channel") for s in g["sources"]):
            g["sources"].append(m)
    return groups


def plan_link(msg: dict) -> str:
    url = msg.get("url") or ""
    if not url and msg.get("channel") and msg.get("id"):
        url = f"https://t.me/{msg['channel']}/{msg['id']}"
    return url


def format_planned_section(telegram: dict, qn: int, sub: str | None, now: datetime) -> list[str]:
    today = now.date()
    today_iso = today.isoformat()
    tomorrow_iso = (today + timedelta(days=1)).isoformat()
    now_min = now.hour * 60 + now.minute + now.second / 60.0
    messages = telegram.get("messages") or []

    dates = sorted(
        {
            str(m.get("date"))
            for m in messages
            if str(m.get("date") or "") >= today_iso and msg_applies(m, qn, sub)
        }
    )
    lines = ["<b>📨 Планові відключення (Telegram)</b>"]
    if not dates:
        lines.append("На сьогодні й найближчі дні планових вікон для цієї черги немає.")
        return lines

    titles = channel_titles(telegram)
    for date in dates[:2]:
        if date == today_iso:
            when = "на сьогодні"
        elif date == tomorrow_iso:
            when = "на завтра"
        else:
            when = "на " + ".".join(reversed(date.split("-")[1:]))
        groups = group_planned(messages, date, qn, sub)
        if not groups:
            continue
        lines.append(f"\n<b>{when[0].upper() + when[1:]}:</b>")
        for g in groups:
            m = g["msg"]
            st = plan_status(m, today_iso, now_min)
            tag = {"now": "триває зараз", "past": "вже минуло", "next": "заплановано", "future": "заплановано"}.get(st, "")
            links = []
            for src in g["sources"]:
                username = str(src.get("channel") or "")
                title = short_channel_title(titles.get(username, username), username)
                url = plan_link(src)
                if url:
                    links.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(title)}</a>')
                else:
                    links.append(html.escape(title))
            src_text = ", ".join(links)
            lines.append(
                f"• <b>{html.escape(str(m.get('start')))}–{html.escape(str(m.get('end')))}</b> — {tag} · {src_text}"
            )
    return lines


# --------------------------------------------------------------------------- #
#  Тексти та клавіатури
# --------------------------------------------------------------------------- #
def esc(text) -> str:
    return html.escape(str(text), quote=True)


def kb_button(text: str, callback_data: str) -> dict:
    return {"text": text, "callback_data": callback_data}


def build_menu_keyboard(schedule: dict) -> dict:
    nums = [int(q["n"]) for q in schedule.get("queues") or []]
    rows = []
    row = []
    for n in nums:
        row.append(kb_button(f"Черга {n}", f"v:q:{n}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([{"text": "🌐 Відкрити сайт", "url": site_url()}])
    return {"inline_keyboard": rows}


def build_view_keyboard(schedule: dict, qn: int, sub: str | None) -> dict:
    q = find_queue(schedule, qn)
    sub_ids = sub_ids_for(q) if q else []
    current_cb = f"v:s:{sub}" if sub else f"v:q:{qn}"
    rows: list[list[dict]] = []

    if sub_ids:
        row = []
        all_text = "• Усі" if sub is None else "Усі"
        row.append(kb_button(all_text, f"v:q:{qn}"))
        for sid in sub_ids:
            txt = f"• {sid}" if sub == sid else sid
            row.append(kb_button(txt, f"v:s:{sid}"))
        rows.append(row)

    nav = []
    nums = [int(x["n"]) for x in schedule.get("queues") or []]
    if len(nums) > 1:
        idx = nums.index(qn) if qn in nums else 0
        prev_n = nums[(idx - 1) % len(nums)]
        next_n = nums[(idx + 1) % len(nums)]
        nav.append(kb_button("←", f"v:q:{prev_n}"))
        nav.append(kb_button("🔄 Оновити", current_cb))
        nav.append(kb_button("→", f"v:q:{next_n}"))
    else:
        nav.append(kb_button("🔄 Оновити", current_cb))
    rows.append(nav)
    rows.append(
        [
            kb_button("☰ Усі черги", "m"),
            {"text": "🌐 Відкрити на сайті", "url": site_url(qn, sub)},
        ]
    )
    return {"inline_keyboard": rows}


def welcome_text(schedule: dict, telegram: dict) -> str:
    meta = schedule.get("meta") or {}
    updated = meta.get("updated_label") or meta.get("updated_short") or "—"
    tg_updated = telegram.get("fetched_label") or "—"
    return (
        "👋 <b>Бот графіка відключень світла</b>\n"
        "Херсонський енерговузол\n\n"
        "Оберіть чергу кнопками нижче — покажу, чи є світло зараз, графік на добу "
        "й планові відключення з Telegram.\n\n"
        f"🗓 Графік оновлено: {esc(updated)}\n"
        f"📡 Планові оновлено: {esc(tg_updated)}\n\n"
        "<b>Команди:</b>\n"
        "/status 3.2 — стан черги або підчерги\n"
        "/address Соборна — пошук адреси\n"
        "/help — довідка"
    )


def help_text() -> str:
    return (
        "<b>Довідка</b>\n\n"
        "• /start — меню з кнопками черг\n"
        "• /status 3 — стан черги 3 (усі підчерги)\n"
        "• /status 3.2 — стан підчерги 3.2\n"
        "• /address Соборна — знайти адресу та її чергу\n"
        "• Можна просто надіслати <code>3</code>, <code>3.2</code> або назву вулиці.\n\n"
        "Натисніть кнопку «Оновити» в картці, щоб перечитати свіжі дані з сайту."
    )


def build_view(
    schedule: dict,
    telegram: dict,
    qn: int,
    sub: str | None = None,
    now: datetime | None = None,
) -> tuple[str, dict | None]:
    """Текст картки черги/підчерги + inline-клавіатура."""
    q = find_queue(schedule, qn)
    if q is None:
        available = ", ".join(str(x["n"]) for x in schedule.get("queues") or [])
        return (f"Не знайдено чергу {esc(qn)}. Доступні черги: {esc(available)}.", None)

    sub_obj = None
    if sub is not None:
        found = find_sub(schedule, sub)
        if found is None or int(found[0]["n"]) != qn:
            available = ", ".join(sub_ids_for(q)) or "—"
            return (
                f"Не знайдено підчергу {esc(sub)} для черги {qn}. Доступні: {esc(available)}.",
                build_view_keyboard(schedule, qn, None),
            )
        sub_obj = found[1]

    now = now or datetime.now(KYIV)
    now_min = now.hour * 60 + now.minute + now.second / 60.0
    st = status_at(q, now_min)
    next_day = (now_min + st["rem"]) >= (1440 - 1e-6)

    if st["off"]:
        state_line = (
            f"🔴 Зараз <b>без світла</b> до <b>{fmt_hm(st['end'])}</b>"
            + (" (завтра)" if next_day else "")
            + f" — залишилось {dur_text(st['rem'])}"
        )
    else:
        state_line = (
            f"🟢 Зараз <b>світло є</b>. Відключення о <b>{fmt_hm(st['start'])}</b>"
            + (" (завтра)" if next_day else "")
            + f" — через {dur_text(st['rem'])}"
        )

    if sub_obj is not None:
        count = sub_count(sub_obj)
        header = f"<b>Черга {qn} · підчерга {esc(sub)}</b> ({count} {addr_word(count)})"
    else:
        total = sum(sub_count(s) for s in q.get("subs") or [])
        header = f"<b>Черга {qn}</b> ({total} {addr_word(total)})"

    ranges = parse_ranges(q)
    sched_lines = [f"• {esc(r['label'])}" for r in ranges] or ["• —"]

    lines = [
        header,
        state_line,
        "",
        "<b>📋 Графік на добу (без світла):</b>",
        *sched_lines,
        "",
        *format_planned_section(telegram, qn, sub, now),
        "",
        f"<i>Час київський · зараз {now.strftime('%H:%M')}</i>",
    ]
    if schedule.get("meta", {}).get("updated_short"):
        lines.append(f"<i>PDF-графік оновлено {esc(schedule['meta']['updated_short'])}</i>")
    return "\n".join(lines), build_view_keyboard(schedule, qn, sub)


# --------------------------------------------------------------------------- #
#  Пошук адрес
# --------------------------------------------------------------------------- #
def norm_text(text: str) -> str:
    s = str(text or "").casefold()
    s = s.replace("’", "'").replace("`", "'").replace("ʼ", "'")
    s = s.replace("ё", "е").replace("ъ", "").replace("ы", "и").replace("э", "е")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def build_address_index(schedule: dict) -> list[dict]:
    items = []
    for q in schedule.get("queues") or []:
        for sub in q.get("subs") or []:
            for group in sub.get("groups") or []:
                district = str(group.get("d") or "")
                for addr in group.get("s") or []:
                    hay = norm_text(f"{district} {addr}")
                    items.append(
                        {
                            "qn": int(q["n"]),
                            "queue": q,
                            "sub_id": str(sub["id"]),
                            "district": district,
                            "addr": str(addr),
                            "hay": hay,
                        }
                    )
    return items


_address_index_cache: dict = {"key": None, "items": None}


def address_index(schedule: dict) -> list[dict]:
    key = id(schedule)
    if _address_index_cache.get("key") != key:
        _address_index_cache.update({"key": key, "items": build_address_index(schedule)})
    return _address_index_cache["items"]


def short_state_text(queue: dict, now: datetime) -> str:
    now_min = now.hour * 60 + now.minute + now.second / 60.0
    st = status_at(queue, now_min)
    if st["off"]:
        return f"🔴 без світла до {fmt_hm(st['end'])}"
    return f"🟢 світло є (відключення о {fmt_hm(st['start'])})"


def search_addresses(schedule: dict, query: str, now: datetime | None = None) -> tuple[str, dict]:
    now = now or datetime.now(KYIV)
    terms = [t for t in norm_text(query).split(" ") if t]
    items = address_index(schedule)
    matches = [it for it in items if all(t in it["hay"] for t in terms)] if terms else []
    # якщо точних збігів багато, адреси з номером будинку в запиті шукаються як підрядок — це вже так
    limit = 8
    lines = [f"🔎 Пошук: <b>{esc(query)}</b>"]
    if not matches:
        lines.append("Нічого не знайдено. Спробуйте коротшу назву вулиці (напр., «Соборна») або село.")
        kb = {"inline_keyboard": [[kb_button("☰ Усі черги", "m")]]}
        return "\n".join(lines), kb

    total = len(matches)
    shown = matches[:limit]
    lines.append(f"Знайдено {total} {addr_word(total)}" + (f", показано перші {limit}" if total > limit else "") + ":")
    state_cache: dict[tuple[int, str], str] = {}
    unique_sel: list[tuple[int, str]] = []
    for it in shown:
        key = (it["qn"], it["sub_id"])
        if key not in state_cache:
            state_cache[key] = short_state_text(it["queue"], now)
        if key not in unique_sel:
            unique_sel.append(key)
        district = f" ({esc(it['district'])})" if it["district"] else ""
        lines.append(
            f"• <b>{esc(it['addr'])}</b>{district} — черга {it['qn']}, підчерга {esc(it['sub_id'])} · {state_cache[key]}"
        )
    if total > limit:
        lines.append(f"\n<i>Уточніть запит, щоб побачити інші {total - limit}.</i>")

    rows = []
    row = []
    for qn, sid in unique_sel[:5]:
        row.append(kb_button(f"Черга {sid}", f"v:s:{sid}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([kb_button("☰ Усі черги", "m")])
    return "\n".join(lines), {"inline_keyboard": rows}


# --------------------------------------------------------------------------- #
#  Telegram Bot API
# --------------------------------------------------------------------------- #
class TelegramError(RuntimeError):
    pass


def bot_token() -> str:
    return (os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()


def api_call(method: str, payload: dict, timeout: float = 15) -> object:
    token = bot_token()
    if not token:
        raise TelegramError("не задано змінну оточення BOT_TOKEN")
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            err = json.loads(raw)
            desc = err.get("description") or raw
        except Exception:  # noqa: BLE001
            desc = raw or f"HTTP {e.code}"
        raise TelegramError(f"{method}: {desc}") from None
    except Exception as e:  # noqa: BLE001
        raise TelegramError(f"{method}: {type(e).__name__}: {e}") from None
    try:
        body = json.loads(raw)
    except Exception:  # noqa: BLE001
        raise TelegramError(f"{method}: некоректна відповідь Telegram") from None
    if not body.get("ok"):
        desc = body.get("description") or "невідома помилка"
        raise TelegramError(f"{method}: {desc}")
    return body.get("result")


def send_message(chat_id: int, text: str, reply_markup: dict | None = None) -> None:
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    api_call("sendMessage", payload)


RE_SELECTION = re.compile(r"^\s*(\d+)(?:\.(\d+))?\s*$")


def parse_selection(text: str, schedule: dict) -> tuple[int, str | None] | None:
    m = RE_SELECTION.match(str(text or ""))
    if not m:
        return None
    qn = int(m.group(1))
    q = find_queue(schedule, qn)
    if q is None:
        return None
    if m.group(2):
        sub = f"{qn}.{m.group(2)}"
        found = find_sub(schedule, sub)
        if found is None or int(found[0]["n"]) != qn:
            return None
        return qn, sub
    return qn, None


ERROR_TEXT = "😔 Не вдалося отримати дані графіка. Спробуйте за хвилину /start."


def _error_message(e: Exception) -> str:
    return ERROR_TEXT


def handle_message(message: dict) -> None:
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return
    text = str(message.get("text") or "").strip()
    if not text:
        return

    if text.startswith("/"):
        first, _, rest = text.partition(" ")
        cmd = first[1:].split("@", 1)[0].lower()
        args = rest.strip()
        if cmd in ("start", "menu"):
            try:
                schedule, telegram = get_data()
                send_message(chat_id, welcome_text(schedule, telegram), build_menu_keyboard(schedule))
            except Exception:  # noqa: BLE001
                send_message(chat_id, _error_message(Exception()))
            return
        if cmd == "help":
            send_message(chat_id, help_text())
            return
        if cmd in ("status", "s", "state"):
            try:
                schedule, telegram = get_data()
            except Exception:  # noqa: BLE001
                send_message(chat_id, _error_message(Exception()))
                return
            if not args:
                send_message(
                    chat_id,
                    "Вкажіть чергу: <code>/status 3</code> або підчергу: <code>/status 3.2</code>",
                    build_menu_keyboard(schedule),
                )
                return
            sel = parse_selection(args, schedule)
            if sel is None:
                send_message(
                    chat_id,
                    "Не вдалося розпізнати чергу. Приклад: <code>/status 3</code> або <code>/status 3.2</code>",
                )
                return
            qn, sub = sel
            view, kb = build_view(schedule, telegram, qn, sub)
            send_message(chat_id, view, kb)
            return
        if cmd in ("address", "addr", "search", "a"):
            try:
                schedule, _ = get_data()
            except Exception:  # noqa: BLE001
                send_message(chat_id, _error_message(Exception()))
                return
            if not args:
                send_message(chat_id, "Напишіть назву вулиці: <code>/address Соборна</code>")
                return
            view, kb = search_addresses(schedule, args)
            send_message(chat_id, view, kb)
            return
        if cmd in ("site", "website"):
            send_message(chat_id, f'🌐 {site_url()}')
            return
        send_message(chat_id, "Невідома команда. Натисніть /start або /help.")
        return

    # Звичайний текст: номер черги/підчерги або пошук адреси.
    try:
        schedule, telegram = get_data()
    except Exception:  # noqa: BLE001
        send_message(chat_id, _error_message(Exception()))
        return
    sel = parse_selection(text, schedule)
    if sel is not None:
        qn, sub = sel
        view, kb = build_view(schedule, telegram, qn, sub)
        send_message(chat_id, view, kb)
        return
    if RE_SELECTION.match(text):
        positions = ", ".join(str(x["n"]) for x in schedule.get("queues") or [])
        send_message(chat_id, f"Такої черги/підчерги немає. Доступні черги: {esc(positions)}.", build_menu_keyboard(schedule))
        return
    if len(text) < 2:
        send_message(chat_id, help_text(), build_menu_keyboard(schedule))
        return
    view, kb = search_addresses(schedule, text)
    send_message(chat_id, view, kb)


def handle_callback(callback: dict) -> None:
    cb_id = callback.get("id")
    data = str(callback.get("data") or "")
    msg = callback.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    message_id = msg.get("message_id")

    if cb_id:
        try:
            api_call("answerCallbackQuery", {"callback_query_id": cb_id})
        except TelegramError as e:
            print(f"answerCallbackQuery: {e}", file=sys.stderr, flush=True)

    try:
        schedule, telegram = get_data()
        if data == "m":
            text = welcome_text(schedule, telegram)
            kb = build_menu_keyboard(schedule)
        elif data.startswith("v:q:"):
            try:
                qn = int(data.split(":", 2)[2])
            except ValueError:
                return
            text, kb = build_view(schedule, telegram, qn, None)
        elif data.startswith("v:s:"):
            sub = data.split(":", 2)[2]
            found = find_sub(schedule, sub)
            if found is None:
                text, kb = f"Не знайдено підчергу {esc(sub)}. Натисніть /start.", None
            else:
                text, kb = build_view(schedule, telegram, int(found[0]["n"]), sub)
        else:
            return
    except Exception as e:  # noqa: BLE001
        print(f"callback error: {e}", file=sys.stderr, flush=True)
        text, kb = _error_message(e), None

    if chat_id is None:
        return
    if message_id is not None:
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if kb:
            payload["reply_markup"] = kb
        try:
            api_call("editMessageText", payload)
            return
        except TelegramError as e:
            if "message is not modified" in str(e):
                return
            print(f"editMessageText: {e}; надсилаю нове повідомлення", file=sys.stderr, flush=True)
    send_message(chat_id, text, kb)


def handle_update(update: dict) -> None:
    if not isinstance(update, dict):
        return
    if "message" in update:
        handle_message(update["message"])
    elif "callback_query" in update:
        handle_callback(update["callback_query"])


# --------------------------------------------------------------------------- #
#  Vercel webhook handler (файл api/telegram.py -> /api/telegram)
# --------------------------------------------------------------------------- #
class handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: A003
        print("webhook: " + (fmt % args), file=sys.stderr, flush=True)

    def _send(self, code: int, body: str = "ok", content_type: str = "text/plain; charset=utf-8") -> None:
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        self._send(200, "Power cut schedule bot is running")

    def do_POST(self):  # noqa: N802
        secret = (os.environ.get("TELEGRAM_WEBHOOK_SECRET") or "").strip()
        if secret:
            got = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if not hmac.compare_digest(got, secret):
                self._send(401, "unauthorized")
                return

        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            update = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception as e:  # noqa: BLE001
            print(f"bad update: {e}", file=sys.stderr, flush=True)
            self._send(400, "bad request")
            return

        try:
            handle_update(update)
        except Exception as e:  # noqa: BLE001
            print(f"update error: {e}", file=sys.stderr, flush=True)
            self._send(500, "error")
            return
        self._send(200, "ok")
