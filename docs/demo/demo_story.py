"""The demo's story: the real MCP server of this repo on a fake hh.ru with invented candidates.

Everything the demo shows comes out of `run()`: the tools are called through an in-memory MCP session
(`mcp.client.Client`), hh.ru is the fake of the tests (tests/_fakehh.py), and the data are the synthetic fixtures
of tests/fixtures/hh with a few invented edits below. Only the model is canned: in a real session the harness's
own model answers the fit tasks; here the answers are written in `VERDICTS`, one of them with a quote that is
not in the resume, as a model may invent one. The score, the check of every quote, the knock-out, the shortlist,
the draft and the human's approval are the program's.
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pypdf import PdfReader  # noqa: E402

from tests._fakehh import R1, R2, R3, FakeHH, fake_aiohttp, fixture  # noqa: E402

VACANCY = "900000101"
N1, N2, N3 = "4000000001", "4000000002", "4000000003"
CLIENT = "demo-client"
SETTINGS = {"HH_CLIENT_ID": "demo", "HH_CLIENT_SECRET": "demo", "HH_USER_AGENT": "hermes-recruiter-demo/1.0 (demo@example.com)"}
BRAND = ROOT / "docs" / "brand-demo" / "brand.json"

ASK = "Разбери отклики на вакансию «Менеджер по продажам стройматериалов»"
INVITE_ASK = "Пригласи Алексея на звонок"
TEXT = "Алексей, добрый день! Спасибо за отклик. Приглашаем на звонок на 20 минут — удобно в четверг в 11:00?"

CARD = {
    "title": "Менеджер по продажам стройматериалов",
    "instructions": "Смотри на продажи компаниям.",
    "criteria": [
        {"id": "location", "label": "Работа в Ростове-на-Дону", "kind": "knockout", "basis": "location",
         "hint": "Город в резюме или готовность к переезду."},
        {"id": "b2b", "label": "Продажи B2B", "kind": "required", "weight": 60, "hint": "Продажи компаниям."},
        {"id": "materials", "label": "Знание стройматериалов", "kind": "preferred", "weight": 40},
    ],
}

# The canned model: (status, quotes, explanation) per criterion, and a verdict, by resume.
INVENTED = "Продавала сухие строительные смеси застройщикам."     # not in Marina's resume
VERDICTS = {
    R1: ({"location": ("supported", ["Город: Ростов-на-Дону"], "Живёт в Ростове-на-Дону."),
          "b2b": ("supported", ["B2B-продажи стройматериалов, план 4 млн ₽ в месяц."], "Продаёт компаниям с 2019 года."),
          "materials": ("supported", ["Продаю стройматериалы застройщикам и подрядчикам."], "Продаёт тот же товар.")},
         "Продаёт стройматериалы компаниям с планом 4 млн ₽ в месяц."),
    R2: ({"location": ("supported", ["Город: Ростов-на-Дону"], "Живёт в Ростове-на-Дону."),
          "b2b": ("partial", ["около 30 % выручки — корпоративные клиенты"], "Часть продаж — компаниям."),
          "materials": ("supported", [INVENTED], "Продавала стройматериалы.")},
         "Розница с долей корпоративных клиентов."),
    R3: ({"location": ("conflicting", ["Город: Краснодар", "Переезд: не готов к переезду"], "Живёт в Краснодаре, переезд не рассматривает."),
          "b2b": ("supported", ["B2B-продажи стройматериалов, план 4 млн ₽ в месяц."], "Продаёт компаниям."),
          "materials": ("supported", ["Продаю стройматериалы застройщикам и подрядчикам."], "Продаёт тот же товар.")},
         "Сильный опыт, но другой город без переезда."),
}

RESUME_OF = re.compile(r"document_id=hh-resume:(\w+)")
CRITERION = re.compile(r"^- \[(?P<kind>[^\]]+)\] (?P<label>[^:]+): (?P<status>[^.]+)\.")
QUOTE = re.compile(r"^\s+«(?P<quote>.+)»(?P<missing> ⚠ не найдена в резюме)?$")


def world() -> FakeHH:
    """The fake hh with three responses to the vacancy and the invented edits of the demo."""
    hh = FakeHH()
    marina = copy.deepcopy(fixture("resume_full.json"))
    marina.update(id=R2, first_name="Марина", last_name="Выдумкина", title="Специалист по продажам",
                  total_experience={"months": 30}, skills="Подбираю мебель для офисов и гостиниц, веду договоры.")
    marina["experience"] = [{**marina["experience"][0], "company": "ООО «Мебель-Пример»", "position": "Специалист по продажам",
                             "start": "2022-06-01",
                             "description": "Продажи мебели в салоне, около 30 % выручки — корпоративные клиенты."}]
    hh.resumes[R2] = marina
    krasnodar = {"id": "53", "name": "Краснодар", "url": "https://api.hh.ru/areas/53"}
    hh.resumes[R3]["area"] = krasnodar
    hh.resumes[R3]["relocation"] = {"type": {"id": "no_relocation", "name": "не готов к переезду"}, "area": []}
    for item in [*hh.response_list["items"], *hh.negotiations.values()]:
        if str(item["id"]) == N3:
            item["resume"]["area"] = krasnodar
    return hh


def fit_answer(prompt: str) -> dict:
    task = re.search(r'"task_id": "([0-9a-f]{24})"', prompt).group(1)
    criteria, verdict = VERDICTS[RESUME_OF.search(prompt).group(1)]
    return {"schema_version": "1.0", "kind": "fit", "task_id": task, "score": None, "score_is_advisory": True,
            "criteria": [{"criterion_id": cid, "evidence_status": status, "explanation": why, "quotes": quotes}
                         for cid, (status, quotes, why) in criteria.items()],
            "verdict": verdict, "findings": [], "insufficient_evidence": [], "warnings": []}


def criteria_of(report: str) -> list[dict]:
    """The criteria block of a fit report, as the human reads it: label, kind, status and every quote with
    whether the program found it in the resume."""
    out = []
    for line in report.splitlines():
        if m := CRITERION.match(line):
            out.append({**m.groupdict(), "quotes": []})
        elif out and (q := QUOTE.match(line)):
            out[-1]["quotes"].append({"text": q["quote"], "found": not q["missing"]})
    return out


def _text(result) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content)


async def _session(server, hh: FakeHH, story: dict) -> None:
    from mcp.client import Client
    from mcp.types import ElicitResult, Implementation

    async def human(context, params):
        """The human reads the server's own question in the client and ticks the box."""
        story["question"] = params.message
        story["writes_while_asked"] = len(hh.writes)
        return ElicitResult(action="accept", content={"send": True})

    async with Client(server, client_info=Implementation(name=CLIENT, version="1.0"),
                      elicitation_callback=human) as client:
        async def call(name: str, args: dict) -> dict:
            result = await client.call_tool(name, args)
            if result.is_error:
                raise RuntimeError(f"{name}: {_text(result)}")
            return json.loads(_text(result))

        story["responses"] = (await call("hh_responses", {"vacancy_id": VACANCY}))["items"]
        story["card"] = (await call("recruiter_card_save", {"vacancy_id": VACANCY, "card": CARD}))["card"]
        queue = await call("recruiter_score_queue", {"vacancy_id": VACANCY})
        story["fits"] = []
        for item in queue["items"]:
            task = await call("recruiter_fit_prepare", {"negotiation_id": item["negotiation_id"]})
            fit = await call("recruiter_submit", {"task_id": task["task_id"], "answer": fit_answer(task["prompt"])})
            story["fits"].append({"negotiation_id": item["negotiation_id"], "candidate": item["candidate"],
                                  "score": fit["score"], "coverage": fit["coverage"], "outcome": fit["outcome"],
                                  "review": fit["review"], "knocked_out": fit["knocked_out"],
                                  "criteria": criteria_of(fit["report"]), "report": fit["report"]})
        story["matrix"] = await call("recruiter_matrix", {"vacancy_id": VACANCY})
        story["shortlist"] = await call("recruiter_shortlist", {"vacancy_id": VACANCY, "format": "pdf"})
        story["draft"] = await call("hh_message_draft", {"negotiation_id": N1, "text": TEXT})
        story["writes_after_draft"] = len(hh.writes)
        story["sent"] = await call("hh_message_confirm", {"draft_id": story["draft"]["draft_id"], "negotiation_id": N1,
                                                          "text": TEXT})


