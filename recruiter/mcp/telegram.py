"""Human approval of a write in MCP through the owner's own Telegram bot, for clients without trusted elicitation.

The server sends the preview of the stored draft to the owner's private chat with two buttons, ✅ and ❌, and
acts only on a `callback_query` that this very process fetched from Telegram (`getUpdates`). Nothing on disk says
"approved": the model can write files, it cannot press a button in the owner's Telegram account. A press counts
only when all of these hold:

- it comes from the owner (`from.id`) in the owner's private chat (`message.chat`), on the message this
  confirmation sent (`message_id`), and that message still shows exactly the text and the buttons it was sent
  with (whoever has the bot token can edit the bot's messages);
- its data carries the one-time id of this confirmation (random, never reused) and the start of the draft
  digest;
- it is the first answer to this confirmation, and it arrived before the draft expired.

A press from anyone else, an old button (a finished, cancelled or expired confirmation, a replayed update) and a
press after the deadline are answered with a toast and ignored. The owner's press on a message whose text or
buttons were changed, or that Telegram no longer shows in full, ends the attempt: the owner did not see the preview. ❌, the deadline and a cancelled tool call end
the attempt: nothing is sent, and the attempt does not move on to another channel.

One bot, one reader: Telegram answers a second concurrent `getUpdates` with 409. The process polls the bot only
while it waits for an answer, under an inter-process lock on the bot. The lock lives in one place per OS user,
`~/.recruiter/locks/telegram-bot-<id>.lock`, not in RECRUITER_HOME: two data folders (two hh accounts, two
clients) may share one bot, and a lock per folder would let both read it.
While the lock is held — another client, or another confirmation in this one, is waiting — a confirmation that
would need the bot is refused at once: such a client stays read-only until the bot is free. A 409 under the lock
means some other program reads this bot's updates; the attempt stops, and the bot should be one made for this.

Settings (RECRUITER_HOME/.env or the env block of the MCP server): RECRUITER_TELEGRAM_BOT_TOKEN (from @BotFather)
and RECRUITER_TELEGRAM_CHAT_ID (the owner's numeric Telegram id; in a private chat it is the chat id).
Imports only the standard library and aiohttp, like the core.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from recruiter.core.confirm import TTL_SECONDS, ConfirmError, Draft
from recruiter.core.home import ensure_dir
from recruiter.core.locking import FileLock, LockTimeout

TOKEN_SETTING = "RECRUITER_TELEGRAM_BOT_TOKEN"
CHAT_SETTING = "RECRUITER_TELEGRAM_CHAT_ID"
API_BASE = "https://api.telegram.org"
TOKEN_RE = re.compile(r"^(\d{1,20}):[A-Za-z0-9_-]{30,64}$")
POLL_S = 25                    # long-poll window of one getUpdates
HTTP_SLACK_S = 10              # the HTTP timeout of a getUpdates is its poll window plus this
CALL_TIMEOUT_S = 20            # every other Bot API call
BACKOFF_MAX_S = 10
TEXT_LIMIT = 4096              # Telegram's limit for a message, in UTF-16 code units
STATUS_ROOM = 120              # kept free for the status line added when the attempt ends
PREFIX = "rc"                  # callback data: rc:<confirmation id>:<digest[:16]>:y|n

APPROVED, DECLINED, EXPIRED = "y", "n", "expired"
STATUS = {
    APPROVED: "✅ Подтверждено — выполняю.",
    DECLINED: "❌ Отменено — ничего не отправлено.",
    EXPIRED: "⌛ Время вышло — ничего не отправлено.",
    "cancelled": "⏹ Запрос прервал ИИ-клиент — ничего не отправлено.",
    "failed": "⚠️ Подтверждение не прошло — ничего не отправлено.",
}
TOAST = {APPROVED: "Принято", DECLINED: "Отменено", "foreign": "Эта кнопка не для вас.",
         "stale": "Кнопка устарела — ничего не отправлено.", "late": "Время вышло — ничего не отправлено.",
         "changed": "Сообщение изменено после отправки — ничего не отправлено."}
CHANGED = ("Not sent: the confirmation message in Telegram was changed after the server sent it, or Telegram no "
           "longer shows it in full, so the human did not see the preview it was sent with. Someone else may have "
           "this bot's token: make a new bot token (@BotFather, /revoke), then confirm again.")


class TelegramError(Exception):
    """Telegram refused the call (bad token, unknown chat, the bot was never started…). description is Telegram's
    own short text, never the token."""

    def __init__(self, code: int, description: str):
        super().__init__(f"Telegram {code}: {description}")
        self.code = code
        self.description = description


class TemporaryError(TelegramError):
    """No answer, a network failure, 5xx, 429: the call may be repeated. retry_after — seconds Telegram asked for."""

    def __init__(self, code: int, description: str, retry_after: float = 0.0):
        super().__init__(code, description)
        self.retry_after = retry_after


class Conflict(TelegramError):
    """409: another program reads this bot's updates (or the bot has a webhook)."""


