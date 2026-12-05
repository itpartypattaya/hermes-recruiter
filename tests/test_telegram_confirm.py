"""Confirmation through the owner's own Telegram bot, for MCP clients without trusted elicitation.

Requirements (plan v0.1.2, Codex review findings 4–5): the server sends the preview with ✅/❌ to the owner's
private chat and acts only on a press this process itself got from Telegram. Exact outcomes:
- the owner's ✅ — the action happens once; the owner saw the exact text, candidate and vacancy;
- ❌, a press from anyone else, a press outside the owner's private chat, an old or tampered button, a press after
  the draft expired, no press at all, a cancelled tool call — **0** sends;
- two presses of ✅ at once (a double tap, one batch or two) — exactly **1** send;
- an update Telegram delivers again (not confirmed) never approves a later confirmation;
- a network failure while waiting does not lose the press; a 409 (someone else reads the bot) stops the attempt;
- while another process holds the bot, a confirmation that needs it is refused at once and nothing is sent.
Channel order in the MCP server: elicitation of an enabled client → Telegram → read-only; a declined
elicitation does not fall through to Telegram.
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from mcp.client import Client
from mcp.types import ElicitResult, Implementation

from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import TTL_SECONDS, ConfirmError
from recruiter.core.locking import FileLock
from recruiter.core.state import State
from recruiter.mcp import server as S
from recruiter.mcp import telegram as tg
from recruiter.service import RecruiterService
from tests._fakebot import BOT_ID, OWNER, STRANGER, TOKEN, FakeBot
from tests._fakehh import FakeHH, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
TEXT = "Добрый день! Приглашаем на звонок завтра в 11:00."
NID = "4000000001"


def text_of(result) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.now = [1_800_000_000.0]
        self.service = RecruiterService(HHConfig.from_settings(SETTINGS, self.home), state=self.state,
                                        clock=lambda: self.now[0])
        self.bot = FakeBot(self.now)
        self.channel = tg.TelegramChannel(self.bot, OWNER, BOT_ID, self.home / f"telegram-bot-{BOT_ID}.lock",
                                          clock=lambda: self.now[0], sleep=self.fake_sleep)

    async def fake_sleep(self, seconds):
        self.now[0] += seconds

    def sends(self) -> list:
        return self.hh.writes

    def confirm(self, *, stage=False, draft=None):
        """Draft (unless given) and confirm through Telegram; returns (result or ConfirmError, draft_id)."""
        async def go():
            d = draft or await (self.service.stage_draft(NID, "discard_by_employer") if stage
                                else self.service.message_draft(NID, TEXT))
            approve = self.channel.approver("test-client 1.0")
            try:
                if stage:
                    out = await self.service.stage_confirm(d["draft_id"], NID, "discard_by_employer", approve)
                else:
                    out = await self.service.message_confirm(d["draft_id"], NID, TEXT, approve)
            except ConfirmError as exc:
                out = exc
            await asyncio.sleep(0)               # let the cosmetic edit of the message run
            return out, d
        return asyncio.run(go())

    def draft_status(self, d) -> str:
        return self.state.get_draft(d["draft_id"])["status"]


class OwnerAnswers(Base):
    def test_owners_yes_sends_once_and_the_owner_saw_the_exact_text(self):
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
        out, d = self.confirm()
        self.assertTrue(out["sent"], out)
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], [TEXT])
        sent = self.bot.method_calls("sendMessage")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["chat_id"], OWNER)
        self.assertNotIn("parse_mode", sent[0])          # the text is shown as is, markup and links included
        for part in (TEXT, "Примеров Алексей", "Менеджер по продажам ПО для ресторанов", "test-client 1.0"):
            self.assertIn(part, sent[0]["text"])
        self.assertEqual(self.draft_status(d), "done")
        self.assertIn("Подтверждено", self.bot.edits[-1][1])

    def test_owners_no_sends_nothing(self):
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "n")
        out, d = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(out.reason, "not_approved")
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.draft_status(d), "pending")
        self.assertIn("Отменено", self.bot.edits[-1][1])

    def test_stage_change_waits_for_the_owner_too(self):
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
        out, _ = self.confirm(stage=True)
        self.assertTrue(out["done"], out)
        self.assertEqual([(m, p) for m, p, _ in self.hh.writes], [("PUT", f"/negotiations/discard_by_employer/{NID}")])
        self.assertIn("Отказ", self.bot.method_calls("sendMessage")[0]["text"])


class PressesThatDoNotCount(Base):
    def test_strangers_yes_sends_nothing(self):
        """From the stranger's own chat, and — should Telegram ever deliver it — from someone else in the owner's
        chat: the press is checked by who pressed, not only by where."""
        def presses(m):
            self.bot.press(m["message_id"], "y", from_id=STRANGER, chat_id=STRANGER)
            self.bot.press(m["message_id"], "y", from_id=STRANGER, chat_id=OWNER)
        self.bot.on_send = presses
        out, _ = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.bot.toasts, ["Эта кнопка не для вас."] * 2)

    def test_strangers_press_decides_nothing_and_the_owner_still_can(self):
        """A stranger's ❌ does not cancel the owner's confirmation; the owner's ✅ after it sends once."""
        def presses(m):
            self.bot.press(m["message_id"], "n", from_id=STRANGER, chat_id=STRANGER)
            self.bot.press(m["message_id"], "y")
        self.bot.on_send = presses
        out, _ = self.confirm()
        self.assertTrue(out["sent"], out)
        self.assertEqual(len(self.hh.chat_writes()), 1)

    def test_owners_press_outside_the_private_chat_sends_nothing(self):
        """The owner's id is right, the chat is not: a copy of the buttons in a group does not count."""
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y", chat_id=-100500, chat_type="supergroup")
        out, _ = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])

    def test_owners_press_from_another_chat_with_the_same_type_sends_nothing(self):
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y", chat_id=STRANGER)
        out, _ = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])

    def test_tampered_buttons_send_nothing(self):
        """The right one-time id with another digest, another id with the right digest, the right data on another
        message, an unknown verdict: none of them counts."""
        def presses(m):
            prefix, cid, tag, _ = self.bot.button(m["message_id"], "y").split(":")
            self.bot.press(m["message_id"], data=f"{prefix}:{cid}:{'0' * 16}:y")
            self.bot.press(m["message_id"], data=f"{prefix}:{'x' * len(cid)}:{tag}:y")
            self.bot.press(m["message_id"] + 7, data=f"{prefix}:{cid}:{tag}:y")
            self.bot.press(m["message_id"], data=f"{prefix}:{cid}:{tag}:yes")
            self.bot.press(m["message_id"], data=f"zz:{cid}:{tag}:y")
            self.bot.press(m["message_id"], data=f"{prefix}:{cid}:{tag}:y:more")
            self.bot.press(m["message_id"], data="hello")
            self.bot.press(m["message_id"], data=prefix)
            self.bot.press(m["message_id"], data=f"{prefix}:ключ:{tag}:y")
        self.bot.on_send = presses
        out, _ = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.bot.toasts.count("Кнопка устарела — ничего не отправлено."), 9)

    def test_press_on_a_message_someone_edited_sends_nothing(self):
        """Whoever has the bot token can edit the bot's message before the owner looks at it. The owner's real ✅ on
        the edited text must not send the draft the owner never saw; the attempt ends and says why."""
        def edit_then_press(m):
            self.bot.editMessageText(OWNER, m["message_id"], "Отправить кандидату: «Ждём вас завтра»",
                                     reply_markup=self.bot.messages[m["message_id"]]["reply_markup"])
            self.bot.press(m["message_id"], "y")
        self.bot.on_send = edit_then_press
        out, d = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertIn("changed after the server sent it", str(out))
        self.assertIn("Сообщение изменено после отправки — ничего не отправлено.", self.bot.toasts)
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.draft_status(d), "pending")

    def test_press_on_a_message_whose_buttons_were_swapped_sends_nothing(self):
        """Text intact, the captions swapped: the owner pressing "❌ Отменить" would send ✅'s data."""
        def swap_then_press(m):
            row = self.bot.messages[m["message_id"]]["reply_markup"]["inline_keyboard"][0]
            swapped = {"inline_keyboard": [[{"text": row[1]["text"], "callback_data": row[0]["callback_data"]},
                                            {"text": row[0]["text"], "callback_data": row[1]["callback_data"]}]]}
            self.bot.editMessageText(OWNER, m["message_id"], m["text"], reply_markup=swapped)
            self.bot.press(m["message_id"], "y")
        self.bot.on_send = swap_then_press
        out, _ = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])

    def test_press_whose_message_telegram_no_longer_shows_sends_nothing(self):
        """An inaccessible message comes without its text: the server cannot tell what the owner saw."""
        def press_on_inaccessible(m):
            update = self.bot.press(m["message_id"], "y")
            update["callback_query"]["message"] = {"message_id": m["message_id"], "date": 0,
                                                   "chat": {"id": OWNER, "type": "private"}}
        self.bot.on_send = press_on_inaccessible
        out, _ = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])

    def test_no_press_until_the_draft_expires_sends_nothing(self):
        out, d = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(out.reason, "not_approved")
        self.assertEqual(self.sends(), [])
        self.assertGreaterEqual(self.now[0], 1_800_000_000.0 + TTL_SECONDS)
        self.assertIn("Время вышло", self.bot.edits[-1][1])
        self.assertEqual(self.draft_status(d), "pending")

    def test_press_after_the_draft_expired_sends_nothing(self):
        """The owner presses ✅ a second after the draft expired (the update arrives late): refused."""
        message = {}

        def late(bot):
            if not message:
                message["id"] = bot.last_message_id()
                self.now[0] = 1_800_000_000.0 + TTL_SECONDS + 1
                bot.press(message["id"], "y")
        self.bot.on_poll = late
        out, _ = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])
        self.assertIn("Время вышло — ничего не отправлено.", self.bot.toasts)

    def test_the_buttons_live_no_longer_than_the_draft(self):
        """Confirmed 8 minutes after the draft was made: the buttons work for the 2 minutes the draft has left, not
        for 10 more. A press at minute 11 is refused."""
        async def go():
            d = await self.service.message_draft(NID, TEXT)
            self.now[0] += 8 * 60
            pressed = []

            def press_at_minute_11(bot):
                if not pressed:
                    self.now[0] = 1_800_000_000.0 + 11 * 60
                    pressed.append(bot.press(bot.last_message_id(), "y"))
            self.bot.on_poll = press_at_minute_11
            try:
                return await self.service.message_confirm(d["draft_id"], NID, TEXT, self.channel.approver())
            except ConfirmError as exc:
                return exc
        out = asyncio.run(go())
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])

    def test_yes_after_no_on_the_same_message_sends_nothing(self):
        def presses(m):
            self.bot.press(m["message_id"], "n")
            self.bot.press(m["message_id"], "y")
        self.bot.on_send = presses
        out, _ = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])

    def test_button_of_a_cancelled_call_sends_nothing_later(self):
        """The AI client cancels the tool call while the owner has not answered; the owner presses ✅ on that message
        later, while a new confirmation of the same draft waits: nothing is sent."""
        async def go():
            d = await self.service.message_draft(NID, TEXT)
            first = asyncio.create_task(self.service.message_confirm(d["draft_id"], NID, TEXT,
                                                                     self.channel.approver()))
            while not self.bot.messages:
                await asyncio.sleep(0)
            old = self.bot.last_message_id()
            old_yes = self.bot.button(old, "y")
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            await asyncio.sleep(0)
            self.assertEqual(self.draft_status(d), "pending")
            self.bot.on_send = lambda m: self.bot.press(old, data=old_yes)
            try:
                await self.service.message_confirm(d["draft_id"], NID, TEXT, self.channel.approver())
            except ConfirmError as exc:
                return exc
        out = asyncio.run(go())
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])
        self.assertTrue(any("прервал" in text for _, text in self.bot.edits))


