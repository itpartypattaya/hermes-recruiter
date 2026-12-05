"""SuperJob, experimental and read only (plan v0.5; Codex's design advice).

Requirements:
- Nothing without the app's settings or without signing in: the error says what to do.
- Sign-in by the code flow: the code is swapped by POST (the secret never sits in a URL); the tokens are saved
  with their expiry; every request carries the app's key (X-Api-App-Id) and the access token.
- A token about to expire is renewed under the inter-process lock; a 401 renews once and retries; when another
  process renewed meanwhile, its tokens are used; a refused renewal keeps the old pair and says «sign in again».
- Errors show the status and SuperJob's error code only — never a token, the secret or a URL.
- Read only: the vacancies of the signed-in user (all but archived), the responses to a vacancy and a resume —
  without contacts and photo (in the nested resume of a response too); paid contact opening is never called.
  No contact gets out under a field name this adapter does not know («other_contacts», «socialProfiles») or inside
  a text: a phone or a handle in the resume's text or in a cover letter is cut out (Codex's review).
- A list without «objects», or with something other than objects in it, is a format error; an empty «objects» is
  «no responses»; «more» says whether the list is complete; a cover letter comes as a string or as a list.
- A token answer without a usable lifetime is kept without an expiry (renewed on a 401), not a crash and not a
  renewal before every request.
- MCP offers sj_vacancies, sj_responses, sj_resume; doctor says whether SuperJob is set up.
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from recruiter.boards.superjob import client as S

VAC, RES = str(48_000_001), str(47_000_001)
USER = {"id": 46_000_001, "firstname": "Мария", "lastname": "Пример", "is_hr": True}
RESUME = {"id": 47_000_001, "firstname": "Алексей", "lastname": "Примеров", "profession": "Менеджер по продажам",
          "town": {"title": "Ростов-на-Дону"}, "phone1": "+7 (000) 000-00-41", "email": "candidate@example.com",
          "photo": "https://example.com/p.jpg", "contacts": "Telegram: @candidate", "experience": {"id": 3},
          "work_history": [{"name": "ООО «Пример»", "profession": "Менеджер", "yearbeg": 2019, "monthbeg": 2}]}


class FakeSJ:
    """SuperJob as the adapter sees it; answers by path."""

    def __init__(self):
        self.calls = []
        self.answers = {}               # path → (status, body) or a list of them in turn
        self.token = {"access_token": "AT1", "refresh_token": "RT1", "expires_in": 86400}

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
        status, body = answer
        outer = self

        class Resp:
            async def read(self):
                return json.dumps(body, ensure_ascii=False).encode("utf-8") if not isinstance(body, bytes) else body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False
        Resp.status = status
        outer.last = Resp
        return Resp()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cfg = S.SJConfig(self.home, "cid", "app-secret-0123", "https://example.com/sj")
        self.sj = FakeSJ()
        self.now = 1_800_000_000.0

    def run_client(self, method, *args, cfg=None):
        async def go():
            async with S.SJClient(cfg or self.cfg, session_factory=self.sj, clock=lambda: self.now) as c:
                return await getattr(c, method)(*args)
        return asyncio.run(go())

    def sign_in(self, expires_in=86400):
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
        self.run_client("exchange", "the-code")
        [call] = self.sj.calls
        self.assertEqual((call["method"], call["path"]), ("POST", "oauth2/access_token/"))
        self.assertEqual(call["data"]["code"], "the-code")
        self.assertNotIn("app-secret-0123", call["url"])
        kept = S.read_tokens(self.cfg.tokens_file)
        self.assertEqual((kept["access_token"], kept["expires_at"]), ("AT1", self.now + 86400))
        self.assertIn("www.superjob.ru/authorize/?client_id=cid", S.authorize_url(self.cfg))

    def test_a_token_without_a_usable_lifetime_is_kept_without_an_expiry(self):
        for lifetime in ("сутки", None):
            with self.subTest(lifetime=lifetime):
                self.sj.calls.clear()
                self.sj.token = {"access_token": "AT1", "refresh_token": "RT1", "expires_in": lifetime}
                self.run_client("exchange", "the-code")
                self.assertIsNone(S.read_tokens(self.cfg.tokens_file)["expires_at"])
                self.run_client("me")
                self.assertEqual([c["path"] for c in self.sj.calls], ["oauth2/access_token/", "user/current/"])

    def test_every_request_carries_the_app_key_and_the_token(self):
        self.sign_in()
        self.run_client("me")
        headers = self.sj.calls[-1]["headers"]
        self.assertEqual((headers["X-Api-App-Id"], headers["Authorization"]), ("app-secret-0123", "Bearer AT0"))
        self.assertFalse(self.sj.calls[-1]["redirects"])


class Renewal(Base):
    def test_a_token_about_to_expire_is_renewed_first(self):
        self.sign_in(expires_in=60)
        self.run_client("me")
        self.assertEqual([c["path"] for c in self.sj.calls], ["oauth2/refresh_token/", "user/current/"])
        self.assertEqual(self.sj.calls[-1]["headers"]["Authorization"], "Bearer AT1")
        self.assertEqual(S.read_tokens(self.cfg.tokens_file)["access_token"], "AT1")

    def test_a_401_renews_once_and_retries(self):
        self.sign_in()
        self.sj.answers["user/current/"] = [(401, {"error": {"code": 401}}), (200, USER)]
        self.assertEqual(self.run_client("me")["id"], USER["id"])
        self.assertEqual([c["path"] for c in self.sj.calls], ["user/current/", "oauth2/refresh_token/", "user/current/"])

    def test_tokens_another_process_renewed_are_used(self):
        self.sign_in(expires_in=60)
        stale = S.read_tokens(self.cfg.tokens_file)
        S.save_tokens(self.cfg.tokens_file, {"access_token": "AT9", "refresh_token": "RT9", "expires_in": 86400}, self.now)

        async def go():
            async with S.SJClient(self.cfg, session_factory=self.sj, clock=lambda: self.now) as c:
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


class Reading(Base):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def test_vacancies_of_the_signed_in_user_all_but_archived(self):
        self.sj.answers["hr/vacancies/"] = (200, {"objects": [{"id": 48_000_001, "profession": "РОП",
                                                               "town": {"title": "Москва"}}], "total": 1, "more": False})
        out = self.run_client("vacancies")
        self.assertEqual((out["items"][0]["profession"], out["complete"]), ("РОП", True))
        params = self.sj.calls[-1]["params"]
        self.assertEqual((params["status"], params["id_user"]), ("all_not_archive", USER["id"]))

    def test_responses_without_contacts_and_both_forms_of_a_cover_letter(self):
        nested = dict(RESUME)
        self.sj.answers[f"resumes/received/{VAC}/"] = (200, {"objects": [
            {"resume": nested, "events": [{"date_event": 1_800_000_000}], "cover_letter": "Хочу у вас работать."},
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

    def test_a_resume_without_contacts_and_nothing_paid_or_written(self):
        self.sj.answers[f"resumes/{RES}/"] = (200, RESUME)
        out = self.run_client("resume", RES)
        self.assertEqual(out["profession"], "Менеджер по продажам")
        for key in ("phone1", "email", "photo", "contacts"):
            self.assertNotIn(key, out)
        self.assertTrue(all(c["method"] == "GET" for c in self.sj.calls))
        self.assertFalse(any("/open" in c["path"] or "/buy" in c["path"] for c in self.sj.calls))

    def test_an_error_shows_the_status_and_code_only(self):
        self.sj.answers[f"resumes/{RES}/"] = (403, {"error": {"code": 403, "message": "Резюме Алексей Примеров скрыто"}})
        with self.assertRaises(S.SJError) as ctx:
            self.run_client("resume", RES)
        self.assertEqual(str(ctx.exception), "SuperJob answered 403 (code 403)")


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
