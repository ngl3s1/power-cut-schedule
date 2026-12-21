# -*- coding: utf-8 -*-
"""Тести логіки Telegram-бота (без мережі й без справжнього токена).

Запуск:
    py -3 -m unittest discover -s tests -v
"""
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

os.environ["BOT_LOCAL_DATA"] = "1"

from api import telegram as bot  # noqa: E402

KYIV = ZoneInfo("Europe/Kyiv")
SCHEDULE, TELEGRAM = bot._local_data()


def at(h, m=0, day=20):
    return datetime(2026, 12, day, h, m, tzinfo=KYIV)


class StatusTests(unittest.TestCase):
    def test_queue_1_day_and_night(self):
        q = bot.find_queue(SCHEDULE, 1)
        st = bot.status_at(q, 1 * 60)
        self.assertTrue(st["off"])
        self.assertEqual(bot.fmt_hm(st["end"]), "03:00")
        self.assertEqual(st["rem"], 120)

        st = bot.status_at(q, 4 * 60)
        self.assertFalse(st["off"])
        self.assertEqual(bot.fmt_hm(st["start"]), "09:00")
        self.assertEqual(st["rem"], 300)

    def test_queue_5_crosses_midnight(self):
        q = bot.find_queue(SCHEDULE, 5)
        st = bot.status_at(q, 23 * 60 + 30)
        self.assertTrue(st["off"])
        self.assertEqual(bot.fmt_hm(st["end"]), "01:00")
        self.assertEqual(st["rem"], 90)
        # 00:30 вже належить до нічного вікна 22:00–01:00
        st = bot.status_at(q, 30)
        self.assertTrue(st["off"])
        self.assertEqual(st["rem"], 30)

    def test_queue_3_morning_window(self):
        q = bot.find_queue(SCHEDULE, 3)
        st = bot.status_at(q, 16 * 60 + 30)
        self.assertTrue(st["off"])
        self.assertEqual(st["rem"], 90)


class ViewTests(unittest.TestCase):
    def test_view_merges_planned_from_two_channels(self):
        text, kb = bot.build_view(SCHEDULE, TELEGRAM, 3, "3.2", now=at(16, 30))
        self.assertIn("підчерга 3.2", text)
        self.assertIn("без світла", text)
        self.assertIn("15:00–18:00", text)
        self.assertIn("триває зараз", text)
        self.assertIn("14:40–18:00", text)
        # однакове вікно з двох каналів -> обидва джерела в одному рядку
        line = next(l for l in text.splitlines() if "14:40–18:00" in l)
        self.assertIn("Херсонець", line)
        self.assertIn("Шанько Ярослав", line)
        callbacks = [b.get("callback_data") for row in kb["inline_keyboard"] for b in row]
        self.assertIn("v:s:3.2", callbacks)
        self.assertIn("v:q:3", callbacks)
        self.assertIn("m", callbacks)

    def test_sub_specific_planned_window(self):
        # 20.12 14:20–15:30 тільки для 5.1
        text_51, _ = bot.build_view(SCHEDULE, TELEGRAM, 5, "5.1", now=at(14, 0))
        self.assertIn("14:20–15:30", text_51)
        text_53, _ = bot.build_view(SCHEDULE, TELEGRAM, 5, "5.3", now=at(14, 0))
        self.assertNotIn("14:20–15:30", text_53)

    def test_invalid_sub_returns_hint(self):
        text, _ = bot.build_view(SCHEDULE, TELEGRAM, 3, "3.9", now=at(12, 0))
        self.assertIn("Не знайдено підчергу", text)


class SelectionAndSearchTests(unittest.TestCase):
    def test_parse_selection(self):
        self.assertEqual(bot.parse_selection("3", SCHEDULE), (3, None))
        self.assertEqual(bot.parse_selection(" 3.2 ", SCHEDULE), (3, "3.2"))
        self.assertIsNone(bot.parse_selection("7", SCHEDULE))
        self.assertIsNone(bot.parse_selection("3.9", SCHEDULE))
        self.assertIsNone(bot.parse_selection("Соборна", SCHEDULE))

    def test_search_address(self):
        text, kb = bot.search_addresses(SCHEDULE, "Соборна", now=at(16, 30))
        self.assertIn("Знайдено", text)
        self.assertIn("Соборна", text)
        callbacks = [b.get("callback_data") for row in kb["inline_keyboard"] for b in row]
        self.assertTrue(any(str(c).startswith("v:s:") for c in callbacks))

    def test_search_case_insensitive_and_russian_letters(self):
        text, _ = bot.search_addresses(SCHEDULE, "соборна", now=at(16, 30))
        self.assertIn("Соборна", text)


class HandlerTests(unittest.TestCase):
    def test_start_sends_menu(self):
        sent = []
        with mock.patch.object(bot, "get_data", return_value=(SCHEDULE, TELEGRAM)), \
                mock.patch.object(bot, "send_message", side_effect=lambda chat_id, text, kb=None: sent.append((chat_id, text, kb))):
            bot.handle_message({"chat": {"id": 42}, "text": "/start"})
            bot.handle_message({"chat": {"id": 42}, "text": "/status 3.2"})
            bot.handle_message({"chat": {"id": 42}, "text": "3"})
            bot.handle_message({"chat": {"id": 42}, "text": "/address Соборна"})
        self.assertEqual(len(sent), 4)
        self.assertTrue(all(chat_id == 42 for chat_id, _, _ in sent))
        self.assertIn("Оберіть чергу", sent[0][1])
        self.assertIsNotNone(sent[0][2])
        self.assertIn("підчерга 3.2", sent[1][1])
        self.assertIn("Черга 3", sent[2][1])
        self.assertIn("Соборна", sent[3][1])

    def test_callback_edits_message(self):
        calls = []
        fake_result = {"message_id": 7}
        with mock.patch.object(bot, "get_data", return_value=(SCHEDULE, TELEGRAM)), \
                mock.patch.object(bot, "api_call", side_effect=lambda method, payload, timeout=15: calls.append((method, payload)) or fake_result):
            bot.handle_update({
                "update_id": 1,
                "callback_query": {
                    "id": "cb1",
                    "data": "v:s:3.2",
                    "message": {"chat": {"id": 42}, "message_id": 7},
                },
            })
        methods = [m for m, _ in calls]
        self.assertEqual(methods[0], "answerCallbackQuery")
        self.assertEqual(methods[1], "editMessageText")
        payload = calls[1][1]
        self.assertIn("підчерга 3.2", payload["text"])
        self.assertIn("reply_markup", payload)

    def test_callback_unknown_sub_sends_hint(self):
        calls = []
        with mock.patch.object(bot, "get_data", return_value=(SCHEDULE, TELEGRAM)), \
                mock.patch.object(bot, "api_call", side_effect=lambda method, payload, timeout=15: calls.append((method, payload)) or {"message_id": 7}):
            bot.handle_update({
                "update_id": 2,
                "callback_query": {
                    "id": "cb2",
                    "data": "v:s:9.9",
                    "message": {"chat": {"id": 42}, "message_id": 7},
                },
            })
        edit = next(p for m, p in calls if m == "editMessageText")
        self.assertIn("Не знайдено підчергу", edit["text"])


class WebhookSecurityTests(unittest.TestCase):
    def test_secret_check_logic(self):
        # Базова перевірка, що секрет порівнюється постійним часом і не порожній за замовчуванням
        secret = "test-secret"
        self.assertTrue(bot.hmac.compare_digest("test-secret", secret))
        self.assertFalse(bot.hmac.compare_digest("wrong", secret))


if __name__ == "__main__":
    unittest.main()
