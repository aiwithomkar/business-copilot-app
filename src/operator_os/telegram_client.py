"""Small, non-retrying client for https://core.telegram.org/bots/api.

Each instance can send only to its configured private chat. Authorization of
incoming commands and customer consent belong to the calling service.
"""

import re
from typing import Any

import httpx

from operator_os.errors import ProviderError


class TelegramError(ProviderError):
    def __init__(
        self,
        message: str,
        status_code: int = 502,
        ambiguous: bool = False,
        retry_after: int | None = None,
    ):
        super().__init__(message, status_code=status_code, ambiguous=ambiguous)
        self.retry_after = retry_after


class _RedactedURL(httpx.URL):
    """Keep the wire path intact while hiding credentials in HTTPX logs/repr."""

    def __str__(self) -> str:
        return re.sub(r"/bot[^/]+/", "/bot[REDACTED]/", super().__str__())

    def __repr__(self) -> str:
        return f"URL({str(self)!r})"


def _integer(value: Any, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def _text(value: str, maximum: int, *, empty: bool = False) -> None:
    try:
        valid = isinstance(value, str) and (empty or bool(value.strip()))
        valid = valid and len(value.encode("utf-16-le")) // 2 <= maximum
    except UnicodeError:
        valid = False
    if not valid:
        raise TelegramError("Telegram text is empty, invalid, or too long.", status_code=422)


class TelegramClient:
    def __init__(self, client: httpx.AsyncClient, token: str, chat_id: str):
        if not isinstance(token, str) or not re.fullmatch(r"[1-9][0-9]*:[A-Za-z0-9_-]+", token):
            raise TelegramError("Configure a valid Telegram bot token.", status_code=503)
        if (
            not isinstance(chat_id, str)
            or not re.fullmatch(r"[1-9][0-9]{0,15}", chat_id)
            or int(chat_id) >= 2**52
        ):
            raise TelegramError("Configure a positive private Telegram chat ID.", status_code=503)
        self._client = client
        self._token = token
        self._chat_id = int(chat_id)

    async def send_message(self, text: str, reply_markup: dict | None = None) -> int:
        _text(text, 4000)
        if reply_markup is not None and not isinstance(reply_markup, dict):
            raise TelegramError("Telegram reply markup must be an object.", status_code=422)
        body: dict[str, Any] = {
            "chat_id": self._chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        result = await self._request("sendMessage", sending=True, json=body)
        return self._sent_message_id(result)

    async def send_document(self, content: bytes, filename: str, caption: str = "") -> int:
        _text(caption, 1024, empty=True)
        if not isinstance(content, bytes) or not 0 < len(content) <= 50_000_000:
            raise TelegramError("Telegram documents must contain 1–50,000,000 bytes.", 422)
        if (
            not isinstance(filename, str)
            or not filename.strip()
            or len(filename) > 200
            or any(c in filename for c in "/\\\r\n\x00")
        ):
            raise TelegramError("Telegram document filename is invalid.", 422)
        result = await self._request(
            "sendDocument",
            sending=True,
            data={"chat_id": str(self._chat_id), "caption": caption},
            files={"document": (filename, content, "application/octet-stream")},
        )
        return self._sent_message_id(result)

    async def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        if not _integer(timeout) or timeout > 50 or (offset is not None and not _integer(offset)):
            raise TelegramError("Telegram polling offset or timeout is invalid.", 422)
        body: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message"], "limit": 100}
        if offset is not None:
            body["offset"] = offset
        result = await self._request("getUpdates", timeout=timeout + 10, json=body)
        if not isinstance(result, list) or any(
            not isinstance(update, dict) or not _integer(update.get("update_id"))
            for update in result
        ):
            raise TelegramError("Telegram returned invalid updates.")
        return result

    async def get_me(self) -> dict:
        result = await self._request("getMe", json={})
        if (
            not isinstance(result, dict)
            or not _integer(result.get("id"), 1)
            or result.get("is_bot") is not True
        ):
            raise TelegramError("Telegram returned an invalid bot identity.")
        return result

    async def get_webhook_info(self) -> dict:
        result = await self._request("getWebhookInfo", json={})
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("url"), str)
            or not _integer(result.get("pending_update_count"))
        ):
            raise TelegramError("Telegram returned invalid webhook information.")
        return result

    def _sent_message_id(self, result: Any) -> int:
        if isinstance(result, dict):
            chat = result.get("chat")
            if (
                _integer(result.get("message_id"), 1)
                and isinstance(chat, dict)
                and type(chat.get("id")) is int
                and chat["id"] == self._chat_id
                and chat.get("type") == "private"
            ):
                return result["message_id"]
        # Sending may have succeeded, so an invalid acknowledgement must never
        # be treated as permission to automatically send the message again.
        raise TelegramError("Telegram delivery acknowledgement is invalid.", ambiguous=True)

    async def _request(
        self, method: str, *, sending: bool = False, timeout: int = 30, **kwargs: Any
    ) -> Any:
        try:
            request = self._client.build_request(
                "POST",
                f"https://api.telegram.org/bot{self._token}/{method}",
                timeout=httpx.Timeout(timeout, connect=10),
                **kwargs,
            )
            # HTTPX normalizes URL subclasses during build_request; install the
            # redacted representation afterwards. Its raw_path still goes on wire.
            request.url = _RedactedURL(request.url)
        except (TypeError, ValueError, UnicodeError):
            raise TelegramError("Telegram request payload is invalid.", 422) from None
        try:
            response = await self._client.send(request, follow_redirects=False, auth=None)
        except (httpx.HTTPError, OSError):
            raise TelegramError(
                "Telegram request could not be completed.", ambiguous=sending
            ) from None

        try:
            body = response.json()
        except (ValueError, UnicodeError):
            body = None
        error_code = response.status_code
        if isinstance(body, dict) and body.get("ok") is False:
            if _integer(body.get("error_code"), 400) and response.is_success:
                error_code = body["error_code"]
        if error_code == 429:
            parameters = body.get("parameters") if isinstance(body, dict) else None
            retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
            if not _integer(retry_after):
                retry_after = None
            raise TelegramError("Telegram rate limit reached.", 429, retry_after=retry_after)
        if 400 <= error_code < 500:
            messages = {
                400: "Telegram rejected the request.",
                401: "Telegram rejected the bot credentials.",
                403: "Telegram denied access to this chat.",
                409: "Telegram polling conflicts with another consumer or webhook.",
            }
            raise TelegramError(
                messages.get(error_code, "Telegram rejected the request."), error_code
            )
        if not response.is_success or not isinstance(body, dict) or body.get("ok") is not True:
            raise TelegramError(
                "Telegram returned an invalid or unsuccessful response.", ambiguous=sending
            )
        return body.get("result")
