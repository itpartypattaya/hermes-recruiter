"""Criteria cards of vacancies: stored versions, the user's edits, and a draft a model makes from the vacancy text.

A card belongs to a vacancy of an employer account. Every save is a new version, numbered by the store; a score
names the version it was computed with. The model only proposes: its draft comes back checked (a criterion about
a protected attribute is removed and listed, not passed on), and the user edits and saves it.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from recruiter.assess import Rejected
from recruiter.assess import comparison as C
from recruiter.assess.source import Source
from recruiter.assess.task import Prepared, bind, check_echo, new_task
from recruiter.core.scorecard import Card, CardError, apply_edits, forbidden_topic
from recruiter.core.state import State

PROMPT = "card.txt"


@dataclass(frozen=True)
class StoredCard:
    vacancy: str
    version: int
    card: Card

    @property
    def ref(self) -> dict:
        return {"vacancy": self.vacancy, "version": self.version, "digest": self.card.digest}


def save(state: State, employer: str, vacancy: str, card: Card, note: str | None = None,
         now: float | None = None) -> tuple[StoredCard, bool]:
    """(stored card, created). Saving what the latest version already holds creates no version."""
    if not isinstance(vacancy, str) or not vacancy.strip():
        raise CardError(["vacancy must be the hh vacancy id or another non-empty key"])
    version, created = state.save_card(employer, vacancy, card.to_dict(), card.digest,
                                       time.time() if now is None else now, note)
    return StoredCard(vacancy, version, card), created


def load(state: State, employer: str, vacancy: str, version: int | None = None) -> StoredCard | None:
    row = state.get_card(employer, vacancy, version)
    if row is None:
        return None
    return StoredCard(vacancy, row["version"], Card.from_dict(json.loads(row["body"])))


def history(state: State, employer: str, vacancy: str) -> list[dict]:
    return [dict(row) for row in state.card_versions(employer, vacancy)]


def edit(state: State, employer: str, vacancy: str, ops: list, note: str | None = None,
         now: float | None = None) -> StoredCard:
    """Apply the edits to the latest version and save the result as the next one."""
    latest = load(state, employer, vacancy)
    if latest is None:
        raise CardError([f"vacancy {vacancy!r} has no card yet: create one first"])
    return save(state, employer, vacancy, apply_edits(latest.card, ops), note, now)[0]


# ── a draft from the vacancy text ─────────────────────────────────────────────

@dataclass(frozen=True)
class CardDraft:
    card: Card
    dropped: list[str] = field(default_factory=list)   # removed by the code: protected attributes
    skipped: list[dict] = field(default_factory=list)  # left out by the model, with its reason


def _base_ref(base: Card | None) -> dict | None:
    return {"template": base.template, "digest": base.digest} if base else None


def prepare_card(vacancy: Source, base: Card | None = None) -> Prepared:
    """A task for the model: draft a card from the vacancy text, starting from a role template when given."""
    if vacancy.role != "vacancy":
        raise Rejected("wrong_task", "the source of a card draft must have the role vacancy")
    version = C.template_version(PROMPT)
    task = new_task("card", version, [vacancy], _base_ref(base))
    base_block = ""
    if base:
        base_json = json.dumps({k: v for k, v in base.to_dict().items() if k != "template"}, ensure_ascii=False,
                               indent=2)
        base_block = ("\nШаблон роли (возьми за основу; убери то, чего нет в вакансии, добавь то, что в ней есть):\n"
                      + base_json + "\n")
    prompt = C.fill(C.read_template(PROMPT).decode("utf-8"), {
        "{{TASK_ID}}": task.id,
        "{{BASE_NOTE}}": " (и из шаблона роли ниже, если он подходит к вакансии)" if base else "",
        "{{BASE_BLOCK}}": base_block,
        "{{VACANCY_DOC_ID}}": vacancy.ref,
        "{{VACANCY_VERSION_ID}}": vacancy.version,
        "{{VACANCY_TEXT}}": C.sanitize_source(vacancy.text),
    })
    return Prepared(task, prompt)


def submit_card(task, sources: list[Source], raw, base: Card | None = None) -> CardDraft:
    """The model's draft, checked. Criteria about protected attributes are removed and listed; a draft that is
    still not a valid card is Rejected with the reasons, for the model to retry."""
    bind(task, "card", sources, _base_ref(base))
    answer = C.parse_response(raw)
    errors = check_echo(answer, task, "card")
    if answer.get("schema_version") != C.SCHEMA_VERSION:
        errors.append(f"schema_version must be {C.SCHEMA_VERSION}")
    criteria = answer.get("criteria")
    if not isinstance(criteria, list):
        errors.append("criteria must be a list")
        criteria = []
    dropped, kept = [], []
    for item in criteria:
        topic = forbidden_topic(f"{item.get('label', '')}\n{item.get('hint', '')}") if isinstance(item, dict) else None
        if topic:
            dropped.append(f"«{item.get('label')}»: {topic} is not a selection criterion")
        else:
            kept.append(item)
    instructions = answer.get("instructions") or ""
    if isinstance(instructions, str) and forbidden_topic(instructions):
        dropped.append(f"instructions «{instructions}»: {forbidden_topic(instructions)} is not a selection criterion")
        instructions = ""
    skipped = [s for s in answer.get("skipped") or [] if isinstance(s, dict)]
    if errors:
        raise Rejected("invalid_output", errors)
    try:
        card = Card.from_dict({"title": answer.get("title"), "instructions": instructions, "criteria": kept,
                               "template": base.template if base else ""})
    except CardError as exc:
        raise Rejected("invalid_output", exc.reasons) from exc
    return CardDraft(card=card, dropped=dropped, skipped=skipped)
