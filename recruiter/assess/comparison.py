"""Comparison summary, schema 1.0: parse, validate and ground a model's answer for a pair of documents.

A comparison puts two sources side by side (resume and vacancy, two resumes, interview and vacancy...). The
model returns one JSON object: criteria with an evidence status each, findings with verbatim quotes from both
sources (or a reason why a side has none), facts it lacks evidence for, warnings. This module:

- builds the prompt in one pass, so a marker typed inside a document is not expanded into another source;
- parses the answer (between the summary markers, or a bare JSON object);
- clips oversized lists and strings with a warning instead of dropping the whole answer;
- validates the structure; the rules that keep a comparison of two people neutral (no score, no ranking
  findings) and the arithmetic of the score where the code checks it;
- grounds every quote in the immutable source text: the offsets are the code's, never the model's; a quote that
  is not in the text is a quality warning, not a confirmed fact;
- renders a plain-text report from the checked summary only.

Validation reasons are English lines for the model to fix on a retry; the report is for the recruiter, in Russian.
"""
from __future__ import annotations

import hashlib
import json
import re
from importlib import resources

from recruiter.assess import Rejected
from recruiter.core.grounding import locate

SCHEMA_VERSION = "1.0"

# Lists and strings above the schema limits are clipped with a warning: an oversized tail does not hide the rest.
LIMITS = {"criteria": 20, "sections": 12, "findings": 30, "insufficient_evidence": 30, "warnings": 30}
STR_CLIP = 2000
KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")

START = "<<<СВЕРКА-СВОДКА>>>"
END = "<<<КОНЕЦ СВОДКИ>>>"
MAX_SUMMARY_CHARS = 64_000
MAX_PROMPT_CHARS = 400_000

CATEGORIES = {"requirement_gap", "contradiction", "omission", "clarification", "unsupported_claim"}
SEVERITIES = {"low", "medium", "high", "critical"}
EVIDENCE_STATUSES = {"supported", "partial", "missing", "conflicting", "insufficient"}

# kind -> ((left role, document types it accepts), (right role, ...))
KINDS = {
    "resume_vacancy": (("resume", {"resume"}), ("vacancy", {"vacancy", "profile"})),
    "resume_interview": (("resume", {"resume"}), ("interview", {"interview"})),
    "interview_vacancy": (("interview", {"interview"}), ("vacancy", {"vacancy", "profile"})),
    "resume_resume": (("resume_a", {"resume"}), ("resume_b", {"resume"})),
    "interview_interview": (("interview_a", {"interview"}), ("interview_b", {"interview"})),
}

# Two different people are compared: they need not say the same things, so only neutral findings are allowed,
# and no number may rank them: neither the total score, nor a criterion score, nor a section value.
NEUTRAL_FINDING_KINDS = {"resume_resume", "interview_interview"}
NEUTRAL_CATEGORIES = {"clarification", "omission"}
NEUTRAL_SEVERITIES = {"low", "medium"}
SCORE_FORBIDDEN_KINDS = {"resume_resume", "interview_interview"}

# A score without a breakdown is an unexplained number: these kinds must list criteria.
CRITERIA_REQUIRED_KINDS = {"resume_vacancy", "interview_vacancy", "resume_resume", "interview_interview"}

# For these kinds the code checks the arithmetic of the model's score: insufficient ⇔ criterion score null;
# under half of the weight covered ⇒ the total is null; otherwise it is the weighted mean of the covered
# criteria (±1 for rounding). A score of a criteria card is computed by recruiter.core.scorecard instead.
SCORE_ARITHMETIC_KINDS = {"interview_vacancy"}

# Prompt templates shipped with the package (recruiter/assess/prompts).
PROMPT_FILES = {"resume_resume": "resume_resume.txt"}

KIND_LABELS = {"resume_vacancy": "Резюме ↔ Вакансия",
               "resume_interview": "Резюме ↔ Интервью",
               "interview_vacancy": "Интервью ↔ Вакансия",
               "resume_resume": "Резюме ↔ Резюме",
               "interview_interview": "Интервью ↔ Интервью"}