class ExactlyOnce(Base):
    def test_two_yes_presses_in_one_batch_send_once(self):
        def double_tap(m):
            self.bot.press(m["message_id"], "y")
            self.bot.press(m["message_id"], "y")
        self.bot.on_send = double_tap
        out, _ = self.confirm()
        self.assertTrue(out["sent"], out)
        self.assertEqual(len(self.hh.chat_writes()), 1)
        self.assertEqual(self.bot.toasts, ["Принято", "Кнопка устарела — ничего не отправлено."])

    def test_second_tap_that_comes_after_the_first_was_taken_sends_nothing(self):
        """The second tap reaches Telegram after the reader took the first and stopped reading: it waits for a later
        reader — the next confirmation, of another draft — which must refuse it."""
        taps = []
        self.bot.on_send = lambda m: taps.append(self.bot.press(m["message_id"], "y"))
        out, _ = self.confirm()
        self.assertTrue(out["sent"], out)
        first = taps[0]["callback_query"]
        self.bot.press(first["message"]["message_id"], data=first["data"])      # the late second tap
        self.bot.on_send = None
        out2, _ = self.confirm()
        self.assertIsInstance(out2, ConfirmError)
        self.assertEqual(len(self.hh.chat_writes()), 1)

    def test_two_confirms_of_one_draft_at_once_ask_once_and_send_once(self):
        async def go():
            d = await self.service.message_draft(NID, TEXT)
            self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
            return await asyncio.gather(
                self.service.message_confirm(d["draft_id"], NID, TEXT, self.channel.approver()),
                self.service.message_confirm(d["draft_id"], NID, TEXT, self.channel.approver()),
                return_exceptions=True)
        results = asyncio.run(go())
        self.assertEqual(sum(1 for r in results if isinstance(r, dict) and r.get("sent")), 1, results)
        self.assertEqual(len(self.bot.method_calls("sendMessage")), 1)
        self.assertEqual(len(self.hh.chat_writes()), 1)

    def test_a_replayed_yes_does_not_approve_the_next_confirmation(self):
        """Telegram delivers an update again until the reader confirms it with an offset. The ✅ of the first
        confirmation, delivered again, must not approve the second one (another draft, another message)."""
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
        out, _ = self.confirm()
        self.assertTrue(out["sent"], out)
        replay = [u for u in self.bot.updates]           # the first ✅ is still unconfirmed on Telegram's side
        self.assertEqual(len(replay), 1)
        self.bot.on_send = None
        out2, _ = self.confirm()
        self.assertIsInstance(out2, ConfirmError)
        self.assertEqual(len(self.hh.chat_writes()), 1)
        self.assertIn("Кнопка устарела — ничего не отправлено.", self.bot.toasts)


