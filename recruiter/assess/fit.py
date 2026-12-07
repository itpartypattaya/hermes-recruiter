"""Fit of a candidate to the criteria card of a vacancy: the task for the model and the strict check of its answer.

For every criterion of the card the model gives an evidence status, a short explanation and verbatim quotes from
the resume; it also lists findings to clarify at the interview (comparison schema 1.0). The code:
- takes the answer only for this task: the task id, the card version and the resume snapshot must match, and
  the criteria must be exactly the card's: none missing, none added, none twice;
- looks up every quote in the resume: a criterion claimed as met (or contradicted) without a quote found becomes
  insufficient and goes to a human (recruiter.core.scorecard has the whole table);
- computes the score, the coverage and the knock-outs itself; a score the model sends is ignored.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass

from recruiter.assess import Rejected
from recruiter.assess import comparison as C
from recruiter.assess.cards import StoredCard
from recruiter.assess.source import Source
from recruiter.assess.task import Prepared, Task, bind, check_echo, new_task
from recruiter.core.grounding import locate
from recruiter.core.scorecard import STATUSES, Card, Judgement, Scorecard, forbidden_reasons, related, score

PROMPT = "fit.txt"
MAX_QUOTES = 8

KIND_LABELS = {"knockout": "knock-out", "required": "обязательный", "preferred": "желательный",
               "red_flag": "красный флаг"}
REVIEW_LABELS = {"no_quote": "модель сослалась на резюме, но не все её цитаты найдены в нём",
                 "unclear": "knock-out не выполнен явно и не провален явно",
                 "scattered": "основание отказа собрано из разных мест резюме",
                 "unrelated": "цитаты не говорят о самом критерии",
                 "free_criterion": "у knock-out нет профессионального основания — отказ только решением человека"}
REPORT_CLAIM = ("Инструмент скрининга: балл, покрытие и knock-out считает программа по статусам критериев и "
                "найденным в резюме цитатам; объяснения и находки — модели. Решение всегда за рекрутером.")


def prepare_fit(stored: StoredCard, resume: Source, vacancy: Source | None = None,
                negotiation: str | None = None) -> Prepared:
    """A task for the model: judge the resume against the card (the vacancy text, when given, is context).
    negotiation: the hh response this resume came with; the score of such a task is kept."""
    if resume.role != "resume" or (vacancy is not None and vacancy.role != "vacancy"):
        raise Rejected("wrong_task", "a fit needs a source with the role resume and, optionally, one with vacancy")
    sources = [resume] + ([vacancy] if vacancy else [])
    task = new_task("fit", C.template_version(PROMPT), sources, stored.ref, negotiation)
    card = stored.card
    card_json = json.dumps([{"criterion_id": c.id, "label": c.label, "kind": c.kind, "hint": c.hint}
                            for c in card.criteria], ensure_ascii=False, indent=2)
    evidence = ",\n".join(
        f'        {{"role": "{s.role}", "document_id": "{s.ref}", "version_id": "{s.version}", '
        f'"quote": "точная цитата", "absence_reason": null, "start": null, "end": null}}' for s in sources)
    vacancy_block = ""
    if vacancy:
        vacancy_block = (f"\n<<<ИСТОЧНИК vacancy — document_id={vacancy.ref}, version_id={vacancy.version}>>>\n"
                         f"{C.sanitize_source(vacancy.text)}\n<<<КОНЕЦ ИСТОЧНИКА>>>\n")
    prompt = C.fill(C.read_template(PROMPT).decode("utf-8"), {
        "{{TASK_ID}}": task.id,
        "{{ROLES}}": ", ".join(s.role for s in sources),
        "{{EVIDENCE_EXAMPLE}}": evidence,
        "{{CARD_JSON}}": C.sanitize_source(card_json),
        "{{INSTRUCTIONS}}": C.sanitize_source(card.instructions) or "нет",
        "{{RESUME_DOC_ID}}": resume.ref,
        "{{RESUME_VERSION_ID}}": resume.version,
        "{{RESUME_TEXT}}": C.sanitize_source(resume.text),
        "{{VACANCY_BLOCK}}": vacancy_block,
    })
    return Prepared(task, prompt)


def validate_fit(answer: dict, task: Task, card: Card, sources: dict) -> tuple[list[str], list[str]]:
    """(errors, warnings) of the model's answer; errors go back to the model for a retry."""
    errors = check_echo(answer, task, "fit")
    if answer.get("schema_version") != C.SCHEMA_VERSION:
        errors.append(f"schema_version must be {C.SCHEMA_VERSION}")
    for name in ("criteria", "findings", "insufficient_evidence", "warnings"):
        if not isinstance(answer.get(name), list):
            errors.append(f"{name} must be a list")
    if not C.nonempty(answer.get("verdict")):
        errors.append("verdict must be a non-empty string")
    seen = []
    for index, item in enumerate(answer.get("criteria") if isinstance(answer.get("criteria"), list) else []):
        prefix = f"criteria[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} must be an object")
            continue
        cid = item.get("criterion_id")
        if cid not in card.ids:
            errors.append(f"{prefix}.criterion_id {cid!r} is not in the card; the card has {card.ids}")
            continue
        if cid in seen:
            errors.append(f"{prefix}: {cid} is listed twice")
            continue
        seen.append(cid)
        if item.get("evidence_status") not in STATUSES:
            errors.append(f"{prefix}.evidence_status must be one of {list(STATUSES)}")
        if not C.nonempty(item.get("explanation")):
            errors.append(f"{prefix}.explanation must be a non-empty string")
        quotes = item.get("quotes")
        if not isinstance(quotes, list) or len(quotes) > MAX_QUOTES or not all(C.nonempty(q) for q in quotes):
            errors.append(f"{prefix}.quotes must be a list of up to {MAX_QUOTES} non-empty strings")
    missing = [cid for cid in card.ids if cid not in seen]
    if missing:
        errors.append(f"criteria missing from the answer: {missing}; judge every criterion of the card")
    errors += forbidden_reasons(_model_text(answer))
    e, warnings = C.check_findings(answer.get("findings"), "fit", sources)
    errors += e
    e, w = C.check_insufficient(answer.get("insufficient_evidence"), sources)
    errors += e
    warnings += w
    for index, item in enumerate(answer.get("warnings") if isinstance(answer.get("warnings"), list) else []):
        if not isinstance(item, str):
            errors.append(f"warnings[{index}] must be a string")
    return errors, warnings


