# -*- coding: utf-8 -*-
"""Безперервний поллер сповіщень для GitHub Actions (без сторонніх залежностей).

Запускається на кілька годин і раз на хвилину перевіряє ДВІ події, які можуть
потребувати сповіщення:
  1. зміна стану будь-якої черги за PDF-графіком (перехід світло ↔ без світла);
  2. поява нового повідомлення в одному з Telegram-каналів.

Лише коли є така подія (або на першому колі — щоб наздогнати пропущене), скрипт
викликає захищений endpoint /api/telegram?action=notify. Це тримає сховище
підписок (Neon Postgres) «сплячим» і не витрачає його безкінечно.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
KYIV = ZoneInfo("Europe/Kyiv")
CHANNELS = ["yaroslavshanko", "kherson_resident_news"]
NOTIFY_URL = os.environ.get("NOTIFY_URL", "").strip() or (
    "https://power-cut-schedule-9q98.vercel.app/api/telegram?action=notify"
)
NOTIFY_SECRET = (os.environ.get("NOTIFY_SECRET") or "").strip()
DURATION_SEC = 330 * 60  # workflow job timeout 355 min
RE_POST_ID = re.compile(r'data-post="[^"/]+/(\d+)"')
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


def load_queues() -> list[dict]:
    with open(ROOT / "data" / "schedule.json", "r", encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for q in data.get("queues") or []:
        ranges = []
        for raw in q.get("times") or []:
            a_s, b_s = str(raw).split("-", 1)
            a = int(a_s.split(":")[0]) * 60 + int(a_s.split(":")[1])
            b = int(b_s.split(":")[0]) * 60 + int(b_s.split(":")[1])
            if b <= a:
                b += 1440
            ranges.append((a, b))
        out.append({"n": int(q["n"]), "ranges": ranges})
    return out


def is_off(queue: dict, minute: int) -> bool:
    t = ((int(minute) % 1440) + 1440) % 1440
    for a, b in queue["ranges"]:
        if a <= t < b or a <= t + 1440 < b:
            return True
    return False


def fetch_max_post_id(username: str) -> int | None:
    url = f"https://t.me/s/{username}"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.7"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        print(f"t.me @{username}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        return None
    ids = [int(x) for x in RE_POST_ID.findall(html)]
    return max(ids) if ids else None


def call_notify() -> bool:
    payload = b"{}"
    headers = {"Content-Type": "application/json"}
    if NOTIFY_SECRET:
        headers["x-notify-secret"] = NOTIFY_SECRET
    req = urllib.request.Request(NOTIFY_URL, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8", "replace")
            print(f"notify -> HTTP {resp.status}: {body[:300]}", flush=True)
            return 200 <= resp.status < 300
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        print(f"notify -> HTTP {e.code}: {detail}", file=sys.stderr, flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"notify error: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    return False


def main() -> None:
    queues = load_queues()
    last_minute: int | None = None
    last_ids: dict[str, int] = {}
    first = True
    end = time.monotonic() + DURATION_SEC
    print(f"notify poller started; queues={len(queues)}, url={NOTIFY_URL}", flush=True)

    while time.monotonic() < end:
        tick = time.monotonic()
        now = datetime.now(KYIV)
        cur_minute = now.hour * 60 + now.minute

        schedule_changed = False
        if last_minute is not None and cur_minute != last_minute:
            schedule_changed = any(is_off(q, last_minute) != is_off(q, cur_minute) for q in queues)

        fetched_ids: dict[str, int | None] = {ch: fetch_max_post_id(ch) for ch in CHANNELS}
        new_post = False
        for ch, mid in fetched_ids.items():
            if mid is None:
                continue
            if first or mid > last_ids.get(ch, -1):
                new_post = True

        need = first or schedule_changed or new_post
        if need:
            reasons = []
            if first:
                reasons.append("startup catch-up")
            if schedule_changed:
                reasons.append("schedule transition")
            if new_post and not first:
                reasons.append("new Telegram post")
            print(f"{now.strftime('%Y-%m-%d %H:%M')} КИЇВ: notify ({', '.join(reasons)})", flush=True)
            if call_notify():
                first = False
                last_minute = cur_minute
                for ch, mid in fetched_ids.items():
                    if mid is not None:
                        last_ids[ch] = mid
        else:
            last_minute = cur_minute

        elapsed = time.monotonic() - tick
        time.sleep(max(1.0, 60.0 - elapsed))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
