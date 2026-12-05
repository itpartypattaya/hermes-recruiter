"""A fake hh.ru employer API that behaves like the specification, plus an aiohttp stand-in for it.

Answers come from tests/fixtures/hh. It checks the bearer token (a wrong one gets the "token expired"
answer of the spec), accepts a chat message only as the spec's ChatsCommonMessagePostText (text and a
UUID idempotency key, nothing else), answers a repeated idempotency key with 409 and keeps one message
(what hh does with a repeat is not documented; 409 is the harder case for the client), refuses the
deprecated negotiation messages, and runs stage actions only by their `actions[].url`.
"""
from __future__ import annotations

import copy
import json
import re
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from recruiter.boards.hh import client as C

FIXTURES = Path(__file__).parent / "fixtures" / "hh"
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
CHAT_FIELDS = {"text", "idempotency_key", "is_automated", "reply_to_message_id"}
R1, R2, R3 = ("d0d0d0d0d0d0d0d0d0d0d0d0d0d0a001", "d0d0d0d0d0d0d0d0d0d0d0d0d0d0a002",
              "d0d0d0d0d0d0d0d0d0d0d0d0d0d0a003")
EMPLOYER_ID = "900001"
# hh lists responses at most 50 a page: per_page 51 or 100 is a 400 bad_argument (live check, 06.12.2026)
NEGOTIATIONS_PER_PAGE = 50


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def error(name: str) -> tuple[int, dict]:
    data = fixture(f"errors/{name}.json")
    return data["status"], data["body"]


