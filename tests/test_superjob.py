"""SuperJob, experimental and read only (plan v0.5; Codex's design advice; checked against SuperJob's API documentation
2.20 — the job seeker's page for sign-in, tokens, limits and lists, the employer's page for vacancies, responses and
resumes).

Requirements:
- Nothing without the app's settings or without signing in: the error says what to do.
- Sign-in by the code flow: the code is swapped by POST (the secret never sits in a URL); the tokens are saved
  with their expiry; every request carries the app's key (X-Api-App-Id) and the access token.
- Only an employer is signed in: user/current/ says so in «hr»; a job seeker («hr»: false) is refused with a plain
  reason and their tokens are not kept; `check` refuses them too.
- The expiry: «expires_in» seconds from now; without a usable one, «ttl» — the moment the token expires — when it
  lies ahead; with neither, no expiry (renewed when SuperJob says the token expired), not a crash and not a renewal
  before every request.
- A token about to expire is renewed under the inter-process lock; an expired one (410) or an invalid one (401)
  renews once and retries; when another process renewed meanwhile, its tokens are used; a refused renewal keeps the
  old pair and says «sign in again». A token SuperJob does not know (404 token_not_found) is not renewed: «sign in
  again» — while a 404 for a resume stays «not found».
- Over the limit (120 requests a minute from one IP; the docs name both 429 and 503) a read waits once and retries;
  still over it, it says so and stops. A renewal over the limit says «wait», not «sign in again».
- Errors show the status, SuperJob's error code and its string codes («invalid_token», «client_blocked») only —
  never a message text, a token, the secret or a URL.
- Read only: the vacancies of the signed-in user (all but archived; no user id is passed and no extra request is
  made for it) with their response counters, the responses to a vacancy and a resume — without contacts and photo
  (in the nested resume of a response too); whether the contacts are bought stays, as a yes/no. Paid contact
  opening is never called.
  No contact gets out under a field name this adapter does not know («other_contacts», «socialProfiles») or inside
  a text: a phone or a handle in the resume's text or in a cover letter is cut out (Codex's review).
- Responses are those the candidates sent (type 10), in a window the answer names: the last 90 days unless
  since/until say otherwise; the date of a response is the candidate's sending to this vacancy, not whichever event
  comes first (a rejection, a letter).
- A list without «objects», or with something other than objects in it, is a format error; an empty «objects» is
  «no responses»; «more» says whether the list is complete; a cover letter comes as a string or as a list.
  SuperJob gives at most 500 items of a list: a longer list says how many cannot be read, and a page past them is
  not asked for.
- MCP offers sj_vacancies, sj_responses, sj_resume; doctor says whether SuperJob is set up.
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from recruiter.boards.superjob import auth as A
from recruiter.boards.superjob import client as S

NOW = 1_800_000_000
DAY = 86_400
VAC, RES = str(48_000_001), str(47_000_001)
# user/current/ of an employer (the employer's page) and of a job seeker (the job seeker's page): «hr» says which
USER = {"id": 46_000_001, "firstname": "Мария", "lastname": "Пример", "name": "Пример и партнёры", "hr": True}
SEEKER = {"id": 46_000_001, "name": "Пётр Примеров", "email": "seeker@example.com", "hr": False}
RESUME = {"id": 47_000_001, "firstname": "Алексей", "lastname": "Примеров", "profession": "Менеджер по продажам",
          "town": {"title": "Новосибирск"}, "phone1": "+7 (000) 000-00-41", "email": "candidate@example.com",
          "photo": "https://example.com/p.jpg", "contacts": "Telegram: @candidate", "experience": {"id": 3},
          "contacts_bought": True,
          "work_history": [{"name": "ООО «Пример»", "profession": "Менеджер", "yearbeg": 2019, "monthbeg": 2}]}
# SuperJob's own errors, as the docs give them
EXPIRED = (410, {"error": {"code": 410, "message": "Истек срок действия авторизационного токена. Обновите его с "
                           "помощью метода /refresh", "error": "invalid_token"}})
INVALID = (401, {"error": {"code": 401, "message": "Неверный авторизационный токен", "error": "invalid_token"}})
UNKNOWN = (404, {"error": {"code": 404, "message": "Авторизационный токен не найден", "error": "token_not_found"}})
LIMIT = {429: (429, {"error": {"code": 429, "message": "Превышено ограничение по частоте запросов"}}),
         503: (503, {"error": {"code": 503, "message": "Service Unavailable"}})}


def sent(when, vac=int(VAC)):
    return {"id_resume": int(RES), "id_vac": vac, "type": 10, "date_event": when, "text": "Прислано соискателем"}


class FakeSJ:
    """SuperJob as the adapter sees it; answers by path."""

    def __init__(self):
        self.calls = []
        self.answers = {}               # path → (status, body) or a list of them in turn
        self.token = {"access_token": "AT1", "refresh_token": "RT1", "ttl": NOW + DAY, "expires_in": DAY,
                      "token_type": "bearer"}

    def __call__(self):
        return self

    async def close(self):
        pass

    def request(self, method, url, headers=None, params=None, data=None, allow_redirects=True):
        path = url.split("/2.0/", 1)[1]
        self.calls.append({"method": method, "path": path, "headers": dict(headers or {}), "params": params,
                           "data": data, "url": url, "redirects": allow_redirects})
        answer = self.answers.get(path)
        if isinstance(answer, list):
            answer = answer.pop(0)
        if answer is None:
            if path.startswith("oauth2/"):
                answer = (200, self.token)
            elif path == "user/current/":
                answer = (200, USER)
            else:
                answer = (404, {"error": {"code": 404, "message": f"нет {path}"}})
        status, body, *rest = answer
        outer = self

        class Resp:
            headers = rest[0] if rest else {}

            async def read(self):
                return json.dumps(body, ensure_ascii=False).encode("utf-8") if not isinstance(body, bytes) else body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False
        Resp.status = status
        outer.last = Resp
        return Resp()

    def paths(self):
        return [c["path"] for c in self.calls]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cfg = S.SJConfig(self.home, "cid", "app-secret-0123", "https://example.com/sj")
        self.sj = FakeSJ()
        self.now = float(NOW)
        self.slept = []

    def client(self, cfg=None):
        c = S.SJClient(cfg or self.cfg, session_factory=self.sj, clock=lambda: self.now)
        c.sleep = self.pause                         # a pause is noted, not waited
        return c

    async def pause(self, seconds):
        self.slept.append(seconds)

    def run_client(self, method, *args, cfg=None):
        async def go():
            async with self.client(cfg) as c:
                return await getattr(c, method)(*args)
        return asyncio.run(go())

    def sign_in(self, expires_in=DAY):
        S.save_tokens(self.cfg.tokens_file, {"access_token": "AT0", "refresh_token": "RT0", "expires_in": expires_in},
                      self.now)


class SignIn(Base):
    def test_nothing_without_settings_or_sign_in(self):
        with self.assertRaises(S.SJAuthError) as ctx:
            self.run_client("me", cfg=S.SJConfig(self.home))
        self.assertIn("RECRUITER_SJ_CLIENT_ID", str(ctx.exception))
        with self.assertRaises(S.SJAuthError) as ctx:
            self.run_client("me")
        self.assertIn("auth superjob url", str(ctx.exception))

    def test_the_code_is_swapped_by_post_and_the_tokens_are_kept_with_their_expiry(self):
        self.assertEqual(self.run_client("exchange", "the-code")["id"], USER["id"])
        call, check = self.sj.calls
        self.assertEqual((call["method"], call["path"]), ("POST", "oauth2/access_token/"))
        self.assertEqual((check["path"], check["headers"]["Authorization"]), ("user/current/", "Bearer AT1"))
        self.assertEqual(call["data"]["code"], "the-code")
        self.assertNotIn("app-secret-0123", call["url"])
        kept = S.read_tokens(self.cfg.tokens_file)
        self.assertEqual((kept["access_token"], kept["expires_at"]), ("AT1", self.now + DAY))
        self.assertIn("www.superjob.ru/authorize/?client_id=cid", S.authorize_url(self.cfg))

    def test_a_token_without_a_usable_lifetime_is_kept_without_an_expiry(self):
        for lifetime, ttl in (("сутки", None), (None, None), (None, NOW - 60), (None, "завтра")):
            with self.subTest(lifetime=lifetime, ttl=ttl):
                self.sj.calls.clear()
                self.sj.token = {"access_token": "AT1", "refresh_token": "RT1", "expires_in": lifetime, "ttl": ttl}
                self.run_client("exchange", "the-code")
                self.assertIsNone(S.read_tokens(self.cfg.tokens_file)["expires_at"])
                self.run_client("me")
                self.assertEqual(self.sj.paths(), ["oauth2/access_token/", "user/current/", "user/current/"])

    def test_without_expires_in_the_expiry_is_the_ttl_moment(self):
        self.sj.token = {"access_token": "AT1", "refresh_token": "RT1", "ttl": NOW + 7200, "token_type": "bearer"}
        self.run_client("exchange", "the-code")
        self.assertEqual(S.read_tokens(self.cfg.tokens_file)["expires_at"], NOW + 7200)

    def test_every_request_carries_the_app_key_and_the_token(self):
        self.sign_in()
        self.run_client("me")
        headers = self.sj.calls[-1]["headers"]
        self.assertEqual((headers["X-Api-App-Id"], headers["Authorization"]), ("app-secret-0123", "Bearer AT0"))
        self.assertFalse(self.sj.calls[-1]["redirects"])


class Role(Base):
    """`hermes-recruiter auth superjob exchange|check`: only an employer is signed in."""

    def run_auth(self, step, *args):
        with mock.patch.object(A, "SJClient", lambda cfg: self.client(cfg)):
            return asyncio.run(step(self.cfg, *args))

    def test_an_employer_is_signed_in(self):
        said = self.run_auth(A._exchange, "the-code")
        self.assertTrue(said.startswith("✅ Подключено: Пример Мария"), said)
        self.assertIsNotNone(S.read_tokens(self.cfg.tokens_file))
        self.assertTrue(self.run_auth(A._check).startswith("✅"))

    def test_a_job_seeker_is_refused_and_their_tokens_are_not_kept(self):
        self.sj.answers["user/current/"] = (200, SEEKER)
        with self.assertRaises(S.SJAuthError) as ctx:
            self.run_auth(A._exchange, "the-code")
        self.assertIn("не как работодатель", str(ctx.exception))
        self.assertIn("Пётр Примеров", str(ctx.exception))
        self.assertIsNone(S.read_tokens(self.cfg.tokens_file))
        self.sign_in()                                          # an employer signed in before: their sign-in stays
        self.sj.answers["user/current/"] = (200, SEEKER)
        with self.assertRaises(S.SJAuthError):
            self.run_auth(A._exchange, "the-code")
        self.assertEqual(S.read_tokens(self.cfg.tokens_file)["access_token"], "AT0")
        self.sj.answers["user/current/"] = (200, SEEKER)        # a seeker's tokens saved before this fix: check refuses too
        self.sj.answers["user/current/"] = (200, SEEKER)
        with self.assertRaises(S.SJAuthError) as ctx:
            self.run_auth(A._check)
        self.assertIn("не как работодатель", str(ctx.exception))

    def test_a_role_superjob_did_not_give_is_said_not_passed_as_an_employer(self):
        self.sj.answers["user/current/"] = (200, {k: v for k, v in USER.items() if k != "hr"})
        said = self.run_auth(A._exchange, "the-code")
        self.assertIn("не сообщил", said)
        self.assertNotIn("✅", said)


class Renewal(Base):
    def test_a_token_about_to_expire_is_renewed_first(self):
        self.sign_in(expires_in=60)
        self.run_client("me")
        self.assertEqual(self.sj.paths(), ["oauth2/refresh_token/", "user/current/"])
        self.assertEqual(self.sj.calls[-1]["headers"]["Authorization"], "Bearer AT1")
        self.assertEqual(S.read_tokens(self.cfg.tokens_file)["access_token"], "AT1")

    def test_an_expired_or_invalid_token_renews_once_and_retries(self):
        for refused in (EXPIRED, INVALID):
            with self.subTest(status=refused[0]):
                self.sign_in()
                self.sj.calls.clear()
                self.sj.answers["user/current/"] = [refused, (200, USER)]
                self.assertEqual(self.run_client("me")["id"], USER["id"])
                self.assertEqual(self.sj.paths(), ["user/current/", "oauth2/refresh_token/", "user/current/"])
                self.assertEqual(self.sj.calls[-1]["headers"]["Authorization"], "Bearer AT1")

    def test_a_token_refused_after_renewal_asks_to_sign_in_again_with_superjobs_code(self):
        self.sign_in()
        self.sj.answers["user/current/"] = [EXPIRED, EXPIRED]
        with self.assertRaises(S.SJAuthError) as ctx:
            self.run_client("me")
        self.assertIn("sign in again", str(ctx.exception))
        self.assertIn("invalid_token", str(ctx.exception))
        self.assertEqual(self.sj.paths(), ["user/current/", "oauth2/refresh_token/", "user/current/"])

    def test_a_token_superjob_does_not_know_asks_to_sign_in_again_without_a_renewal(self):
        self.sign_in()
        self.sj.answers["user/current/"] = UNKNOWN
        with self.assertRaises(S.SJAuthError) as ctx:
            self.run_client("me")
        self.assertIn("sign in again", str(ctx.exception))
        self.assertIn("token_not_found", str(ctx.exception))
        self.assertEqual(self.sj.paths(), ["user/current/"])
        self.sj.answers[f"resumes/{RES}/"] = (404, {"error": {"code": 404, "message": "Резюме не найдено"}})
        with self.assertRaises(S.SJError) as ctx:                     # a resume that is gone is not a lost sign-in
            self.run_client("resume", RES)
        self.assertNotIsInstance(ctx.exception, S.SJAuthError)
        self.sj.calls.clear()                                         # the type of the error in the header only
        self.sj.answers["user/current/"] = (404, {}, {"X-Oauth-Error": "token_not_found"})
        with self.assertRaises(S.SJAuthError) as ctx:
            self.run_client("me")
        self.assertIn("token_not_found", str(ctx.exception))

    def test_a_410_that_is_not_about_the_token_is_not_a_lost_sign_in(self):
        self.sign_in()
        self.sj.answers[f"resumes/{RES}/"] = (410, {"error": {"code": 410, "message": "Срок истёк"}})
        with self.assertRaises(S.SJError) as ctx:
            self.run_client("resume", RES)
        self.assertNotIsInstance(ctx.exception, S.SJAuthError)
        self.assertEqual(self.sj.paths(), [f"resumes/{RES}/"])

    def test_tokens_another_process_renewed_are_used(self):
        self.sign_in(expires_in=60)
        stale = S.read_tokens(self.cfg.tokens_file)
        S.save_tokens(self.cfg.tokens_file, {"access_token": "AT9", "refresh_token": "RT9", "expires_in": DAY}, self.now)

        async def go():
            async with self.client() as c:
                return await c._refresh(stale)
        self.assertEqual(asyncio.run(go())["access_token"], "AT9")
        self.assertEqual(self.sj.calls, [])

    def test_a_refused_renewal_keeps_the_old_pair_and_shows_no_secret(self):
        self.sign_in(expires_in=60)
        self.sj.answers["oauth2/refresh_token/"] = (400, {"error": {"code": 400, "message": "bad RT0 app-secret-0123"}})
        with self.assertRaises(S.SJAuthError) as ctx:
            self.run_client("me")
        message = str(ctx.exception)
        for secret in ("RT0", "app-secret-0123", "refresh_token=", "AT0"):
            self.assertNotIn(secret, message)
        self.assertIn("sign in again", message)
        self.assertEqual(S.read_tokens(self.cfg.tokens_file)["access_token"], "AT0")

    def test_renewal_without_new_refresh_token_keeps_the_old_one(self):
        self.sign_in(expires_in=60)
        self.sj.answers["oauth2/refresh_token/"] = (200, {"access_token": "AT2", "expires_in": DAY})
        self.run_client("me")
        saved = S.read_tokens(self.cfg.tokens_file)
        self.assertEqual(saved["access_token"], "AT2")
        self.assertEqual(saved["refresh_token"], "RT0")

    def test_a_500_during_renewal_is_a_transient_error_not_a_lost_sign_in(self):
        self.sign_in(expires_in=60)
        self.sj.answers["oauth2/refresh_token/"] = (502, {"error": {"code": 502, "message": "Bad Gateway"}})
        with self.assertRaises(S.SJError) as ctx:
            self.run_client("me")
        self.assertNotIsInstance(ctx.exception, S.SJAuthError)

    def test_a_non_numeric_expires_at_does_not_crash(self):
        self.sign_in()
        self.cfg.tokens_file.write_text(json.dumps({"access_token": "AT0", "refresh_token": "RT0",
                                                    "expires_at": "invalid"}), encoding="utf-8")
        self.assertEqual(self.run_client("me")["id"], USER["id"])

    def test_cancelled_caller_during_renewal_still_saves_the_new_pair(self):
        self.sign_in(expires_in=60)
        started = asyncio.Event()
        release = asyncio.Event()
        orig = S.SJClient._send

        async def slow_send(client, method, url, headers, **kw):
            if "refresh_token" in url:
                started.set()
                await release.wait()
            return await orig(client, method, url, headers, **kw)

        async def go():
            async with self.client() as c:
                with mock.patch.object(S.SJClient, "_send", slow_send):
                    task = asyncio.create_task(c.me())
                    await started.wait()
                    task.cancel()
                    release.set()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    await asyncio.sleep(0.05)

        asyncio.run(go())
        self.assertEqual(S.read_tokens(self.cfg.tokens_file)["access_token"], "AT1")


class Limits(Base):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def test_over_the_limit_a_read_waits_once_and_retries(self):
        for status in (429, 503):
            with self.subTest(status=status):
                self.sj.calls.clear()
                self.slept.clear()
                self.sj.answers[f"resumes/{RES}/"] = [LIMIT[status], (200, RESUME)]
                self.assertEqual(self.run_client("resume", RES)["profession"], "Менеджер по продажам")
                self.assertEqual(self.sj.paths(), [f"resumes/{RES}/"] * 2)
                [pause] = self.slept                                  # long enough to matter, within the minute
                self.assertTrue(5 <= pause <= 60, pause)

    def test_still_over_the_limit_after_one_wait_it_says_so_and_stops(self):
        for status in (429, 503):
            with self.subTest(status=status):
                self.sj.calls.clear()
                self.sj.answers[f"resumes/{RES}/"] = [LIMIT[status]] * 5
                with self.assertRaises(S.SJError) as ctx:
                    self.run_client("resume", RES)
                self.assertIn("120", str(ctx.exception))
                self.assertIn("wait", str(ctx.exception))
                self.assertEqual(self.sj.paths(), [f"resumes/{RES}/"] * 2)

    def test_a_renewal_over_the_limit_says_wait_not_sign_in_again(self):
        self.sign_in(expires_in=60)                              # ahead of time: put off, the token is still good
        self.sj.answers["oauth2/refresh_token/"] = LIMIT[503]
        self.assertEqual(self.run_client("me")["id"], USER["id"])
        self.assertEqual(self.sj.calls[-1]["headers"]["Authorization"], "Bearer AT0")
        self.sj.answers["user/current/"] = EXPIRED               # expired: the renewal is needed and says «wait»
        self.sj.answers["oauth2/refresh_token/"] = LIMIT[503]
        with self.assertRaises(S.SJError) as ctx:
            self.run_client("me")
        self.assertIn("wait", str(ctx.exception))
        self.assertNotIn("sign in again", str(ctx.exception))
        self.assertEqual(S.read_tokens(self.cfg.tokens_file)["access_token"], "AT0")

    def test_a_list_past_500_says_how_many_cannot_be_read_and_no_page_past_them_is_asked(self):
        for more in (True, False):
            self.sj.answers["hr/vacancies/"] = (200, {"objects": [{"id": 48_000_001}], "total": 730, "more": more})
            out = self.run_client("vacancies", 9)
            self.assertIn("230", out["warning"])
            self.assertIn("500", out["warning"])
            self.assertIs(out["complete"], False)
        self.sj.calls.clear()
        with self.assertRaises(S.SJError) as ctx:
            self.run_client("responses", VAC, 10)
        self.assertIn("500", str(ctx.exception))
        self.assertIn("since", str(ctx.exception))                   # how to reach the rest: a narrower window
        self.assertEqual(self.sj.calls, [])
        with self.assertRaises(S.SJError):
            self.run_client("vacancies", -1)
        self.assertEqual(self.sj.calls, [])
        self.sj.answers["hr/vacancies/"] = (200, {"objects": [{"id": 48_000_001}], "total": 1, "more": False})
        self.assertNotIn("warning", self.run_client("vacancies"))


class Reading(Base):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def test_vacancies_of_the_signed_in_user_all_but_archived_with_their_counters(self):
        self.sj.answers["hr/vacancies/"] = (200, {"objects": [{"id": 48_000_001, "profession": "РОП",
                                                               "town": {"title": "Москва"}, "resumes_all": 12,
                                                               "resumes_new": 3}], "total": 1, "more": False})
        out = self.run_client("vacancies")
        item = out["items"][0]
        self.assertEqual((item["profession"], item["resumes_all"], item["resumes_new"], out["complete"]),
                         ("РОП", 12, 3, True))
        [call] = self.sj.calls                                            # no user/current/ for an id
        self.assertEqual(call["path"], "hr/vacancies/")
        self.assertEqual(call["params"]["status"], "all_not_archive")
        self.assertNotIn("id_user", call["params"])
        self.sj.answers["hr/vacancies/"] = (200, {"objects": [{"id": 48_000_001, "resumes_all": "candidate@example.com",
                                                               "resumes_new": True}], "more": False})
        item = self.run_client("vacancies")["items"][0]
        self.assertEqual((item["resumes_all"], item["resumes_new"]), (None, None))   # counters are numbers or nothing

    def test_responses_are_those_candidates_sent_in_a_window_the_answer_names(self):
        self.sj.answers[f"resumes/received/{VAC}/"] = (200, {"objects": [], "total": 0, "more": False})
        out = self.run_client("responses", VAC)
        params = self.sj.calls[-1]["params"]
        self.assertEqual(params["type"], 10)
        self.assertEqual((params["date_event_from"], params["date_event_to"]), (NOW // DAY * DAY - 90 * DAY, NOW))
        self.assertEqual(out["window"], {"from": "2026-10-17", "to": "2027-01-15"})
        out = self.run_client("responses", VAC, 0, "2026-01-01", "2026-06-30")
        params = self.sj.calls[-1]["params"]
        self.assertEqual((params["date_event_from"], params["date_event_to"]), (1_767_225_600, 1_782_863_999))
        self.assertEqual(out["window"], {"from": "2026-01-01", "to": "2026-06-30"})
        for since, until in (("01.01.2026", None), ("2026-06-30", "2026-01-01")):
            with self.subTest(since=since, until=until), self.assertRaises(S.SJError):
                self.run_client("responses", VAC, 0, since, until)

    def test_the_date_of_a_response_is_the_candidates_sending_to_this_vacancy(self):
        events = [{"id_resume": int(RES), "id_vac": int(VAC), "type": 80, "date_event": NOW, "text": "Отклонено"},
                  sent(NOW - DAY, vac=48_000_002),                        # the same resume sent to another vacancy
                  {"id_resume": int(RES), "id_vac": int(VAC), "type": 90, "date_event": NOW - 2 * DAY},
                  sent(NOW - 5 * DAY), sent(NOW - 10 * DAY),              # sent twice: the latest counts
                  sent(NOW - 3 * DAY, vac=0)]                             # no vacancy: only when none is this one
        self.sj.answers[f"resumes/received/{VAC}/"] = (200, {"objects": [
            {"resume": RESUME, "is_new": False, "events": events},
            {"resume": RESUME, "is_new": True, "events": [{"type": 80, "date_event": NOW}]},
            {"resume": RESUME, "events": [sent(NOW - 3 * DAY, vac=0)]}], "more": False})
        first, second, third = self.run_client("responses", VAC)["items"]
        self.assertEqual(first["responded_at"], "2027-01-10")
        self.assertIsNone(second["responded_at"])                         # no sending event: unknown, not a guess
        self.assertEqual(third["responded_at"], "2027-01-12")
        self.assertEqual((first["is_new"], second["is_new"], third["is_new"]), (False, True, None))

    def test_responses_without_contacts_and_both_forms_of_a_cover_letter(self):
        nested = dict(RESUME)
        self.sj.answers[f"resumes/received/{VAC}/"] = (200, {"objects": [
            {"resume": nested, "events": [sent(NOW)], "cover_letter": "Хочу у вас работать."},
            {"resume": nested, "events": [], "cover_letter": ["Строка один", "Строка два"]}], "total": 2})
        out = self.run_client("responses", VAC)
        text = json.dumps(out, ensure_ascii=False)
        for secret in ("000-00-41", "candidate@example.com", "@candidate", "p.jpg"):
            self.assertNotIn(secret, text)
        self.assertEqual([i["cover_letter"] for i in out["items"]], ["Хочу у вас работать.", "Строка один\nСтрока два"])
        self.assertIsNone(out["complete"])                                    # «more» not given: unknown

    def test_a_list_without_objects_is_a_format_error_and_an_empty_one_is_nothing(self):
        self.sj.answers[f"resumes/received/{VAC}/"] = (200, {"total": 0})
        with self.assertRaises(S.SJError) as ctx:
            self.run_client("responses", VAC)
        self.assertIn("format", str(ctx.exception))
        self.sj.answers[f"resumes/received/{VAC}/"] = (200, {"objects": [None], "total": 1, "more": False})
        with self.assertRaises(S.SJError) as ctx:
            self.run_client("responses", VAC)
        self.assertIn("format", str(ctx.exception))
        self.sj.answers[f"resumes/received/{VAC}/"] = (200, {"objects": [], "total": 0, "more": False})
        self.assertEqual(self.run_client("responses", VAC)["items"], [])

    def test_the_link_to_the_resume_on_superjob_stays_and_no_other(self):
        link = f"https://www.superjob.ru/resume/menedzher-po-prodazham-{RES}.html"
        self.sj.answers[f"resumes/{RES}/"] = (200, {**RESUME, "link": link, "additional_info": f"Моё резюме: {link}"})
        out = self.run_client("resume", RES)
        self.assertEqual(out["link"], link)
        self.assertNotIn("superjob.ru", out["additional_info"])            # typed by the candidate: cut as before
        for other in ("https://superjob.ru.example.com/resume/1.html", "https://example.com/me",
                      "https://www.superjob.ru/resume/1.html?phone=70000000041",
                      f"https://www.superjob.ru/resume/anna-7-000-000-00-41-{RES}.html",
                      "https://www.superjob.ru/resume/menedzher-70000000041.html", "@candidate", None, {"a": "@candidate"}):
            self.sj.answers[f"resumes/{RES}/"] = (200, {**RESUME, "link": other})
            shown = json.dumps(self.run_client("resume", RES).get("link"), ensure_ascii=False)
            for secret in ("example.com", "70000000041", "000-00-41", "@candidate"):
                self.assertNotIn(secret, shown)

    def test_no_contact_under_an_unknown_field_or_inside_a_text(self):
        card = dict(RESUME, other_contacts="WhatsApp +7 (000) 000-00-43",
                    socialProfiles=[{"type": "vk", "url": "https://vk.com/candidate"}],
                    achievements="Выручка 1 500 000 руб. Звоните: +7 (000) 000-00-44",
                    work_history=[dict(RESUME["work_history"][0], description="Пишите: candidate@example.com")])
        self.sj.answers[f"resumes/{RES}/"] = (200, card)
        self.sj.answers[f"resumes/received/{VAC}/"] = (200, {"objects": [
            {"resume": card, "events": [], "cover_letter": "Мой телефон +7 (000) 000-00-45, Telegram @candidate"}],
            "more": False})
        out = json.dumps([self.run_client("resume", RES), self.run_client("responses", VAC)], ensure_ascii=False)
        for secret in ("000-00-43", "000-00-44", "000-00-45", "vk.com/candidate", "candidate@example.com",
                       "@candidate", "other_contacts", "socialProfiles"):
            self.assertNotIn(secret, out)
        for kept in ("Выручка 1 500 000 руб.", "Мой телефон", "ООО «Пример»", "Алексей"):
            self.assertIn(kept, out)

    def test_a_resume_without_contacts_but_with_whether_they_are_bought_and_nothing_paid_or_written(self):
        self.sj.answers[f"resumes/{RES}/"] = (200, RESUME)
        out = self.run_client("resume", RES)
        self.assertEqual(out["profession"], "Менеджер по продажам")
        for key in ("phone1", "email", "photo", "contacts"):
            self.assertNotIn(key, out)
        self.assertIs(out["contacts_bought"], True)
        self.sj.answers[f"resumes/{RES}/"] = (200, dict(RESUME, contacts_bought="+7 (000) 000-00-46"))
        self.assertNotIn("contacts_bought", self.run_client("resume", RES))   # a flag only, never a value
        self.assertTrue(all(c["method"] == "GET" for c in self.sj.calls))
        self.assertFalse(any("/open" in c["path"] or "/buy" in c["path"] for c in self.sj.calls))

    def test_an_error_shows_the_status_and_codes_only(self):
        self.sj.answers[f"resumes/{RES}/"] = (403, {"error": {"code": 403, "message": "Резюме Алексей Примеров скрыто"}})
        with self.assertRaises(S.SJError) as ctx:
            self.run_client("resume", RES)
        self.assertEqual(str(ctx.exception), "SuperJob answered 403 (code 403)")
        self.sj.answers[f"resumes/{RES}/"] = (403, {"error": {"code": 403, "message": "Ваша регистрация заблокирована",
                                                              "errors": [{"reason": "user_blocked_by_other_user",
                                                                          "reason_text": "Заблокирован коллегой",
                                                                          "user_name": "Иван Примеров"}]}})
        with self.assertRaises(S.SJError) as ctx:
            self.run_client("resume", RES)
        self.assertEqual(str(ctx.exception), "SuperJob answered 403 (code 403, user_blocked_by_other_user)")

    def test_non_positive_or_non_numeric_ids_raise_sj_error(self):
        for bad in ("abc", "0", "-5"):
            with self.assertRaises(S.SJError):
                self.run_client("resume", bad)
            with self.assertRaises(S.SJError):
                self.run_client("responses", bad)


    def test_a_fractional_id_is_refused_not_cut_to_another_candidate(self):
        # «12.7» or 12.7 cut to 12 would read the resume of someone else: refused before any request
        self.sign_in()
        for bad in (12.7, "12.7", True):
            with self.subTest(bad=bad):
                self.sj.calls.clear()
                with self.assertRaises(S.SJError):
                    self.run_client("resume", bad)
                with self.assertRaises(S.SJError):
                    self.run_client("responses", bad)
                self.assertEqual(self.sj.paths(), [])

class Shells(unittest.TestCase):
    def test_mcp_offers_the_three_tools_and_doctor_says_whether_it_is_set_up(self):
        from tests.test_mcp_server import READS
        self.assertTrue({"sj_vacancies", "sj_responses", "sj_resume"} <= READS)
        from recruiter import doctor
        from recruiter.boards.hh.oauth import HHConfig
        from tests.test_assess_tools import SETTINGS
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("RECRUITER_SJ_CLIENT_ID=cid\n", encoding="utf-8")
            _, lines = doctor.run(HHConfig.from_settings(SETTINGS, Path(tmp)), get_me=lambda cfg, a: (200, {}))
        self.assertTrue(any(line.startswith("⚠️ SuperJob (экспериментально): не хватает") for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
