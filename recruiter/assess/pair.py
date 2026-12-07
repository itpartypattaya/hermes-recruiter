"""Candidate against candidate: a neutral side-by-side table of two resumes, without a score and without a winner.

One task for the two resumes (comparison kind resume_resume). The answer is refused when it carries a number of
any kind (the total, a criterion score, a section value), a ranking finding, a field outside the schema (such as
"winner" or "recommendation"), or wording that names a winner ("лучший кандидат", "кандидат А предпочтительнее",
"рекомендую нанять кандидата Б"). A difference on one theme ("Кандидат А: шесть лет; Кандидат Б: четыре года")
is what the table is for and passes. For two or three finalists; ranking everyone is the matrix of fit scores.
The themes are the model's, so they get the same check of protected attributes as a criteria card: a theme or a
line about age, gender, citizenship and the like is refused. The whole answer is checked before anything in it
is clipped."""
from __future__ import annotations

import re
from dataclasses import dataclass

from recruiter.assess import Rejected
from recruiter.assess import comparison as C
from recruiter.assess.source import Source
from recruiter.assess.task import Prepared, Task, bind, check_echo, new_task
from recruiter.core.scorecard import forbidden_reasons

KIND = "resume_resume"
FIELDS = {"schema_version", "kind", "task_id", "score", "score_is_advisory", "criteria", "sections", "verdict",
          "findings", "insufficient_evidence", "warnings"}

RANKING = re.compile(
    r"лучш(ий|ая|его|ему|им|ей)\s+(кандидат|выбор|вариант)"
    r"|(кандидат\w*|резюме)\s*[АБAB]\b\s+(в целом\s+)?(лучше|предпочтительнее|выигрывает|побеждает)"
    r"|(рекоменд\w*|советую|стоит|следует|лучше)\s+(нанять|выбрать|пригласить|взять|предпочесть)\s+(кандидат|резюме)"
    r"|победител\w*\s+(сравнения|в паре|из двух)|в пользу кандидата"
    r"|\b(better|best|stronger|preferred)\s+(candidate|choice)\b|\bcandidate\s+[AB]\s+(is\s+)?(better|preferable)\b"
    r"|\brecommend\s+(hiring|choosing)\b|\bwinner\b",
    re.IGNORECASE)


def model_text(summary: dict) -> list[tuple[str, object]]:
    """What the model wrote in its own words: themes, verdict, notes, findings (not the quotes)."""
    def items(key):
        value = summary.get(key)
        return enumerate(value if isinstance(value, list) else [])

    places = [("verdict", summary.get("verdict"))]
    for i, c in items("criteria"):
        if isinstance(c, dict):
            places += [(f"criteria[{i}].label", c.get("label")), (f"criteria[{i}].explanation", c.get("explanation"))]
    for i, s in items("sections"):
        if isinstance(s, dict):
            places += [(f"sections[{i}].label", s.get("label")), (f"sections[{i}].note", s.get("note"))]
    for i, f in items("findings"):
        if isinstance(f, dict):
            places += [(f"findings[{i}].{k}", f.get(k)) for k in ("title", "explanation", "recommended_question")]
            for ev_i, ev in enumerate(f.get("evidence") if isinstance(f.get("evidence"), list) else []):
                if isinstance(ev, dict):
                    places.append((f"findings[{i}].evidence[{ev_i}].absence_reason", ev.get("absence_reason")))
    for i, item in items("insufficient_evidence"):
        if isinstance(item, dict):
            places.append((f"insufficient_evidence[{i}].reason", item.get("reason")))
    for i, w in items("warnings"):
        places.append((f"warnings[{i}]", w))
    return places


def ranking_wording(summary: dict) -> list[str]:
    """Where the summary names a winner in words."""
    return [f"{where} ranks the candidates; describe the difference without naming who is better"
            for where, text in model_text(summary) if isinstance(text, str) and RANKING.search(text)]


def prepare_pair(resume_a: Source, resume_b: Source) -> Prepared:
    if (resume_a.role, resume_b.role) != ("resume_a", "resume_b"):
        raise Rejected("wrong_task", "a pair needs two sources with the roles resume_a and resume_b")
    if resume_a.digest == resume_b.digest:
        raise Rejected("wrong_task", "both sides are the same resume")
    name = C.PROMPT_FILES[KIND]
    task = new_task("pair", C.template_version(name), [resume_a, resume_b])
    sources = {s.role: s.as_comparison() for s in (resume_a, resume_b)}
    prompt = C.build_prompt(KIND, sources, {"{{TASK_ID}}": task.id})[0]
    return Prepared(task, prompt)


@dataclass(frozen=True)
class PairResult:
    task_id: str
    prompt_version: str
    sources: dict               # role → {"ref", "digest"}
    summary: dict               # checked and grounded, every number null
    warnings: list

    def report(self) -> str:
        inputs = [{"role": role, "document_title_snapshot": s["ref"], "version_id": s["digest"][:16]}
                  for role, s in self.sources.items()]
        return C.build_report(KIND, inputs, self.summary, self.warnings, KIND, self.prompt_version)


def submit_pair(task: Task, sources: list[Source], raw) -> PairResult:
    by_role = bind(task, "pair", sources)
    cmp_sources = {role: s.as_comparison() for role, s in by_role.items()}
    summary = C.parse_response(raw)
    errors = check_echo(summary, task, KIND)
    extra = sorted(set(summary) - FIELDS)
    if extra:
        errors.append(f"fields outside the schema: {extra}; a comparison has no winner or recommendation field")
    found, quality = C.validate_summary(summary, KIND, cmp_sources)
    errors += [e for e in found if not e.startswith("kind must be")]      # check_echo said it already
    errors += ranking_wording(summary)
    errors += forbidden_reasons(model_text(summary))
    if errors:
        raise Rejected("invalid_output", errors)
    warnings = quality + C.sanitize_summary(summary)          # clipping only after the whole answer was checked
    warnings += C.ground_summary(summary, cmp_sources)
    return PairResult(task_id=task.id, prompt_version=task.prompt_version,
                      sources={role: {"ref": s.ref, "digest": s.digest} for role, s in by_role.items()},
                      summary=summary, warnings=warnings)
