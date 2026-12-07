"""Scores of a vacancy's responses: what is kept of a fit, the matrix «candidates × criteria», the shortlist.

A response is scored under one version of the vacancy's criteria card (recruiter.assess.fit). Its row keeps what
the program computed (the score, the coverage, the outcome, the status of every criterion), the model's
explanations, verdict and interview questions without quotes from the resume, and what the matrix sorts by: the
response date, the experience and the age as hh gives them. Rows live 180 days (core.state).

Scores of different card versions are not compared: the matrix shows one version, and responses scored only
under an older one are listed apart, to be scored again. Age is never a criterion (core.scorecard): it is a sort
key only, shown when the human sorts by it, and never put into the shortlist, which may go to a client.
"""
from __future__ import annotations

from datetime import datetime

from recruiter.assess.fit import KIND_LABELS, FitResult
from recruiter.core.scorecard import SCORED, Card
from recruiter.cv import contacts as C

KEEP_SECONDS = 180 * 86400
SORTS = {"score": "desc", "date": "desc", "experience": "desc", "age": "asc"}    # sort key → its default order
SORT_LABELS = {"score": "балл", "date": "дата отклика", "experience": "опыт", "age": "возраст"}
MARK = {"supported": "✅", "partial": "◐", "missing": "❌", "conflicting": "⚠", "not_mentioned": "—",
        "insufficient": "?"}
LEGEND = "✅ есть · ◐ частично · ❌ нет · ⚠ противоречие · — не упомянуто · ? проверить вручную"
OUTCOMES = {"scored": "оценён", "review": "на проверку", "knockout": "knock-out", "unscored": "без балла"}
FAILURES = {"resume_unavailable": "резюме недоступно на hh", "invalid_output": "модель дважды не дала годного ответа"}
SHORTLIST_TOP = 5
MAX_SHORTLIST = 20
CLAIM = ("Балл и покрытие считает программа по карточке критериев и цитатам, найденным в резюме; объяснения, "
         "вывод и вопросы — модели. Решение за рекрутером.")


class ScoreError(ValueError):
    """A matrix or a shortlist that cannot be built as asked; the text says what to do."""


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def subject(negotiation: dict) -> dict:
    """Who responded, as the matrix shows and sorts them: from an hh response (a list item or one response)."""
    resume = negotiation.get("resume") or {}
    name = " ".join(x for x in (resume.get("last_name"), resume.get("first_name")) if x)
    return {"negotiation": str(negotiation.get("id") or ""), "resume": resume.get("id"), "candidate": name or None,
            "resume_title": resume.get("title"), "responded_at": negotiation.get("created_at"),
            "experience_months": _int((resume.get("total_experience") or {}).get("months")),
            "age": _int(resume.get("age"))}


def scored_row(employer: str, card_ref: dict, negotiation: dict, result: FitResult, now: float) -> dict:
    sc = result.scorecard
    questions = [f["recommended_question"] for f in result.findings
                 if isinstance(f, dict) and isinstance(f.get("recommended_question"), str)
                 and f["recommended_question"].strip()]
    body = {"task": result.task_id, "verdict": result.verdict, "questions": questions,
            "knocked_out": list(sc.knocked_out), "review": list(sc.review), "flags": list(sc.flags),
            "criteria": [{"id": c.id, "status": c.status, "model_status": c.model_status, "review": c.review,
                          "explanation": result.details[c.id]["explanation"]} for c in sc.criteria]}
    return {"employer": employer, "vacancy": card_ref["vacancy"], "card_version": card_ref["version"],
            "status": "scored", "score": sc.score, "coverage": sc.coverage, "outcome": sc.outcome,
            **subject(negotiation), "body": body, "created_at": now}


def failed_row(employer: str, card_ref: dict, negotiation: dict, code: str, reasons: list[str], now: float) -> dict:
    return {"employer": employer, "vacancy": card_ref["vacancy"], "card_version": card_ref["version"],
            "status": "failed", **subject(negotiation), "body": {"error": code, "reasons": list(reasons)[:5]},
            "created_at": now}


# ── the matrix ───────────────────────────────────────────────────────────────

def _when(value) -> float | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return None


KEYS = {"score": lambda r: r["score"], "date": lambda r: _when(r["responded_at"]),
        "experience": lambda r: r["experience_months"], "age": lambda r: r["age"]}


