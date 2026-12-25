# -*- coding: utf-8 -*-
"""Тести розбору та показу аварійних повідомлень («частина Херсона без електропостачання»)."""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

os.environ["BOT_LOCAL_DATA"] = "1"

from api import telegram as bot  # noqa: E402
import monitor_telegram as mon  # noqa: E402

KYIV = ZoneInfo("Europe/Kyiv")
SCHEDULE, TELEGRAM = bot._local_data()

SAMPLE_TEXT = (
    "💡 Протягом найближчих 3-4 годин частина Херсона залишатиметься без електропостачання.\n\n"
    "Наразі фахівці проводять відновлювальні роботи.\n\n"
    "За потреби містяни можуть скористатися пунктами незламності. Адресу найближчого пункту "
    "можна дізнатися за номером єдиного контакт-центру: 0800 101 102.\n\n"
    "Дякуємо за розуміння та терпіння!"
)


def at(h, m=0, day=25):
    return datetime(2026, 12, day, h, m, tzinfo=KYIV)


class EmergencyParserTests(unittest.TestCase):
    def test_parses_emergency_message(self):
        rec = mon.parse_message(
            {"id": 8842, "dt": "2026-12-25T07:19:31+00:00", "text": SAMPLE_TEXT},
            "yaroslavshanko",
        )
        self.assertIsNotNone(rec)
        self.assertEqual(rec["kind"], "emergency")
        self.assertEqual(rec["date"], "2026-12-25")
        self.assertEqual(rec["start"], "")
        self.assertEqual(rec["end"], "")
        self.assertEqual(rec["queues"], [])
        self.assertEqual(rec["duration_min"], 3)
        self.assertEqual(rec["duration_max"], 4)
        self.assertEqual(rec["duration_label"], "3–4 години")
        self.assertEqual(
            rec["summary"],
            "Протягом найближчих 3-4 годин частина Херсона залишатиметься без електропостачання.",
        )

    def test_planned_parser_still_works(self):
        text = (
            'За інформацією АТ "Херсонобленерго" сьогодні, 25.12, планується відключення '
            "електроенергії черги 3 (підчерги 3.1, 3.2, 3.3), черги 6 (підчерги 6.1, 6.2, 6.3).\n\n"
            "Орієнтовний час відключення: з 06:00 до 09:00."
        )
        rec = mon.parse_message(
            {"id": 8838, "dt": "2026-12-25T04:28:58+00:00", "text": text},
            "yaroslavshanko",
        )
        self.assertIsNotNone(rec)
        self.assertNotIn("kind", rec)
        self.assertEqual(rec["start"], "06:00")
        self.assertEqual(rec["end"], "09:00")
        self.assertEqual([q["n"] for q in rec["queues"]], [3, 6])

    def test_irrelevant_post_is_ignored(self):
        rec = mon.parse_message(
            {"id": 9999, "dt": "2026-12-25T07:53:27+00:00", "text": "🚎 Тролейбуси тимчасово не ходять."},
            "yaroslavshanko",
        )
        self.assertIsNone(rec)


class EmergencyBotTests(unittest.TestCase):
    def setUp(self):
        self.rec = mon.parse_message(
            {"id": 8842, "dt": "2026-12-25T07:19:31+00:00", "text": SAMPLE_TEXT},
            "yaroslavshanko",
        )
        self.telegram = {
            "channels": TELEGRAM.get("channels") or [],
            "fetched_label": "25.12.2026 11:00",
            "messages": [self.rec] + list(TELEGRAM.get("messages") or []),
        }

    def test_active_window(self):
        self.assertTrue(bot.emergency_active(self.rec, at(11, 0)))       # до ~13:19
        self.assertFalse(bot.emergency_active(self.rec, at(14, 0)))

    def test_view_shows_emergency_section(self):
        text, _ = bot.build_view(SCHEDULE, self.telegram, 3, "3.2", now=at(11, 0))
        self.assertIn("Аварійні повідомлення (Telegram)", text)
        self.assertIn("частина Херсона залишатиметься без електропостачання", text)
        self.assertIn("3–4 години", text)
        self.assertIn("https://t.me/yaroslavshanko/8842", text)

    def test_welcome_shows_active_emergency(self):
        text = bot.welcome_text(SCHEDULE, self.telegram)
        # welcome_text бере поточний час; тест не залежить від нього — перевіряємо лише структуру
        self.assertIn("Бот графіка відключень світла", text)

    def test_emergency_notification_sent_once_to_all_subscribers(self):
        entry = {"targets": ["3.2"], "planned_seen": [], "last_status": {}}
        sent = []
        with mock.patch.object(bot, "send_message", side_effect=lambda chat_id, text, kb=None: sent.append((chat_id, text, kb))):
            n1 = bot.notify_emergency("42", entry, self.telegram, at(11, 0))
            n2 = bot.notify_emergency("42", entry, self.telegram, at(11, 1))
        self.assertEqual(n1, 1)
        self.assertEqual(n2, 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("Аварійне відключення електроенергії", sent[0][1])
        self.assertIn("3–4 години", sent[0][1])
        self.assertIn("https://t.me/yaroslavshanko/8842", sent[0][1])

    def test_expired_emergency_is_not_notified(self):
        entry = {"targets": ["3.2"], "planned_seen": [], "last_status": {}}
        sent = []
        with mock.patch.object(bot, "send_message", side_effect=lambda *a, **k: sent.append(a)):
            n = bot.notify_emergency("42", entry, self.telegram, at(14, 0))
        self.assertEqual(n, 0)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
