# -*- coding: utf-8 -*-
"""Повне оновлення сторінки: моніторинг Telegram -> збірка index.html.

Одна команда для cron / планувальника завдань (наприклад, кожні 5 хвилин):
    python tools/update.py
    python tools/update.py --backfill   # + пошук t.me за старішою історією

Звичайний запуск робить по одному запиту до t.me на канал (стрічка каналу).
Якщо Telegram тимчасово недоступний, моніторинг не валить оновлення:
сторінка збирається з останнім збереженим архівом data/telegram.json.
"""
from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(script: str, *args: str) -> int:
    print(f"\n>>> {script} {' '.join(args)}".rstrip(), flush=True)
    cmd = [sys.executable, os.path.join(ROOT, "tools", script), *args]
    return subprocess.call(cmd, cwd=ROOT)


def main() -> None:
    monitor_args = ["--backfill"] if "--backfill" in sys.argv[1:] else []
    rc_monitor = run("monitor_telegram.py", *monitor_args)
    if rc_monitor != 0:
        print("УВАГА: моніторинг Telegram не оновився — збираю сторінку з наявним архівом.", file=sys.stderr, flush=True)
    rc_build = run("build.py")
    sys.exit(rc_build)


if __name__ == "__main__":
    main()