def ordered(rows: list[dict], sort: str, order: str) -> list[dict]:
    """Rows by the key; rows without it (no score, no age given) after the rest. By score, knock-outs go last:
    a knock-out is a proposal to refuse, whatever the rest of the card says."""
    key = KEYS[sort]
    rows = sorted(rows, key=lambda r: r["negotiation"])          # a stable order for equal keys
    known = sorted((r for r in rows if key(r) is not None), key=key, reverse=order == "desc")
    unknown = [r for r in rows if key(r) is None]
    if sort != "score":
        return known + unknown
    return ([r for r in known + unknown if r["outcome"] != "knockout"]
            + [r for r in known + unknown if r["outcome"] == "knockout"])


def columns(card: Card) -> list[dict]:
    total = sum(c.weight for c in card.criteria if c.kind in SCORED)
    return [{"column": f"К{i}", "id": c.id, "label": c.label, "kind": c.kind,
             "share": round(100 * c.weight / total, 1) if c.kind in SCORED and total else None}
            for i, c in enumerate(card.criteria, 1)]


def split(rows: list[dict], version: int) -> tuple[list[dict], list[dict], list[dict]]:
    """(scored under this version, failed under it, scored only under an older version — the latest of those)."""
    current = {r["negotiation"] for r in rows if r["card_version"] == version}
    scored = [r for r in rows if r["card_version"] == version and r["status"] == "scored"]
    failed = [r for r in rows if r["card_version"] == version and r["status"] == "failed"]
    older: dict[str, dict] = {}
    for r in rows:
        if r["status"] == "scored" and r["card_version"] < version and r["negotiation"] not in current:
            if r["negotiation"] not in older or r["card_version"] > older[r["negotiation"]]["card_version"]:
                older[r["negotiation"]] = r
    return scored, failed, list(older.values())


def name(row: dict) -> str:
    return row["candidate"] or "(имя скрыто)"


def experience(months) -> str:
    if months is None:
        return "—"
    years, rest = divmod(months, 12)
    return " ".join(x for x in (f"{years} г." if years else "", f"{rest} мес." if rest else "") if x) or "0 мес."


def _cell(value) -> str:
    return str(value).replace("|", "/").replace("\n", " ")


def matrix(vacancy: str, version: int, card: Card, rows: list[dict], sort: str = "score",
           order: str | None = None) -> dict:
    if sort not in SORTS:
        raise ScoreError(f"sort must be one of {list(SORTS)}")
    order = order or SORTS[sort]
    if order not in ("asc", "desc"):
        raise ScoreError("order must be asc or desc")
    cols = columns(card)
    scored, failed, older = split(rows, version)
    show_age = sort == "age"
    out_rows = []
    for rank, r in enumerate(ordered(scored, sort, order), 1):
        statuses = {c["id"]: c["status"] for c in r["body"]["criteria"]}
        item = {"rank": rank, "negotiation_id": r["negotiation"], "candidate": name(r), "resume_id": r["resume"],
                "resume_title": r["resume_title"], "responded_at": r["responded_at"],
                "experience_months": r["experience_months"], "score": r["score"], "coverage": r["coverage"],
                "outcome": r["outcome"], "statuses": statuses, "knocked_out": r["body"]["knocked_out"],
                "review": r["body"]["review"], "flags": r["body"]["flags"]}
        if show_age:
            item["age"] = r["age"]
        out_rows.append(item)

    head = ["#", "Кандидат", "Балл", "Покрытие", "Итог", "Отклик", "Опыт"] + (["Возраст"] if show_age else [])
    lines = [f"**{_cell(card.title)}** — вакансия {vacancy}, карточка критериев v{version}; сортировка: "
             f"{SORT_LABELS[sort]}, {'по убыванию' if order == 'desc' else 'по возрастанию'}.", ""]
    if out_rows:
        lines += ["| " + " | ".join(head + [c["column"] for c in cols]) + " |",
                  "|" + "---|" * (len(head) + len(cols))]
        for item in out_rows:
            cells = [str(item["rank"]), _cell(item["candidate"]),
                     "—" if item["score"] is None else str(item["score"]),
                     "—" if item["coverage"] is None else f"{round(100 * item['coverage'])} %",
                     OUTCOMES.get(item["outcome"], item["outcome"]), str(item["responded_at"] or "—")[:10],
                     experience(item["experience_months"])]
            if show_age:
                cells.append("—" if item["age"] is None else str(item["age"]))
            cells += [MARK.get(item["statuses"].get(c["id"]), "·") for c in cols]
            lines.append("| " + " | ".join(cells) + " |")
        lines += ["", "Критерии: " + "; ".join(
            f"{c['column']} — {_cell(c['label'])} ({KIND_LABELS[c['kind']]}"
            + (f", {c['share']:g} %" if c["share"] is not None else "") + ")" for c in cols) + ".",
            f"Знаки: {LEGEND}."]
    else:
        lines.append("Оценённых откликов по этой версии карточки нет.")
    if failed:
        lines += ["", "Не оценены: " + "; ".join(
            f"{_cell(name(r))} (отклик {r['negotiation']}): {FAILURES.get(r['body']['error'], r['body']['error'])}"
            for r in failed) + "."]
    if older:
        lines += ["", f"Оценены только по старой версии карточки: {len(older)} — оцените заново, чтобы сравнивать "
                      "по текущей."]
    return {"vacancy_id": vacancy, "card_version": version, "card_title": card.title, "sort": sort, "order": order,
            "criteria": cols, "rows": out_rows,
            "failed": [{"negotiation_id": r["negotiation"], "candidate": name(r), "error": r["body"]["error"]}
                       for r in failed],
            "outdated": [{"negotiation_id": r["negotiation"], "candidate": name(r), "card_version": r["card_version"],
                          "score": r["score"]} for r in older],
            "table": "\n".join(lines) + "\n"}


