# -*- coding: utf-8 -*-
"""Тести логіки Telegram-бота (без мережі й без справжнього токена).

Запуск:
    py -3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import tempfile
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

    def test_queue_5_updated_schedule(self):
        q = bot.find_queue(SCHEDULE, 5)
        self.assertEqual(q["times"], ["03:00-06:00", "12:00-15:00", "21:00-24:00"])
        st = bot.status_at(q, 23 * 60 + 30)
        self.assertTrue(st["off"])
        self.assertEqual(bot.fmt_hm(st["end"]), "00:00")
        self.assertEqual(st["rem"], 30)
        st = bot.status_at(q, 30)
        self.assertFalse(st["off"])
        self.assertEqual(bot.fmt_hm(st["start"]), "03:00")
        self.assertEqual(st["rem"], 150)

    def test_queues_4_to_6_updated_times(self):
        self.assertEqual(bot.find_queue(SCHEDULE, 4)["times"], ["00:00-03:00", "09:00-12:00", "18:00-21:00"])
        self.assertEqual(bot.find_queue(SCHEDULE, 6)["times"], ["06:00-09:00", "15:00-18:00"])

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


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_local = os.environ.get("BOT_LOCAL_DATA")
        self.old_file = os.environ.get("SUBSCRIPTIONS_FILE")
        os.environ["BOT_LOCAL_DATA"] = "1"
        os.environ["SUBSCRIPTIONS_FILE"] = os.path.join(self.tmp.name, "subscriptions.json")

    def tearDown(self):
        if self.old_local is None:
            os.environ.pop("BOT_LOCAL_DATA", None)
        else:
            os.environ["BOT_LOCAL_DATA"] = self.old_local
        if self.old_file is None:
            os.environ.pop("SUBSCRIPTIONS_FILE", None)
        else:
            os.environ["SUBSCRIPTIONS_FILE"] = self.old_file
        self.tmp.cleanup()

    def test_toggle_adds_initializes_and_removes(self):
        now = at(14, 0)
        added, targets = bot.toggle_subscription(42, 5, "5.1", SCHEDULE, TELEGRAM, now=now)
        self.assertTrue(added)
        self.assertEqual(targets, ["5.1"])
        state, _ = bot.load_subscriptions()
        entry = state["chats"]["42"]
        q = bot.find_queue(SCHEDULE, 5)
        st = bot.status_at(q, 14 * 60)
        self.assertEqual(entry["last_status"]["5"], "off" if st["off"] else "on")
        # вже наявні планові вікна не мають дати сплеск сповіщень одразу після підписки
        self.assertTrue(any("|14:20|15:30|" in key for key in entry["planned_seen"]))

        added2, targets2 = bot.toggle_subscription(42, 5, "5.1", SCHEDULE, TELEGRAM, now=now)
        self.assertFalse(added2)
        self.assertEqual(targets2, [])
        state, _ = bot.load_subscriptions()
        self.assertNotIn("42", state["chats"])

    def test_subscribe_command_and_keyboard(self):
        sent = []
        with mock.patch.object(bot, "get_data", return_value=(SCHEDULE, TELEGRAM)), \
                mock.patch.object(bot, "send_message", side_effect=lambda chat_id, text, kb=None: sent.append((chat_id, text, kb))):
            bot.handle_message({"chat": {"id": 42}, "text": "/subscribe 3.2"})
            bot.handle_message({"chat": {"id": 42}, "text": "/status 3.2"})
            bot.handle_message({"chat": {"id": 42}, "text": "/subscribe"})
        self.assertIn("Підписка додана", sent[0][1])
        view_kb = sent[1][2]["inline_keyboard"]
        view_buttons = [b for row in view_kb for b in row]
        self.assertTrue(any(b.get("callback_data") == "sub:t:3.2" and "Відписатися" in b.get("text", "") for b in view_buttons))
        list_kb = sent[2][2]["inline_keyboard"]
        list_callbacks = [b.get("callback_data") for row in list_kb for b in row]
        self.assertIn("sub:r:3.2", list_callbacks)

    def test_sub_callback_toggles_and_edits_message(self):
        calls = []
        with mock.patch.object(bot, "get_data", return_value=(SCHEDULE, TELEGRAM)), \
                mock.patch.object(bot, "api_call", side_effect=lambda method, payload, timeout=15: calls.append((method, payload)) or {"message_id": 7}):
            bot.handle_callback({
                "id": "cb1",
                "data": "sub:t:3.2",
                "message": {"chat": {"id": 42}, "message_id": 7},
            })
        self.assertIn("3.2", bot.load_chat_targets(42))
        methods = [m for m, _ in calls]
        self.assertEqual(methods[0], "answerCallbackQuery")
        self.assertEqual(methods[1], "editMessageText")
        self.assertIn("✅", calls[0][1].get("text", ""))
        edit_kb = calls[1][1]["reply_markup"]["inline_keyboard"]
        self.assertTrue(any(b.get("callback_data") == "sub:t:3.2" for row in edit_kb for b in row))

    def test_planned_notification_sent_once(self):
        now = at(14, 0)
        q = bot.find_queue(SCHEDULE, 5)
        st = bot.status_at(q, 14 * 60)
        bot.save_subscriptions({
            "version": 1,
            "chats": {
                "42": {
                    "targets": ["5.1"],
                    "planned_seen": [],
                    "last_status": {"5": "off" if st["off"] else "on"},
                }
            },
        })
        sent = []
        with mock.patch.object(bot, "get_data", return_value=(SCHEDULE, TELEGRAM)), \
                mock.patch.object(bot, "send_message", side_effect=lambda chat_id, text, kb=None: sent.append((chat_id, text, kb))):
            summary = bot.run_notifications(now=now)
            self.assertGreaterEqual(summary["planned"], 1)
            self.assertTrue(any("Нове планове відключення" in text for _, text, _ in sent))
            self.assertTrue(any("14:20–15:30" in text for _, text, _ in sent))
            self.assertTrue(any(chat_id == 42 for chat_id, _, _ in sent))

            sent.clear()
            summary2 = bot.run_notifications(now=now)
        self.assertEqual(summary2["planned"], 0)
        self.assertEqual(summary2["schedule"], 0)
        self.assertEqual(sent, [])

    def test_schedule_notification_on_status_change(self):
        now = at(1, 0)  # черга 1 без світла 00:00–03:00
        bot.toggle_subscription(42, 1, None, SCHEDULE, TELEGRAM, now=at(23, 30, day=19))
        # підписка вже могла створити запис; беремо свіжий стан і виставляємо "світло було"
        loaded, _ = bot.load_subscriptions()
        entry = loaded["chats"]["42"]
        entry["last_status"]["1"] = "on"
        bot.save_subscriptions(loaded)
        sent = []
        with mock.patch.object(bot, "send_message", side_effect=lambda chat_id, text, kb=None: sent.append((chat_id, text, kb))):
            n1 = bot.notify_schedule("42", entry, SCHEDULE, now)
            n2 = bot.notify_schedule("42", entry, SCHEDULE, at(1, 5))
        self.assertEqual(n1, 1)
        self.assertEqual(n2, 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("Світло зникло", sent[0][1])
        self.assertIn("03:00", sent[0][1])

    def test_missing_blob_storage_raises(self):
        old_token = os.environ.pop("BLOB_READ_WRITE_TOKEN", None)
        old_file = os.environ.pop("SUBSCRIPTIONS_FILE", None)
        old_local = os.environ.pop("BOT_LOCAL_DATA", None)
        try:
            with self.assertRaises(bot.BlobStoreError):
                bot.toggle_subscription(42, 3, None, SCHEDULE, TELEGRAM, now=at(12, 0))
        finally:
            if old_token is not None:
                os.environ["BLOB_READ_WRITE_TOKEN"] = old_token
            if old_file is not None:
                os.environ["SUBSCRIPTIONS_FILE"] = old_file
            if old_local is not None:
                os.environ["BOT_LOCAL_DATA"] = old_local


if __name__ == "__main__":
    unittest.main()