def _model_text(answer: dict) -> list[tuple[str, object]]:
    """What the model wrote in its own words (not the quotes of the resume)."""
    places = [("verdict", answer.get("verdict"))]
    for index, item in enumerate(answer.get("criteria") if isinstance(answer.get("criteria"), list) else []):
        if isinstance(item, dict):
            places.append((f"criteria[{index}].explanation", item.get("explanation")))
    for index, item in enumerate(answer.get("findings") if isinstance(answer.get("findings"), list) else []):
        if isinstance(item, dict):
            places += [(f"findings[{index}].{key}", item.get(key))
                       for key in ("title", "explanation", "recommended_question")]
            for ev_i, ev in enumerate(item.get("evidence") if isinstance(item.get("evidence"), list) else []):
                if isinstance(ev, dict):
                    places.append((f"findings[{index}].evidence[{ev_i}].absence_reason", ev.get("absence_reason")))
    for index, item in enumerate(answer.get("insufficient_evidence")
                                 if isinstance(answer.get("insufficient_evidence"), list) else []):
        if isinstance(item, dict):
            places.append((f"insufficient_evidence[{index}].reason", item.get("reason")))
    for index, item in enumerate(answer.get("warnings") if isinstance(answer.get("warnings"), list) else []):
        places.append((f"warnings[{index}]", item))
    return places


