# -*- coding: utf-8 -*-
"""Розбір PDF «Графік екстрених відключень електричних мереж Херсонського енерговузла».

PDF — це таблиця з 4 колонок: час | № черги | № підчерги | адреси.
Межі рядків намальовані тонкими лініями; клітинки часу/черги об'єднані
(і можуть продовжуватися на наступній сторінці), тому рядки групуються
за лініями на всю ширину таблиці.

Використання:
    python tools/extract_pdf.py source.pdf data/schedule.json
"""
from __future__ import annotations

import json
import os
import re
import sys

import pymupdf


# --------------------------------------------------------------------------- #
#  текстові нормалізації
# --------------------------------------------------------------------------- #
def clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip()


def clean_heading(text: str) -> str:
    text = clean_space(text)
    text = re.sub(r"\s*,\s*", ", ", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    return text.strip(" ,;")


def clean_entry(text: str) -> str:
    text = clean_space(text)
    text = re.sub(r"\s+,", ",", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    text = re.sub(r"[\s,;.]+$", "", text)
    return text.strip()


def sort_key(text: str):
    return (text.casefold().replace("ґ", "г").replace("’", "'"), text)


# --------------------------------------------------------------------------- #
#  геометрія сторінки
# --------------------------------------------------------------------------- #
def horizontal_rules(page):
    """Повертає список горизонтальних ліній таблиці: (y, x0, x1)."""
    rules = []
    for d in page.get_drawings():
        w = d.get("width") or 0
        for it in d["items"]:
            if it[0] == "l":
                p1, p2 = it[1], it[2]
                if abs(p1.y - p2.y) < 0.4 and abs(p1.x - p2.x) > 100 and w < 0.5:
                    rules.append((round(p1.y, 1), round(min(p1.x, p2.x), 1), round(max(p1.x, p2.x), 1)))
    uniq = []
    for r in sorted(rules):
        if not uniq or abs(uniq[-1][0] - r[0]) > 0.3:
            uniq.append(r)
    return uniq


def page_spans(page):
    spans = []
    for block in page.get_text("dict")["blocks"]:
        if block["type"]:
            continue
        for line in block["lines"]:
            for s in line["spans"]:
                if not s["text"].strip():
                    continue
                x0, y0, x1, y1 = s["bbox"]
                spans.append({
                    "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "yc": (y0 + y1) / 2,
                    "font": s["font"], "text": s["text"],
                })
    return spans


# --------------------------------------------------------------------------- #
#  основне перетворення
# --------------------------------------------------------------------------- #
def extract(pdf_path: str) -> dict:
    doc = pymupdf.open(pdf_path)
    all_rows = []

    for pi, page in enumerate(doc):
        rules = horizontal_rules(page)
        ys = [r[0] for r in rules]
        full = {r[0] for r in rules if r[1] < 20}  # лінія від лівого краю = межа черги/часу
        start = 0
        if pi == 0:
            while ys[start] < 56:  # пропускаємо шапку таблиці
                start += 1
        rows = []
        for i in range(start, len(ys) - 1):
            top, bottom = ys[i], ys[i + 1]
            rows.append({
                "top": top, "bottom": bottom, "page": pi + 1,
                "sub": None, "qlabel": None, "times": [], "addr": [],
                "full_after": ys[i + 1] in full,
            })
        if not rows:
            continue

        for s in page_spans(page):
            yc = s["yc"]
            if yc <= rows[0]["top"] - 0.5 or yc >= rows[-1]["bottom"] + 0.5:
                continue
            row = next((r for r in rows if r["top"] - 0.5 <= yc <= r["bottom"] + 0.5), None)
            if row is None:
                continue
            t = s["text"].strip()
            if s["x0"] < 60:                      # колонка часу
                if re.fullmatch(r"\d\d:\d\d-\d\d:\d\d", t):
                    row["times"].append(t)
            elif s["x0"] < 73:                    # колонка номера черги
                if re.fullmatch(r"\d+", t):
                    row["qlabel"] = t
            elif s["x0"] < 90:                    # колонка підчерги
                if re.fullmatch(r"\d+\.\d+", t):
                    row["sub"] = t
            else:                                 # колонка адрес
                row["addr"].append(s)
        all_rows.extend(rows)

    # ---- логічні черги: новий запис починається після лінії на всю ширину ----
    groups, cur = [], None
    for r in all_rows:
        if cur is None:
            cur = {"rows": [], "times": []}
            groups.append(cur)
        cur["rows"].append(r)
        cur["times"].extend(r["times"])
        if r["full_after"]:
            cur = None

    queues = []
    for g in groups:
        rows = [r for r in g["rows"] if r["sub"]]
        if not rows:
            continue
        times = g["times"]
        if not times:
            raise ValueError(f"Не знайдено часу для підчерг {[r['sub'] for r in rows]}")
        qn = int(rows[0]["sub"].split(".")[0])
        subs = []
        for r in rows:
            # збираємо рядки тексту в клітинці адрес
            lines = []
            for s in sorted(r["addr"], key=lambda s: (round(s["y0"], 1), s["x0"])):
                if lines and abs(lines[-1]["y0"] - s["y0"]) < 1.0:
                    lines[-1]["spans"].append(s)
                else:
                    lines.append({"y0": s["y0"], "spans": [s]})
            cell_groups, curg = [], None
            for ln in lines:
                for s in sorted(ln["spans"], key=lambda s: s["x0"]):
                    if "Bold" in s["font"]:
                        # жирний фрагмент у колонці адрес — назва населеного пункту/району
                        curg = {"d": clean_heading(s["text"]), "raw": ""}
                        cell_groups.append(curg)
                    else:
                        if curg is None:
                            curg = {"d": None, "raw": ""}
                            cell_groups.append(curg)
                        curg["raw"] += s["text"]
            out_groups = []
            for cg in cell_groups:
                items = [clean_entry(x) for x in clean_space(cg["raw"]).split(";")]
                items = sorted([x for x in items if x], key=sort_key)
                if items:  # поодинокі жирні «хвости» без адрес (с.Зеленівка) пропускаємо
                    out_groups.append({"d": cg["d"], "s": items})
            subs.append({"id": r["sub"], "groups": out_groups})
        subs.sort(key=lambda s: [int(x) for x in s["id"].split(".")])
        queues.append({"n": qn, "times": times, "subs": subs})

    queues.sort(key=lambda q: q["n"])
    return {
        "title": "Графік екстрених відключень електричних мереж Херсонського енерговузла",
        "source": os.path.basename(pdf_path),
        "pages": len(doc),
        "queues": queues,
    }


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("Використання: python tools/extract_pdf.py <pdf> <out.json>")
    data = extract(sys.argv[1])
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    total = sum(len(g["s"]) for q in data["queues"] for s in q["subs"] for g in s["groups"])
    print(f"OK: {len(data['queues'])} черг, "
          f"{sum(len(q['subs']) for q in data['queues'])} підчерг, {total} адрес -> {sys.argv[2]}")