# ── the shortlist ────────────────────────────────────────────────────────────

def shortlist(vacancy: str, version: int, card: Card, rows: list[dict], today: str,
              picks: list[str] | None = None, top: int | None = None) -> dict:
    """The chosen responses, or the top by score among those with a score and no knock-out."""
    scored, _, _ = split(rows, version)
    by_id = {r["negotiation"]: r for r in scored}
    if picks:
        picks = [str(p) for p in dict.fromkeys(picks)]
        missing = [p for p in picks if p not in by_id]
        if missing:
            raise ScoreError(f"no score under card version {version} for responses {missing}: score them first")
        chosen = [by_id[p] for p in picks]
    else:
        top = SHORTLIST_TOP if top is None else top
        chosen = [r for r in ordered(scored, "score", "desc") if r["score"] is not None
                  and r["outcome"] != "knockout"][:top]
        if not chosen:
            raise ScoreError(f"no response has a score without a knock-out under card version {version}: score the "
                             "responses first, or name the ones to put in")
    if len(chosen) > MAX_SHORTLIST:
        raise ScoreError(f"a shortlist holds up to {MAX_SHORTLIST} candidates")
    cols = {c["id"]: c for c in columns(card)}
    lines = [f"# Шортлист: {_cell(card.title)}",
             f"Вакансия {vacancy} · карточка критериев v{version} · кандидатов: {len(chosen)} · {today}", "", CLAIM]
    for n, r in enumerate(chosen, 1):
        body = r["body"]
        lines += ["", f"## {n}. {_cell(name(r))}" + ("" if r["score"] is None else f" — {r['score']}/100")]
        about = [f"Отклик {str(r['responded_at'] or '—')[:10]}", f"опыт {experience(r['experience_months'])}"]
        if r["resume_title"]:
            about.append(f"резюме «{C.redact(_cell(r['resume_title']))[0]}»")
        lines.append(" · ".join(about + [f"отклик hh {r['negotiation']}"]))
        if r["coverage"] is not None:
            lines.append(f"Покрытие критериев данными резюме: {round(100 * r['coverage'])} %. "
                         f"Итог: {OUTCOMES.get(r['outcome'], r['outcome'])}.")
        if body["knocked_out"]:
            lines.append("Knock-out: " + "; ".join(f"«{_cell(cols[i]['label'])}»" for i in body["knocked_out"])
                         + " — предложение отказа, решение за рекрутером.")
        if body["flags"]:
            lines.append("Красные флаги: " + "; ".join(f"«{_cell(cols[i]['label'])}»" for i in body["flags"]) + ".")
        lines.append("Критерии:")
        for c in body["criteria"]:
            col = cols[c["id"]]
            share = f", {col['share']:g} %" if col["share"] is not None else ""
            lines.append(f"- {MARK.get(c['status'], '·')} {_cell(col['label'])} ({KIND_LABELS[col['kind']]}{share}): "
                         f"{C.redact(_cell(c['explanation']))[0]}")
        lines.append(f"Вывод: {C.redact(_cell(body['verdict']))[0]}")
        if body["questions"]:
            lines.append("Вопросы на интервью:")
            lines += [f"- {C.redact(_cell(q))[0]}" for q in body["questions"]]
    lines += ["", f"Знаки: {LEGEND}."]
    return {"vacancy_id": vacancy, "card_version": version, "negotiation_ids": [r["negotiation"] for r in chosen],
            "document": "\n".join(lines) + "\n"}
