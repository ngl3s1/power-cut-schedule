# -*- coding: utf-8 -*-
"""Щоденна перевірка, чи змінився офіційний PDF графіка на ksoe.com.ua.

Завантажує PDF із https://ksoe.com.ua/statics/web/files/grafik_ekstrennih_vidkljuchen.pdf,
порівнює SHA-256 з `source/grafik_ekstrennih_vidkljuchen.pdf`. Якщо файл інший, зберігає
його в `.pdf-check/`, формує `.pdf-check/issue_body.md` з коротким описом змін (години
черг, кількість адрес) і пише `changed=true` у `$GITHUB_OUTPUT` для GitHub Actions.

Запуск локально:
    py -3 tools/check_source_pdf.py
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from extract_pdf import extract  # noqa: E402

REMOTE_URL = "https://ksoe.com.ua/statics/web/files/grafik_ekstrennih_vidkljuchen.pdf"
PAGE_URL = "https://ksoe.com.ua/disconnection/"
SOURCE_PDF = os.path.join(ROOT, "source", "grafik_ekstrennih_vidkljuchen.pdf")
DATA_PATH = os.path.join(ROOT, "data", "schedule.json")
CHECK_DIR = os.path.join(ROOT, ".pdf-check")
DOWNLOADED_PDF = os.path.join(CHECK_DIR, "grafik_ekstrennih_vidkljuchen.pdf")
ISSUE_BODY = os.path.join(CHECK_DIR, "issue_body.md")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: str, attempts: int = 3) -> None:
    last_err: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "PowerCutScheduleMonitor/1.0 (+https://github.com/ngl3s1/power-cut-schedule)",
                    "Accept": "application/pdf,*/*;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            if not data.startswith(b"%PDF"):
                raise ValueError("відповідь не схожа на PDF")
            with open(dest, "wb") as f:
                f.write(data)
            return
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < attempts:
                time.sleep(3)
    raise RuntimeError(f"не вдалося завантажити {url}: {type(last_err).__name__}: {last_err}")


def addrs(sub: dict) -> list[str]:
    return [str(a) for g in (sub.get("groups") or []) for a in (g.get("s") or [])]


def compare_schedules(old: dict, new: dict) -> list[str]:
    lines: list[str] = []
    old_q = {int(q["n"]): q for q in old.get("queues") or []}
    new_q = {int(q["n"]): q for q in new.get("queues") or []}
    for qn in sorted(set(old_q) | set(new_q)):
        oq, nq = old_q.get(qn), new_q.get(qn)
        if oq is None:
            lines.append(f"- З'явилася черга {qn}: {nq.get('times')}")
            continue
        if nq is None:
            lines.append(f"- Зникла черга {qn}")
            continue
        if oq.get("times") != nq.get("times"):
            lines.append(
                f"- Черга {qn}: було {', '.join(oq.get('times') or [])} → стало {', '.join(nq.get('times') or [])}"
            )
        osubs = {s["id"]: s for s in oq.get("subs") or []}
        nsubs = {s["id"]: s for s in nq.get("subs") or []}
        for sid in sorted(set(osubs) | set(nsubs)):
            if sid not in osubs:
                lines.append(f"  - Підчерга {sid}: нова ({len(addrs(nsubs[sid]))} адрес)")
                continue
            if sid not in nsubs:
                lines.append(f"  - Підчерга {sid}: зникла")
                continue
            oa, na = addrs(osubs[sid]), addrs(nsubs[sid])
            added = [a for a in na if a not in oa]
            removed = [a for a in oa if a not in na]
            if added or removed:
                lines.append(f"  - Підчерга {sid}: додано {len(added)} адрес, прибрано {len(removed)}")
                for a in added[:5]:
                    lines.append(f"    - + {a}")
                if len(added) > 5:
                    lines.append(f"    - … ще {len(added) - 5}")
                for a in removed[:5]:
                    lines.append(f"    - − {a}")
                if len(removed) > 5:
                    lines.append(f"    - … ще {len(removed) - 5}")
    if not lines:
        lines.append("- Структура графіка (черги, години, адреси) не змінилася — відрізняється лише сам файл/метадані.")
    return lines


def write_output(key: str, value: str) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if out_path:
        with open(out_path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def main() -> int:
    if not os.path.exists(SOURCE_PDF):
        print(f"Немає локального PDF: {SOURCE_PDF}", file=sys.stderr)
        return 2
    local_hash = sha256_file(SOURCE_PDF)
    os.makedirs(CHECK_DIR, exist_ok=True)
    try:
        download(REMOTE_URL, DOWNLOADED_PDF)
    except Exception as e:  # noqa: BLE001
        print(f"ПОМИЛКА перевірки: {e}", file=sys.stderr)
        write_output("changed", "false")
        return 2

    remote_hash = sha256_file(DOWNLOADED_PDF)
    print(f"local  sha256: {local_hash}")
    print(f"remote sha256: {remote_hash}")
    if remote_hash == local_hash:
        print("PDF на ksoe.com.ua не змінився.")
        write_output("changed", "false")
        return 0

    print("PDF на ksoe.com.ua ЗМІНИВСЯ.")
    now_utc = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    old_data = {}
    try:
        with open(DATA_PATH, "r", encoding="utf-8") as f:
            old_data = json.load(f)
    except Exception:  # noqa: BLE001
        pass
    changes: list[str] = []
    try:
        new_data = extract(DOWNLOADED_PDF)
        if old_data:
            changes = compare_schedules(old_data, new_data)
        else:
            changes = ["- Не вдалося прочитати поточний data/schedule.json для порівняння."]
    except Exception as e:  # noqa: BLE001
        changes = [f"- PDF завантажено, але не вдалося розібрати його автоматично: {e}"]

    body = [
        f"Офіційний PDF графіка на [ksoe.com.ua/disconnection/]({PAGE_URL}) змінився ({now_utc}).",
        "",
        f"- Посилання на файл: {REMOTE_URL}",
        f"- Було SHA-256: `{local_hash}`",
        f"- Стало SHA-256: `{remote_hash}`",
        "",
        "### Що змінилося",
        *changes,
        "",
        "### Як оновити",
        "1. Завантажити артефакт `grafik-ekstrennih-vidkljuchen-new` з цього запуску GitHub Actions.",
        "2. Замінити `source/grafik_ekstrennih_vidkljuchen.pdf` новим файлом.",
        "3. Оновити `UPDATED_SHORT` і `UPDATED_LABEL` у `tools/build.py` (дата з PDF).",
        "4. Виконати `py -3 tools/build.py` і перевірити зміни через `git diff`.",
    ]
    with open(ISSUE_BODY, "w", encoding="utf-8") as f:
        f.write("\n".join(body) + "\n")
    print("\n".join(body))
    write_output("changed", "true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
