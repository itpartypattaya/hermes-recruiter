"""A fake Telegram Bot API for the confirmation channel: the methods it uses, with the semantics of the real one.

- `sendMessage` to a user who never pressed Start is refused with 403, like Telegram does.
- `getUpdates` returns every update not yet confirmed; an `offset` confirms (drops) the updates before it, so an
  update the reader did not confirm is delivered again on the next call — a replay, as on the real API. With
  nothing to return it "waits" its long-poll window: the shared fake clock moves on by `timeout` seconds.
- `callback_query` updates carry `from`, `message` (with `chat`, `message_id`, and the text and buttons the message
  shows at the moment of the press) and `data`, as in the API. `editMessageText` without `reply_markup` takes the
  buttons off, as in the API; a test calls it directly to play someone else who has the bot token.
- `fail[method]` — exceptions to raise on the next calls of that method (409, a network failure…), one per call.
- `on_send(message)` / `on_poll(bot)` — the test's hands: press buttons right after the message arrives, or when
  the reader finds nothing new.

Ids are synthetic: the owner is 700001, a stranger 600001, the bot 1000001 (see tests/fixtures/hh/README.md).
"""
from __future__ import annotations

import asyncio

from recruiter.mcp import telegram as tg

OWNER = 700001
STRANGER = 600001
BOT_ID = "1000001"
TOKEN = f"{BOT_ID}:AAtest-token-made-up-for-tests-only_0001"


class FakeBot:
    def __init__(self, now: list[float]):
        self.now = now                       # the clock shared with the service: [seconds]
        self.started = {OWNER}               # users who pressed Start in the bot
        self.messages: dict[int, dict] = {}  # message_id → {"chat_id", "text", "reply_markup"}
        self.updates: list[dict] = []        # not confirmed yet
        self.calls: list[tuple[str, dict]] = []
        self.toasts: list[str] = []          # texts of answerCallbackQuery
        self.edits: list[tuple[int, str]] = []
        self.fail: dict[str, list[Exception]] = {}
        self.on_send = None
        self.on_poll = None
        self._next_update = 501
        self._next_message = 41

    async def call(self, method: str, params: dict, timeout: float = 0):
        await asyncio.sleep(0)                   # a real call waits for the network: other tasks run meanwhile
        self.calls.append((method, dict(params)))
        if self.fail.get(method):
            raise self.fail[method].pop(0)
        return getattr(self, method)(**params)

    # ── Bot API methods ───────────────────────────────────────────────────────

    def sendMessage(self, chat_id, text, reply_markup=None, **_):
        if chat_id not in self.started:
            raise tg.TelegramError(403, "Forbidden: bot can't initiate conversation with a user")
        message_id = self._next_message
        self._next_message += 1
        self.messages[message_id] = {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
        message = {"message_id": message_id, "date": int(self.now[0]), "text": text,
                   "chat": {"id": chat_id, "type": "private", "first_name": "Owner"}}
        if self.on_send:
            self.on_send(message)
        return message

    def getUpdates(self, offset=None, timeout=0, **_):
        if offset is not None:
            self.updates = [u for u in self.updates if u["update_id"] >= offset]
        if not self.updates and self.on_poll:
            self.on_poll(self)
        if not self.updates:
            self.now[0] += timeout           # a long poll that got nothing
            return []
        return [dict(u) for u in self.updates]

    def answerCallbackQuery(self, callback_query_id, text=None, **_):
        self.toasts.append(text)
        return True

    def editMessageText(self, chat_id, message_id, text, reply_markup=None, **_):
        self.edits.append((message_id, text))
        self.messages[message_id] = {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
        return True

    # ── the test's hands ──────────────────────────────────────────────────────

    def last_message_id(self) -> int:
        return max(self.messages)

    def button(self, message_id: int, verdict: str) -> str:
        markup = self.messages[message_id]["reply_markup"] or {}
        for row in markup.get("inline_keyboard", []):
            for b in row:
                if b["callback_data"].endswith(f":{verdict}"):
                    return b["callback_data"]
        raise AssertionError(f"message {message_id} has no {verdict!r} button")

    def press(self, message_id: int | None = None, verdict: str = "y", *, data: str | None = None,
              from_id: int = OWNER, chat_id: int = OWNER, chat_type: str = "private") -> dict:
        """Queue a callback_query as Telegram delivers it when someone presses a button."""
        message_id = self.last_message_id() if message_id is None else message_id
        shown = self.messages.get(message_id, {})
        message = {"message_id": message_id, "date": int(self.now[0]), "chat": {"id": chat_id, "type": chat_type},
                   "text": shown.get("text")}
        if shown.get("reply_markup"):
            message["reply_markup"] = shown["reply_markup"]
        update = {"update_id": self._next_update, "callback_query": {
            "id": f"cq{self._next_update}", "chat_instance": "ci-1",
            "from": {"id": from_id, "is_bot": False, "first_name": "X"},
            "message": message,
            "data": data if data is not None else self.button(message_id, verdict)}}
        self._next_update += 1
        self.updates.append(update)
        return update

    def method_calls(self, method: str) -> list[dict]:
        return [p for m, p in self.calls if m == method]