async def _read_only(server) -> str:
    """What a client the owner did not enable gets for a confirm: the refusal, and nobody is asked."""
    from mcp.client import Client
    from mcp.types import Implementation

    async with Client(server, client_info=Implementation(name="some-client", version="1.0")) as client:
        draft = json.loads(_text(await client.call_tool("hh_message_draft", {"negotiation_id": N1, "text": TEXT})))
        result = await client.call_tool("hh_message_confirm", {"draft_id": draft["draft_id"], "negotiation_id": N1,
                                                               "text": TEXT})
    if not result.is_error:
        raise RuntimeError("a client nobody enabled was able to send")
    return _text(result)


def run() -> dict:
    """Play the demo through the real server and return what every scene shows."""
    hh = world()
    story: dict = {"ask": ASK, "invite_ask": INVITE_ASK, "text": TEXT}
    with mock.patch.dict(sys.modules, {"aiohttp": fake_aiohttp(hh)}), tempfile.TemporaryDirectory() as tmp:
        from recruiter.boards.hh.oauth import HHConfig
        from recruiter.core.state import State
        from recruiter.mcp.server import build_server
        from recruiter.service import RecruiterService

        home = Path(tmp)
        (home / "hh_tokens.json").write_text(json.dumps({"access_token": hh.valid_token, "refresh_token": hh.refresh}),
                                             encoding="utf-8")
        (home / "brand").mkdir()
        shutil.copy(BRAND, home / "brand" / "brand.json")
        state = State(home / "state.sqlite")
        try:
            service = RecruiterService(HHConfig.from_settings(SETTINGS, home), state=state)
            story["read_only"] = asyncio.run(_read_only(build_server(service)))
            story["writes_read_only"] = len(hh.writes)
            asyncio.run(_session(build_server(service, confirm_clients=frozenset({CLIENT})), hh, story))
            pdf = Path(story["shortlist"]["file"])
            story["shortlist"]["pdf_text"] = "\n".join(page.extract_text() for page in PdfReader(pdf).pages)
            story["shortlist"]["file"] = pdf.name
        finally:
            state.close()
    story["chat"] = [m["text"] for m in hh.chats[7001]]
    story["brand"] = json.loads(BRAND.read_text(encoding="utf-8"))
    return story


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(run(), ensure_ascii=False, indent=2))
