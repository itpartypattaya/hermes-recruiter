"""Criteria card of a vacancy, and the score the code computes from a model's verdict on every criterion.

The user sets the criteria: a model may draft a card from the vacancy text and turn the user's words into edits,
but the card is checked here, and the score is computed here, so it means the same with any model.

Criterion kinds:
    knockout   a gate: clearly not met → the candidate is proposed for refusal; unclear → a human looks.
               It fires by itself only with a professional basis (BASES: location, work permit, licence,
               experience, education, language, schedule, salary); a free one ("other") always goes to a human.
    required   scored, with a weight
    preferred  scored, with a weight
    red_flag   not scored: present → shown to the human as a risk

Age (also as a range: "до 35 лет", "от 25 до 40"), gender, photo and appearance, marital status and children,
citizenship, nationality, race and religion are not criteria (the author's decisions): the same check refuses
them in a card, in a model's draft of a card and in whatever the model writes back (recruiter.assess). The
permission to work is a criterion. Age, when a resume states it, may sort a list; that happens outside the card.

Statuses: supported, partial, missing (the resume shows it is NOT met), conflicting (the resume contradicts it),
not_mentioned (the resume says nothing on it), insufficient (something is said, too little to judge). A status
that claims evidence counts only when EVERY quote the model gave was found in the source; the table:

    status          quotes found   scored criterion          knockout                    red_flag
    supported       all            100 % of the weight       passed                      present
    partial         all            50 % of the weight        human review                present
    missing /       all            0, counted in coverage    fired when the basis is     absent
      conflicting                                            professional and the quotes
                                                             lie in one place and speak
                                                             of the criterion; else review
    missing         none given     = not_mentioned           human review                absent
    any of above    not all        insufficient, review      human review                human review
    not_mentioned   —              not in coverage           human review                absent
    insufficient    —              not in coverage           human review                absent

Coverage is the share of the scored weight the resume speaks to (not "not mentioned", not "insufficient"); under
MIN_COVERAGE there is no score and the candidate goes to a human (the author's decision: silence is not a zero).
Otherwise the score is the weighted mean of the covered criteria, 0..100. Weights are relative: 3 and 1 mean 75 %
and 25 %.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from importlib import resources

KINDS = ("knockout", "required", "preferred", "red_flag")
SCORED = ("required", "preferred")
STATUSES = ("supported", "partial", "missing", "conflicting", "not_mentioned", "insufficient")
EVIDENCED = ("supported", "partial", "missing", "conflicting")      # need quotes
CREDIT = {"supported": 1.0, "partial": 0.5, "missing": 0.0, "conflicting": 0.0}
MIN_COVERAGE = 0.5
BASES = ("location", "work_permit", "license", "experience", "education", "language", "schedule", "salary", "other")
AUTO_BASES = BASES[:-1]                                              # a knockout may fire by itself

ID_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_CRITERIA = 20
MAX_LABEL = 200
MAX_HINT = 1000
MAX_INSTRUCTIONS = 2000
MAX_TITLE = 200

# Topics that are not criteria. The patterns aim at the candidate's attribute, not at a product ("женская одежда",
# "наливной пол", "товары для детей" pass), so a disguised wording can still slip by: the prompts say the same,
# and the scoring never looks at these attributes.
ORGANISATION = r"(?!\s+(компани|команд|рын|отрасл|направлени|бизнес|бренд|проект|сет|организаци|фирм|company|team))"
FORBIDDEN = [
    ("age", re.compile(
        r"возраст|лет от роду|не старше|не моложе|(старше|моложе)\s+\d|молод(ой|ая|ые|ого|ую|ых)\b" + ORGANISATION
        + r"|молод[её]жь\b|год(а)? рождения|дата рождения|\bг\.\s?р\.|пенсионер|\bage\b|\byoung\b" + ORGANISATION
        + r"|\bunder\s+\d\d\b", re.IGNORECASE)),
    ("citizenship", re.compile(
        r"гражданств|\bграждан(ин|ка|е)\b|\bпаспорт\w*\s+(рф|росси)|\bcitizen", re.IGNORECASE)),
    ("gender", re.compile(
        r"\bпол(а)?\s+(кандидата|сотрудника|соискателя)|(мужск|женск)(ого|ой|ий)\s+пол|\bпол\s*[:—-]\s*(муж|жен)|"
        r"\b(мужчин|женщин)(а|ы|у|е|ам|ами|ой)?\b|\bдевушк|\bпар(ень|ня|ней|ни|ням)\b|\bgender\b|\b(male|female)\b",
        re.IGNORECASE)),
    ("photo or appearance", re.compile(
        r"внешност|внешний вид|привлекательн|(наличие|с)\s+фото|фото\s+(в резюме|кандидата)|\bappearance\b|"
        r"\bphoto\b", re.IGNORECASE)),
    ("marital status or children", re.compile(
        r"семейн\w+\s+положени|замуж|\bженат|холост|(наличи\w+|без|есть)\s+дет(ей|и)\b|беремен|декрет|"
        r"\bmarital\b|\bchildren\b|\bpregnan", re.IGNORECASE)),
    ("nationality, race or religion", re.compile(
        r"национальност|славян|этническ|\bрас(а|ы|е|овой)\b|цвет\w* кожи|вероисповед|религи|\bnationality\b|"
        r"\bethnic|\brace\b|\breligio", re.IGNORECASE)),
]


class CardError(ValueError):
    """The card cannot be saved. `reasons` are short English lines for the model to relay or fix."""

    def __init__(self, reasons: list[str]):
        self.reasons = list(reasons)
        super().__init__("; ".join(self.reasons))


# "до 35 лет", "от 25 до 40": an age, unless the range itself counts experience, money, people or units: the unit
# word is the next word ("до 20 лет опыта", "от 20 до 30 менеджеров") or one of the two words before it in the same
# clause ("стаж от 20 лет", "оклад от 30 до 50"). A unit elsewhere in the clause does not count: "До 35 лет и опыт
# продаж" is an age (Codex review 4).
AGE_RANGE = re.compile(r"(?<!\d)(?:(?:до|от)\s*(\d{2})\s*(?:лет|года)\b|от\s*(\d{2})\s*до\s*(\d{2})(?!\d))",
                       re.IGNORECASE)
UNIT_AFTER = re.compile(r"опыт|стаж|практик|зарплат|оклад|доход|тыс|руб|₽|\$|%|чел|сотрудник|клиент|менеджер|"
                        r"аудитори|км|час|смен|дн|месяц|недел|заказ|сделк|объ[её]м|шт", re.IGNORECASE)
UNIT_BEFORE = re.compile(r"опыт|стаж|практик|зарплат|оклад|доход|бюджет", re.IGNORECASE)
NEXT_WORD = re.compile(r"\s*(?:(?:лет|года)\b)?\s*(\S*)", re.IGNORECASE)


def _age_range(text: str) -> bool:
    for m in AGE_RANGE.finditer(text):
        if not all(16 <= int(n) <= 75 for n in m.groups() if n):
            continue
        after = NEXT_WORD.match(text, m.end()).group(1)
        before = re.split(r"[,.;:\n()]", text[:m.start()])[-1].split()[-2:]
        if UNIT_AFTER.search(after) or any(UNIT_BEFORE.search(word) for word in before):
            continue
        return True
    return False


def forbidden_topic(text: str) -> str | None:
    """The protected attribute a text is about, or None. The one check for every place a criterion or a statement
    about a candidate comes from: the user, a model's draft, a model's answer."""
    text = text or ""
    for topic, pattern in FORBIDDEN:
        if pattern.search(text):
            return topic
    return "age" if _age_range(text) else None


def forbidden_reasons(places: list[tuple[str, object]]) -> list[str]:
    """Reasons for the strings among (where, text) that are about a protected attribute."""
    reasons = []
    for where, text in places:
        topic = forbidden_topic(text) if isinstance(text, str) else None
        if topic:
            reasons.append(f"{where}: {topic} is not a selection criterion; leave it out")
    return reasons


@dataclass(frozen=True)
class Criterion:
    id: str
    label: str
    kind: str
    weight: int = 0
    hint: str = ""
    basis: str = ""          # knockout only: one of BASES

    def to_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "kind": self.kind, "weight": self.weight, "hint": self.hint,
                "basis": self.basis}


@dataclass(frozen=True)
class Card:
    title: str
    criteria: tuple[Criterion, ...]
    instructions: str = ""
    template: str = ""

    def to_dict(self) -> dict:
        return {"title": self.title, "criteria": [c.to_dict() for c in self.criteria],
                "instructions": self.instructions, "template": self.template}

    @property
    def digest(self) -> str:
        canonical = json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @property
    def ids(self) -> list[str]:
        return [c.id for c in self.criteria]

    def criterion(self, criterion_id: str) -> Criterion:
        for c in self.criteria:
            if c.id == criterion_id:
                return c
        raise KeyError(criterion_id)

    @classmethod
    def from_dict(cls, data) -> Card:
        """A checked card; CardError lists everything that is wrong at once."""
        if not isinstance(data, dict):
            raise CardError(["the card must be an object"])
        errors = []
        title = _text(data.get("title"), "title", MAX_TITLE, errors, required=True)
        instructions = _text(data.get("instructions"), "instructions", MAX_INSTRUCTIONS, errors)
        template = data.get("template") or ""
        if not isinstance(template, str):
            errors.append("template must be a string")
            template = ""
        raw = data.get("criteria")
        if not isinstance(raw, list) or not raw:
            errors.append("criteria must be a non-empty list")
            raw = []
        if len(raw) > MAX_CRITERIA:
            errors.append(f"at most {MAX_CRITERIA} criteria")
        criteria, seen = [], set()
        for index, item in enumerate(raw):
            cid = item.get("id") if isinstance(item, dict) else None
            if isinstance(cid, str):
                if cid in seen:                             # named even when the first one has other problems
                    errors.append(f"criteria[{index}]: duplicate id {cid!r}")
                seen.add(cid)
            criterion = _criterion(item, f"criteria[{index}]", errors)
            if criterion is not None:
                criteria.append(criterion)
        for name, value in (("title", title), ("instructions", instructions)):
            topic = forbidden_topic(value)
            if topic:
                errors.append(f"{name}: {topic} is not a selection criterion; remove it")
        if errors:
            raise CardError(errors)
        return cls(title=title, criteria=tuple(criteria), instructions=instructions, template=template)


def _text(value, name: str, limit: int, errors: list, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        errors.append(f"{name} must be a string")
        return ""
    value = value.strip()
    if required and not value:
        errors.append(f"{name} must be a non-empty string")
    if len(value) > limit:
        errors.append(f"{name} is longer than {limit} characters")
    return value


def _criterion(item, prefix: str, errors: list) -> Criterion | None:
    if not isinstance(item, dict):
        errors.append(f"{prefix} must be an object")
        return None
    before = len(errors)
    cid = item.get("id")
    if not isinstance(cid, str) or not ID_RE.fullmatch(cid):
        errors.append(f"{prefix}.id must be snake_case latin: a-z, 0-9, _ (up to 64)")
    label = _text(item.get("label"), f"{prefix}.label", MAX_LABEL, errors, required=True)
    hint = _text(item.get("hint"), f"{prefix}.hint", MAX_HINT, errors)
    kind = item.get("kind")
    if kind not in KINDS:
        errors.append(f"{prefix}.kind must be one of {list(KINDS)}")
    weight = item.get("weight", 0)
    if kind in SCORED:
        if not isinstance(weight, int) or isinstance(weight, bool) or not 1 <= weight <= 100:
            errors.append(f"{prefix}.weight must be an integer 1..100 for a {kind} criterion")
    else:
        weight = 0                          # a gate or a flag has no weight
    basis = ""
    if kind == "knockout":
        basis = item.get("basis") or "other"           # without a professional basis it never fires by itself
        if basis not in BASES:
            errors.append(f"{prefix}.basis must be one of {list(BASES)}")
    topic = forbidden_topic(f"{label}\n{hint}")
    if topic:
        errors.append(f"{prefix}: {topic} is not a selection criterion; remove it")
    if len(errors) > before:
        return None
    return Criterion(id=cid, label=label, kind=kind, weight=weight, hint=hint, basis=basis)


# ── edits ─────────────────────────────────────────────────────────────────────

EDITABLE = ("label", "kind", "weight", "hint", "basis")


def apply_edits(card: Card, ops: list) -> Card:
    """A new card with the edits applied in order. An edit is one of:
        {"op": "add", "criterion": {...}}
        {"op": "update", "id": "...", "set": {"label"|"kind"|"weight"|"hint"|"basis": ...}}
        {"op": "remove", "id": "..."}
        {"op": "title", "text": "..."}       {"op": "instructions", "text": "..."}
    Ids stay as they are, so results of different versions can be compared criterion by criterion."""
    if not isinstance(ops, list) or not ops:
        raise CardError(["edits must be a non-empty list"])
    data = card.to_dict()
    criteria = data["criteria"]
    errors = []
    for index, op in enumerate(ops):
        name = op.get("op") if isinstance(op, dict) else None
        ids = [c["id"] for c in criteria]
        if name == "add":
            if not isinstance(op.get("criterion"), dict):
                errors.append(f"edits[{index}]: add needs a criterion object")
            elif op["criterion"].get("id") in ids:
                errors.append(f"edits[{index}]: criterion {op['criterion'].get('id')!r} exists; use update")
            else:
                criteria.append(dict(op["criterion"]))
        elif name in ("update", "remove"):
            if op.get("id") not in ids:
                errors.append(f"edits[{index}]: no criterion {op.get('id')!r}; the card has {ids}")
            elif name == "remove":
                criteria.pop(ids.index(op["id"]))
            else:
                changes = op.get("set")
                if not isinstance(changes, dict) or not changes or set(changes) - set(EDITABLE):
                    errors.append(f"edits[{index}]: set must change some of {list(EDITABLE)}")
                else:
                    criteria[ids.index(op["id"])].update(changes)
        elif name in ("title", "instructions"):
            data[name] = op.get("text")
        else:
            errors.append(f"edits[{index}]: op must be add, update, remove, title or instructions")
    if errors:
        raise CardError(errors)
    return Card.from_dict(data)


# ── role templates ────────────────────────────────────────────────────────────

def templates() -> dict[str, str]:
    """{template id: title} of the role templates shipped with the package."""
    out = {}
    for entry in resources.files("recruiter.core").joinpath("card_templates").iterdir():
        if entry.name.endswith(".json"):
            out[entry.name[:-5]] = json.loads(entry.read_text(encoding="utf-8"))["title"]
    return dict(sorted(out.items()))


def template(template_id: str) -> Card:
    if template_id not in templates():
        raise CardError([f"no template {template_id!r}; there are {list(templates())}"])
    entry = resources.files("recruiter.core").joinpath("card_templates", f"{template_id}.json")
    data = json.loads(entry.read_text(encoding="utf-8"))
    data["template"] = template_id
    return Card.from_dict(data)


# ── score ─────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Judgement:
    """What the model said about one criterion, and what the code found of its quotes in the source."""
    status: str
    quotes: int = 0           # quotes the model gave
    found: int = 0            # of them found in the source
    one_place: bool = True    # the quotes found lie in one element of the source (one job, one section)
    related: bool = True      # the quotes share a word with the label or the hint of the criterion

    @property
    def grounded(self) -> bool:
        """Every quote the model gave was found; at least one was given."""
        return self.quotes > 0 and self.found == self.quotes


WORD = re.compile(r"[0-9a-zа-яё]+", re.IGNORECASE)
# Stems of words every resume line or criterion may carry ("Опыт работы:", "Должность:", "Период:").
NO_SIGNAL = {"опыт", "работ", "есть", "налич", "должн", "перио", "более", "менее"}


def stems(text: str) -> set[str]:
    """Crude stems: the first five letters of words of three letters or more (or with a digit)."""
    words = (w.lower().replace("ё", "е") for w in WORD.findall(text or ""))
    return {w[:5] for w in words if len(w) >= 3 or any(ch.isdigit() for ch in w)} - NO_SIGNAL


def related(criterion: Criterion, quotes: list[str]) -> bool:
    """The quotes speak of the criterion at least by one word. A proxy, not a proof of meaning: it keeps a refusal
    from resting on a line about something else."""
    return bool(stems(f"{criterion.label} {criterion.hint}") & stems(" ".join(quotes)))


@dataclass(frozen=True)
class CriterionScore:
    id: str
    label: str
    kind: str
    weight: int
    share: float | None      # % of the scored weight; None for knockout and red_flag
    model_status: str
    status: str              # after the quote check
    review: str | None       # why a human should look, or None


@dataclass(frozen=True)
class Scorecard:
    score: int | None
    coverage: float | None   # share of the scored weight with a usable status, 0..1; None without scored criteria
    knocked_out: list[str] = field(default_factory=list)
    review: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    criteria: list[CriterionScore] = field(default_factory=list)

    @property
    def low_coverage(self) -> bool:
        """The resume speaks to less than MIN_COVERAGE of the scored weight: no score, a human looks."""
        return self.coverage is not None and self.score is None

    @property
    def outcome(self) -> str:
        """knockout | review | scored | unscored (a card without weighted criteria): a label to sort and filter by,
        not a decision."""
        if self.knocked_out:
            return "knockout"
        if self.review or self.low_coverage:
            return "review"
        return "unscored" if self.score is None else "scored"


# review reasons
NO_QUOTE = "no_quote"                  # the model claims evidence, and not all of it was found in the source
UNCLEAR = "unclear"                    # a knockout that is neither clearly met nor clearly failed
SCATTERED = "scattered"                # a knockout resting on quotes from different places of the source
UNRELATED = "unrelated"                # a knockout resting on quotes that do not speak of the criterion
FREE = "free_criterion"                # a knockout without a professional basis never fires by itself


def score(card: Card, judgements: dict[str, Judgement]) -> Scorecard:
    """The score of a card from the model's judgements. The set of criteria must be exactly the card's."""
    if set(judgements) != set(card.ids):
        raise ValueError("judgements must cover exactly the criteria of the card")
    total = sum(c.weight for c in card.criteria if c.kind in SCORED)
    rows, knocked_out, review, flags = [], [], [], []
    covered_weight, earned = 0, 0.0
    for c in card.criteria:
        j = judgements[c.id]
        if j.status not in STATUSES:
            raise ValueError(f"unknown status {j.status!r}")
        status, reason = j.status, None
        if status in EVIDENCED and not j.grounded:
            if status == "missing" and j.quotes == 0:
                status = "not_mentioned"                   # silence is not "explicitly not met"
            else:
                status, reason = "insufficient", NO_QUOTE
        if c.kind in SCORED:
            if status in CREDIT:
                covered_weight += c.weight
                earned += c.weight * CREDIT[status]
        elif c.kind == "knockout":
            if status in ("missing", "conflicting"):
                if c.basis not in AUTO_BASES:
                    reason = FREE
                elif not j.one_place:
                    reason = SCATTERED
                elif not j.related:
                    reason = UNRELATED
                else:
                    knocked_out.append(c.id)
            elif status != "supported":
                reason = reason or UNCLEAR
        elif status in ("supported", "partial"):          # red_flag with a quote found
            flags.append(c.id)
        if reason:
            review.append(c.id)
        share = round(100 * c.weight / total, 1) if c.kind in SCORED and total else None
        rows.append(CriterionScore(id=c.id, label=c.label, kind=c.kind, weight=c.weight, share=share,
                                   model_status=j.status, status=status, review=reason))
    coverage = covered_weight / total if total else None
    value = None
    if coverage is not None and coverage >= MIN_COVERAGE and covered_weight:
        value = int(100 * earned / covered_weight + 0.5)
    return Scorecard(score=value, coverage=coverage, knocked_out=knocked_out, review=review, flags=flags,
                     criteria=rows)
