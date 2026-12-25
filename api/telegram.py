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
    {"command": "subscribe", "description": "Підписатися на сповіщення, напр. /subscribe 3.2"},
    {"command": "unsubscribe", "description": "Відписатися від сповіщень"},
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


def _norm_plan_time(value) -> str:
    text = str(value or "").strip()
    return "00:" + text[3:] if text.startswith("24:") else text


def plan_key(msg: dict) -> str:
    return (
        f"{msg.get('date')}|{_norm_plan_time(msg.get('start'))}|"
        f"{_norm_plan_time(msg.get('end'))}|{msg_queues_key(msg)}"
    )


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


def msg_is_emergency(msg: dict) -> bool:
    return str(msg.get("kind") or "") == "emergency"


def emergency_published(msg: dict) -> datetime | None:
    raw = str(msg.get("published_kyiv") or msg.get("published_utc") or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KYIV)
    return dt.astimezone(KYIV)


def emergency_end(msg: dict) -> datetime | None:
    pub = emergency_published(msg)
    if pub is None:
        return None
    try:
        hours = int(msg.get("duration_max") or msg.get("duration_min") or 4)
    except (TypeError, ValueError):
        hours = 4
    return pub + timedelta(hours=max(1, hours))


def emergency_active(msg: dict, now: datetime) -> bool:
    end = emergency_end(msg)
    return end is not None and now <= end


def emergency_duration_label(msg: dict) -> str:
    label = str(msg.get("duration_label") or "").strip()
    if label:
        return label
    lo = msg.get("duration_min") or 3
    hi = msg.get("duration_max") or lo
    return f"{lo}–{hi} години" if str(lo) != str(hi) else f"{lo} години"


def emergency_summary(msg: dict) -> str:
    text = str(msg.get("summary") or "").strip()
    if not text:
        for line in str(msg.get("text") or "").splitlines():
            line = line.strip()
            if line:
                text = re.sub(r"^[\W_]+", "", line).strip()
                break
    return text or "Частина Херсона залишається без електропостачання"


def _emergency_links(msg: dict, telegram: dict) -> list[str]:
    titles = channel_titles(telegram)
    username = str(msg.get("channel") or "")
    title = short_channel_title(titles.get(username, username), username)
    url = plan_link(msg)
    if url:
        return [f'<a href="{html.escape(url, quote=True)}">{html.escape(title)}</a>']
    return [html.escape(title)]