class BotAPI:
    """Bot API over HTTPS with aiohttp. The token is part of the URL; no error text carries the URL."""

    def __init__(self, token: str, base: str = API_BASE):
        self._url = f"{base}/bot{token}/"

    async def call(self, method: str, params: dict, timeout: float = CALL_TIMEOUT_S):
        import aiohttp
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session, \
                    session.post(self._url + method, json=params, allow_redirects=False) as resp:
                status, raw = resp.status, await resp.read()
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise TemporaryError(0, f"no answer ({type(exc).__name__})") from None
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict) or "ok" not in body:
            raise TemporaryError(status, "not a Bot API answer")
        if body["ok"] is True:
            return body.get("result")
        code = int(body.get("error_code") or status)
        description = str(body.get("description") or "")[:200]
        if code == 409:
            raise Conflict(code, description)
        if code == 429 or code >= 500:
            retry = (body.get("parameters") or {}).get("retry_after") or 0
            raise TemporaryError(code, description, float(retry))
        raise TelegramError(code, description)


class SettingsError(ValueError):
    """A half or wrong Telegram setup; the text is for `doctor` (Russian, like the rest of its output)."""


def lock_dir() -> Path:
    """Where the bot locks live: the same for every process of this OS user, whatever its RECRUITER_HOME."""
    return Path.home() / ".recruiter" / "locks"


def from_settings(settings: dict[str, str]) -> TelegramChannel | None:
    """The channel described by the settings; None when Telegram is not set up; SettingsError when half or badly."""
    token = settings.get(TOKEN_SETTING, "").strip()
    chat = settings.get(CHAT_SETTING, "").strip()
    if not token and not chat:
        return None
    match = TOKEN_RE.match(token)
    if not match:
        raise SettingsError(f"{TOKEN_SETTING} не задан или не похож на токен бота от @BotFather "
                            "(цифры, двоеточие, буквы)")
    if not re.fullmatch(r"\d{1,20}", chat) or int(chat) == 0:
        raise SettingsError(f"{CHAT_SETTING} — нужен ваш числовой id в Telegram (положительное число); "
                            "группы не подходят")
    bot_id = match.group(1)
    return TelegramChannel(BotAPI(token), int(chat), bot_id, lock_dir() / f"telegram-bot-{bot_id}.lock")


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


@dataclass
class Pending:
    """One confirmation waiting in the owner's chat: in this process's memory only."""
    cid: str
    tag: str
    message_id: int
    deadline: float
    text: str                  # what the owner must be looking at when they press: the text and the buttons
    markup: dict               # exactly as sent
    answered: bool = False