class FakeHH:
    def __init__(self):
        self.valid_token = "A1"
        self.refresh = "R1"
        self.negotiations = {nid: fixture(f"negotiation_{nid}.json") for nid in ("4000000001", "4000000002", "4000000003")}
        self.resumes = {R1: fixture("resume_full.json"), R3: fixture("resume_hidden_names.json")}
        self.vacancies = {"900000101": fixture("vacancy_900000101.json")}
        self.response_list = fixture("negotiations_response.json")   # the collection, paged like hh by page/per_page
        self.collection_index = fixture("negotiations_collections.json")   # GET /negotiations?vacancy_id=
        self.collection_lists: dict[str, dict] = {}       # other collections by name, paged the same way
        self.histories: dict[str, dict] = {}              # resume → /resumes/{id}/negotiations_history
        self.history_paid = True                          # hh gives the history only with paid API access
        self.search_items: list[dict] = []                # GET /vacancies, the public search
        self.searches: list[dict] = []
        self.chats: dict[int, list[dict]] = {7001: [], 7003: []}
        self.calls: list[tuple[str, str]] = []          # every request but /token: (method, path)
        self.writes: list[tuple[str, str, object]] = []  # POST/PUT/DELETE: (method, path, body)
        self.token_calls: list[dict] = []
        self.fail_next: dict[tuple[str, str], tuple[int, dict]] = {}   # (method, path regex) → one answer
        self.expire_on_next_chat_post = False
        self.token_delay = 0.0                            # seconds before the /token answer arrives
        self.me = fixture("me_employer.json")             # who is signed in; a test may switch the account
        # vacancy drafts and publication (spec: «Черновики вакансий», «Услуги работодателя»)
        self.vacancy_drafts = {"5000001": fixture("vacancy_draft_5000001.json")}
        self.duplicates: dict[str, dict] = {}             # draft → /duplicates answer; none found by default
        self.available = fixture("available_publications.json")
        self.available_asked: list[dict] = []
        self.active_asked: list[dict] = []
        self.new_vacancies: list[dict] = []               # published here: appear among the active vacancies
        self.keep_published_drafts = True                 # what hh does with a published draft is not documented
        self.next_draft_id = 5000002
        self.next_vacancy_id = 9000301
        self.areas = {"76": fixture("area_76.json")}      # GET /areas/{id}; another id is a bad argument
        self.professional_roles = fixture("professional_roles.json")
        self.now = None                                   # () → epoch for created_at of a published vacancy

    # ── dispatch ──────────────────────────────────────────────────────────────

    def handle(self, method: str, url: str, headers: dict, params=None, json_body=None, data=None):
        parts = urlsplit(url)
        assert f"{parts.scheme}://{parts.netloc}" == C.HH_BASE, url
        path = parts.path
        self.calls.append((method, path))
        if method in ("POST", "PUT", "DELETE"):
            self.writes.append((method, path, json_body if json_body is not None else data))
            if self.expire_on_next_chat_post and path.startswith("/common/chats/"):
                self.expire_on_next_chat_post = False
                self.valid_token = "A2"          # access expired between reading the response and posting
        if headers.get("Authorization") != f"Bearer {self.valid_token}":
            return error("token_expired")
        if not headers.get("HH-User-Agent"):
            return 400, {"errors": [{"type": "bad_user_agent", "value": "missing"}]}
        for (m, pattern), answer in list(self.fail_next.items()):
            if m == method and re.fullmatch(pattern, path):
                del self.fail_next[(m, pattern)]
                return answer
        return self.route(method, path, params or {}, json_body)

    def route(self, method, path, params, body):
        if method == "GET" and path == "/me":
            return 200, copy.deepcopy(self.me)
        if method == "GET" and path == f"/employers/{EMPLOYER_ID}/vacancies/active":
            return 200, self.active(params)
        if method == "GET" and path == f"/employers/{EMPLOYER_ID}/services/available_publications":
            self.available_asked.append(dict(params))
            return 200, copy.deepcopy(self.available)
        if path.startswith("/vacancies/drafts"):
            return self.vacancy_draft_route(method, path, body)
        if method == "GET" and path == "/professional_roles":
            return 200, copy.deepcopy(self.professional_roles)
        if method == "GET" and path == "/dictionaries":
            return 200, fixture("dictionaries.json")
        if method == "GET" and path.startswith("/areas/"):
            area = self.areas.get(path.removeprefix("/areas/"))
            return (200, copy.deepcopy(area)) if area else (400, {"request_id": "req-400", "errors": [
                {"type": "bad_argument", "value": "area_id"}]})
        if method == "GET" and path == "/negotiations":
            return 200, copy.deepcopy(self.collection_index)
        if method == "GET" and path == "/negotiations/response":
            return self.negotiation_page(self.response_list, params)
        if method == "GET" and path == "/vacancies":
            self.searches.append(dict(params))
            return 200, self.page_of({"items": self.search_items}, params)
        m = re.fullmatch(r"/negotiations/([a-z_]+)", path)
        if method == "GET" and m and m.group(1) in self.collection_ids():     # an empty collection lists nothing
            return self.negotiation_page(self.collection_lists.get(m.group(1), {"items": []}), params)
        m = re.fullmatch(r"/resumes/(\w+)/negotiations_history", path)
        if method == "GET" and m:
            if not self.history_paid:
                return 403, {"request_id": "req-403", "errors": [{"type": "forbidden"}]}
            return (200, copy.deepcopy(self.histories.get(m.group(1), {"vacancies": []})))                 if m.group(1) in self.resumes else error("resume_not_found")
        m = re.fullmatch(r"/negotiations/(\d+)", path)
        if method == "GET" and m:
            neg = self.negotiations.get(m.group(1))
            return (200, copy.deepcopy(neg)) if neg else error("resume_not_found")
        m = re.fullmatch(r"/resumes/(\w+)", path)
        if method == "GET" and m:
            res = self.resumes.get(m.group(1))
            return (200, copy.deepcopy(res)) if res else error("resume_not_found")
        m = re.fullmatch(r"/vacancies/(\d+)", path)
        if method == "GET" and m:
            vac = self.vacancies.get(m.group(1))
            return (200, copy.deepcopy(vac)) if vac else (404, {"request_id": "req-404",
                                                               "errors": [{"type": "not_found"}]})
        m = re.fullmatch(r"/resumes/(\w+)/download/[^/]+", path)
        if method == "GET" and m:
            return (200, b"%PDF-1.4 synthetic resume\n") if m.group(1) in self.resumes else error("resume_not_found")
        m = re.fullmatch(r"/common/chats/(\d+)/messages", path)
        if method == "POST" and m:
            return self.post_chat(int(m.group(1)), body)
        m = re.fullmatch(r"/negotiations/(\w+)/(\d+)", path)
        if method == "PUT" and m:
            return self.run_action(m.group(1), m.group(2))
        return 404, {"request_id": "req-404", "errors": [{"type": "not_found"}]}

    def collection_ids(self) -> set[str]:
        ids = set(self.collection_lists)
        for c in self.collection_index.get("collections") or []:
            ids.add(c["id"])
            ids.update(sub["id"] for sub in c.get("sub_collections") or [])
        return ids

    def response_page(self, params: dict) -> dict:
        return self.page_of(self.response_list, params)

    def negotiation_page(self, listing: dict, params: dict) -> tuple[int, dict]:
        if int(params.get("per_page", 20)) > NEGOTIATIONS_PER_PAGE:
            return 400, {"request_id": "req-400", "errors": [{"type": "bad_argument", "value": "per_page"}]}
        return 200, self.page_of(listing, params)

    @staticmethod
    def page_of(listing: dict, params: dict) -> dict:
        per_page, page = int(params.get("per_page", 20)), int(params.get("page", 0))   # hh's default page is 20
        items = listing["items"]
        out = {k: copy.deepcopy(v) for k, v in listing.items() if k != "items"}
        out.update(found=len(items), page=page, per_page=per_page, pages=-(-len(items) // per_page),
                   items=copy.deepcopy(items[page * per_page:(page + 1) * per_page]))
        return out

    def post_chat(self, chat_id: int, body):
        chat = self.chats.get(chat_id)
        if chat is None:
            return 404, {"request_id": "req-404", "errors": [{"type": "not_found"}]}
        if (not isinstance(body, dict) or set(body) - CHAT_FIELDS or not body.get("text")
                or not UUID_RE.match(str(body.get("idempotency_key", "")))):
            return error("chat_bad_request")
        if any(msg["idempotency_key"] == body["idempotency_key"] for msg in chat):
            return 409, {"request_id": "req-409", "errors": [{"type": "conflict", "value": "idempotency_key"}]}
        chat.append(dict(body))
        return 201, {"id": str(len(chat))}

    def run_action(self, action_id: str, nid: str):
        neg = self.negotiations.get(nid)
        if neg is None:
            return 404, {"request_id": "req-404", "errors": [{"type": "negotiations", "value": "topic_not_found"}]}
        action = next((a for a in neg["actions"] if a["id"] == action_id), None)
        if action is None or not action["enabled"]:
            return 403, {"request_id": "req-403", "errors": [{"type": "negotiations", "value": "wrong_state"}]}
        neg["employer_state"] = dict(action["resulting_employer_state"])
        return 204, None

    def active(self, params: dict) -> dict:
        """The active vacancies of the fixture and those published here; `text` searches the name."""
        self.active_asked.append(dict(params))
        listing = fixture("vacancies_active.json")
        listing["items"] = listing["items"] + copy.deepcopy(self.new_vacancies)
        text = str(params.get("text") or "").lower()
        if text:
            listing["items"] = [v for v in listing["items"] if text in str(v.get("name", "")).lower()]
        return self.page_of(listing, params)

    def vacancy_draft_route(self, method: str, path: str, body):
        if method == "POST" and path == "/vacancies/drafts":
            if not isinstance(body, dict) or not body.get("name"):
                return 400, {"request_id": "req-400", "errors": [{"type": "bad_json_data"}]}
            draft_id = str(self.next_draft_id)
            self.next_draft_id += 1
            if "vacancy_properties" in body:     # a publication type chosen: ready, as the spec's example
                saved = copy.deepcopy(self.vacancy_drafts["5000001"]) if "5000001" in self.vacancy_drafts else {}
            else:                                # none: as a live hh answered on 05.12 — not ready, nothing required
                saved = fixture("vacancy_draft_5000090.json")
            saved["meta_info"] = dict(saved.get("meta_info") or {}, draft_id=draft_id, scheduled_at=None,
                                      auto_publication=None)
            return 201, self.save_draft(draft_id, saved, body)
        m = re.fullmatch(r"/vacancies/drafts/(\w+)(/duplicates|/publish)?", path)
        if not m:
            return 404, {"request_id": "req-404", "errors": [{"type": "not_found"}]}
        draft_id, tail = m.group(1), m.group(2)
        draft = self.vacancy_drafts.get(draft_id)
        if draft is None:
            return 404, {"request_id": "req-404", "errors": [{"type": "not_found"}]}
        if method == "GET" and tail is None:
            return 200, copy.deepcopy(draft)
        if method == "PUT" and tail is None:
            if not isinstance(body, dict):
                return 400, {"request_id": "req-400", "errors": [{"type": "bad_json_data"}]}
            return 200, self.save_draft(draft_id, draft, body)
        if method == "GET" and tail == "/duplicates":
            return 200, copy.deepcopy(self.duplicates.get(draft_id, {"found": 0, "has_duplicates": False,
                                                                     "items": []}))
        if method == "POST" and tail == "/publish":
            return self.publish(draft_id, draft)
        return 404, {"request_id": "req-404", "errors": [{"type": "not_found"}]}

    def save_draft(self, draft_id: str, draft: dict, body: dict) -> dict:
        """POST/PUT of a draft: the fields are kept; `employer_service_id` only together with `vacancy_properties`
        (spec: ServicesEmployerServiceId), otherwise it is ignored and named in `ignored_fields`."""
        ignored = []
        fields = dict(body)
        if "employer_service_id" in fields and "vacancy_properties" not in fields:
            fields.pop("employer_service_id")
            ignored.append("employer_service_id")
        draft.update(copy.deepcopy(fields))
        self.vacancy_drafts[draft_id] = draft
        return {"id": draft_id, "name": draft.get("name"),
                "publication_ready": bool((draft.get("meta_info") or {}).get("publication_ready")),
                "ignored_fields": ignored, "validation_errors": []}

    def publish(self, draft_id: str, draft: dict):
        meta = draft.get("meta_info") or {}
        if meta.get("insufficient_publications") or meta.get("insufficient_quotas"):
            return 403, {"request_id": "req-403", "errors": [{"type": "vacancies", "value": "not_enough_purchased_services"}]}
        vacancy_id = str(self.next_vacancy_id)
        self.next_vacancy_id += 1
        now = self.now() if self.now else time.time()
        created = datetime.fromtimestamp(now, timezone(timedelta(hours=3))).strftime("%Y-%m-%dT%H:%M:%S%z")
        self.new_vacancies.append({"id": vacancy_id, "name": draft.get("name"), "created_at": created,
                                   "published_at": created, "area": (draft.get("areas") or [{}])[0],
                                   "manager": {"id": (draft.get("assigned_manager") or {}).get("id")},
                                   "counters": {"responses": 0, "unread_responses": 0}})
        if not self.keep_published_drafts:
            del self.vacancy_drafts[draft_id]
        return 201, {"vacancy_ids": [int(vacancy_id)]}

    def publish_writes(self, draft_id: str = "5000001") -> list:
        return [w for w in self.writes if w[0] == "POST" and w[1] == f"/vacancies/drafts/{draft_id}/publish"]

    def token(self, data: dict):
        self.token_calls.append(dict(data))
        if data.get("grant_type") != "refresh_token" or data.get("refresh_token") != self.refresh:
            return error("token_deactivated")
        self.refresh = "R2"
        return 200, {"access_token": self.valid_token, "token_type": "bearer", "expires_in": 1209600,
                     "refresh_token": "R2"}

    # ── views for assertions ──────────────────────────────────────────────────

    def chat_writes(self):
        return [(p, b) for m, p, b in self.writes if p.startswith("/common/chats/")]


class FakeResp:
    def __init__(self, status, body, delay=0.0):
        self.status = status
        self._body = body
        self._delay = delay

    async def read(self):
        if self._delay:
            import asyncio
            await asyncio.sleep(self._delay)
        if isinstance(self._body, bytes):
            return self._body
        return b"" if self._body is None else json.dumps(self._body, ensure_ascii=False).encode("utf-8")

    async def json(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeSession:
    def __init__(self, hh: FakeHH):
        self.hh = hh

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def close(self):
        pass

    def request(self, method, url, headers=None, params=None, json=None, data=None, allow_redirects=True):
        assert allow_redirects is False, "requests that carry the token must not follow redirects"
        return FakeResp(*self.hh.handle(method, url, headers or {}, params, json, data))

    def get(self, url, headers=None, params=None, allow_redirects=True):
        return self.request("GET", url, headers=headers, params=params, allow_redirects=allow_redirects)

    def post(self, url, data=None, headers=None, json=None, allow_redirects=True):
        assert allow_redirects is False, "requests that carry the token must not follow redirects"
        if url == f"{C.HH_BASE}/token":
            return FakeResp(*self.hh.token(data or {}), delay=self.hh.token_delay)
        return self.request("POST", url, headers=headers, json=json, data=data)


def fake_aiohttp(hh: FakeHH) -> types.ModuleType:
    module = types.ModuleType("aiohttp")
    module.ClientSession = lambda *a, **k: FakeSession(hh)
    module.ClientTimeout = lambda **k: k
    return module


def install(testcase, hh: FakeHH) -> None:
    """Replace aiohttp with the fake for the duration of a test."""
    from unittest import mock
    patcher = mock.patch.dict(sys.modules, {"aiohttp": fake_aiohttp(hh)})
    patcher.start()
    testcase.addCleanup(patcher.stop)