ROLE_LABELS = {"resume": "Резюме", "vacancy": "Вакансия", "interview": "Интервью", "profile": "Профиль",
               "resume_a": "Резюме А", "resume_b": "Резюме Б", "interview_a": "Интервью А",
               "interview_b": "Интервью Б"}
SEVERITY_LABELS = {"low": "низкая", "medium": "средняя", "high": "высокая", "critical": "критичная"}
EVIDENCE_STATUS_LABELS = {"supported": "подтверждено", "partial": "частично", "missing": "не найдено",
                          "conflicting": "противоречиво", "insufficient": "мало данных",
                          "not_mentioned": "не упомянуто"}

# The report promises only what the code checks: findings are grounded in quotes; a score and a verdict are the
# model's reading of them.
REPORT_CLAIM = ("Инструмент скрининга: находки подкреплены цитатами из документов, балл и вердикт — оценка "
                "модели по ним, а не цитата. Решение всегда за рекрутером.")


# ── prompt ────────────────────────────────────────────────────────────────────

def sanitize_source(text: str) -> str:
    """Defuse the service markers of the prompt inside a document: a fake summary block or source delimiter in a
    resume must not pass for our instructions. A quote with such a marker will not ground any more; that is the
    price."""
    return (text.replace(START, "«СВЕРКА-СВОДКА»")
                .replace(END, "«КОНЕЦ СВОДКИ»")
                .replace("<<<ИСТОЧНИК", "«ИСТОЧНИК")
                .replace("<<<КОНЕЦ ИСТОЧНИКА>>>", "«КОНЕЦ ИСТОЧНИКА»"))


PLACEHOLDER_RE = re.compile(r"\{\{[A-Z_]+\}\}")


def read_template(name: str) -> bytes:
    return resources.files("recruiter.assess").joinpath("prompts", name).read_bytes()


def template_version(name: str) -> str:
    return hashlib.sha256(read_template(name)).hexdigest()


def fill(template: str, values: dict[str, str]) -> str:
    """Substitute {{MARKERS}} in ONE pass over the template: a substituted value is never scanned again, so
    "{{RIGHT_TEXT}}" typed in a resume stays letters of the resume instead of pulling the other source in (and
    cannot blow the prompt up). An unknown marker stays as it is: a template error, not a reason to put another
    value there."""
    prompt = PLACEHOLDER_RE.sub(lambda m: values.get(m.group(0), m.group(0)), template)
    if len(prompt) > MAX_PROMPT_CHARS:
        raise Rejected("input_too_large", "The documents are too large for one task: shorten or split them.")
    return prompt


def build_prompt(kind: str, sources: dict, extra: dict[str, str] | None = None) -> tuple[str, str, str]:
    """(prompt, prompt_id, prompt_version); the version is the sha256 of the template bytes. `extra` fills
    markers beyond the two sources, such as {{TASK_ID}}."""
    name = PROMPT_FILES[kind]
    template_bytes = read_template(name)
    left, right = KINDS[kind][0][0], KINDS[kind][1][0]
    values = dict(extra or {})
    for side, role in (("LEFT", left), ("RIGHT", right)):
        src = sources[role]
        values[f"{{{{{side}_DOC_ID}}}}"] = str(src["document_id"])
        values[f"{{{{{side}_VERSION_ID}}}}"] = str(src["version_id"])
        values[f"{{{{{side}_TYPE}}}}"] = str(src.get("document_type") or src.get("type") or "")
        values[f"{{{{{side}_TEXT}}}}"] = sanitize_source(src["text"])
    prompt = fill(template_bytes.decode("utf-8"), values)
    return prompt, name.rsplit(".", 1)[0], hashlib.sha256(template_bytes).hexdigest()


# ── parsing ───────────────────────────────────────────────────────────────────

def extract_summary(text: str) -> dict:
    """The JSON object between the summary markers; text after the end marker is ignored."""
    start = text.find(START)
    if start < 0:
        raise Rejected("invalid_output", "No start marker of the summary block.")
    start += len(START)
    end = text.find(END, start)
    if end < 0:
        raise Rejected("invalid_output", "No end marker of the summary block.")
    return _load_object(text[start:end])


