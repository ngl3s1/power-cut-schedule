# -*- coding: utf-8 -*-
"""Збірка сторінки: PDF -> data/schedule.json -> index.html (один автономний файл).

Запуск:
    python tools/build.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from extract_pdf import extract  # noqa: E402

SOURCE_DIR = os.path.join(ROOT, "source")
PDF_NAME = "grafik_ekstrennih_vidkljuchen (2).pdf"
PDF_PATH = os.path.join(SOURCE_DIR, PDF_NAME)
DATA_PATH = os.path.join(ROOT, "data", "schedule.json")
TG_PATH = os.path.join(ROOT, "data", "telegram.json")
TEMPLATE_PATH = os.path.join(ROOT, "src", "index.template.html")
STYLE_PATH = os.path.join(ROOT, "src", "styles.css")
SCRIPT_PATH = os.path.join(ROOT, "src", "app.js")
OUT_PATH = os.path.join(ROOT, "index.html")

# Коли PDF збережено / оновлено (з Telegram Desktop). Змініть разом із новим PDF.
UPDATED_SHORT = "18.12.2026 23:36"
UPDATED_LABEL = "18 грудня 2026, 23:36"

# Якщо PDF ще не покладено в source/, беремо оригінал із Telegram Desktop.
DOWNLOADS_PDF = os.path.join(os.path.expanduser("~"), "Downloads", "Telegram Desktop", PDF_NAME)


def read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def main() -> None:
    if not os.path.exists(PDF_PATH):
        os.makedirs(SOURCE_DIR, exist_ok=True)
        shutil.copyfile(DOWNLOADS_PDF, PDF_PATH)

    data = extract(PDF_PATH)
    data["meta"] = {"updated_short": UPDATED_SHORT, "updated_label": UPDATED_LABEL}
    os.makedirs(os.path.dirname(DATA_PATH), exist_ok=True)
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)

    # JSON для вбудови в <script type="application/json">
    def safe_json(obj) -> str:
        s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        return s.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")

    payload = safe_json(data)
    if os.path.exists(TG_PATH):
        with open(TG_PATH, "r", encoding="utf-8") as f:
            tg_data = json.load(f)
    else:
        tg_data = {"channel": None, "fetched_label": None, "messages": []}
    tg_payload = safe_json(tg_data)

    html = read(TEMPLATE_PATH)
    css = read(STYLE_PATH)
    js = read(SCRIPT_PATH)
    for marker, value in (("/*__CSS__*/", css), ("/*__DATA__*/", payload), ("/*__TG__*/", tg_payload), ("/*__JS__*/", js)):
        if html.count(marker) != 1:
            raise SystemExit(f"У шаблоні немає маркера {marker}")
        html = html.replace(marker, value)
    if "</script" in js.lower():
        raise SystemExit("app.js містить </script> — це зламає вбудову")

    with open(OUT_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)

    total = sum(len(g["s"]) for q in data["queues"] for s in q["subs"] for g in s["groups"])
    tg_channels = tg_data.get("channels") or ([tg_data["channel"]] if tg_data.get("channel") else [])
    print(f"index.html зібрано: {os.path.getsize(OUT_PATH) / 1024:.1f} КБ; "
          f"{len(data['queues'])} черг, {sum(len(q['subs']) for q in data['queues'])} підчерг, {total} адрес; "
          f"Telegram: {len(tg_data.get('messages', []))} повідомлень з {len(tg_channels)} каналів "
          f"(оновлено {tg_data.get('fetched_label') or '—'})")


if __name__ == "__main__":
    main()
