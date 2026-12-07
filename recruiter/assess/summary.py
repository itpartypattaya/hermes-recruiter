"""A grounded summary of a candidate: who, key experience, strengths, risks, interview questions.

Every fact the model writes names ONE element of the resume (one job, one education...) and brings what it rests
on: the organization, the period, the position and quotes. The code looks each of them up inside that element
only (recruiter.core.grounding.locate_within), so a company of one job with the period or the figures of another
does not pass even though each exists somewhere in the resume. Every number of the fact's text must stand in the
same element, and so must a name in quotes. A fact that fails any of this is removed (and listed for the model to
fix); a position that is not found word for word stays with a warning, because a fair rewording of a job title
is allowed. Interview questions may not bring numbers or names the resume does not have.

The match with the vacancy is not the model's: the report takes it from the fit result the code computed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from recruiter.assess import Rejected
from recruiter.assess import comparison as C
from recruiter.assess.cards import StoredCard
from recruiter.assess.fit import FitResult
from recruiter.assess.source import MARKER, Source
from recruiter.assess.task import Prepared, Task, bind, check_echo, new_task
from recruiter.core.grounding import locate, locate_within
from recruiter.core.scorecard import forbidden_reasons

PROMPT = "summary.txt"
LIMITS = {"profile": 4, "strengths": 5, "risks": 5, "questions": 6}
MAX_QUOTES = 3
HARD = ("organization", "period")

THOUSANDS = re.compile(r"(?<=\d)[   ](?=\d{3}(?!\d))")
NAME_IN_QUOTES = re.compile(r"[«\"„“]([^«»\"„“”]{2,80})[»\"“”]")


def numbers(text: str) -> set[str]:
    """Numbers of a text as written: "120 000" is one number, "0,30" and "1.5" keep their decimals (a comma read as
    a dot), so "30" is not found in "0,30"; the "[eN]" labels of the code do not count."""
    text = THOUSANDS.sub("", MARKER.sub("", text))
    return {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)*", text)}


def prepare_summary(resume: Source, stored: StoredCard | None = None) -> Prepared:
    if resume.role != "resume":
        raise Rejected("wrong_task", "a summary needs a source with the role resume")
    task = new_task("summary", C.template_version(PROMPT), [resume], stored.ref if stored else None)
    card_block = ""
    if stored:
        criteria = "\n".join(f"- {c.label}" for c in stored.card.criteria)
        card_block = (f"\nВакансия: {stored.card.title}. Критерии пользователя — на что смотреть в сильных сторонах "
                      f"и рисках (балл не ставь, его считает программа):\n{criteria}\n")
    prompt = C.fill(C.read_template(PROMPT).decode("utf-8"), {
        "{{TASK_ID}}": task.id,
        "{{CARD_BLOCK}}": C.sanitize_source(card_block),
        "{{RESUME_DOC_ID}}": resume.ref,
        "{{RESUME_VERSION_ID}}": resume.version,
        "{{RESUME_TEXT}}": C.sanitize_source(resume.text),
    })
    return Prepared(task, prompt)


@dataclass(frozen=True)
class Fact:
    text: str
    element: str
    organization: str | None
    period: str | None
    position: str | None
    quotes: list                       # [{"quote", "start", "end"}], offsets in the resume text
    question: str | None = None        # risks only
    notes: list = field(default_factory=list)
    section: str = ""


@dataclass(frozen=True)
class SummaryResult:
    task_id: str
    prompt_version: str
    resume: dict                       # ref, digest
    card: dict | None
    profile: list
    strengths: list
    risks: list
    questions: list
    dropped: list                      # [{"section", "text", "reasons"}]: removed by the code, for the model to fix
    insufficient_evidence: list
    warnings: list
    model_warnings: list
    to_check: list = field(default_factory=list)   # facts each part of which was found, but not together

    def report(self, fit: FitResult | None = None) -> str:
        """The summary for the recruiter. A fit result goes in only for the same resume (id and text) and, for a
        summary prepared for a vacancy, for the same card version."""
        if fit is not None:
            if (fit.resume["ref"], fit.resume["digest"]) != (self.resume["ref"], self.resume["digest"]):
                raise ValueError("the fit result is for another resume")
            if self.card is not None and fit.card != self.card:
                raise ValueError("the fit result is for another criteria card or another version of it")
        lines = [f"САММАРИ КАНДИДАТА — резюме {self.resume['ref']} (версия {self.resume['digest'][:16]})", ""]
        for title, facts in (("КТО", self.profile), ("СИЛЬНЫЕ СТОРОНЫ", self.strengths)):
            if facts:
                lines.append(title + ":")
                lines += [line for f in facts for line in _fact_lines(f)]
                lines.append("")
        if fit is not None:
            sc = fit.scorecard
            lines.append(f"СООТВЕТСТВИЕ ВАКАНСИИ «{fit.card_title}» (карточка, версия {fit.card['version']}):")
            lines.append(f"- балл {sc.score}/100" if sc.score is not None
                         else "- балл не выставлен: резюме говорит меньше чем о половине веса критериев — "
                              "на ручную проверку")
            labels = {c.id: c.label for c in sc.criteria}
            for name, ids in (("knock-out", sc.knocked_out), ("на ручную проверку", sc.review),
                              ("красные флаги", sc.flags)):
                if ids:
                    lines.append(f"- {name}: " + "; ".join(f"«{labels[i]}»" for i in ids))
            lines.append("")
        if self.risks:
            lines.append("РИСКИ:")
            for f in self.risks:
                lines += _fact_lines(f)
                if f.question:
                    lines.append(f"   Вопрос: {f.question}")
            lines.append("")
        if self.questions:
            lines.append("ВОПРОСЫ НА ИНТЕРВЬЮ:")
            lines += [f"- {q}" for q in self.questions]
            lines.append("")
        if self.to_check:
            lines.append("ТРЕБУЕТ ПРОВЕРКИ (каждая часть есть в резюме, но не в одной цитате):")
            lines += [line for f in self.to_check for line in _fact_lines(f)]
            lines.append("")
        if self.insufficient_evidence:
            lines.append("ДАННЫХ НЕДОСТАТОЧНО:")
            lines += [f"- {i.get('reason') or i.get('fact_key')}" for i in self.insufficient_evidence]
            lines.append("")
        if self.dropped:
            lines.append(f"УБРАНО ПРОГРАММОЙ: {len(self.dropped)} — не нашлись в указанном месте резюме "
                         "(компания, период, цитата или число) либо касались защищённых признаков.")
        if self.warnings or self.model_warnings:
            lines.append("ПРЕДУПРЕЖДЕНИЯ КАЧЕСТВА: " + "; ".join(self.model_warnings + self.warnings))
        lines += ["", "—" * 3,
                  ("Каждый факт сверен с резюме программой: компания, период, цитаты и числа — в пределах одного "
                   "места работы или раздела. Решение всегда за рекрутером."),
                  f"Промт: summary@{self.prompt_version[:12]}"]
        return "\n".join(lines) + "\n"


def _fact_lines(f: Fact) -> list[str]:
    lines = [f"- {f.text}"]
    lines += [f"   «{q['quote']}» ({f.element})" for q in f.quotes]
    if "position_not_found" in f.notes:
        lines.append(f"   ⚠ должность «{f.position}» не найдена дословно — проверь")
    return lines


def _check_structure(answer: dict, task: Task, sources: dict) -> list[str]:
    errors = check_echo(answer, task, "summary")
    if answer.get("schema_version") != C.SCHEMA_VERSION:
        errors.append(f"schema_version must be {C.SCHEMA_VERSION}")
    for section in ("profile", "strengths", "risks"):
        items = answer.get(section)
        if not isinstance(items, list):
            errors.append(f"{section} must be a list")
            continue
        for index, item in enumerate(items):
            prefix = f"{section}[{index}]"
            if not isinstance(item, dict):
                errors.append(f"{prefix} must be an object")
                continue
            for key in ("text", "element"):
                if not C.nonempty(item.get(key)):
                    errors.append(f"{prefix}.{key} must be a non-empty string")
            for key in ("organization", "period", "position"):
                if item.get(key) is not None and not C.nonempty(item.get(key)):
                    errors.append(f"{prefix}.{key} must be a non-empty string or null")
            quotes = item.get("quotes")
            if not isinstance(quotes, list) or len(quotes) > MAX_QUOTES or not all(C.nonempty(q) for q in quotes):
                errors.append(f"{prefix}.quotes must be a list of up to {MAX_QUOTES} non-empty strings")
            if section == "risks" and ("question" not in item
                                       or item["question"] is not None and not C.nonempty(item["question"])):
                errors.append(f"{prefix}.question must be a non-empty string or null")
    questions = answer.get("questions")
    if not isinstance(questions, list) or not all(C.nonempty(q) for q in questions):
        errors.append("questions must be a list of non-empty strings")
    if not isinstance(answer.get("insufficient_evidence"), list):
        errors.append("insufficient_evidence must be a list")
    errors += C.check_insufficient(answer.get("insufficient_evidence"), sources)[0]
    if not isinstance(answer.get("warnings"), list) or not all(isinstance(w, str) for w in answer["warnings"]):
        errors.append("warnings must be a list of strings")
    extra_text = [(f"insufficient_evidence[{i}].reason", item.get("reason"))
                  for i, item in enumerate(answer.get("insufficient_evidence")
                                           if isinstance(answer.get("insufficient_evidence"), list) else [])
                  if isinstance(item, dict)]
    extra_text += [(f"warnings[{i}]", w)
                   for i, w in enumerate(answer.get("warnings") if isinstance(answer.get("warnings"), list) else [])]
    errors += forbidden_reasons(extra_text)
    return errors


KEPT, TO_CHECK, DROPPED = "kept", "to_check", "dropped"


def ground_fact(resume: Source, item: dict, section: str) -> tuple[str, Fact | None, list[str]]:
    """(KEPT, fact, notes) when everything of the fact is inside its element; (TO_CHECK, fact, notes) when, in a
    plain text, every part is found but no single quote holds them together; (DROPPED, None, reasons) otherwise."""
    reasons = forbidden_reasons([("text", item["text"]), ("position", item.get("position"))])
    element = resume.element(item["element"])
    if element is None:
        return DROPPED, None, reasons + [f"element {item['element']!r} is not in the resume"]
    text, start, end = resume.text, element.start, element.end
    notes, quotes, anchors = [], [], 0
    for key in HARD:
        value = item.get(key)
        if value is not None:
            if locate_within(text, value, start, end) is None:
                reasons.append(f"{key} {value!r} is not in {element.id}")
            else:
                anchors += 1
    for quote in item["quotes"]:
        found = locate_within(text, quote, start, end)
        if found is None:
            reasons.append(f"quote {quote!r} is not in {element.id}")
        else:
            quotes.append({"quote": quote, "start": found[0], "end": found[1]})
    if item.get("position") is not None:
        if locate_within(text, item["position"], start, end) is None:
            notes.append("position_not_found")
        else:
            anchors += 1
    in_element = numbers(text[start:end])
    for n in sorted(numbers(item["text"]) - in_element):
        reasons.append(f"the number {n} is not in {element.id}")
    for name in NAME_IN_QUOTES.findall(item["text"]):
        if locate_within(text, name, start, end) is None:
            reasons.append(f"the name «{name}» is not in {element.id}")
    if section == "risks" and not quotes:
        reasons.append("a risk needs a quote of the resume that shows it")
    elif not quotes and not anchors:
        reasons.append("nothing found to check the fact against: give the organization, period, position or a "
                       "quote as they stand in the resume")
    if reasons:
        return DROPPED, None, reasons
    fact = Fact(text=item["text"], element=element.id, organization=item.get("organization"),
                period=item.get("period"), position=item.get("position"), quotes=quotes,
                question=item.get("question"), notes=notes, section=section)
    if not resume.structured and not _held_by_one_quote(text, item, quotes):
        return TO_CHECK, fact, notes + ["not_in_one_quote"]
    return KEPT, fact, notes


def _held_by_one_quote(text: str, item: dict, quotes: list) -> bool:
    """In a plain text "one element" is the whole document, so the organization, the period, the figures and the
    names of a fact must stand together in one quote; a fact with none of them needs nothing more."""
    parts = [item[key] for key in HARD if item.get(key)] + NAME_IN_QUOTES.findall(item["text"])
    figures = numbers(item["text"])
    if not parts and not figures:
        return True
    return any(all(locate_within(text, part, q["start"], q["end"]) for part in parts)
               and figures <= numbers(text[q["start"]:q["end"]]) for q in quotes)


def question_problems(resume: Source, question: str) -> list[str]:
    """A question may not bring a number or a name the resume does not have, nor ask about a protected attribute."""
    problems = [f"the number {n} is not in the resume" for n in sorted(numbers(question) - numbers(resume.text))]
    problems += [f"the name «{name}» is not in the resume" for name in NAME_IN_QUOTES.findall(question)
                 if locate(resume.text, name) is None]
    return problems + forbidden_reasons([("question", question)])


def submit_summary(task: Task, sources: list[Source], raw, stored: StoredCard | None = None) -> SummaryResult:
    by_role = bind(task, "summary", sources, stored.ref if stored else None)
    resume = by_role["resume"]
    answer = C.parse_response(raw)
    errors = _check_structure(answer, task, {"resume": resume.as_comparison()})
    if errors:
        raise Rejected("invalid_output", errors)
    warnings, dropped, to_check, kept = [], [], [], {}
    for section, limit in LIMITS.items():
        if len(answer[section]) > limit:
            answer[section] = answer[section][:limit]
            warnings.append(f"clipped:{section}")
    for section in ("profile", "strengths", "risks"):
        kept[section] = []
        for item in answer[section]:
            status, fact, notes = ground_fact(resume, item, section)
            if status == DROPPED:
                dropped.append({"section": section, "text": item["text"], "reasons": notes})
                continue
            if section == "risks" and fact.question and question_problems(resume, fact.question):
                dropped.append({"section": "risks.question", "text": fact.question,
                                "reasons": question_problems(resume, fact.question)})
                fact = replace(fact, question=None)
            (to_check if status == TO_CHECK else kept[section]).append(fact)
            warnings += [f"{note}:{section}" for note in notes]
    questions = []
    for q in answer["questions"]:
        problems = question_problems(resume, q)
        if problems:
            dropped.append({"section": "questions", "text": q, "reasons": problems})
        else:
            questions.append(q)
    return SummaryResult(
        task_id=task.id, prompt_version=task.prompt_version, resume={"ref": resume.ref, "digest": resume.digest},
        card=stored.ref if stored else None, profile=kept["profile"], strengths=kept["strengths"],
        risks=kept["risks"], questions=questions, dropped=dropped,
        insufficient_evidence=answer["insufficient_evidence"], warnings=warnings,
        model_warnings=list(answer["warnings"]), to_check=to_check)
