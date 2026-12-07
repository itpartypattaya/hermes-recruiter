"""References: the recruiter asks people the candidate named, with the candidate's consent, and notes the answer.

The plugin never writes to a referee. It keeps three things, under the hh employer account (or under «local»
for a candidate from a file) and for 180 days at most:
- the consent: the recruiter's own record that the candidate agreed to have this person asked — for what, and
  how the consent was given (a message, a call, a form); without it no request is drafted and no answer noted;
- a draft of the request, for the recruiter to send themselves;
- the answer as the recruiter noted it, which a candidate summary then shows apart, dated and marked «со слов
  рекомендателя» — never mixed with facts quoted from the resume.
The recruiter deletes them when hiring ends or the candidate withdraws the consent.
"""
from __future__ import annotations

import re
import time
from datetime import datetime

from recruiter.boards.hh import client as hh

KEEP_SECONDS = 180 * 86400
LOCAL = "local"
MAX_NOTE = 3000
MAX_FIELD = 200
LABEL = re.compile(r"[^\x00-\x1f]{1,80}")         # any visible text the human names the candidate by


class ReferenceError_(ValueError):
    """A reference step that cannot be done as asked; the text says what to do."""


def candidate_key(resume_id: str | None, label: str | None) -> str:
    if bool(resume_id) == bool(label):
        raise ReferenceError_("name the candidate by resume_id (hh) or by label (a candidate from a file) — one of them")
    if resume_id:
        return f"hh-resume:{hh.seg(resume_id)}"
    label = " ".join(str(label).split())
    if not LABEL.fullmatch(label):
        raise ReferenceError_("label: up to 80 characters")
    return f"label:{label}"


def _field(value, name: str, required: bool = True, limit: int = MAX_FIELD) -> str:
    value = " ".join(str(value or "").split())
    if required and not value:
        raise ReferenceError_(f"{name} is required")
    if len(value) > limit:
        raise ReferenceError_(f"{name}: up to {limit} characters")
    return value


def notes_section(rows: list[dict]) -> str:
    """The answers of referees for a candidate summary, dated and marked as hearsay."""
    noted = [r for r in rows if r.get("note")]
    if not noted:
        return ""
    lines = ["", "## Отзывы рекомендателей (со слов рекомендателя, не из резюме)"]
    for r in noted:
        when = datetime.fromtimestamp(r["note_at"]).strftime("%Y-%m-%d")
        who = r["referee"] + (f", {r['organization']}" if r.get("organization") else "")
        lines.append(f"- {who} ({when}): {r['note']}")
    return "\n".join(lines) + "\n"


class References:
    def __init__(self, client: hh.HHClient | None, state, clock=time.time):
        self.client, self.state, self.clock = client, state, clock

    async def _owner(self, resume_id: str | None) -> str:
        if resume_id:
            if self.client is None:
                raise ReferenceError_("hh is not connected: name a candidate from a file by label")
            return await self.client.current_employer()
        return LOCAL

    async def consent(self, referee: str, purpose: str, evidence: str, resume_id: str | None = None,
                      label: str | None = None, organization: str | None = None) -> dict:
        key = candidate_key(resume_id, label)
        owner = await self._owner(resume_id)
        referee = _field(referee, "referee")
        self.state.references(owner, key, self.clock() - KEEP_SECONDS)       # what is past its time goes first
        self.state.save_consent(owner, key, referee, _field(organization, "organization", False),
                                _field(purpose, "purpose"), _field(evidence, "evidence (how the candidate agreed)"),
                                self.clock())
        return {"candidate": key, "referee": referee, "recorded": True,
                "next": "Consent recorded as the recruiter stated it. Draft the request with recruiter_reference_request "
                        "only for this referee; the recruiter sends it."}

    async def _row(self, owner: str, key: str, referee: str) -> dict:
        rows = {r["referee"]: r for r in self.state.references(owner, key, self.clock() - KEEP_SECONDS)}
        if referee not in rows:
            raise ReferenceError_(f"no consent of the candidate to ask «{referee}»: record it first with "
                                  "recruiter_reference_consent, after the candidate agreed")
        return rows[referee]

    async def request(self, referee: str, resume_id: str | None = None, label: str | None = None) -> dict:
        """The letter for the purpose the consent was given for — no other: a consent for one vacancy is not one for
        another. The recruiter adds the candidate's name when sending."""
        key = candidate_key(resume_id, label)
        owner = await self._owner(resume_id)
        row = await self._row(owner, key, _field(referee, "referee"))
        text = (f"Здравствуйте, {row['referee']}!\n\nКандидат указал(а) вас как рекомендателя и дал(а) согласие на "
                f"этот запрос. Мы рассматриваем кандидатуру: {row['purpose']}. Если вам удобно, "
                "ответьте, пожалуйста, на несколько вопросов:\n"
                "1. В какой период и в какой роли вы работали вместе?\n"
                "2. Какие сильные стороны вы бы отметили?\n"
                "3. Что стоит развивать?\n"
                "4. Рекомендовали бы вы этого человека снова?\n\nСпасибо!")
        return {"candidate": key, "referee": row["referee"], "purpose": row["purpose"], "text": text,
                "next": "Show the human the text; the human adds the candidate's name and sends it themselves. Then "
                        "note the answer with recruiter_reference_note."}

    async def note(self, referee: str, text: str, resume_id: str | None = None, label: str | None = None) -> dict:
        key = candidate_key(resume_id, label)
        owner = await self._owner(resume_id)
        referee = _field(referee, "referee")
        await self._row(owner, key, referee)
        if not self.state.save_reference_note(owner, key, referee, _field(text, "text", limit=MAX_NOTE), self.clock()):
            raise ReferenceError_(f"no consent of the candidate to ask «{referee}»")
        return {"candidate": key, "referee": referee, "noted": True,
                "next": "Noted. A candidate summary shows it apart, dated and marked «со слов рекомендателя»."}

    async def show(self, resume_id: str | None = None, label: str | None = None) -> dict:
        key = candidate_key(resume_id, label)
        owner = await self._owner(resume_id)
        rows = self.state.references(owner, key, self.clock() - KEEP_SECONDS)
        return {"candidate": key, "references": [
            {"referee": r["referee"], "organization": r["organization"], "purpose": r["purpose"],
             "evidence": r["evidence"], "consent_at": datetime.fromtimestamp(r["consent_at"]).strftime("%Y-%m-%d"),
             "note": r["note"]} for r in rows]}

    async def delete(self, resume_id: str | None = None, label: str | None = None, referee: str | None = None) -> dict:
        key = candidate_key(resume_id, label)
        owner = await self._owner(resume_id)
        gone, wiped = self.state.delete_references(owner, key, _field(referee, "referee", False) or None)
        out = {"candidate": key, "deleted": gone}
        if not wiped:
            out["warning"] = ("Deleted, but another process was reading the database: a copy of the deleted text stays "
                              "in its journal file until the next start of the toolkit wipes it.")
        return out