class TelegramChannel:
    def __init__(self, api, chat_id: int, bot_id: str, lock_path: Path, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, poll_s: int = POLL_S):
        self.api = api
        self.chat_id = chat_id
        self.bot_id = bot_id
        self.lock_path = Path(lock_path)
        self.clock = clock
        self.sleep = sleep
        self.poll_s = poll_s

    def approver(self, client: str = ""):
        """The service's `approve` for one tool call: asks the owner in Telegram, True only on their ✅."""
        async def approve(draft: Draft, preview: str) -> bool:
            return await self.approve(draft, preview, client)
        return approve

    async def approve(self, draft: Draft, preview: str, client: str = "") -> bool:
        ensure_dir(self.lock_path.parent)
        lock = FileLock(self.lock_path, timeout=0)
        try:
            lock.acquire()
        except LockTimeout:
            raise ConfirmError("no_channel", "Not sent: the Telegram bot is waiting for an answer to another "
                                             "confirmation (in this or another AI client). Answer or let it expire, "
                                             "then confirm again.") from None
        try:
            return await self._ask(draft, preview, client)
        finally:
            lock.release()

    async def _ask(self, draft: Draft, preview: str, client: str) -> bool:
        deadline = min(draft.expires_at, self.clock() + TTL_SECONDS)
        text = self._text(preview, client, deadline)
        if utf16_len(text) > TEXT_LIMIT - STATUS_ROOM:
            raise ConfirmError("no_channel", "Not sent: the text is too long for a Telegram message, and the human "
                                             "must see all of it. Shorten it or confirm in a client with elicitation.")
        cid, tag = secrets.token_urlsafe(12), draft.digest[:16]
        keyboard = {"inline_keyboard": [[
            {"text": "✅ Выполнить", "callback_data": f"{PREFIX}:{cid}:{tag}:{APPROVED}"},
            {"text": "❌ Отменить", "callback_data": f"{PREFIX}:{cid}:{tag}:{DECLINED}"}]]}
        try:
            sent = await self.api.call("sendMessage", {"chat_id": self.chat_id, "text": text,
                                                       "reply_markup": keyboard})
        except TelegramError as exc:
            raise ConfirmError("no_channel", f"Not sent: the confirmation could not be sent to Telegram "
                                             f"({why(exc)}).") from None
        pending = Pending(cid, tag, int(sent["message_id"]), deadline, text, keyboard)
        try:
            outcome = await self._wait(pending)
        except asyncio.CancelledError:
            self._close_soon(pending, text, "cancelled")
            raise
        except BaseException:
            self._close_soon(pending, text, "failed")
            raise
        self._close_soon(pending, text, outcome)
        return outcome == APPROVED

    def unfit(self, preview: str) -> str | None:
        """None when a confirmation with this preview fits one Telegram message whatever client asks for it;
        otherwise why not."""
        if utf16_len(self._text(preview, "x" * 60, self.clock())) <= TEXT_LIMIT - STATUS_ROOM:
            return None
        return ("Telegram shows one message of 4096 characters, and the confirmation with this preview would not fit "
                "in it.")

    def _text(self, preview: str, client: str, deadline: float) -> str:
        head = "hermes-recruiter просит подтвердить" + (f" (клиент {client})" if client else "") + ":"
        until = time.strftime("%H:%M", time.localtime(deadline))
        return f"{head}\n\n{preview}\n\n✅ — выполнить, ❌ — отменить. Кнопки действуют до {until}."

    async def _wait(self, pending: Pending) -> str:
        """APPROVED, DECLINED or EXPIRED. ConfirmError when Telegram cannot be read (409, a refused call) or the owner
        pressed a button on a message that was changed."""
        offset = None
        pause = 1.0
        while True:
            left = pending.deadline - self.clock()
            if left <= 0:
                return EXPIRED
            window = max(1, int(min(self.poll_s, left)))     # a press after the deadline is refused in _judge
            params = {"timeout": window} if offset is None else {"timeout": window, "offset": offset}
            try:
                updates = await self.api.call("getUpdates", params, timeout=window + HTTP_SLACK_S)
            except Conflict:
                raise ConfirmError("no_channel", "Not sent: another program reads this Telegram bot's updates "
                                                 "(Telegram answered 409). Use a bot made only for "
                                                 "hermes-recruiter.") from None
            except TemporaryError as exc:
                await self.sleep(min(max(exc.retry_after, pause), max(left, 0)))
                pause = min(pause * 2, BACKOFF_MAX_S)
                continue
            except TelegramError as exc:
                raise ConfirmError("no_channel", f"Not sent: Telegram refused to give the bot's updates "
                                                 f"({why(exc)}).") from None
            pause = 1.0
            outcome = None
            for update in updates or []:
                offset = max(offset or 0, int(update["update_id"]) + 1)
                verdict = await self._judge(pending, update)
                outcome = outcome or verdict
            if outcome == "changed":
                raise ConfirmError("no_channel", CHANGED)
            if outcome:
                return outcome

    async def _judge(self, pending: Pending, update: dict) -> str | None:
        """The verdict of a press on this confirmation's message — APPROVED, DECLINED, or "changed" when the owner
        pressed on a message that no longer shows what was sent — or None for anything else (answered and ignored)."""
        query = update.get("callback_query")
        if not isinstance(query, dict):
            return None
        message = query.get("message") or {}
        chat = message.get("chat") or {}
        parts = str(query.get("data") or "").split(":")
        if (query.get("from") or {}).get("id") != self.chat_id or chat.get("id") != self.chat_id \
                or chat.get("type") != "private":
            verdict, toast = None, "foreign"
        elif (len(parts) != 4 or parts[0] != PREFIX or parts[1] != pending.cid
              or parts[2] != pending.tag or parts[3] not in (APPROVED, DECLINED)
              or message.get("message_id") != pending.message_id or pending.answered):
            verdict, toast = None, "stale"
        elif message.get("text") != pending.text or message.get("reply_markup") != pending.markup:
            pending.answered = True
            verdict = toast = "changed"
        elif self.clock() > pending.deadline:
            verdict, toast = None, "late"
        else:
            pending.answered = True
            verdict = toast = parts[3]
        await self._quietly("answerCallbackQuery", {"callback_query_id": query.get("id"), "text": TOAST[toast]})
        return verdict

    def _close_soon(self, pending: Pending, text: str, outcome: str) -> None:
        """Take the buttons off the message and say how it ended. Cosmetic: the outcome is already decided, so it
        runs as its own task — a cancelled tool call does not stop it, and nothing waits for it."""
        task = asyncio.ensure_future(self._quietly("editMessageText", {
            "chat_id": self.chat_id, "message_id": pending.message_id, "text": f"{text}\n\n{STATUS[outcome]}"}))
        _background.add(task)
        task.add_done_callback(_background.discard)

    async def _quietly(self, method: str, params: dict) -> None:
        """A toast or an edit: if Telegram does not take it, the human sees a spinner or old buttons, and an old
        button is refused anyway; the confirmation does not depend on it."""
        try:
            await self.api.call(method, params)
        except TelegramError:
            pass


_background: set[asyncio.Future] = set()   # edits still running; a reference keeps them from being collected


def why(exc: TelegramError) -> str:
    """What to tell the human for a refused call, by Telegram's code."""
    if isinstance(exc, TemporaryError):
        return "Telegram did not answer; try again"
    if exc.code == 401:
        return f"Telegram does not accept the bot token: check {TOKEN_SETTING}"
    if exc.code == 403:
        return "the bot may not write to you: open the bot in Telegram, press Start and do not block it"
    if exc.code == 400 and "chat not found" in exc.description.lower():
        return f"Telegram does not know this chat: check {CHAT_SETTING} and press Start in the bot"
    return f"Telegram {exc.code}: {exc.description}"
