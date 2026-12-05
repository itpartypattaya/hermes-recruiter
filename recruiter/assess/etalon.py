"""The etalon: does the fit check keep the candidates a recruiter invited and drop those the recruiter rejected?

The recruiter's decisions are already in the hh funnel of a vacancy: the responses moved on (a call, «consider»,
an interview, an offer, hired) are «invited», those refused by the employer are «rejected». A sample of both is
scored by the same fit check the tools use, under the vacancy's saved criteria card and one fixed model, and
compared with those decisions. The rules are fixed before the model answers anything: the sample, the card, the
model, the score below which the plugin would drop a candidate and the thresholds are written into the run's
manifest by `sample`, and `run` and `report` refuse to work with other ones.

The plugin «drops» a candidate when the program knocks them out, or when a confident score (outcome `scored`)
is below the cut score. A score that needs a human look (outcome `review`) is not a drop: the human sees it. A
response without a score (the resume speaks to less than half of the weighted criteria) is shown apart and kept
out of the two rates, as the plan asks; a knock-out without a score is a drop. A response that could not be
scored (the resume is closed, the model twice failed) is shown apart too. The same rates over the whole sample
count every response without a confident outcome against the plugin: an invited one without a score or not
scored as dropped (the matrix puts it after every score), a rejected one as kept. A verdict
needs both views: the rates over the scored part may pass while the whole sample does not confirm them.

Without hh's history (`history: not_used`, the usual case: hh gives it only with paid API access) the «rejected»
also hold people the recruiter turned down after a call: their resume passed, and the plugin keeps them, as it
should. Each of them pulls the measured cut down, never up, so the cut is a lower bound there, while the recall is
measured on clean data (the invited). A run whose recall and knock-outs pass — over the scored part and over the
whole sample — and whose cut does not is therefore «not proven», not «failed»; a recall below its threshold fails
whatever the history (plan, decision of 06.12).
With the history a refusal after an invitation counts as invited and the verdicts are as above.

Rates come with a 95 % Wilson interval: 30 of 30 is a pass on the sample, and still only says «at least ~89 %»
about other responses. The report holds counts and rates only: no names, no ids of candidates.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

from recruiter.assess.llm import fixed_temperature

INVITED = ("phone_interview", "consider", "assessment", "interview", "offer", "hired")
REJECTED = ("discard_by_employer",)
LABELS = ("invited", "rejected")
THRESHOLDS = {"recall": 0.90, "cut": 0.40, "knockout": 0.05}   # the plan's proposal, written before any run
CUT_SCORE = 50
GRID = (30, 40, 50, 60, 70)
PER_CLASS = 40
MAX_PER_CLASS = 200
SEED = 1
FORMAT = 1
Z95 = 1.959964

FAILURES = {"resume_unavailable": "резюме закрыто или удалено на hh",
            "invalid_output": "модель дважды не дала годного ответа"}
VERDICTS = {
    "pass": "✅ Зачёт: пороги пройдены и на оценённой части, и по всей выборке.",
    "pass_on_scored": "◐ Пороги пройдены на оценённой части; по всей выборке (неоценённые — против плагина) "
                      "результат не подтверждён.",
    "fail": "❌ Незачёт: хотя бы один порог не пройден.",
    "not_proven": "◌ Не доказано: полнота по «звать» и knock-out в норме, отсечение ниже порога. История откликов "
                  "не читалась, поэтому в «отказах» есть и отказы после звонка: по резюме такие люди прошли, плагин "
                  "их честно оставляет, и каждый тянет измеренное отсечение вниз — это нижняя граница, а не провал. "
                  "Доказать можно выборкой с `--history` (платный доступ к API hh).",
    "incomplete": "⏳ Прогон не закончен: часть выборки ещё не оценена — запустите `run` ещё раз. Зачёта нет.",
    "insufficient": "— Нечего считать: нет оценённых позванных или отказанных.",
}


class EtalonError(ValueError):
    """A run that cannot go on as asked; the text says what to do."""


def pick(pool: dict[str, list[dict]], per_class: int, seed: int) -> list[dict]:
    """Up to per_class responses of each label, the same for the same pool and seed (sorted by id first)."""
    out = []
    for label in LABELS:
        items = sorted(pool.get(label, []), key=lambda i: i["negotiation"])
        rng = random.Random(f"{seed}:{label}")
        chosen = items if len(items) <= per_class else rng.sample(items, per_class)
        out += sorted(({**i, "label": label} for i in chosen), key=lambda i: i["negotiation"])
    return out


def invited_before(history: dict, vacancy: str, invited: tuple[str, ...]) -> bool:
    """hh's history of a resume with this employer: was it ever moved to an «invited» state for this vacancy?"""
    for v in (history or {}).get("vacancies") or []:
        if str((v or {}).get("id") or "") != vacancy:
            continue
        for item in v.get("items") or []:
            if str(((item or {}).get("employer_state") or {}).get("id") or "") in invited:
                return True
    return False