def format_emergency_section(telegram: dict, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(KYIV)
    today_iso = now.date().isoformat()
    messages = [
        m
        for m in (telegram.get("messages") or [])
        if msg_is_emergency(m)
        and (str(m.get("date") or "") >= today_iso or emergency_active(m, now))
    ]
    if not messages:
        return []
    messages.sort(
        key=lambda m: (
            str(m.get("published_kyiv") or m.get("published_utc") or ""),
            int(m.get("id") or 0),
        ),
        reverse=True,
    )
    lines = ["<b>🚨 Аварійні повідомлення (Telegram)</b>"]
    for m in messages[:3]:
        end = emergency_end(m)
        status = "діє зараз" if emergency_active(m, now) else "орієнтовно завершилось"
        until = f" (до {end.strftime('%H:%M')})" if end is not None and emergency_active(m, now) else ""
        lines.append(f"• <b>{status}</b> · {html.escape(emergency_summary(m))}")
        lines.append(
            f"  ⏱ Орієнтовно {html.escape(emergency_duration_label(m))}{until} · "
            + ", ".join(_emergency_links(m, telegram))
        )
    return lines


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
    rows.append(
        [
            kb_button("🔔 Мої підписки", "sub:list"),
            {"text": "🌐 Відкрити сайт", "url": site_url()},
        ]
    )
    return {"inline_keyboard": rows}


def build_view_keyboard(schedule: dict, qn: int, sub: str | None, subscribed: bool = False) -> dict:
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
    target = target_str(qn, sub)
    if subscribed:
        rows.append([kb_button("🔕 Відписатися від сповіщень", f"sub:t:{target}")])
    else:
        rows.append([kb_button("🔔 Підписатися на відключення", f"sub:t:{target}")])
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
    date_part, _, time_part = str(tg_updated).partition(" ")
    tg_when = f"{esc(date_part)} о {esc(time_part)}" if time_part else esc(tg_updated)
    emergency_lines = format_emergency_section(telegram)
    lines = [
        "👋 <b>Бот графіка відключень світла</b>",
        "Херсонський енерговузол",
        "",
        "Оберіть чергу кнопками нижче — покажу, чи є світло зараз, графік на добу "
        "й планові відключення з Telegram.",
        "",
    ]
    if emergency_lines:
        lines.extend(emergency_lines)
        lines.append("")
    lines.extend(
        [
            f"🗓 Графік оновлено: {esc(updated)}",
            f"📡 Останнє сповіщення про планові відключення отримано {tg_when}",
            "",
            "<b>Команди:</b>",
            "/status 3.2 — стан черги або підчерги",
            "/address Соборна — пошук адреси",
            "/subscribe 3.2 — сповіщення про відключення",
            "/unsubscribe — скасувати всі сповіщення",
            "/help — довідка",
        ]
    )
    return "\n".join(lines)


def help_text() -> str:
    return (
        "<b>Довідка</b>\n\n"
        "• /start — меню з кнопками черг\n"
        "• /status 3 — стан черги 3 (усі підчерги)\n"
        "• /status 3.2 — стан підчерги 3.2\n"
        "• /address Соборна — знайти адресу та її чергу\n"
        "• /subscribe 3.2 — підписатися на сповіщення (можна й кнопкою в картці черги)\n"
        "• /unsubscribe — скасувати всі підписки (або /unsubscribe 3.2 — одну)\n"
        "• Можна просто надіслати <code>3</code>, <code>3.2</code> або назву вулиці.\n\n"
        "Бот сповіщає про нові планові відключення з Telegram-каналів для вашої черги, "
        "про аварійні повідомлення про відключення та про початок/кінець відключення за графіком.\n\n"
        "Натисніть кнопку «Оновити» в картці, щоб перечитати свіжі дані з сайту."
    )


def build_view(
    schedule: dict,
    telegram: dict,
    qn: int,
    sub: str | None = None,
    now: datetime | None = None,
    subscribed: bool = False,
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
                build_view_keyboard(schedule, qn, None, subscribed=False),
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
    emergency_lines = format_emergency_section(telegram, now)

    lines = [
        header,
        state_line,
        "",
    ]
    if emergency_lines:
        lines.extend([*emergency_lines, ""])
    lines.extend(
        [
            "<b>📋 Графік на добу (без світла):</b>",
            *sched_lines,
            "",
            *format_planned_section(telegram, qn, sub, now),
            "",
            f"<i>Час київський · зараз {now.strftime('%H:%M')}</i>",
        ]
    )
    if schedule.get("meta", {}).get("updated_short"):
        lines.append(f"<i>PDF-графік оновлено {esc(schedule['meta']['updated_short'])}</i>")
    return "\n".join(lines), build_view_keyboard(schedule, qn, sub, subscribed=subscribed)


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
        if cmd in ("subscribe", "sub", "subscriptions", "mysubs"):
            try:
                schedule, telegram = get_data()
            except Exception:  # noqa: BLE001
                send_message(chat_id, _error_message(Exception()))
                return
            if args:
                sel = validate_target(args, schedule)
                if sel is None:
                    send_message(
                        chat_id,
                        "Не вдалося розпізнати чергу. Приклад: <code>/subscribe 3</code> або <code>/subscribe 3.2</code>",
                    )
                    return
                qn, sub = sel
                try:
                    added, _targets = toggle_subscription(chat_id, qn, sub, schedule, telegram)
                except BlobStoreError as e:
                    print(f"subscribe error: {e}", file=sys.stderr, flush=True)
                    send_message(chat_id, STORAGE_ERROR_TEXT)
                    return
                if added:
                    reply = (
                        f"✅ Підписка додана: {esc(target_label(qn, sub))}.\n"
                        "Бот сповіщатиме про нові планові відключення з Telegram, аварійні "
                        "повідомлення та про початок/кінець відключення за графіком."
                    )
                else:
                    reply = f"🔕 Підписку скасовано: {esc(target_label(qn, sub))}."
                send_message(
                    chat_id,
                    reply,
                    {"inline_keyboard": [[kb_button("🔔 Мої підписки", "sub:list"), kb_button("☰ Усі черги", "m")]]},
                )
                return
            targets = load_chat_targets(chat_id)
            view, kb = build_subscriptions_view(targets, schedule)
            send_message(chat_id, view, kb)
            return
        if cmd in ("unsubscribe", "unsub"):
            try:
                schedule, _ = get_data()
            except Exception:  # noqa: BLE001
                send_message(chat_id, _error_message(Exception()))
                return
            if args:
                sel = validate_target(args, schedule)
                if sel is None:
                    send_message(
                        chat_id,
                        "Не вдалося розпізнати чергу. Приклад: <code>/unsubscribe 3.2</code>",
                    )
                    return
                qn, sub = sel
                try:
                    remove_subscription(chat_id, target_str(qn, sub))
                except BlobStoreError as e:
                    print(f"unsubscribe error: {e}", file=sys.stderr, flush=True)
                    send_message(chat_id, STORAGE_ERROR_TEXT)
                    return
                send_message(chat_id, f"🔕 Підписку скасовано: {esc(target_label(qn, sub))}.")
            else:
                try:
                    clear_subscriptions(chat_id)
                except BlobStoreError as e:
                    print(f"unsubscribe error: {e}", file=sys.stderr, flush=True)
                    send_message(chat_id, STORAGE_ERROR_TEXT)
                    return
                send_message(chat_id, "🔕 Усі підписки скасовано.")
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
            subscribed = target_str(qn, sub) in load_chat_targets(chat_id)
            view, kb = build_view(schedule, telegram, qn, sub, subscribed=subscribed)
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
        subscribed = target_str(qn, sub) in load_chat_targets(chat_id)
        view, kb = build_view(schedule, telegram, qn, sub, subscribed=subscribed)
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
    if data.startswith("sub:"):
        handle_sub_callback(callback)
        return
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
            subscribed = target_str(qn, None) in load_chat_targets(chat_id)
            text, kb = build_view(schedule, telegram, qn, None, subscribed=subscribed)
        elif data.startswith("v:s:"):
            sub = data.split(":", 2)[2]
            found = find_sub(schedule, sub)
            if found is None:
                text, kb = f"Не знайдено підчергу {esc(sub)}. Натисніть /start.", None
            else:
                qn = int(found[0]["n"])
                subscribed = target_str(qn, sub) in load_chat_targets(chat_id)
                text, kb = build_view(schedule, telegram, qn, sub, subscribed=subscribed)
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
#  Підписки на сповіщення (Vercel Blob, локально — файл для тестів)
# --------------------------------------------------------------------------- #
SUBSCRIPTIONS_PATHNAME = os.environ.get("SUBSCRIPTIONS_PATHNAME") or "power-cut-schedule/subscriptions.json"
RE_TARGET = re.compile(r"^(\d+)(?:\.(\d+))?$")
STORAGE_ERROR_TEXT = (
    "⚠️ Не вдалося зберегти підписку: сховище сповіщень не налаштоване "
    "(на Vercel потрібна змінна BLOB_READ_WRITE_TOKEN)."
)


class BlobStoreError(RuntimeError):
    pass


class BlobPreconditionError(BlobStoreError):
    pass


def target_str(qn: int, sub: str | None) -> str:
    return str(sub) if sub else str(qn)


def target_label(qn: int, sub: str | None) -> str:
    return f"черга {qn}" if not sub else f"черга {qn} (підчерга {sub})"


def parse_target(text: str) -> tuple[int, str | None] | None:
    m = RE_TARGET.match(str(text or "").strip())
    if not m:
        return None
    qn = int(m.group(1))
    sub = f"{qn}.{m.group(2)}" if m.group(2) else None
    return qn, sub


def validate_target(text: str, schedule: dict) -> tuple[int, str | None] | None:
    parsed = parse_target(text)
    if parsed is None:
        return None
    qn, sub = parsed
    if find_queue(schedule, qn) is None:
        return None
    if sub is not None:
        found = find_sub(schedule, sub)
        if found is None or int(found[0]["n"]) != qn:
            return None
    return qn, sub


def _subscriptions_local_path() -> str:
    return os.environ.get("SUBSCRIPTIONS_FILE") or os.path.join(ROOT, "data", "subscriptions.local.json")


def _blob_token() -> str:
    return (os.environ.get("BLOB_READ_WRITE_TOKEN") or "").strip()


def _storage_is_local() -> bool:
    return os.environ.get("BOT_LOCAL_DATA") == "1" or bool(os.environ.get("SUBSCRIPTIONS_FILE"))


def _blob_store_id() -> str:
    store_id = (os.environ.get("BLOB_STORE_ID") or "").strip()
    if store_id:
        return store_id[6:] if store_id.startswith("store_") else store_id
    token = _blob_token()
    prefix = "vercel_blob_rw_"
    if token.startswith(prefix):
        return token[len(prefix):].rsplit("_", 1)[0]
    return ""


def _blob_access() -> str:
    return (os.environ.get("BLOB_ACCESS") or "private").strip().lower() or "private"


def _blob_api_base() -> str:
    return (os.environ.get("VERCEL_BLOB_API_URL") or "https://blob.vercel-storage.com").strip().rstrip("/")


def _empty_subscriptions() -> dict:
    return {"version": 1, "chats": {}}


def _normalize_subscriptions(data) -> dict:
    if not isinstance(data, dict):
        return _empty_subscriptions()
    data.setdefault("version", 1)
    chats = data.get("chats")
    if not isinstance(chats, dict):
        data["chats"] = {}
    return data


def _read_blob_subscriptions() -> tuple[dict, str | None]:
    token = _blob_token()
    store_id = _blob_store_id()
    if not token or not store_id:
        raise BlobStoreError("не налаштовано Vercel Blob (BLOB_READ_WRITE_TOKEN)")
    access = _blob_access()
    path = SUBSCRIPTIONS_PATHNAME.lstrip("/")
    host = "private" if access == "private" else "public"
    url = f"https://{store_id}.{host}.blob.vercel-storage.com/{urllib.parse.quote(path, safe='/')}"
    if access == "private":
        url += "?cache=0"
    headers = {"Authorization": f"Bearer {token}"} if access == "private" else {}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", "replace")
            etag = resp.headers.get("ETag")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return _empty_subscriptions(), None
        detail = e.read().decode("utf-8", "replace")[:300]
        raise BlobStoreError(f"Blob GET {e.code}: {detail}") from None
    except Exception as e:  # noqa: BLE001
        raise BlobStoreError(f"Blob GET: {type(e).__name__}: {e}") from None
    try:
        data = json.loads(raw) if raw.strip() else _empty_subscriptions()
    except Exception:  # noqa: BLE001
        raise BlobStoreError("Blob: некоректний JSON підписок") from None
    return _normalize_subscriptions(data), etag


def _write_blob_subscriptions(state: dict, etag: str | None = None) -> str | None:
    token = _blob_token()
    store_id = _blob_store_id()
    if not token or not store_id:
        raise BlobStoreError("не налаштовано Vercel Blob (BLOB_READ_WRITE_TOKEN)")
    access = _blob_access()
    path = SUBSCRIPTIONS_PATHNAME.lstrip("/")
    url = f"{_blob_api_base()}/?{urllib.parse.urlencode({'pathname': path})}"
    body = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "x-api-version": "12",
        "x-vercel-blob-access": access,
        "x-add-random-suffix": "0",
        "x-allow-overwrite": "1",
        "x-content-type": "application/json",
        "Content-Type": "application/json; charset=utf-8",
    }
    if etag:
        headers["x-if-match"] = etag
    req = urllib.request.Request(url, data=body, headers=headers, method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (409, 412):
            raise BlobPreconditionError(f"Blob PUT {e.code}: concurrent update") from None
        detail = e.read().decode("utf-8", "replace")[:300]
        raise BlobStoreError(f"Blob PUT {e.code}: {detail}") from None
    except Exception as e:  # noqa: BLE001
        raise BlobStoreError(f"Blob PUT: {type(e).__name__}: {e}") from None
    try:
        result = json.loads(raw) if raw.strip() else {}
    except Exception:  # noqa: BLE001
        result = {}
    return result.get("etag") if isinstance(result, dict) else None


def _pg_url() -> str:
    return (os.environ.get("SUBS_DATABASE_URL") or "").strip()


_pg_ready = False
_PG_TABLE = "power_cut_subscriptions"


def _pg_ensure(cur) -> None:
    global _pg_ready
    if not _pg_ready:
        cur.execute(
            f"CREATE TABLE IF NOT EXISTS {_PG_TABLE} ("
            "id text PRIMARY KEY, data jsonb NOT NULL, version bigint NOT NULL DEFAULT 1)"
        )
        _pg_ready = True


def _read_pg_subscriptions() -> tuple[dict, str | None]:
    url = _pg_url()
    if not url:
        raise BlobStoreError("не налаштовано сховище підписок (SUBS_DATABASE_URL)")
    try:
        import psycopg  # noqa: PLC0415

        with psycopg.connect(url, connect_timeout=10) as conn:
            with conn.cursor() as cur:
                _pg_ensure(cur)
                cur.execute(f"SELECT data, version FROM {_PG_TABLE} WHERE id = %s", ("subscriptions",))
                row = cur.fetchone()
            conn.commit()
    except Exception as e:  # noqa: BLE001
        raise BlobStoreError(f"Postgres GET: {type(e).__name__}: {str(e)[:200]}") from None
    if not row:
        return _empty_subscriptions(), None
    data, version = row
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:  # noqa: BLE001
            data = _empty_subscriptions()
    return _normalize_subscriptions(data), str(version)


def _write_pg_subscriptions(state: dict, etag: str | None = None) -> str | None:
    url = _pg_url()
    if not url:
        raise BlobStoreError("не налаштовано сховище підписок (SUBS_DATABASE_URL)")
    payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    try:
        import psycopg  # noqa: PLC0415

        with psycopg.connect(url, connect_timeout=10) as conn:
            with conn.cursor() as cur:
                _pg_ensure(cur)
                if etag is None:
                    cur.execute(
                        f"INSERT INTO {_PG_TABLE} (id, data, version) VALUES ('subscriptions', %s::jsonb, 1) "
                        "ON CONFLICT (id) DO NOTHING RETURNING version",
                        (payload,),
                    )
                else:
                    try:
                        version = int(etag)
                    except (TypeError, ValueError):
                        raise BlobPreconditionError("Postgres: некоректна версія стану") from None
                    cur.execute(
                        f"UPDATE {_PG_TABLE} SET data = %s::jsonb, version = version + 1 "
                        "WHERE id = 'subscriptions' AND version = %s RETURNING version",
                        (payload, version),
                    )
                row = cur.fetchone()
            conn.commit()
    except BlobPreconditionError:
        raise
    except Exception as e:  # noqa: BLE001
        raise BlobStoreError(f"Postgres PUT: {type(e).__name__}: {str(e)[:200]}") from None
    if not row:
        raise BlobPreconditionError("Postgres: concurrent update")
    return str(row[0])


def load_subscriptions() -> tuple[dict, str | None]:
    if _storage_is_local():
        path = _subscriptions_local_path()
        if not os.path.exists(path):
            return _empty_subscriptions(), None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:  # noqa: BLE001
            data = _empty_subscriptions()
        return _normalize_subscriptions(data), None
    if _pg_url():
        return _read_pg_subscriptions()
    return _read_blob_subscriptions()


def save_subscriptions(state: dict, etag: str | None = None) -> str | None:
    if _storage_is_local():
        path = _subscriptions_local_path()
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
        return None
    if _pg_url():
        return _write_pg_subscriptions(state, etag)
    return _write_blob_subscriptions(state, etag)


def update_subscriptions(mutator):
    last_exc: Exception | None = None
    for _ in range(4):
        state, etag = load_subscriptions()
        result = mutator(state)
        try:
            save_subscriptions(state, etag)
            return result
        except BlobPreconditionError as e:
            last_exc = e
            continue
    raise last_exc or BlobStoreError("не вдалося зберегти підписки")


def _chat_entry(state: dict, chat_id) -> dict:
    chats = state.setdefault("chats", {})
    entry = chats.get(str(chat_id))
    if not isinstance(entry, dict):
        entry = {}
    entry.setdefault("targets", [])
    entry.setdefault("planned_seen", [])
    entry.setdefault("last_status", {})
    chats[str(chat_id)] = entry
    return entry


def load_chat_targets(chat_id) -> set[str]:
    try:
        state, _ = load_subscriptions()
    except BlobStoreError as e:
        print(f"subscriptions load: {e}", file=sys.stderr, flush=True)
        return set()
    entry = (state.get("chats") or {}).get(str(chat_id))
    if not isinstance(entry, dict):
        return set()
    return {str(t) for t in (entry.get("targets") or [])}


def applicable_plan_keys(telegram: dict, qn: int, sub: str | None, now: datetime) -> set[str]:
    today_iso = now.date().isoformat()
    now_min = now.hour * 60 + now.minute + now.second / 60.0
    keys = set()
    for msg in telegram.get("messages") or []:
        if str(msg.get("date") or "") < today_iso:
            continue
        if not msg_applies(msg, qn, sub):
            continue
        if plan_status(msg, today_iso, now_min) == "past":
            continue
        keys.add(plan_key(msg))
    return keys


def prune_planned_seen(keys, now: datetime) -> list[str]:
    cutoff = (now.date() - timedelta(days=2)).isoformat()
    out = sorted({str(k) for k in keys if isinstance(k, str) and k[:10] >= cutoff})
    return out[-200:]


def toggle_subscription(
    chat_id,
    qn: int,
    sub: str | None,
    schedule: dict,
    telegram: dict,
    now: datetime | None = None,
) -> tuple[bool, list[str]]:
    now = now or datetime.now(KYIV)
    target = target_str(qn, sub)

    def mutate(state: dict):
        entry = _chat_entry(state, chat_id)
        if target in entry["targets"]:
            entry["targets"] = [t for t in entry["targets"] if t != target]
            added = False
        else:
            entry["targets"] = sorted(set(entry["targets"]) | {target})
            added = True
            seen = set(entry.get("planned_seen") or [])
            seen.update(applicable_plan_keys(telegram, qn, sub, now))
            entry["planned_seen"] = prune_planned_seen(seen, now)
            q = find_queue(schedule, qn)
            if q is not None:
                now_min = now.hour * 60 + now.minute + now.second / 60.0
                st = status_at(q, now_min)
                entry.setdefault("last_status", {})[str(qn)] = "off" if st["off"] else "on"
        entry["updated_at"] = now.isoformat()
        targets = list(entry.get("targets") or [])
        if not targets:
            state.get("chats", {}).pop(str(chat_id), None)
        return added, targets

    return update_subscriptions(mutate)


def remove_subscription(chat_id, target: str, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(KYIV)

    def mutate(state: dict):
        chats = state.get("chats") or {}
        entry = chats.get(str(chat_id))
        if not isinstance(entry, dict):
            return []
        entry["targets"] = [t for t in (entry.get("targets") or []) if str(t) != str(target)]
        entry["updated_at"] = now.isoformat()
        targets = list(entry["targets"])
        if not targets:
            chats.pop(str(chat_id), None)
        return targets

    return update_subscriptions(mutate)


def clear_subscriptions(chat_id) -> None:
    def mutate(state: dict):
        (state.get("chats") or {}).pop(str(chat_id), None)

    update_subscriptions(mutate)


def build_subscriptions_view(targets, schedule: dict) -> tuple[str, dict]:
    valid: list[tuple[str, int, str | None]] = []
    for target in sorted({str(t) for t in targets}):
        parsed = validate_target(target, schedule)
        if parsed is not None:
            valid.append((target, parsed[0], parsed[1]))
    lines = ["<b>🔔 Мої підписки</b>"]
    if not valid:
        lines.append(
            "\nПідписок поки немає. Відкрийте чергу (Наприклад /status 3.2) і натисніть "
            "«🔔 Підписатися на відключення» або надішліть <code>/subscribe 3.2</code>."
        )
    else:
        lines.append(
            "\nБот сповіщатиме про нові планові відключення з Telegram-каналів "
            "і про початок/кінець відключення за графіком:"
        )
        for _, qn, sub in valid:
            lines.append(f"• {esc(target_label(qn, sub))}")
    rows = []
    for target, qn, sub in valid:
        rows.append([kb_button(f"🔕 Відписатися: {target_label(qn, sub)}", f"sub:r:{target}")])
    rows.append([kb_button("☰ Усі черги", "m")])
    return "\n".join(lines), {"inline_keyboard": rows}


# --------------------------------------------------------------------------- #
#  Сповіщення підписників
# --------------------------------------------------------------------------- #
def chat_id_for_api(chat_id):
    text = str(chat_id)
    return int(text) if text.lstrip("-").isdigit() else chat_id


def notification_keyboard(qn: int, sub: str | None) -> dict:
    cb = f"v:s:{sub}" if sub else f"v:q:{qn}"
    return {
        "inline_keyboard": [
            [
                kb_button("📊 Відкрити графік", cb),
                {"text": "🌐 Сайт", "url": site_url(qn, sub)},
            ]
        ]
    }


def format_plan_notification(
    telegram: dict,
    group: dict,
    qn: int,
    sub: str | None,
    now: datetime,
    status: str,
) -> str:
    msg = group["msg"]
    today = now.date()
    today_iso = today.isoformat()
    tomorrow_iso = (today + timedelta(days=1)).isoformat()
    date = str(msg.get("date") or "")
    if date == today_iso:
        when = "сьогодні"
    elif date == tomorrow_iso:
        when = "завтра"
    elif "-" in date:
        when = ".".join(reversed(date.split("-")[1:]))
    else:
        when = date
    tag = {"now": "триває зараз", "next": "заплановано", "future": "заплановано"}.get(status, "заплановано")
    titles = channel_titles(telegram)
    links = []
    for src in group.get("sources") or []:
        username = str(src.get("channel") or "")
        title = short_channel_title(titles.get(username, username), username)
        url = plan_link(src)
        if url:
            links.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(title)}</a>')
        else:
            links.append(html.escape(title))
    target = f"Черга {qn}" + (f" · підчерга {esc(sub)}" if sub else "")
    lines = [
        "🔔 <b>Нове планове відключення</b>",
        target,
        f"📅 <b>{when}</b>, <b>{esc(str(msg.get('start')))}–{esc(str(msg.get('end')))}</b> — {tag}",
    ]
    if links:
        lines.append("🔗 " + ", ".join(links))
    return "\n".join(lines)


def format_schedule_notification(
    q: dict,
    qn: int,
    subs: list[str | None],
    st: dict,
    now: datetime,
    cur: str,
) -> str:
    now_min = now.hour * 60 + now.minute + now.second / 60.0
    next_day = (now_min + st["rem"]) >= (1440 - 1e-6)
    sub_names = sorted({s for s in subs if s})
    if sub_names and len(sub_names) == len(subs):
        header = f"<b>Черга {qn} · підчерга {esc(', '.join(sub_names))}</b>"
    else:
        header = f"<b>Черга {qn}</b>"
    if cur == "off":
        lines = [
            "🔴 <b>Світло зникло (за графіком)</b>",
            header,
            f"Без світла до <b>{fmt_hm(st['end'])}</b>"
            + (" (завтра)" if next_day else "")
            + f" — залишилось {dur_text(st['rem'])}",
        ]
    else:
        lines = [
            "🟢 <b>Світло повернулося (за графіком)</b>",
            header,
            f"Світло є. Наступне відключення о <b>{fmt_hm(st['start'])}</b>"
            + (" (завтра)" if next_day else "")
            + f" — через {dur_text(st['rem'])}",
        ]
    lines.append(f"<i>Час київський · зараз {now.strftime('%H:%M')}</i>")
    return "\n".join(lines)


def notify_planned(chat_id, entry: dict, schedule: dict, telegram: dict, now: datetime) -> int:
    sent = 0
    seen = {str(k) for k in (entry.get("planned_seen") or [])}
    messages = telegram.get("messages") or []
    today_iso = now.date().isoformat()
    max_iso = (now.date() + timedelta(days=7)).isoformat()
    now_min = now.hour * 60 + now.minute + now.second / 60.0
    api_chat_id = chat_id_for_api(chat_id)
    for target in sorted({str(t) for t in (entry.get("targets") or [])}):
        parsed = parse_target(target)
        if parsed is None:
            continue
        qn, sub = parsed
        if find_queue(schedule, qn) is None:
            continue
        dates = sorted(
            {
                str(m.get("date") or "")
                for m in messages
                if today_iso <= str(m.get("date") or "") <= max_iso and msg_applies(m, qn, sub)
            }
        )
        for date in dates:
            for group in group_planned(messages, date, qn, sub):
                key = group["key"]
                if key in seen:
                    continue
                status = plan_status(group["msg"], today_iso, now_min)
                if status == "past":
                    seen.add(key)
                    continue
                text = format_plan_notification(telegram, group, qn, sub, now, status)
                try:
                    send_message(api_chat_id, text, notification_keyboard(qn, sub))
                except Exception as e:  # noqa: BLE001
                    print(f"notify planned {chat_id}: {e}", file=sys.stderr, flush=True)
                    continue
                seen.add(key)
                sent += 1
    entry["planned_seen"] = prune_planned_seen(seen, now)
    return sent


def notify_schedule(chat_id, entry: dict, schedule: dict, now: datetime) -> int:
    targets = entry.get("targets") or []
    if not targets:
        return 0
    by_q: dict[int, list[str | None]] = {}
    for target in targets:
        parsed = parse_target(str(target))
        if parsed is None:
            continue
        qn, sub = parsed
        if find_queue(schedule, qn) is None:
            continue
        by_q.setdefault(qn, []).append(sub)
    last = entry.setdefault("last_status", {})
    now_min = now.hour * 60 + now.minute + now.second / 60.0
    api_chat_id = chat_id_for_api(chat_id)
    sent = 0
    for qn in sorted(by_q):
        q = find_queue(schedule, qn)
        if q is None:
            continue
        st = status_at(q, now_min)
        cur = "off" if st["off"] else "on"
        prev = last.get(str(qn))
        last[str(qn)] = cur
        if prev is None or prev == cur:
            continue
        subs = by_q[qn]
        sub_for_cb = subs[0] if len(subs) == 1 else None
        text = format_schedule_notification(q, qn, subs, st, now, cur)
        try:
            send_message(api_chat_id, text, notification_keyboard(qn, sub_for_cb))
        except Exception as e:  # noqa: BLE001
            print(f"notify schedule {chat_id}: {e}", file=sys.stderr, flush=True)
            last[str(qn)] = prev
            continue
        sent += 1
    return sent


def emergency_notification_key(msg: dict) -> str:
    summary = re.sub(r"\s+", " ", emergency_summary(msg).casefold()).strip()
    return f"{msg.get('date') or ''}|emergency|{summary}|{msg.get('duration_label') or ''}"


def format_emergency_notification(msg: dict, telegram: dict, now: datetime) -> tuple[str, dict | None]:
    end = emergency_end(msg)
    links = _emergency_links(msg, telegram)
    lines = [
        "🚨 <b>Аварійне відключення електроенергії</b>",
        html.escape(emergency_summary(msg)),
        "",
        f"⏱ Орієнтовно {html.escape(emergency_duration_label(msg))}"
        + (f" (до {end.strftime('%H:%M')})" if end is not None else ""),
    ]
    if links:
        lines.append("🔗 " + ", ".join(links))
    pub = str(msg.get("published_label") or "").strip()
    if pub:
        lines.append(f"<i>Опубліковано {html.escape(pub)}</i>")
    url = plan_link(msg)
    kb = {"inline_keyboard": [[{"text": "Повідомлення в Telegram ↗", "url": url}]]} if url else None
    return "\n".join(lines), kb


def notify_emergency(chat_id, entry: dict, telegram: dict, now: datetime) -> int:
    sent = 0
    seen = {str(k) for k in (entry.get("planned_seen") or [])}
    messages = [m for m in (telegram.get("messages") or []) if msg_is_emergency(m)]
    messages.sort(key=lambda m: (str(m.get("date") or ""), int(m.get("id") or 0)))
    api_chat_id = chat_id_for_api(chat_id)
    for m in messages:
        key = emergency_notification_key(m)
        if key in seen:
            continue
        if not emergency_active(m, now):
            seen.add(key)
            continue
        text, kb = format_emergency_notification(m, telegram, now)
        try:
            send_message(api_chat_id, text, kb)
        except Exception as e:  # noqa: BLE001
            print(f"notify emergency {chat_id}: {e}", file=sys.stderr, flush=True)
            continue
        seen.add(key)
        sent += 1
    entry["planned_seen"] = prune_planned_seen(seen, now)
    return sent


def fetch_fresh_telegram(base: dict | None = None) -> dict:
    """Читає свіжі повідомлення каналів напряму з t.me (щоб не чекати GitHub Actions)."""
    if os.environ.get("BOT_LOCAL_DATA") == "1":
        return base or {}
    try:
        tools_dir = os.path.join(ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import monitor_telegram as mon  # noqa: PLC0415
    except Exception as e:  # noqa: BLE001
        print(f"fresh telegram import: {e}", file=sys.stderr, flush=True)
        return base or {}
    base = base or {}
    channels: list[str] = []
    for ch in base.get("channels") or []:
        username = ch.get("username") if isinstance(ch, dict) else None
        if username and username not in channels:
            channels.append(str(username))
    for username in getattr(mon, "DEFAULT_CHANNELS", []):
        if username not in channels:
            channels.append(username)
    if not channels:
        return base
    merged: dict[tuple[str, int], dict] = {}
    for m in base.get("messages") or []:
        if isinstance(m, dict) and m.get("id") is not None and m.get("channel"):
            merged[(str(m["channel"]), int(m["id"]))] = m
    got_any = False
    for username in channels:
        try:
            _info, raw = mon.fetch_channel(username, backfill=False)
        except Exception as e:  # noqa: BLE001
            print(f"fresh telegram @{username}: {e}", file=sys.stderr, flush=True)
            continue
        got_any = True
        for mid, raw_msg in raw.items():
            parsed = mon.parse_message(raw_msg, username)
            if parsed:
                merged[(username, int(mid))] = parsed
    if not got_any:
        return base
    messages = sorted(
        merged.values(),
        key=lambda m: (
            str(m.get("date") or ""),
            str(m.get("start") or ""),
            str(m.get("channel") or ""),
            int(m.get("id") or 0),
        ),
    )
    out = dict(base)
    out["messages"] = messages
    return out


def run_notifications(now: datetime | None = None) -> dict:
    now = now or datetime.now(KYIV)
    schedule, telegram = get_data(force_refresh=True)
    live_telegram = fetch_fresh_telegram(telegram if isinstance(telegram, dict) else {})
    if live_telegram:
        telegram = live_telegram
    state, etag = load_subscriptions()
    before_state = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    chats = state.get("chats") or {}
    planned_total = 0
    schedule_total = 0
    emergency_total = 0
    errors: list[str] = []
    active_chats = {cid: entry for cid, entry in chats.items() if isinstance(entry, dict) and entry.get("targets")}
    for chat_id, entry in active_chats.items():
        try:
            planned_total += notify_planned(chat_id, entry, schedule, telegram, now)
            schedule_total += notify_schedule(chat_id, entry, schedule, now)
            emergency_total += notify_emergency(chat_id, entry, telegram, now)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{chat_id}: {e}")
            print(f"notify {chat_id}: {e}", file=sys.stderr, flush=True)
    after_state = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if active_chats and after_state != before_state:
        try:
            save_subscriptions(state, etag)
        except BlobPreconditionError:
            latest, latest_etag = load_subscriptions()
            for chat_id, entry in active_chats.items():
                existing = (latest.get("chats") or {}).get(str(chat_id))
                if not isinstance(existing, dict):
                    continue  # підписку вже скасовано — не повертаємо
                target_entry = _chat_entry(latest, chat_id)
                merged = set(target_entry.get("planned_seen") or []) | set(entry.get("planned_seen") or [])
                target_entry["planned_seen"] = prune_planned_seen(merged, now)
                target_entry.setdefault("last_status", {}).update(entry.get("last_status") or {})
            save_subscriptions(latest, latest_etag)
    return {
        "ok": True,
        "chats": len(active_chats),
        "planned": planned_total,
        "schedule": schedule_total,
        "emergency": emergency_total,
        "errors": errors,
    }


def handle_sub_callback(callback: dict) -> None:
    cb_id = callback.get("id")
    data = str(callback.get("data") or "")
    msg = callback.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    message_id = msg.get("message_id")
    answer_text = ""
    text = None
    kb = None
    try:
        schedule, telegram = get_data()
        if data == "sub:list":
            targets = load_chat_targets(chat_id) if chat_id is not None else set()
            text, kb = build_subscriptions_view(targets, schedule)
            answer_text = "Мої підписки"
        elif data.startswith("sub:t:"):
            raw_target = data.split(":", 2)[2]
            parsed = validate_target(raw_target, schedule)
            if parsed is None or chat_id is None:
                answer_text = "Невідома черга"
            else:
                qn, sub = parsed
                added, _targets = toggle_subscription(chat_id, qn, sub, schedule, telegram)
                answer_text = "✅ Підписка додана" if added else "🔕 Підписку скасовано"
                text, kb = build_view(schedule, telegram, qn, sub, subscribed=added)
        elif data.startswith("sub:r:"):
            raw_target = data.split(":", 2)[2]
            parsed = validate_target(raw_target, schedule)
            if chat_id is not None and parsed is not None:
                targets = remove_subscription(chat_id, raw_target)
                answer_text = "🔕 Підписку скасовано"
            else:
                targets = load_chat_targets(chat_id) if chat_id is not None else set()
                answer_text = "Підписку скасовано"
            text, kb = build_subscriptions_view(targets, schedule)
        else:
            return
    except BlobStoreError as e:
        print(f"subscription error: {e}", file=sys.stderr, flush=True)
        answer_text = "⚠️ Сховище підписок не налаштоване"
        text = STORAGE_ERROR_TEXT
        kb = {"inline_keyboard": [[kb_button("☰ Усі черги", "m")]]}
    except Exception as e:  # noqa: BLE001
        print(f"subscription callback error: {e}", file=sys.stderr, flush=True)
        answer_text = "⚠️ Помилка"
        text = "😔 Не вдалося виконати дію. Спробуйте ще раз."
        kb = {"inline_keyboard": [[kb_button("☰ Усі черги", "m")]]}

    if cb_id:
        payload = {"callback_query_id": cb_id}
        if answer_text:
            payload["text"] = answer_text
        try:
            api_call("answerCallbackQuery", payload)
        except TelegramError as e:
            print(f"answerCallbackQuery: {e}", file=sys.stderr, flush=True)
    if chat_id is None or text is None:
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
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path or "").query)
        action = (query.get("action") or [""])[0]
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            update = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception as e:  # noqa: BLE001
            print(f"bad update: {e}", file=sys.stderr, flush=True)
            self._send(400, "bad request")
            return

        # Сповіщення: явний action=notify, порожній POST або виклик Vercel Schedules.
        ua = str(self.headers.get("User-Agent") or "").lower()
        is_cron = "vercel-cron" in ua or bool(self.headers.get("X-Vercel-Cron"))
        if action == "notify" or not update or is_cron:
            notify_secret = (os.environ.get("NOTIFY_SECRET") or "").strip()
            cron_secret = (os.environ.get("CRON_SECRET") or "").strip()
            if notify_secret or cron_secret:
                got_notify = self.headers.get("X-Notify-Secret", "")
                got_auth = self.headers.get("Authorization", "")
                ok = (
                    bool(notify_secret)
                    and hmac.compare_digest(got_notify, notify_secret)
                ) or (
                    bool(cron_secret)
                    and hmac.compare_digest(got_auth, f"Bearer {cron_secret}")
                )
                if not ok:
                    self._send(401, "unauthorized")
                    return
            try:
                summary = run_notifications()
            except Exception as e:  # noqa: BLE001
                print(f"notify error: {e}", file=sys.stderr, flush=True)
                body = json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
                self._send(500, body, "application/json; charset=utf-8")
                return
            self._send(200, json.dumps(summary, ensure_ascii=False), "application/json; charset=utf-8")
            return

        secret = (os.environ.get("TELEGRAM_WEBHOOK_SECRET") or "").strip()
        if secret:
            got = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if not hmac.compare_digest(got, secret):
                self._send(401, "unauthorized")
                return

        try:
            handle_update(update)
        except Exception as e:  # noqa: BLE001
            print(f"update error: {e}", file=sys.stderr, flush=True)
            self._send(500, "error")
            return
        self._send(200, "ok")