def parse_response(raw) -> dict:
    """A model's answer as it comes: a dict (an MCP tool argument), text with the summary markers (a model reply),
    or a bare JSON object."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        raise Rejected("invalid_output", "The answer must be a JSON object.")
    if START in raw:
        return extract_summary(raw)
    block = raw.strip()
    if block.startswith("```"):                     # a fenced block: ```json ... ```
        block = block.split("\n", 1)[-1].rsplit("```", 1)[0]
    return _load_object(block)


def _load_object(block: str) -> dict:
    block = block.strip()
    if len(block) > MAX_SUMMARY_CHARS:
        raise Rejected("invalid_output", "The summary is too large.")
    try:
        summary = json.loads(block)
    except json.JSONDecodeError as exc:
        raise Rejected("invalid_output", f"The summary is not valid JSON: {exc.msg} at line {exc.lineno}.") from exc
    if not isinstance(summary, dict):
        raise Rejected("invalid_output", "The summary must be a JSON object.")
    return summary


def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def nonempty(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def sanitize_summary(summary: dict) -> list[str]:
    """Clip lists and strings above the schema limits; return quality warnings. Quotes are left alone: grounding
    checks them. Call it on a validated summary only: clipping first would hide an extra or repeated criterion
    (Codex review 3, finding 12)."""
    warnings = []
    for field, limit in LIMITS.items():
        val = summary.get(field)
        if isinstance(val, list) and len(val) > limit:
            summary[field] = val[:limit]
            warnings.append(f"clipped:{field}")

    def clip(obj, key):
        v = obj.get(key)
        if isinstance(v, str) and len(v) > STR_CLIP:
            obj[key] = v[:STR_CLIP] + "…"
            return True
        return False

    clipped = clip(summary, "verdict")
    for c in summary.get("criteria") or []:
        if isinstance(c, dict):
            clipped = clip(c, "label") or clipped
            clipped = clip(c, "explanation") or clipped
    for f in summary.get("findings") or []:
        if not isinstance(f, dict):
            continue
        for key in ("title", "explanation", "recommended_question"):
            clipped = clip(f, key) or clipped
        for ev in f.get("evidence") or []:
            if isinstance(ev, dict):
                clipped = clip(ev, "absence_reason") or clipped
    for item in summary.get("insufficient_evidence") or []:
        if isinstance(item, dict):
            clipped = clip(item, "reason") or clipped
    if clipped:
        warnings.append("clipped:strings")
    return warnings


# ── validation ────────────────────────────────────────────────────────────────

def validate_summary(summary: dict, kind: str, sources: dict) -> tuple[list[str], list[str]]:
    """(errors, warnings). Errors make the answer unusable (the model retries); warnings are quality notes.
    A mismatch of document_id/version_id in evidence is a warning: the code knows the real ids by role."""
    errors, warnings = [], []
    required = {"schema_version", "kind", "score", "score_is_advisory", "criteria", "sections", "verdict",
                "findings", "insufficient_evidence", "warnings"}
    missing = required - set(summary)
    if missing:
        errors.append(f"missing fields: {sorted(missing)}")
    if summary.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if summary.get("kind") != kind:
        errors.append(f"kind must be {kind}")
    score = summary.get("score")
    if score is not None and (not is_number(score) or not 0 <= score <= 100):
        errors.append("score must be null or 0..100")
    if summary.get("score_is_advisory") is not True:
        errors.append("score_is_advisory must be true")
    if not nonempty(summary.get("verdict")):
        errors.append("verdict must be a non-empty string")

    criteria = summary.get("criteria")
    if not isinstance(criteria, list):
        errors.append("criteria must be a list")
        criteria = []
    if len(criteria) > LIMITS["criteria"]:          # clipping would leave weights that no longer add up to 100
        errors.append(f"criteria: {len(criteria)} items, at most {LIMITS['criteria']}")
    seen = set()
    for index, criterion in enumerate(criteria):
        if not isinstance(criterion, dict):
            errors.append(f"criteria[{index}] must be an object")
            continue
        if criterion.get("evidence_status") not in EVIDENCE_STATUSES:
            errors.append(f"criteria[{index}].evidence_status must be one of {sorted(EVIDENCE_STATUSES)}")
        for key in ("criterion_id", "label", "explanation"):
            if not nonempty(criterion.get(key)):
                errors.append(f"criteria[{index}].{key} must be a non-empty string")
        cid = criterion.get("criterion_id")
        if nonempty(cid) and not KEY_RE.fullmatch(cid):
            warnings.append(f"bad_key:criteria[{index}]")      # the id is for aggregation, not fatal
        if nonempty(cid):
            if cid in seen:
                errors.append(f"criteria[{index}]: criterion_id {cid!r} is listed twice")
            seen.add(cid)
        weight, cscore = criterion.get("weight"), criterion.get("score")
        if not is_number(weight) or not 0 <= weight <= 100:
            errors.append(f"criteria[{index}].weight must be 0..100")
        if cscore is not None and (not is_number(cscore) or not 0 <= cscore <= 100):
            errors.append(f"criteria[{index}].score must be null or 0..100")
    if criteria and all(isinstance(c, dict) for c in criteria):
        weights = [c.get("weight") for c in criteria if is_number(c.get("weight"))]
        if len(weights) == len(criteria) and abs(sum(weights) - 100) > 0.01:
            errors.append(f"criteria weights add up to {sum(weights)}, not 100")
    if kind in CRITERIA_REQUIRED_KINDS and not criteria:
        errors.append(f"{kind} needs criteria")
    if score is not None and not criteria:
        errors.append("a score without a breakdown by criteria is not allowed")
    if kind in SCORE_FORBIDDEN_KINDS:
        if score is not None:
            errors.append(f"score must be null for {kind}")
        for index, criterion in enumerate(criteria):
            if isinstance(criterion, dict) and criterion.get("score") is not None:
                errors.append(f"criteria[{index}].score must be null for {kind}")
    if kind in SCORE_ARITHMETIC_KINDS:
        errors += _check_arithmetic(score, criteria)

    for field in ("sections", "findings", "insufficient_evidence", "warnings"):
        if not isinstance(summary.get(field), list):
            errors.append(f"{field} must be a list")

    sections = summary.get("sections") if isinstance(summary.get("sections"), list) else []
    for index, sec in enumerate(sections):
        if not isinstance(sec, dict):
            errors.append(f"sections[{index}] must be an object")
            continue
        for key in ("section_id", "label", "note"):
            if not nonempty(sec.get(key)):
                errors.append(f"sections[{index}].{key} must be a non-empty string")
        sid = sec.get("section_id")
        if nonempty(sid) and not KEY_RE.fullmatch(sid):
            warnings.append(f"bad_key:sections[{index}]")
        val = sec.get("value")
        if val is not None and (not is_number(val) or not 0 <= val <= 100):
            errors.append(f"sections[{index}].value must be null or 0..100")
        if kind in SCORE_FORBIDDEN_KINDS and val is not None:
            errors.append(f"sections[{index}].value must be null for {kind}")

    e, w = check_insufficient(summary.get("insufficient_evidence"), sources)
    errors += e
    warnings += w
    model_warnings = summary.get("warnings") if isinstance(summary.get("warnings"), list) else []
    for index, item in enumerate(model_warnings):
        if not isinstance(item, str):
            errors.append(f"warnings[{index}] must be a string")
    e, w = check_findings(summary.get("findings"), kind, sources)
    return errors + e, warnings + w


def _check_arithmetic(score, criteria: list) -> list[str]:
    if not criteria or not all(isinstance(c, dict) and is_number(c.get("weight")) for c in criteria) \
            or not all(c.get("score") is None or is_number(c.get("score")) for c in criteria):
        return []                         # the structure errors are reported already
    errors = []
    for index, criterion in enumerate(criteria):
        insufficient = criterion.get("evidence_status") == "insufficient"
        if insufficient and criterion.get("score") is not None:
            errors.append(f"criteria[{index}]: insufficient requires score null")
        if criterion.get("score") is None and not insufficient:
            errors.append(f"criteria[{index}]: score null is allowed only with evidence_status insufficient")
    covered = [c for c in criteria if c.get("score") is not None]
    covered_weight = sum(c["weight"] for c in covered)
    total_weight = sum(c["weight"] for c in criteria)
    if covered_weight * 2 < total_weight:
        if score is not None:
            errors.append("score must be null: the criteria with evidence cover less than half of the weight")
    elif covered_weight > 0:
        # Half the weight or more is covered: the score must be a number, not silently left out.
        if score is None:
            errors.append("score must be a number: the criteria with evidence cover at least half of the weight")
        elif is_number(score):
            expected = sum(c["weight"] * c["score"] for c in covered) / covered_weight
            if abs(score - expected) > 1.0:
                errors.append(f"score {score} does not match the weighted mean of the covered criteria "
                              f"(~{round(expected)})")
    return errors


def check_insufficient(items, sources: dict) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    for index, item in enumerate(items if isinstance(items, list) else []):
        if not isinstance(item, dict):
            errors.append(f"insufficient_evidence[{index}] must be an object")
            continue
        for key in ("fact_key", "reason"):
            if not nonempty(item.get(key)):
                errors.append(f"insufficient_evidence[{index}].{key} must be a non-empty string")
        fk = item.get("fact_key")
        if nonempty(fk) and not KEY_RE.fullmatch(fk):
            warnings.append(f"bad_key:insufficient_evidence[{index}]")
        roles = item.get("source_roles")
        if not isinstance(roles, list) or not roles or any(not nonempty(r) for r in roles):
            errors.append(f"insufficient_evidence[{index}].source_roles must be a non-empty list of strings")
        elif any(r not in sources for r in roles):
            # A role must be a role of this task: any other string means the model refers to something else.
            errors.append(f"insufficient_evidence[{index}].source_roles: unknown source role")
    return errors, warnings


def check_findings(findings, kind: str, sources: dict) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    for index, finding in enumerate(findings if isinstance(findings, list) else []):
        prefix = f"findings[{index}]"
        if not isinstance(finding, dict):
            errors.append(f"{prefix} must be an object")
            continue
        if finding.get("category") not in CATEGORIES:
            errors.append(f"{prefix}.category must be one of {sorted(CATEGORIES)}")
        if finding.get("severity") not in SEVERITIES:
            errors.append(f"{prefix}.severity must be one of {sorted(SEVERITIES)}")
        if kind in NEUTRAL_FINDING_KINDS:
            if finding.get("category") not in NEUTRAL_CATEGORIES:
                errors.append(f"{prefix}: only clarification and omission are allowed for {kind}")
            if finding.get("severity") not in NEUTRAL_SEVERITIES:
                errors.append(f"{prefix}: only severity low or medium is allowed for {kind}")
        confidence = finding.get("confidence")
        if not is_number(confidence) or not 0 <= confidence <= 1:
            errors.append(f"{prefix}.confidence must be 0..1")
        for key in ("finding_id", "fact_key", "title", "explanation"):
            if not nonempty(finding.get(key)):
                errors.append(f"{prefix}.{key} must be a non-empty string")
        # recommended_question may be null (the source explains the gap itself: nothing to ask), but an absent key
        # or an empty string is an unfinished field, not that decision.
        if "recommended_question" not in finding:
            errors.append(f"{prefix}: recommended_question is missing (null is allowed, absence is not)")
        else:
            question = finding.get("recommended_question")
            if question is not None and not nonempty(question):
                errors.append(f"{prefix}.recommended_question must be a non-empty string or null")
        for key in ("finding_id", "fact_key"):
            v = finding.get(key)
            if nonempty(v) and not KEY_RE.fullmatch(v):
                warnings.append(f"bad_key:{prefix}.{key}")
        evidence_items = finding.get("evidence")
        least = max(1, len(sources))       # one item per source role, as the prompts ask: a fit has one, a pair two
        if not isinstance(evidence_items, list) or not least <= len(evidence_items) <= 8:
            errors.append(f"{prefix}.evidence must list {least} to 8 items")
            continue
        seen_roles = set()
        for eindex, evidence in enumerate(evidence_items):
            eprefix = f"{prefix}.evidence[{eindex}]"
            if not isinstance(evidence, dict):
                errors.append(f"{eprefix} must be an object")
                continue
            role = evidence.get("role")
            if not isinstance(role, str):
                errors.append(f"{eprefix}.role must be a string")
                continue
            seen_roles.add(role)
            source = sources.get(role)
            if not source:
                errors.append(f"{eprefix}: unknown role {role!r}")
                continue
            if evidence.get("document_id") != source["document_id"] \
                    or evidence.get("version_id") != source["version_id"]:
                warnings.append(f"id_mismatch:{finding.get('finding_id') or prefix}")
            quote, absence_reason = evidence.get("quote"), evidence.get("absence_reason")
            if quote is None:
                if not nonempty(absence_reason):
                    errors.append(f"{eprefix}: quote null requires absence_reason")
            elif not nonempty(quote):
                errors.append(f"{eprefix}.quote must be a string or null")
            elif absence_reason is not None:
                errors.append(f"{eprefix}: absence_reason must be null when there is a quote")
        if seen_roles != set(sources):
            errors.append(f"{prefix}: evidence does not cover every source role")
    return errors, warnings


# ── grounding ─────────────────────────────────────────────────────────────────

def ground_summary(summary: dict, sources: dict) -> list[str]:
    """Set start/end of every quote by the immutable source text (first occurrence) and put the real
    document_id/version_id of its role. The model's offsets are ignored; a quote that is not found is a quality
    warning. The search tolerates formatting (recruiter.core.grounding), never invented words."""
    warnings = []
    for finding in summary.get("findings", []):
        if not isinstance(finding, dict):
            continue
        for evidence in finding.get("evidence", []):
            if not isinstance(evidence, dict):
                continue
            source = sources.get(evidence.get("role"))
            if not source:
                continue
            evidence["document_id"] = source["document_id"]
            evidence["version_id"] = source["version_id"]
            found = locate(source["text"], evidence.get("quote"))
            if found is None:
                evidence["start"] = evidence["end"] = None
                if nonempty(evidence.get("quote")):
                    warnings.append(f"ungrounded_quote:{finding.get('finding_id') or '?'}")
                continue
            evidence["start"], evidence["end"] = found
            # A quote of the interviewer's line is not the candidate's words. Transcript formats vary, so this
            # is a flag, not an error.
            is_interview = (source.get("document_type") == "interview" or source.get("type") == "interview"
                            or "interview" in str(evidence.get("role", "")))
            if is_interview and quote_from_interviewer(source["text"], found[0]):
                warnings.append(f"interviewer_quote:{finding.get('finding_id') or '?'}")
    return warnings


SPEAKER_RE = re.compile(r"(?im)^[ \t]*(интервьюер|рекрутер|interviewer)[ \t]*[:—-]"
                        r"|^[ \t]*(кандидат|candidate)[ \t]*[:—-]")


def quote_from_interviewer(text: str, idx: int) -> bool:
    """True when the nearest speaker label before idx is the interviewer. Without labels the speakers cannot be
    told apart: False, no alarm."""
    last = None
    for m in SPEAKER_RE.finditer(text, 0, idx + 1):
        last = m
    return last is not None and last.group(1) is not None


# ── report ────────────────────────────────────────────────────────────────────

def build_report(kind: str, inputs: list[dict], summary: dict, warnings: list[str],
                 prompt_id: str, prompt_version: str) -> str:
    """A plain-text report built ONLY from the checked and grounded summary: free text of the model around the
    summary block may hold conclusions without quotes and does not get here. The model's name is not written
    (the report goes outside); the prompt version is, so the result can be reproduced."""
    lines = ["СВЕРКА — " + KIND_LABELS.get(kind, kind)]
    for item in inputs:
        role = ROLE_LABELS.get(item["role"], item["role"])
        lines.append(f"{role}: «{item['document_title_snapshot']}» (версия {item['version_id']})")
    lines.append("")

    score = summary.get("score")
    if score is not None:
        lines.append(f"БАЛЛ: {score}/100 — ориентировочный: критерии и веса выделены моделью из текста вакансии, "
                     "решение за рекрутером.")
    elif kind in NEUTRAL_FINDING_KINDS:
        lines.append("Числовой балл не выставляется: сравнение финалистов не является рейтингом, решение "
                     "принимает рекрутер по критериям конкретной вакансии.")
    else:
        lines.append("Числовой балл не выставлен: для этого вида сверки он не считается либо данных в "
                     "источниках недостаточно — смотри вердикт и находки.")
    criteria = summary.get("criteria") or []
    if criteria:
        lines += ["", "КРИТЕРИИ:"]
        for c in criteria:
            st = EVIDENCE_STATUS_LABELS.get(c.get("evidence_status"), str(c.get("evidence_status")))
            cs = "—" if c.get("score") is None else f"{c['score']}/100"
            lines.append(f"- {c.get('label')} (вес {c.get('weight')}): {cs}, {st}. {c.get('explanation')}")
    if summary.get("verdict"):
        lines += ["", "ВЕРДИКТ: " + str(summary["verdict"])]
    lines += report_findings(summary, warnings)
    lines += ["", "—" * 3, REPORT_CLAIM, f"Промт: {prompt_id}@{(prompt_version or '')[:12]}"]
    return "\n".join(lines) + "\n"


def report_findings(summary: dict, warnings: list[str]) -> list[str]:
    """Findings with their quotes and marks, facts without evidence and quality warnings: the part of a report
    every kind shares."""
    ungrounded = {w.split(":", 1)[1] for w in warnings if isinstance(w, str) and w.startswith("ungrounded_quote:")}
    from_interviewer = {w.split(":", 1)[1] for w in warnings
                        if isinstance(w, str) and w.startswith("interviewer_quote:")}
    lines = [""]
    findings = summary.get("findings") or []
    if findings:
        lines.append(f"НАХОДКИ ({len(findings)}):")
        for n, f in enumerate(findings, 1):
            sev = SEVERITY_LABELS.get(f.get("severity"), str(f.get("severity")))
            lines.append(f"{n}. [{sev} · {f.get('category')}] {f.get('title')}")
            if f.get("explanation"):
                lines.append("   " + str(f["explanation"]))
            for ev in f.get("evidence") or []:
                role = ROLE_LABELS.get(ev.get("role"), str(ev.get("role")))
                if ev.get("quote"):
                    pos = f" (позиция {ev['start']}–{ev['end']})" if ev.get("start") is not None else ""
                    lines.append(f"   {role}: «{ev['quote']}»{pos}")
                else:
                    lines.append(f"   {role}: цитаты нет — {ev.get('absence_reason') or 'без объяснения'}")
            if f.get("finding_id") in ungrounded:
                lines.append("   ⚠ Цитата не найдена в тексте документа — проверь эту находку вручную.")
            if f.get("finding_id") in from_interviewer:
                lines.append("   ⚠ Цитата, похоже, из слов интервьюера, а не кандидата — проверь эту находку вручную.")
            if f.get("recommended_question"):
                lines.append("   Вопрос кандидату: " + str(f["recommended_question"]))
    else:
        lines.append("Находок-расхождений нет.")

    insufficient = summary.get("insufficient_evidence") or []
    if insufficient:
        lines += ["", "ДАННЫХ НЕДОСТАТОЧНО:"]
        for item in insufficient:
            if isinstance(item, dict):
                lines.append("- " + str(item.get("reason") or item.get("fact_key")))
    quality = [w for w in warnings if isinstance(w, str)]
    model_warnings = [w for w in (summary.get("warnings") or []) if isinstance(w, str)]
    if quality or model_warnings:
        lines += ["", "ПРЕДУПРЕЖДЕНИЯ КАЧЕСТВА: " + "; ".join(model_warnings + quality)]
    return lines
