# -*- coding: utf-8 -*-
"""CLI для Telegram-бота: long polling, встановлення webhook, команди меню.

Токен читається лише зі змінної оточення BOT_TOKEN (не з аргументів і не з файлів).

Приклади:
    py -3 -m bot.cli poll
    py -3 -m bot.cli init https://my-bot.vercel.app/api/telegram --secret <random>
    py -3 -m bot.cli set-commands
    py -3 -m bot.cli webhook-info
    py -3 -m bot.cli delete-webhook
"""
from __future__ import annotations

import argparse
import os
import sys
import time

from api.telegram import BOT_COMMANDS, TelegramError, api_call, handle_update


def _check_token() -> None:
    if not (os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN")):
        print("ПОМИЛКА: задайте змінну оточення BOT_TOKEN (токен нового бота з @BotFather).", file=sys.stderr)
        raise SystemExit(2)


def set_commands() -> None:
    api_call("setMyCommands", {"commands": BOT_COMMANDS})
    print("Меню команд оновлено:", ", ".join("/" + c["command"] for c in BOT_COMMANDS))


def cmd_poll(_args) -> None:
    _check_token()
    me = api_call("getMe", {})
    print(f"Бот @{me.get('username')} запущено в режимі long polling. Ctrl+C — зупинити.", flush=True)
    offset = None
    while True:
        params = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            params["offset"] = offset
        try:
            updates = api_call("getUpdates", params, timeout=40) or []
        except TelegramError as e:
            msg = str(e)
            if "409" in msg or "Conflict" in msg:
                print("ПОПЕРЕДЖЕННЯ: webhook уже встановлено. Спочатку виконайте delete-webhook.", file=sys.stderr, flush=True)
            else:
                print(f"getUpdates: {msg}", file=sys.stderr, flush=True)
            time.sleep(3)
            continue
        except KeyboardInterrupt:
            raise
        for update in updates:
            if isinstance(update, dict) and isinstance(update.get("update_id"), int):
                offset = update["update_id"] + 1
            try:
                handle_update(update)
            except Exception as e:  # noqa: BLE001
                print(f"Помилка обробки update: {e}", file=sys.stderr, flush=True)


def cmd_init(args) -> None:
    _check_token()
    me = api_call("getMe", {})
    url = args.url.strip()
    if not url.startswith("https://"):
        print("ПОМИЛКА: Telegram приймає webhook лише за HTTPS-адресою.", file=sys.stderr)
        raise SystemExit(2)
    secret = (args.secret or os.environ.get("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    payload = {"url": url, "allowed_updates": ["message", "callback_query"]}
    if secret:
        payload["secret_token"] = secret
    # drop_pending_updates, щоб не обробити старі повідомлення, які накопичилися до запуску
    payload["drop_pending_updates"] = bool(args.drop_pending)
    res = api_call("setWebhook", payload)
    print(f"Вебхук для @{me.get('username')} встановлено: {res}")
    set_commands()
    info = api_call("getWebhookInfo", {})
    print(f"Webhook URL: {info.get('url')}")
    if info.get("last_error_message"):
        print(f"Остання помилка Telegram: {info.get('last_error_message')}")
    if secret:
        print("Не забудьте додати такий самий TELEGRAM_WEBHOOK_SECRET у змінні оточення хостингу.")


def cmd_set_commands(_args) -> None:
    _check_token()
    set_commands()


def cmd_webhook_info(_args) -> None:
    _check_token()
    info = api_call("getWebhookInfo", {})
    for k in ("url", "pending_update_count", "last_error_date", "last_error_message", "max_connections"):
        if k in info:
            print(f"{k}: {info[k]}")


def cmd_delete_webhook(_args) -> None:
    _check_token()
    res = api_call("deleteWebhook", {"drop_pending_updates": True})
    print("Webhook видалено:", res)


def main() -> None:
    ap = argparse.ArgumentParser(description="CLI Telegram-бота графіка відключень")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_poll = sub.add_parser("poll", help="запустити бота через long polling (для локального ПК/VPS)")
    p_poll.set_defaults(func=cmd_poll)

    p_init = sub.add_parser("init", help="встановити webhook + меню команд")
    p_init.add_argument("url", help="HTTPS-адреса webhook, напр. https://project.vercel.app/api/telegram")
    p_init.add_argument("--secret", default="", help="секрет для заголовка X-Telegram-Bot-Api-Secret-Token")
    p_init.add_argument("--drop-pending", action="store_true", help="відкинути старі оновлення")
    p_init.set_defaults(func=cmd_init)

    p_cmds = sub.add_parser("set-commands", help="оновити меню команд у Telegram")
    p_cmds.set_defaults(func=cmd_set_commands)

    p_info = sub.add_parser("webhook-info", help="показати стан webhook")
    p_info.set_defaults(func=cmd_webhook_info)

    p_del = sub.add_parser("delete-webhook", help="видалити webhook (щоб користуватися long polling)")
    p_del.set_defaults(func=cmd_delete_webhook)

    args = ap.parse_args()
    try:
        args.func(args)
    except KeyboardInterrupt:
        print("\nЗупинено.")
    except TelegramError as e:
        print(f"ПОМИЛКА Telegram: {e}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