@dataclass(frozen=True)
class FitResult:
    task_id: str
    prompt_version: str
    card: dict                  # vacancy, version, digest
    card_title: str
    resume: dict                # ref, digest
    scorecard: Scorecard
    details: dict               # criterion id → {"explanation", "quotes": [{"quote", "start", "end"}]}
    verdict: str
    findings: list
    insufficient_evidence: list
    warnings: list              # quality notes of the code
    model_warnings: list

    def to_dict(self) -> dict:
        out = asdict(self)
        out["scorecard"]["outcome"] = self.scorecard.outcome
        return out

    def report(self) -> str:
        sc = self.scorecard
        lines = [f"ОЦЕНКА СООТВЕТСТВИЯ — {self.card_title} (карточка, версия {self.card['version']})",
                 f"Резюме: {self.resume['ref']} (версия {self.resume['digest'][:16]})", ""]
        if sc.score is not None:
            lines.append(f"БАЛЛ: {sc.score}/100 (подтверждено данными {round(100 * sc.coverage)} % веса критериев) — "
                         "считает программа по статусам и цитатам.")
        elif sc.coverage is None:
            lines.append("Балл не считается: в карточке нет критериев с весом.")
        else:
            lines.append(f"Балл не выставлен: резюме говорит меньше чем о половине веса критериев "
                         f"({round(100 * sc.coverage)} %) — кандидат на ручную проверку.")
        by_id = {c.id: c for c in sc.criteria}
        if sc.knocked_out:
            lines.append("KNOCK-OUT: " + "; ".join(f"«{by_id[i].label}»" for i in sc.knocked_out)
                         + " — предложение отказа, решение за рекрутером.")
        if sc.review:
            lines.append("НА РУЧНУЮ ПРОВЕРКУ:")
            lines += [f"- «{by_id[i].label}»: {REVIEW_LABELS.get(by_id[i].review, by_id[i].review)}" for i in sc.review]
        if sc.flags:
            lines.append("КРАСНЫЕ ФЛАГИ: " + "; ".join(f"«{by_id[i].label}»" for i in sc.flags))
        lines += ["", "КРИТЕРИИ:"]
        for c in sc.criteria:
            weight = f", {c.share:g} %" if c.share is not None else ""
            status = C.EVIDENCE_STATUS_LABELS.get(c.status, c.status)
            if c.status != c.model_status:
                status += f" (модель: {C.EVIDENCE_STATUS_LABELS.get(c.model_status, c.model_status)})"
            detail = self.details[c.id]
            lines.append(f"- [{KIND_LABELS[c.kind]}{weight}] {c.label}: {status}. {detail['explanation']}")
            for q in detail["quotes"]:
                mark = "" if q["start"] is not None else " ⚠ не найдена в резюме"
                lines.append(f"   «{q['quote']}»{mark}")
        lines += ["", "ВЕРДИКТ МОДЕЛИ: " + self.verdict]
        summary = {"findings": self.findings, "insufficient_evidence": self.insufficient_evidence,
                   "warnings": self.model_warnings}
        lines += C.report_findings(summary, self.warnings)
        lines += ["", "—" * 3, REPORT_CLAIM,
                  (f"Карточка: версия {self.card['version']} ({self.card['digest'][:12]}); "
                   f"промт: fit@{self.prompt_version[:12]}")]
        return "\n".join(lines) + "\n"


def submit_fit(task: Task, stored: StoredCard, sources: list[Source], raw) -> FitResult:
    """The model's answer, checked and scored by the code. Rejected (with reasons for a retry) when it does not
    answer this task or breaks the schema."""
    by_role = bind(task, "fit", sources, stored.ref)
    cmp_sources = {role: s.as_comparison() for role, s in by_role.items()}
    answer = C.parse_response(raw)
    errors, warnings = validate_fit(answer, task, stored.card, cmp_sources)    # the whole answer, before clipping
    if errors:
        raise Rejected("invalid_output", errors)
    warnings += C.sanitize_summary(answer)
    if answer.get("score") is not None:
        warnings.append("model_score_ignored")
    resume = by_role["resume"]
    judgements, details = {}, {}
    for item in answer["criteria"]:
        cid, quotes = item["criterion_id"], []
        for quote in item["quotes"]:
            found = locate(resume.text, quote)
            quotes.append({"quote": quote, "start": found[0] if found else None, "end": found[1] if found else None})
            if found is None:
                warnings.append(f"ungrounded_criterion_quote:{cid}")
        hits = [q for q in quotes if q["start"] is not None]
        if resume.structured:
            spans = {(getattr(resume.element_at(q["start"]), "id", None),
                      getattr(resume.element_at(q["end"] - 1), "id", None)) for q in hits}
            one_place = all(a is not None and a == b for a, b in spans) and len({a for a, _ in spans}) <= 1
        else:
            one_place = len(hits) <= 1
        judgements[cid] = Judgement(item["evidence_status"], len(quotes), len(hits), one_place,
                                    related(stored.card.criterion(cid), [q["quote"] for q in hits]))
        details[cid] = {"explanation": item["explanation"], "quotes": quotes}
    warnings += C.ground_summary(answer, cmp_sources)
    return FitResult(
        task_id=task.id, prompt_version=task.prompt_version, card=stored.ref, card_title=stored.card.title,
        resume={"ref": resume.ref, "digest": resume.digest}, scorecard=score(stored.card, judgements),
        details=details, verdict=answer["verdict"], findings=answer["findings"],
        insufficient_evidence=answer["insufficient_evidence"], warnings=warnings,
        model_warnings=[w for w in answer["warnings"] if isinstance(w, str)])