class TelegramFailures(Base):
    def test_409_stops_the_attempt_and_sends_nothing(self):
        self.bot.fail["getUpdates"] = [tg.Conflict(409, "Conflict: terminated by other getUpdates request")]
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
        out, d = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertIn("409", str(out))
        self.assertIn("another program", str(out))           # the owner learns what to fix: a bot of its own
        self.assertEqual(self.sends(), [])
        self.assertEqual(len(self.bot.method_calls("getUpdates")), 1)      # no fight over the bot
        self.assertEqual(self.draft_status(d), "pending")

    def test_network_failure_while_waiting_does_not_lose_the_press(self):
        self.bot.fail["getUpdates"] = [tg.TemporaryError(0, "no answer (ClientConnectionError)"),
                                       tg.TemporaryError(502, "Bad Gateway")]
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
        out, _ = self.confirm()
        self.assertTrue(out["sent"], out)
        self.assertEqual(len(self.hh.chat_writes()), 1)
        self.assertEqual(len(self.bot.method_calls("getUpdates")), 3)

    def test_network_failure_when_sending_the_question_sends_nothing(self):
        self.bot.fail["sendMessage"] = [tg.TemporaryError(0, "no answer (TimeoutError)")]
        out, d = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.bot.method_calls("getUpdates"), [])
        self.assertEqual(self.draft_status(d), "pending")

    def test_bot_the_owner_never_started_is_named(self):
        self.bot.started = set()
        out, _ = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertIn("press Start", str(out))
        self.assertEqual(self.sends(), [])

    def test_text_too_long_for_telegram_is_refused_not_cut(self):
        long_text = "Очень длинное сообщение. " * 200

        async def go():
            d = await self.service.message_draft(NID, long_text)
            with self.assertRaises(ConfirmError) as ctx:
                await self.service.message_confirm(d["draft_id"], NID, long_text, self.channel.approver())
            return ctx.exception
        out = asyncio.run(go())
        self.assertIn("too long", str(out))
        self.assertEqual(self.bot.method_calls("sendMessage"), [])
        self.assertEqual(self.sends(), [])