def decision(row: dict | None, cut_score: int) -> str:
    """pending | failed | cut | kept | null — what the plugin would do with this response."""
    if row is None:
        return "pending"
    if row.get("status") == "failed":
        return "failed"
    if row.get("outcome") == "knockout":
        return "cut"
    score = row.get("score")
    if score is None:
        return "null"
    if row.get("outcome") == "scored" and score < cut_score:
        return "cut"
    return "kept"


def wilson(k: int, n: int) -> tuple[float, float] | None:
    if n <= 0:
        return None
    p = k / n
    d = 1 + Z95 ** 2 / n
    centre = (p + Z95 ** 2 / (2 * n)) / d
    half = Z95 * math.sqrt(p * (1 - p) / n + Z95 ** 2 / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass
class Rate:
    k: int
    n: int

    @property
    def value(self) -> float | None:
        return self.k / self.n if self.n else None

    def to_dict(self) -> dict:
        ci = wilson(self.k, self.n)
        return {"k": self.k, "n": self.n, "value": self.value, "ci95": list(ci) if ci else None}


def _counts(sample: list[dict], results: dict[str, dict], cut_score: int) -> dict:
    counts = {label: {"sample": 0, "cut": 0, "kept": 0, "null": 0, "failed": 0, "pending": 0, "knockout": 0,
                      "knockout_null": 0, "failures": {}} for label in LABELS}
    for item in sample:
        c = counts[item["label"]]
        row = results.get(item["negotiation"])
        d = decision(row, cut_score)
        c["sample"] += 1
        c[d] += 1
        if d == "failed":
            code = str(row.get("error") or "other")
            c["failures"][code] = c["failures"].get(code, 0) + 1
        if row and row.get("status") != "failed" and row.get("outcome") == "knockout":
            c["knockout"] += 1
            if row.get("score") is None:
                c["knockout_null"] += 1
    return counts


def measure(sample: list[dict], results: dict[str, dict], cut_score: int, thresholds: dict, history: str) -> dict:
    """Counts, rates over the scored part and over the whole sample, and the verdict, at one cut score. history:
    the manifest's `used` / `not_used` — without it a cut below its threshold alone is «not proven»."""
    c = _counts(sample, results, cut_score)
    inv, rej = c["invited"], c["rejected"]
    scored_inv = inv["cut"] + inv["kept"]
    with_outcome_inv = scored_inv + inv["null"]
    rates = {"recall": Rate(inv["kept"], scored_inv), "cut": Rate(rej["cut"], rej["cut"] + rej["kept"]),
             "knockout": Rate(inv["knockout"], with_outcome_inv)}
    # the whole sample, every response without a confident outcome counted against the plugin: an invited one
    # without a score or not scored at all as dropped (the matrix puts it after every score), a rejected one as kept
    whole = {"recall": Rate(inv["kept"], inv["sample"]), "cut": Rate(rej["cut"], rej["sample"]),
             "knockout": Rate(inv["knockout"] + inv["failed"] + inv["pending"], inv["sample"])}

    def invited_pass(r: dict) -> bool:
        return (r["recall"].value is not None and r["recall"].value >= thresholds["recall"]
                and r["knockout"].value is not None and r["knockout"].value <= thresholds["knockout"])

    def passes(r: dict) -> bool:
        return invited_pass(r) and r["cut"].value is not None and r["cut"].value >= thresholds["cut"]

    if inv["pending"] or rej["pending"]:
        verdict = "incomplete"
    elif not scored_inv or not (rej["cut"] + rej["kept"]):
        verdict = "insufficient"
    elif not passes(rates):
        # «not proven» only when the invited pass over the whole sample too: unscored invited are not clean data
        verdict = "not_proven" if history != "used" and invited_pass(rates) and invited_pass(whole) else "fail"
    else:
        verdict = "pass" if passes(whole) else "pass_on_scored"
    return {"cut_score": cut_score, "counts": c, "rates": {k: v.to_dict() for k, v in rates.items()},
            "whole": {k: v.to_dict() for k, v in whole.items()}, "verdict": verdict}


def evaluate(manifest: dict, results: dict[str, dict]) -> dict:
    """The verdict at the manifest's cut score and, for reference only, the same at the grid's cut scores."""
    sample, thresholds, history = manifest["sample"], manifest["thresholds"], manifest["history"]
    main = measure(sample, results, manifest["cut_score"], thresholds, history)
    grid = [measure(sample, results, s, thresholds, history) for s in manifest["grid"]]
    return {"main": main, "grid": [{"cut_score": g["cut_score"], "rates": g["rates"], "verdict": g["verdict"]}
                                   for g in grid]}


# ── the report ───────────────────────────────────────────────────────────────

def _pct(value: float | None) -> str:
    return "—" if value is None else f"{100 * value:.1f}".replace(".", ",") + " %"


def _rate(r: dict) -> str:
    return "—" if not r["n"] else f"{r['k']}/{r['n']} = {_pct(r['value'])}"


def _ci(r: dict) -> str:
    return "—" if not r["ci95"] else f"{_pct(r['ci95'][0])} – {_pct(r['ci95'][1])}"


ROWS = (("recall", "Полнота по «звать»", "≥", "100 %"), ("cut", "Отсечение отказанных", "≥", "0 %"),
        ("knockout", "Knock-out у позванных", "≤", "0 %"))


def _sampling(model: dict) -> str:
    effort = model.get("reasoning_effort")
    if not effort:
        return "temperature 0"
    return (f"reasoning `{effort}`, temperature 0" if fixed_temperature(effort) else
            f"reasoning `{effort}`, temperature модели (с рассуждением OpenAI не принимает temperature)")


def report(manifest: dict, outcome: dict) -> str:
    """Markdown: counts and rates only."""
    main, t = outcome["main"], manifest["thresholds"]
    inv, rej = main["counts"]["invited"], main["counts"]["rejected"]
    pop = manifest["population"]
    lines = [f"# Эталон отбора: вакансия {manifest['vacancy']}", "",
             f"- Модель: `{manifest['model']['name']}` ({manifest['model']['host']}), {_sampling(manifest['model'])}",
             f"- Карточка критериев: версия {manifest['card']['version']}, отпечаток `{manifest['card']['digest'][:12]}`"
             " — правки после фиксации выборки код не пускает",
             f"- Выборка: до {manifest['per_class']} на класс, seed {manifest['seed']}; в воронке позвано "
             f"{pop['invited']}, отказано {pop['rejected']}"
             + ("; hh отдал не все отклики (предел списка)" if pop.get("truncated") else ""),
             f"- Позваны — коллекции {', '.join(manifest['classes']['invited'])}; отказ — "
             f"{', '.join(manifest['classes']['rejected'])}",
             "- История откликов: " + (f"прочитана — {manifest['relabeled']} отказанных сначала были позваны и "
                                       "посчитаны позванными (hh хранит 10 последних переходов отклика: звонок "
                                       "раньше них не виден)" if manifest["history"] == "used" else
                                       "не читалась — в «отказ» могут попасть отказы после звонка"),
             f"- Плагин «отсекает»: knock-out или уверенный балл ниже {main['cut_score']}; балл на ручной проверке "
             "не отсечение", "", "## Итог", "", VERDICTS[main["verdict"]], "",
             "| | Позваны | Отказаны |", "|---|---|---|"]
    for key, name in (("sample", "В выборке"), ("cut", "Отсечены плагином"), ("kept", "Не отсечены"),
                      ("null", "Без балла (резюме покрывает < 50 % веса)"), ("failed", "Не оценены"),
                      ("pending", "Ещё не оценены")):
        lines.append(f"| {name} | {inv[key]} | {rej[key]} |")
    lines.append(f"| из отсечённых — knock-out | {inv['knockout']} | {rej['knockout']} |")
    if inv["knockout_null"] or rej["knockout_null"]:
        lines.append(f"| knock-out без балла (в отсечении) | {inv['knockout_null']} | {rej['knockout_null']} |")
    for label, c in (("позванных", inv), ("отказанных", rej)):
        for code, n in sorted(c["failures"].items()):
            lines.append(f"| не оценены у {label}: {FAILURES.get(code, code)} | "
                         + (f"{n} | |" if c is inv else f"| {n} |"))
    lines += ["", f"## Метрики (порог балла {main['cut_score']})", "",
              "| Метрика | На оценённых | 95 % (Уилсон) | Порог | Вся выборка | «Звать всех» |",
              "|---|---|---|---|---|---|"]
    for key, name, sign, base in ROWS:
        r, w = main["rates"][key], main["whole"][key]
        lines.append(f"| {name} | {_rate(r)} | {_ci(r)} | {sign} {_pct(t[key])} | {_rate(w)} | {base} |")
    lines += ["", "«Вся выборка»: позванные без балла и неоценённые считаются отсечёнными (в матрице они после всех "
              "баллов), отказанные без балла и неоценённые — не отсечёнными.", "",
              "## Для справки: другие пороги балла (зачёт не меняют)", "",
              "| Порог балла | Полнота по «звать» | Отсечение | Итог |", "|---|---|---|---|"]
    for g in outcome["grid"]:
        lines.append(f"| {g['cut_score']} | {_rate(g['rates']['recall'])} | {_rate(g['rates']['cut'])} | "
                     f"{g['verdict']} |")
    lines += ["", "Новый порог, подсказанный этой таблицей, проверяется на свежей выборке, а не на этой.", "",
              "Оговорки: интервал говорит, насколько результат переносится на другие отклики той же вакансии; "
              "карточка должна быть составлена по тексту вакансии, а не подогнана под эти решения; hh отдаёт "
              "текущую версию резюме, а рекрутер мог видеть прежнюю."]
    return "\n".join(lines) + "\n"
