# -*- coding: utf-8 -*-
"""Моніторинг публічних Telegram-каналів на повідомлення про планові відключення.

Підтримуються канали:
  * @yaroslavshanko («Шанько Ярослав - Офіційна сторінка») — україномовний формат
    «За інформацією АТ "Херсонобленерго" … планується відключення електроенергії черги …»;
  * @kherson_resident_news («Херсонець 🇺🇦») — російськомовний формат
    «Ориентировочно с HH:MM до HH:MM планируется отключение электроэнергии …
     Отключение коснётся … очередей (подгрупп …)».

Читає веб-превʼю (t.me/s/<username>) без входу в Telegram і без API-ключів. Звичайний запуск
робить по ОДНОМУ запиту на канал (стрічка) — його і варто запускати за розкладом, наприклад
кожні 5 хвилин. Пошук за старішими повідомленнями (?q=…) виконується лише з прапорцем
--backfill або коли архів цього каналу ще порожній.

Запуск:
    python tools/monitor_telegram.py
    python tools/monitor_telegram.py --backfill
    python tools/monitor_telegram.py --channels yaroslavshanko,kherson_resident_news
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA = os.path.join(ROOT, "data", "telegram.json")
DEFAULT_CHANNELS = ["yaroslavshanko", "kherson_resident_news"]
KYIV = ZoneInfo("Europe/Kyiv")

# Назви за замовчуванням (справжні беруться зі сторінки каналу) і пошукові запити для --backfill.
CHANNEL_DEFAULTS = {
    "yaroslavshanko": {
        "title": "Шанько Ярослав - Офіційна сторінка",
        "queries": ["планується", "відключення", "електропостачання"],
    },
    "kherson_resident_news": {
        "title": "Херсонець 🇺🇦",
        "queries": ["планируется", "отключение", "электроснабжение"],
    },
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7",
}

# ---- україномовний формат (@yaroslavshanko) ----
RE_TIME_OFFICIAL = re.compile(
    r"Орієнтовний час відключення:\s*з\s*(\d{1,2})(?:[:.](\d{2}))?\s*до\s*(\d{1,2})(?:[:.](\d{2}))?",
    re.IGNORECASE,
)
RE_QUEUE_OFFICIAL = re.compile(r"черг[а-яіїєґ]*\s*(\d+)\s*(?:\(([^)]*)\))?", re.IGNORECASE)
RE_TEXT_DATE = re.compile(r"(сьогодні|завтра|післязавтра)?\s*,?\s*(\d{1,2})\.(\d{1,2})", re.IGNORECASE)

# ---- російськомовний формат (@kherson_resident_news) ----
RE_TIME_RESIDENT = re.compile(
    r"Ориентировочно\s+с\s+(\d{1,2})(?:[:.](\d{2}))?.{0,16}?до\s+(\d{1,2})(?:[:.](\d{2}))?",
    re.IGNORECASE | re.DOTALL,
)
# «… очередей (подгрупп 3.1, 3.2, 3.3, 6.1, 6.2 и 6.3)» — дужка стоїть ПЕРЕД словом «подгрупп»
RE_SUBGROUP_PAREN = re.compile(r"\(\s*подгрупп[а-яё]*\s+([^)]*)\)", re.IGNORECASE)
RE_SUBGROUP_LOOSE = re.compile(r"подгрупп[а-яё]*\s*:?\s*([^\n]+)", re.IGNORECASE)

RE_SUB = re.compile(r"\d+\.\d+")


# --------------------------------------------------------------------------- #
#  HTTP + розбір HTML
# --------------------------------------------------------------------------- #
def http_get(url: str, retries: int = 3) -> str:
    last = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, headers=HEADERS, timeout=25)
            r.raise_for_status()
            r.encoding = "utf-8"
            return r.text
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt < retries:
                time.sleep(1.5 * attempt)
    raise RuntimeError(f"Не вдалося завантажити {url}: {last}")


def clean_text(el) -> str:
    """Текст повідомлення без HTML, але з переносами рядків і URL посилань."""
    for br in el.find_all("br"):
        br.replace_with("\n")
    for i in el.find_all("i", class_="emoji"):
        i.replace_with(i.get_text())
    for a in el.find_all("a"):
        href = a.get("href", "")
        txt = a.get_text()
        if href.startswith("http") and href.rstrip("/") != txt.rstrip("/"):
            a.replace_with(f"{txt} ({href})")
        else:
            a.replace_with(txt)
    txt = el.get_text()
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def parse_page(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for wrap in soup.select(".tgme_widget_message"):
        post = wrap.get("data-post", "")
        if "/" not in post:
            continue
        try:
            mid = int(post.rsplit("/", 1)[-1])
        except ValueError:
            continue
        time_el = wrap.select_one(".tgme_widget_message_date time")
        text_el = wrap.select_one(".tgme_widget_message_text")
        out.append({
            "id": mid,
            "dt": time_el.get("datetime") if time_el else None,
            "text": clean_text(text_el) if text_el else "",
        })
    return out


def channel_info(html: str, username: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    el = soup.select_one(".tgme_channel_info_header_title") or soup.select_one(".tgme_header_title")
    title = el.get_text(" ", strip=True) if el else CHANNEL_DEFAULTS.get(username, {}).get("title", username)
    return {"username": username, "title": title or username, "url": f"https://t.me/{username}"}


# --------------------------------------------------------------------------- #
#  Розбір повідомлень про планові відключення
# --------------------------------------------------------------------------- #
def hhmm(h: str, m: str | None) -> str:
    return f"{int(h):02d}:{int(m) if m is not None else 0:02d}"


def infer_official_date(text: str, post_date):
    """Дата з тексту україномовного посту («сьогодні, 20.12» / «завтра, 21.12»)."""
    md = RE_TEXT_DATE.search(text[:250])
    if md and md.group(2) and md.group(3):
        day, month = int(md.group(2)), int(md.group(3))
        if 1 <= day <= 31 and 1 <= month <= 12:
            try:
                cand = post_date.replace(year=post_date.year, month=month, day=day)
            except ValueError:
                cand = None
            if cand is not None:
                if (cand - post_date).days > 180:  # напр., «31.12» у пості 01.01
                    try:
                        cand = cand.replace(year=cand.year - 1)
                    except ValueError:
                        cand = None
                elif (cand - post_date).days < -180:  # напр., «01.01» у пості 31.12
                    try:
                        cand = cand.replace(year=cand.year + 1)
                    except ValueError:
                        cand = None
                if cand is not None and abs((cand - post_date).days) <= 3:
                    return cand
    if md and md.group(1):
        word = md.group(1).lower()
        if word == "завтра":
            return post_date + timedelta(days=1)
        if word == "післязавтра":
            return post_date + timedelta(days=2)
    return post_date


def parse_official_fields(text: str, post_date):
    """«За інформацією АТ "Херсонобленерго" … планується відключення … черги … (підчерги …)»."""
    low = text.lower()
    if "планується відключення" not in low and not (
        "відключення електроенергії" in low and "орієнтовний час" in low
    ):
        return None
    mt = RE_TIME_OFFICIAL.search(text)
    if not mt:
        return None
    start = hhmm(mt.group(1), mt.group(2))
    end = hhmm(mt.group(3), mt.group(4))

    mq_start = re.search(r"відключення електроенергії", low)
    body = text[mq_start.end():mt.start()] if mq_start else text[:mt.start()]
    queues: list[dict] = []
    for mq in RE_QUEUE_OFFICIAL.finditer(body):
        n = int(mq.group(1))
        if not (1 <= n <= 99):
            continue
        subs = list(dict.fromkeys(RE_SUB.findall(mq.group(2) or "")))
        if not any(q["n"] == n for q in queues):
            queues.append({"n": n, "subs": subs})
    if not queues:
        return None
    return {"date": infer_official_date(text, post_date), "start": start, "end": end, "queues": queues}


def parse_resident_fields(text: str, post_date):
    """«Ориентировочно с HH:MM до HH:MM планируется отключение … очередей (подгрупп …)»."""
    low = text.lower()
    if "планируется отключение" not in low and not (
        "отключение электроэнергии" in low and "подгрупп" in low
    ):
        return None
    mt = RE_TIME_RESIDENT.search(text)
    if not mt:
        return None
    start = hhmm(mt.group(1), mt.group(2))
    end = hhmm(mt.group(3), mt.group(4))

    inside = ""
    mp = RE_SUBGROUP_PAREN.search(text)
    if mp:
        inside = mp.group(1)
    else:
        m2 = RE_SUBGROUP_LOOSE.search(text)
        if m2:
            inside = m2.group(1)
    subs: list[str] = list(dict.fromkeys(RE_SUB.findall(inside)))
    queues: list[dict] = []
    if subs:
        by: dict[int, list[str]] = {}
        for sid in subs:
            try:
                n = int(sid.split(".")[0])
            except ValueError:
                continue
            if 1 <= n <= 99:
                by.setdefault(n, []).append(sid)
        queues = [{"n": n, "subs": ss} for n, ss in by.items()]
    else:
        # запасний варіант, якщо підгрупи не вказані: «коснётся 1-й и 4-й очередей»
        mq = re.search(r"косн[её]тся\s+(.+?)(?:\(|\.|\n|$)", text, re.IGNORECASE | re.DOTALL)
        if mq:
            for num in re.findall(r"(\d+)", mq.group(1)):
                n = int(num)
                if 1 <= n <= 99 and not any(q["n"] == n for q in queues):
                    queues.append({"n": n, "subs": []})
    if not queues:
        return None

    target = post_date
    if re.search(r"\bзавтра\b", text[:160], re.IGNORECASE):
        target = post_date + timedelta(days=1)
    return {"date": target, "start": start, "end": end, "queues": queues}


RE_EMERGENCY_HOURS = re.compile(
    r"найближчих\s+(\d{1,2})\s*(?:[-–—]\s*(\d{1,2})\s*)?(?:год\w*|час\w*)",
    re.IGNORECASE,
)
RE_EMERGENCY_HOURS_FALLBACK = re.compile(
    r"(?:протягом|впродовж|в\s+течение)\s+(\d{1,2})\s*(?:[-–—]\s*(\d{1,2})\s*)?(?:год\w*|час\w*)",
    re.IGNORECASE,
)


def _hours_label_uk(n: int) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return "година"
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return "години"
    return "годин"


def parse_emergency_fields(text: str, post_date):
    """Аварійні повідомлення на кшталт «Протягом найближчих 3-4 годин частина Херсона
    залишатиметься без електропостачання. Наразі фахівці проводять відновлювальні роботи»."""
    low = text.lower()
    outage = (
        "без електропостачання" in low
        or "без електроенергії" in low
        or "без электроснабжения" in low
        or "без электроэнергии" in low
    )
    if not outage:
        return None
    md = RE_EMERGENCY_HOURS.search(text) or RE_EMERGENCY_HOURS_FALLBACK.search(text)
    if not md:
        return None
    lo = int(md.group(1))
    hi = int(md.group(2)) if md.group(2) else lo
    if not (1 <= lo <= 48 and 1 <= hi <= 48):
        return None
    if hi < lo:
        lo, hi = hi, lo
    if hi == lo:
        duration_label = f"{lo} {_hours_label_uk(lo)}"
    else:
        duration_label = f"{lo}–{hi} {_hours_label_uk(hi)}"
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    summary = lines[0] if lines else text.strip()
    summary = re.sub(r"^[\W_]+", "", summary).strip()
    return {
        "date": post_date,
        "start": "",
        "end": "",
        "queues": [],
        "kind": "emergency",
        "summary": summary,
        "duration_min": lo,
        "duration_max": hi,
        "duration_label": duration_label,
    }


PARSERS = (parse_official_fields, parse_resident_fields, parse_emergency_fields)


def parse_message(msg: dict, username: str) -> dict | None:
    """Повертає запис про планове/аварійне відключення або None, якщо пост не підходить."""
    text = msg.get("text", "")
    if not msg.get("dt") or not text:
        return None
    try:
        pub_utc = datetime.fromisoformat(msg["dt"]).astimezone(timezone.utc)
    except ValueError:
        return None
    pub_kyiv = pub_utc.astimezone(KYIV)
    post_date = pub_kyiv.date()

    fields = None
    for parser in PARSERS:
        fields = parser(text, post_date)
        if fields:
            break
    if not fields:
        return None

    return {
        "channel": username,
        "id": msg["id"],
        "url": f"https://t.me/{username}/{msg['id']}",
        "published_utc": pub_utc.isoformat(timespec="seconds"),
        "published_kyiv": pub_kyiv.isoformat(timespec="seconds"),
        "published_date": post_date.isoformat(),
        "published_hhmm": pub_kyiv.strftime("%H:%M"),
        "published_label": f"{post_date.strftime('%d.%m')} о {pub_kyiv.strftime('%H:%M')}",
        "date": fields["date"].isoformat(),
        "start": fields["start"],
        "end": fields["end"],
        "queues": fields["queues"],
        "text": text,
        **{
            k: fields[k]
            for k in ("kind", "summary", "duration_min", "duration_max", "duration_label")
            if k in fields
        },
    }


def sort_key(m: dict):
    return (m.get("date") or "", m.get("start") or "", m.get("channel") or "", m.get("id") or 0)


# --------------------------------------------------------------------------- #
#  Завантаження стрічки каналу
# --------------------------------------------------------------------------- #
def fetch_channel(username: str, backfill: bool = False) -> tuple[dict, dict[int, dict]]:
    """Читає стрічку каналу (один запит). З backfill=True додатково проходить пошук t.me."""
    defaults = CHANNEL_DEFAULTS.get(username, {})
    base = f"https://t.me/s/{username}"
    info = {"username": username, "title": defaults.get("title", username), "url": f"https://t.me/{username}"}
    queries = [""]
    if backfill:
        queries += defaults.get("queries", ["планується", "відключення"])
    raw: dict[int, dict] = {}
    for i, q in enumerate(queries):
        url = base if not q else f"{base}?q={urllib.parse.quote(q)}"
        html = http_get(url)
        if i == 0:
            ci = channel_info(html, username)
            if ci.get("title"):
                info = ci
        for m in parse_page(html):
            raw[m["id"]] = m
        if i < len(queries) - 1:
            time.sleep(0.4)
    return info, raw


# --------------------------------------------------------------------------- #
#  Основна логіка: читання архіву, злиття, запис
# --------------------------------------------------------------------------- #
def load_existing(data_path: str):
    """Читає архів (у т.ч. старий формат з одним каналом) -> (messages, channels, updated)."""
    existing: dict[tuple[str, int], dict] = {}
    meta_channels: dict[str, dict] = {}
    updated: dict[str, str] = {}
    if not os.path.exists(data_path):
        return existing, meta_channels, updated
    try:
        with open(data_path, "r", encoding="utf-8") as f:
            old = json.load(f)
    except Exception as e:  # noqa: BLE001
        print(f"Попередній {data_path} не прочитано ({e}) — починаю з чистого архіву", file=sys.stderr)
        return existing, meta_channels, updated

    old_channels = old.get("channels")
    if not isinstance(old_channels, list):
        old_channels = [old["channel"]] if isinstance(old.get("channel"), dict) else []
    for ch in old_channels:
        if isinstance(ch, dict) and ch.get("username"):
            u = ch["username"]
            meta_channels[u] = {"username": u, "title": ch.get("title") or u, "url": ch.get("url") or f"https://t.me/{u}"}
    legacy = old_channels[0]["username"] if old_channels and isinstance(old_channels[0], dict) else None
    for m in old.get("messages", []):
        if not isinstance(m, dict) or not isinstance(m.get("id"), int):
            continue
        ch = m.get("channel") or legacy
        if not ch:
            continue
        mm = dict(m)
        mm["channel"] = ch
        existing[(ch, mm["id"])] = mm
    if isinstance(old.get("updated"), dict):
        updated = {str(k): str(v) for k, v in old["updated"].items() if v}
    return existing, meta_channels, updated


def update(data_path: str, channels: list[str], backfill: bool = False) -> dict:
    now = datetime.now(KYIV)
    now_label = now.strftime("%d.%m.%Y %H:%M")
    existing, meta_channels, updated = load_existing(data_path)

    order: list[str] = []
    for ch in list(channels) + [c["username"] for c in meta_channels.values()] + DEFAULT_CHANNELS:
        if ch not in order:
            order.append(ch)

    ok_any = False
    errors: list[str] = []
    for username in channels:
        had_messages = any(k[0] == username for k in existing)
        do_backfill = backfill or not had_messages  # історію підтягуємо лише для нового/порожнього каналу
        try:
            info, raw = fetch_channel(username, backfill=do_backfill)
        except Exception as e:  # noqa: BLE001
            errors.append(f"@{username}: {e}")
            print(f"УВАГА: @{username} — не вдалося оновити ({e}); залишаю збережений архів", file=sys.stderr, flush=True)
            continue

        ok_any = True
        meta_channels[username] = info
        fresh: dict[tuple[str, int], dict] = {}
        for mid, m in raw.items():
            parsed = parse_message(m, username)
            if parsed:
                fresh[(username, mid)] = parsed
        new_keys = sorted(k for k in fresh if k not in existing)
        changed_keys = sorted(k for k in fresh if k in existing and fresh[k] != existing[k])
        existing.update(fresh)
        updated[username] = now_label

        in_archive = sum(1 for k in existing if k[0] == username)
        print(f"Telegram @{username} ({'стрічка + пошук' if do_backfill else 'стрічка, 1 запит'}): "
              f"отримано {len(raw)} повідомлень, планових знайдено {len(fresh)}; "
              f"нових: {len(new_keys)}, оновлених: {len(changed_keys)}; в архіві {in_archive}", flush=True)
        for k in new_keys:
            m = existing[k]
            if m.get("kind") == "emergency":
                print(f"  + {k[1]}: {m['date']} — аварійне повідомлення ({m.get('duration_label', '')})", flush=True)
                continue
            qs = ", ".join(f"{q['n']} ({', '.join(q['subs']) or 'усі'})" for q in m["queues"])
            print(f"  + {k[1]}: {m['date']} {m['start']}–{m['end']} — черги {qs}", flush=True)
        for k in changed_keys:
            print(f"  ~ {k[1]}: оновлено", flush=True)

    if channels and not ok_any:
        raise RuntimeError("не вдалося оновити жоден канал: " + "; ".join(errors))

    cutoff = (now.date() - timedelta(days=180)).isoformat()
    messages = sorted((m for m in existing.values() if (m.get("date") or "") >= cutoff), key=sort_key)

    channels_meta = []
    for u in order:
        info = meta_channels.get(u) or {
            "username": u,
            "title": CHANNEL_DEFAULTS.get(u, {}).get("title", u),
            "url": f"https://t.me/{u}",
        }
        channels_meta.append({
            "username": u,
            "title": info.get("title") or CHANNEL_DEFAULTS.get(u, {}).get("title", u),
            "url": info.get("url") or f"https://t.me/{u}",
        })

    data = {
        "channels": channels_meta,
        "fetched_at": now.isoformat(timespec="seconds"),
        "fetched_label": now_label,
        "updated": {u: updated[u] for u in order if updated.get(u)},
        "messages": messages,
    }
    os.makedirs(os.path.dirname(os.path.abspath(data_path)), exist_ok=True)
    tmp = data_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, data_path)

    dates = sorted({m["date"] for m in messages})
    per_channel = ", ".join(f"@{u}: {sum(1 for m in messages if m['channel'] == u)}" for u in order)
    print(f"Архів: {len(messages)} повідомлень ({per_channel}); дні: {', '.join(dates) if dates else '—'}", flush=True)
    return data


def main() -> None:
    ap = argparse.ArgumentParser(description="Моніторинг Telegram-каналів на планові відключення")
    ap.add_argument("--channels", default=",".join(DEFAULT_CHANNELS),
                    help="список каналів через кому (типово: %(default)s)")
    ap.add_argument("--channel", action="append", default=[], help=argparse.SUPPRESS)
    ap.add_argument("--data", default=DEFAULT_DATA, help="шлях до JSON-архіву")
    ap.add_argument("--backfill", action="store_true",
                    help="додатково прошерстити пошук t.me (?q=…) за старішими повідомленнями")
    args = ap.parse_args()
    channels = [c.strip().lstrip("@") for c in args.channels.split(",") if c.strip()]
    for c in args.channel:
        c = c.strip().lstrip("@")
        if c and c not in channels:
            channels.append(c)
    try:
        update(os.path.abspath(args.data), channels, backfill=args.backfill)
    except Exception as e:  # noqa: BLE001
        print(f"ПОМИЛКА моніторингу: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