LOCK_HOLDER = """
import sys, time
from recruiter.core.locking import FileLock
lock = FileLock(sys.argv[1])
lock.acquire()
print("held", flush=True)
time.sleep(60)
"""


def lock_holder_process(lock: Path) -> subprocess.Popen:
    """A process that is itself the lock holder, so that killing it frees the lock.

    In a Windows venv `sys.executable` is a redirector that runs the real interpreter as its own child: `kill()` and
    `wait()` end the redirector, while the interpreter holding the lock is ended by the OS a moment later — the lock
    was still taken right after `wait()` in 124 of 200 tries (0 of 200 with the real interpreter). multiprocessing
    bypasses the redirector the same way: the base interpreter, told which venv it belongs to."""
    exe, env = sys.executable, {**os.environ, "PYTHONIOENCODING": "utf-8"}
    if os.name == "nt" and os.path.normcase(sys._base_executable) != os.path.normcase(sys.executable):
        exe, env["__PYVENV_LAUNCHER__"] = sys._base_executable, sys.executable
    return subprocess.Popen([exe, "-c", LOCK_HOLDER, str(lock)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


class BotHeldByAnotherProcess(Base):
    def test_while_another_process_holds_the_bot_this_one_is_read_only(self):
        lock = self.home / f"telegram-bot-{BOT_ID}.lock"
        child = lock_holder_process(lock)
        self.addCleanup(child.stderr.close)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        if child.stdout.readline().strip() != b"held":
            self.fail(child.stderr.read().decode("utf-8", "replace")[-2000:])
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
        out, d = self.confirm()
        self.assertIsInstance(out, ConfirmError)
        self.assertIn("another confirmation", str(out))
        self.assertEqual(self.bot.calls, [])           # this process did not touch the bot at all
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.draft_status(d), "pending")

        child.kill()
        child.wait()
        out, _ = self.confirm(draft=d)                  # the bot is free again: the same draft goes through
        self.assertTrue(out["sent"], out)
        self.assertEqual(len(self.hh.chat_writes()), 1)


class Settings(unittest.TestCase):
    def test_not_set_up_half_set_up_and_set_up(self):
        self.assertIsNone(tg.from_settings({}))
        for bad in ({tg.TOKEN_SETTING: TOKEN},                                         # no chat id
                    {tg.CHAT_SETTING: str(OWNER)},                                    # no token
                    {tg.TOKEN_SETTING: "not-a-token", tg.CHAT_SETTING: str(OWNER)},
                    {tg.TOKEN_SETTING: TOKEN, tg.CHAT_SETTING: "-100500"},            # a group
                    {tg.TOKEN_SETTING: TOKEN, tg.CHAT_SETTING: "@owner"}):
            with self.assertRaises(tg.SettingsError, msg=bad):
                tg.from_settings(bad)
        channel = tg.from_settings({tg.TOKEN_SETTING: TOKEN, tg.CHAT_SETTING: f" {OWNER} "})
        self.assertEqual((channel.chat_id, channel.bot_id), (OWNER, BOT_ID))

    def test_one_bot_one_lock_whatever_the_data_folder(self):
        """Two MCP servers with different RECRUITER_HOME (two hh accounts) and one bot must not both read it: the
        second one is refused while the first waits for an answer."""
        settings = {tg.TOKEN_SETTING: TOKEN, tg.CHAT_SETTING: str(OWNER)}
        with tempfile.TemporaryDirectory() as user_home,                 mock.patch("pathlib.Path.home", return_value=Path(user_home)):
            paths = []
            for data in ("profile-a", "profile-b"):
                with mock.patch.dict(os.environ, {"RECRUITER_HOME": str(Path(user_home) / data)}):
                    paths.append(tg.from_settings(settings).lock_path)
            self.assertEqual(paths[0], paths[1])
            self.assertEqual(paths[0].parent, Path(user_home) / ".recruiter" / "locks")
            first = FileLock(paths[0])
            paths[0].parent.mkdir(parents=True)
            first.acquire()
            try:
                with self.assertRaises(ConfirmError) as cm:
                    asyncio.run(tg.TelegramChannel(FakeBot([0.0]), OWNER, BOT_ID, paths[1]).approve(None, ""))
                self.assertIn("another confirmation", str(cm.exception))
            finally:
                first.release()


class DoctorSaysHowWritesAreConfirmed(unittest.TestCase):
    """doctor names the confirmation channels: a half or wrong Telegram setup is a failure the owner must fix
    (they meant to set it up), a missing one only a warning (reading works without it)."""

    def run_doctor(self, settings, clients=frozenset()):
        from recruiter import doctor
        from tests._fakehh import fixture
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                 encoding="utf-8")
            ok, lines = doctor.run(HHConfig.from_settings(SETTINGS, home),
                                   get_me=lambda c, a: (200, fixture("me_employer.json")),
                                   confirm_clients=clients, settings=settings)
        return ok, "\n".join(lines)

    def test_telegram_set_up(self):
        ok, out = self.run_doctor({tg.TOKEN_SETTING: TOKEN, tg.CHAT_SETTING: str(OWNER)})
        self.assertTrue(ok, out)
        self.assertIn(f"Telegram (бот id {BOT_ID})", out)
        self.assertNotIn("запись через MCP выключена", out)
        self.assertNotIn(TOKEN.split(":")[1], out)

    def test_telegram_half_set_up_fails(self):
        ok, out = self.run_doctor({tg.TOKEN_SETTING: TOKEN})
        self.assertFalse(ok)
        self.assertIn(tg.CHAT_SETTING, out)

    def test_no_channel_at_all_warns(self):
        ok, out = self.run_doctor({})
        self.assertTrue(ok, out)
        self.assertIn("запись через MCP выключена", out)


