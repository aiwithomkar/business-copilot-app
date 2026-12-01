"""Check Telegram credentials or discover private chat IDs without sending messages."""

import argparse
import asyncio
import re
import sys

import httpx
from pydantic import ValidationError

from operator_os.config import Settings
from operator_os.telegram_client import TelegramClient, TelegramError


def _username(value: object) -> str:
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}", value):
        return f" @{value}"
    return ""


async def check(
    settings: Settings, http: httpx.AsyncClient, *, discover_chat: bool = False
) -> None:
    if discover_chat and settings.telegram_enabled:
        raise TelegramError(
            "Stop the server and set TELEGRAM_ENABLED=false before discovering chats.", 409
        )
    # The placeholder is used only by read methods; this module never sends.
    telegram = TelegramClient(http, settings.telegram_bot_token, settings.telegram_chat_id or "1")
    bot = await telegram.get_me()
    webhook = await telegram.get_webhook_info()
    print(f"Telegram bot credentials verified.{_username(bot.get('username'))}")
    if webhook["url"]:
        raise TelegramError(
            "An existing webhook is configured. Use a dedicated bot or remove that webhook "
            "in its current integration before enabling polling. No webhook was changed.",
            409,
        )
    print("Webhook: none; polling is available.")
    if discover_chat:
        updates = await telegram.get_updates(offset=None, timeout=0)
        chats: dict[int, str] = {}
        for update in updates:
            message = update.get("message")
            chat = message.get("chat") if isinstance(message, dict) else None
            if (
                isinstance(chat, dict)
                and chat.get("type") == "private"
                and type(chat.get("id")) is int
                and 0 < chat["id"] < 2**52
            ):
                chats[chat["id"]] = _username(chat.get("username"))
        if chats:
            print("Private chat IDs in pending updates (copy your own ID to TELEGRAM_CHAT_ID):")
            for chat_id, username in sorted(chats.items()):
                print(f"{chat_id}{username}")
        else:
            print(
                "No private chats found. Open this bot, send /start, then run --discover-chat again."
            )
        print("Pending updates were not acknowledged.")
    else:
        print(
            "Owner chat: configured."
            if settings.telegram_chat_id
            else "Owner chat: missing. Send /start to the bot, then run --discover-chat."
        )
        print(
            f"Telegram delivery in .env: {'enabled' if settings.telegram_enabled else 'disabled'}."
        )
    print("No messages sent; .env unchanged.")


async def _run(settings: Settings, discover_chat: bool) -> None:
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as http:
        await check(settings, http, discover_chat=discover_chat)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check Telegram bot credentials/webhook status without sending messages."
    )
    parser.add_argument(
        "--discover-chat",
        action="store_true",
        help="Read pending private chat IDs without acknowledging updates; delivery must be disabled.",
    )
    args = parser.parse_args(argv)
    try:
        settings = Settings(_env_file=".env")
        asyncio.run(_run(settings, args.discover_chat))
    except ValidationError:
        # Pydantic's normal validation report includes input values, potentially
        # containing customer phone numbers or credentials from the environment.
        print(
            "Invalid .env configuration. Check Telegram and other setting formats.", file=sys.stderr
        )
        return 1
    except TelegramError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