class FakeAiohttp:
    """aiohttp stand-in for BotAPI: records the request, answers with (status, raw body) or raises."""

    class ClientError(Exception):
        pass

    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def module(self):
        outer = self

        class Resp:
            def __init__(self, status, raw):
                self.status, self._raw = status, raw

            async def read(self):
                return self._raw

        class Post:
            async def __aenter__(self):
                if isinstance(outer.answer, Exception):
                    raise outer.answer
                return Resp(*outer.answer)

            async def __aexit__(self, *a):
                return False

        class Session:
            def __init__(self, timeout=None):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def post(self, url, json=None, allow_redirects=True):
                outer.requests.append((url, json, allow_redirects))
                return Post()

        m = types.ModuleType("aiohttp")
        m.ClientSession = Session
        m.ClientTimeout = lambda **k: k
        m.ClientError = FakeAiohttp.ClientError
        return m

    def call(self, method="getMe", params=None):
        api = tg.BotAPI(TOKEN, base="https://bot.example.com")
        with mock.patch.dict(sys.modules, {"aiohttp": self.module()}):
            return asyncio.run(api.call(method, params or {}))


class BotAPITransport(unittest.TestCase):
    def test_result_of_an_ok_answer(self):
        fake = FakeAiohttp((200, json.dumps({"ok": True, "result": {"message_id": 5}}).encode()))
        self.assertEqual(fake.call("sendMessage", {"chat_id": OWNER, "text": "x"}), {"message_id": 5})
        url, body, redirects = fake.requests[0]
        self.assertEqual(url, f"https://bot.example.com/bot{TOKEN}/sendMessage")
        self.assertEqual(body, {"chat_id": OWNER, "text": "x"})
        self.assertFalse(redirects)                     # the token is in the URL: never follow a redirect

    def test_refusals_by_kind(self):
        def refusal(status, body):
            with self.assertRaises(tg.TelegramError) as ctx:
                FakeAiohttp((status, body if isinstance(body, bytes) else json.dumps(body).encode())).call()
            return ctx.exception
        conflict = refusal(409, {"ok": False, "error_code": 409, "description": "Conflict: terminated by other "
                                                                              "getUpdates request"})
        self.assertIsInstance(conflict, tg.Conflict)
        flood = refusal(429, {"ok": False, "error_code": 429, "description": "Too Many Requests",
                              "parameters": {"retry_after": 7}})
        self.assertIsInstance(flood, tg.TemporaryError)
        self.assertEqual(flood.retry_after, 7)
        self.assertIsInstance(refusal(502, b"<html>Bad Gateway</html>"), tg.TemporaryError)
        bad_token = refusal(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
        self.assertNotIsInstance(bad_token, tg.TemporaryError)
        self.assertEqual(bad_token.code, 401)

    def test_network_failure_is_temporary_and_never_shows_the_token(self):
        fake = FakeAiohttp(FakeAiohttp.ClientError(f"Cannot connect to https://bot.example.com/bot{TOKEN}/getUpdates"))
        with self.assertRaises(tg.TemporaryError) as ctx:
            fake.call("getUpdates")
        exc = ctx.exception
        self.assertNotIn(TOKEN.split(":")[1], str(exc))
        self.assertIsNone(exc.__cause__)
        self.assertTrue(exc.__suppress_context__)       # the traceback does not carry the URL either


# ── the MCP server: which channel asks ─────────────────────────────────────────────────────────────────────────

class ChannelOrder(Base):
    def setUp(self):
        super().setUp()
        self.asked: list[str] = []

    def answer(self, action, content=None):
        async def callback(context, params):
            self.asked.append(params.message)
            return ElicitResult(action=action, content=content)
        return callback

    def call(self, callback, *, trusted=frozenset(), telegram=True, name="kimi-code", draft=None):
        async def go():
            server = S.build_server(self.service, confirm_clients=trusted,
                                    telegram=self.channel if telegram else None)
            kwargs = {"client_info": Implementation(name=name, version="1.0")}
            if callback is not None:
                kwargs["elicitation_callback"] = callback
            async with Client(server, **kwargs) as client:
                d = draft or json.loads(text_of(await client.call_tool(
                    "hh_message_draft", {"negotiation_id": NID, "text": TEXT})))
                return await client.call_tool("hh_message_confirm", {
                    "draft_id": d["draft_id"], "negotiation_id": NID, "text": TEXT})
        return asyncio.run(go())

    def test_client_not_enabled_confirms_in_telegram_and_is_not_asked_itself(self):
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
        result = self.call(self.answer("accept", {"send": True}))
        self.assertFalse(result.is_error, text_of(result))
        self.assertEqual(self.asked, [])
        self.assertEqual(len(self.bot.method_calls("sendMessage")), 1)
        self.assertIn("kimi-code 1.0", self.bot.method_calls("sendMessage")[0]["text"])
        self.assertEqual(len(self.hh.chat_writes()), 1)

    def test_client_without_elicitation_confirms_in_telegram_and_no_sends_on_no(self):
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "n")
        result = self.call(None)
        self.assertTrue(result.is_error)
        self.assertIn("not sent", text_of(result).lower())
        self.assertEqual(self.sends(), [])

    def test_enabled_client_without_a_form_falls_back_to_telegram(self):
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
        result = self.call(None, trusted=frozenset({"kimi-code"}))
        self.assertFalse(result.is_error, text_of(result))
        self.assertEqual(len(self.hh.chat_writes()), 1)

    def test_enabled_client_asks_in_the_client_and_a_decline_does_not_go_to_telegram(self):
        result = self.call(self.answer("decline"), trusted=frozenset({"kimi-code"}))
        self.assertTrue(result.is_error)
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.bot.calls, [])
        self.assertEqual(self.sends(), [])

    def test_enabled_client_cancel_does_not_go_to_telegram(self):
        result = self.call(self.answer("cancel"), trusted=frozenset({"kimi-code"}))
        self.assertTrue(result.is_error)
        self.assertEqual(self.bot.calls, [])
        self.assertEqual(self.sends(), [])

    def test_without_telegram_and_elicitation_the_refusal_says_how_to_enable(self):
        result = self.call(self.answer("accept", {"send": True}), telegram=False)
        self.assertTrue(result.is_error)
        self.assertIn("RECRUITER_TELEGRAM_BOT_TOKEN", text_of(result))
        self.assertEqual(self.sends(), [])

    def test_draft_of_another_employer_is_not_put_to_the_owner_in_telegram(self):
        async def make():
            return await self.service.message_draft(NID, TEXT)
        d = asyncio.run(make())
        self.hh.me = {**self.hh.me, "employer": {**self.hh.me["employer"], "id": "900002"}}
        self.bot.on_send = lambda m: self.bot.press(m["message_id"], "y")
        result = self.call(None, draft=d)
        self.assertTrue(result.is_error)
        self.assertIn("another hh employer", text_of(result))
        self.assertEqual(self.bot.calls, [])
        self.assertEqual(self.sends(), [])


class AcceptedMeansTheForm(unittest.TestCase):
    def test_only_a_ticked_form_counts(self):
        from mcp.server.elicitation import AcceptedElicitation, DeclinedElicitation

        from recruiter.mcp.approval import Approval, accepted
        self.assertTrue(accepted(AcceptedElicitation(data=Approval(send=True))))
        self.assertFalse(accepted(AcceptedElicitation(data=Approval(send=False))))
        self.assertFalse(accepted(DeclinedElicitation()))
        # a resolver's plain value reaches the body as "accepted" too: anything but the form's answer must not count
        # the SDK hands a resolver's plain value to the body as "accepted" without validating it (model_construct):
        # anything but the form's own answer must not count
        self.assertFalse(accepted(AcceptedElicitation.model_construct(data=types.SimpleNamespace(send=True))))
        self.assertFalse(accepted(AcceptedElicitation.model_construct(
            data=tg.TelegramChannel(None, OWNER, BOT_ID, Path("x")))))


if __name__ == "__main__":
    unittest.main()
