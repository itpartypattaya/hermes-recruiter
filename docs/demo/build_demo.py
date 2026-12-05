"""Build the demo: play the story through the real server (demo_story.py), draw the frames, encode GIF and MP4.

    uv run python docs/demo/build_demo.py       # writes docs/demo/demo.gif and docs/demo/demo.mp4

Needs ffmpeg on PATH for the encoding; the frames are drawn with Pillow (a dependency of reportlab) in the DejaVu
Sans fonts the package ships. Every caption states what the story shows, and every fact on screen comes from
the story: tests/test_demo.py checks both.
"""
from __future__ import annotations

import argparse
import logging
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import demo_story as scenario  # noqa: E402

from recruiter.assess.scoring import OUTCOMES  # noqa: E402

FONTS = scenario.ROOT / "recruiter" / "cv" / "fonts"
W, H = 1280, 720                       # design units; a frame is drawn at W*scale × H*scale pixels
X0, X1, TOP, BOTTOM = 48, 1232, 84, 640
BG, PANEL, BORDER = "#0d1117", "#161b22", "#30363d"
TEXT, MUTED, ACCENT, TOOL = "#e6edf3", "#8b949e", "#58a6ff", "#7ee787"
USER = "#1f4f8f"
GREEN, AMBER, RED = "#3fb950", "#d29922", "#f85149"
STEPS = [("Отклики", "Responses"), ("Критерии", "Criteria"), ("Оценка с цитатами", "Scoring with quotes"),
         ("Шортлист", "Shortlist"), ("Черновик ответа", "Draft reply"), ("Подтверждение", "Approval")]
# The matrix gives statuses; the report and the shortlist name them in words. Colours and marks drawn here
# (DejaVu has no emoji, so the shortlist's ✅ and ❌ become ✓ and ✗).
MARKS = {"supported": ("✓", GREEN), "partial": ("◐", AMBER), "missing": ("✗", RED), "conflicting": ("⚠", RED),
         "not_mentioned": ("—", MUTED), "insufficient": ("?", AMBER)}
EMOJI = {"✅": "✓", "❌": "✗"}
REPO = "github.com/itpartypattaya/hermes-recruiter"
KINDS = {"knockout": "knock-out", "required": "обязательный", "preferred": "желательный", "red_flag": "красный флаг"}


class Overflow(ValueError):
    """Text that does not fit the frame: the scene must be shortened, not clipped."""


def glyphs(path: Path) -> set[int]:
    from reportlab.pdfbase.ttfonts import TTFontFile
    return set(TTFontFile(str(path)).charToGlyph)


class Frame:
    """One frame: the window chrome (step, progress, caption) and drawing helpers in design units."""

    covered: dict[bool, set[int]] = {}

    def __init__(self, scale: float, step: int | None = None, caption: str = ""):
        self.s = scale
        self.im = Image.new("RGB", (round(W * scale), round(H * scale)), BG)
        self.d = ImageDraw.Draw(self.im)
        if not Frame.covered:
            Frame.covered = {False: glyphs(FONTS / "DejaVuSans.ttf"), True: glyphs(FONTS / "DejaVuSans-Bold.ttf")}
        self.chrome(step, caption)

    def font(self, size: float, bold: bool = False):
        name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
        return ImageFont.truetype(str(FONTS / name), max(1, round(size * self.s)))

    def width(self, text: str, size: float, bold: bool = False) -> float:
        return self.font(size, bold).getlength(text) / self.s

    def text(self, x, y, text: str, size: float, color=TEXT, bold=False, anchor="la") -> float:
        missing = {ch for ch in text if ord(ch) not in Frame.covered[bold] and not ch.isspace()}
        if missing:
            raise ValueError(f"no glyph in DejaVu Sans for {sorted(missing)}")
        self.d.text((x * self.s, y * self.s), text, font=self.font(size, bold), fill=color, anchor=anchor)
        return self.width(text, size, bold)

    def box(self, x0, y0, x1, y1, fill=PANEL, outline=BORDER, radius=10, line=1):
        self.d.rounded_rectangle([x0 * self.s, y0 * self.s, x1 * self.s, y1 * self.s], radius=radius * self.s,
                                 fill=fill, outline=outline, width=max(1, round(line * self.s)))

    def wrap(self, text: str, size: float, width: float, bold=False) -> list[str]:
        lines = []
        for para in text.split("\n"):
            line = ""
            for word in para.split(" "):
                candidate = f"{line} {word}" if line else word
                if self.width(candidate, size, bold) <= width:
                    line = candidate
                elif not line:
                    raise Overflow(f"a word wider than {width}: {word!r}")
                else:
                    lines.append(line)
                    line = word
            lines.append(line)
        return lines

    def para(self, x, y, text: str, size: float, width: float, color=TEXT, bold=False, leading=1.4) -> float:
        for line in self.wrap(text, size, width, bold):
            self.text(x, y, line, size, color, bold)
            y += size * leading
        return y

    def fits(self, y: float, bottom: float = BOTTOM) -> float:
        if y > bottom:
            raise Overflow(f"content runs to {y:.0f}, past {bottom}")
        return y

    # ── pieces ──────────────────────────────────────────────────────────────

    def chrome(self, step: int | None, caption: str):
        if step is not None:
            ru, en = STEPS[step]
            x = self.text(X0, 26, f"{step + 1} / {len(STEPS)}", 15, MUTED)
            x = X0 + x + 16 + self.text(X0 + x + 16, 22, ru, 21, TEXT, bold=True)
            self.text(x + 10, 26, f"· {en}", 15, MUTED)
            seg = (X1 - X0 - 10 * (len(STEPS) - 1)) / len(STEPS)
            for i in range(len(STEPS)):
                left = X0 + i * (seg + 10)
                self.box(left, 58, left + seg, 62, fill=ACCENT if i <= step else BORDER, outline=None, radius=2)
        self.text(X1, 26, "hermes-recruiter · демо на выдуманных данных", 14, MUTED, anchor="ra")
        if caption:
            self.box(0, 662, W, H, fill="#0a0d12", outline=None, radius=0)
            lines = self.wrap(caption, 19, X1 - X0)
            if len(lines) > 2:
                raise Overflow(f"caption of {len(lines)} lines: {caption!r}")
            y = 691 - (len(lines) - 1) * 13
            for line in lines:
                self.text(W / 2, y, line, 19, TEXT, anchor="mm")
                y += 26

    def user(self, y: float, text: str, full: str) -> float:
        """The recruiter's message, right-aligned; `full` sizes the bubble so it does not grow while typing."""
        width = min(self.width(full, 18) + 2, 700)
        lines = self.wrap(full, 18, width)
        height = len(lines) * 26 + 22
        self.box(X1 - width - 32, y, X1, y + height, fill=USER, outline=None, radius=14)
        shown, ty = text, y + 12
        for line in lines:
            part, shown = shown[:len(line)], shown[len(line) + 1:]
            if part:
                self.text(X1 - width - 16, ty, part, 18)
            ty += 26
        return self.fits(y + height + 16)

    def tool(self, y: float, name: str, detail: str = "") -> float:
        width = 30 + self.width(name, 15, True) + (self.width(detail, 14) + 14 if detail else 0)
        self.box(X0, y, X0 + width + 16, y + 32, fill="#10151c", radius=8)
        x = X0 + 14 + self.text(X0 + 14, y + 8, "▸", 15, TOOL)
        x += 8 + self.text(x + 8, y + 7, name, 15, TOOL, bold=True)
        if detail:
            self.text(x + 22, y + 8, detail, 14, MUTED)
        return self.fits(y + 46)

    def badge(self, x, y, label: str, color: str, size=13) -> float:
        width = self.width(label, size, True) + 16
        self.box(x, y, x + width, y + size + 10, fill=PANEL, outline=color, radius=(size + 10) / 2)
        self.text(x + 8, y + 4, label, size, color, bold=True)
        return width


# ── what the scenes show, from the story ─────────────────────────────────────

def status_color(status: str) -> str:
    if status.startswith("подтвержд"):
        return GREEN
    if status.startswith(("противореч", "нет")):
        return RED
    return AMBER


def years(months: int | None) -> str:
    if not months:
        return "опыт не указан"
    y = months // 12
    word = "год" if y % 10 == 1 and y % 100 != 11 else "года" if 2 <= y % 10 <= 4 and not 12 <= y % 100 <= 14 else "лет"
    return f"опыт {y} {word}" + (f" {months % 12} мес." if months % 12 else "")


def names(story: dict) -> dict[str, str]:
    """Candidates as the recruiter sees them (score_queue gives a hidden name in Russian)."""
    return {f["negotiation_id"]: f["candidate"] for f in story["fits"]}


def refusal(story: dict) -> str:
    text = story["read_only"].split("hh_message_confirm: ", 1)[-1]
    return text.split(". ", 1)[0] + "."


def typing(text: str, seconds: float = 1.2, fps: int = 15):
    steps = max(1, round(seconds * fps))
    for i in range(1, steps + 1):
        yield text[:round(len(text) * i / steps)], 1 / fps


# ── scenes: each yields (frame, seconds) ─────────────────────────────────────

def title(s: float, story: dict):
    pipeline = ["Отклики", "Оценка с цитатами", "Шортлист", "Черновик ответа", "Подтверждение"]

    def draw(k: int) -> Frame:
        f = Frame(s)
        f.text(W / 2, 230, "hermes-recruiter", 56, TEXT, bold=True, anchor="mm")
        f.text(W / 2, 290, "MCP-сервер и плагин Hermes для рекрутера: hh.ru, оценка, шортлист", 21, MUTED, anchor="mm")
        widths = [f.width(p, 17, True) + 28 for p in pipeline]
        x = W / 2 - (sum(widths) + 34 * (len(pipeline) - 1)) / 2
        for i, (p, w) in enumerate(zip(pipeline, widths)):
            if i < k:
                f.box(x, 352, x + w, 388, fill=PANEL, outline=ACCENT, radius=18)
                f.text(x + w / 2, 370, p, 17, TEXT, bold=True, anchor="mm")
                if i < len(pipeline) - 1:
                    f.text(x + w + 17, 370, "→", 18, MUTED, anchor="mm")
            x += w + 34
        f.para(250, 452, "Данные выдуманы, hh.ru — фейк из тестов, сервер настоящий. Ответы модели — заготовки; "
                         "балл, проверку цитат и подтверждение делает код.", 16, W - 500, MUTED)
        return f

    for k in range(len(pipeline) + 1):
        yield draw(k), 0.25 if k < len(pipeline) else 2.75


def responses(s: float, story: dict):
    who = names(story)
    rows = story["responses"]
    caption = "Агент читает отклики через API hh.ru: только чтение, без записи"

    def draw(typed: str, chip: bool, shown: int) -> Frame:
        f = Frame(s, 0, caption)
        y = f.user(TOP + 8, typed, story["ask"])
        if chip:
            y = f.tool(y, "hh_responses", f"vacancy_id={scenario.VACANCY}")
        if shown:
            f.box(X0, y, X1, y + 58 + 64 * len(rows))
            f.text(X0 + 20, y + 16, f"Откликов: {len(rows)}", 17, MUTED)
            ry = y + 52
            for item in rows[:shown]:
                name = who[item["negotiation_id"]]
                f.box(X0 + 20, ry + 6, X0 + 64, ry + 50, fill="#22324a", outline=None, radius=22)
                initials = "".join(p[0] for p in name.split()[:2]) if not name.startswith("(") else "?"
                f.text(X0 + 42, ry + 28, initials, 16, TEXT, bold=True, anchor="mm")
                f.text(X0 + 80, ry + 6, name, 18, TEXT, bold=True)
                f.text(X0 + 80, ry + 31, f"{item['title']} · {item['area']} · {years(item['experience_months'])}",
                       15, MUTED)
                ry += 64
            f.fits(y + 58 + 64 * len(rows))
        return f

    for part, t in typing(story["ask"]):
        yield draw(part, False, 0), t
    yield draw(story["ask"], True, 0), 0.6
    for k in range(1, len(rows) + 1):
        yield draw(story["ask"], True, k), 0.35 if k < len(rows) else 3.0


def criteria(s: float, story: dict):
    card = story["card"]
    kinds = {"knockout": ("knock-out", RED), "required": ("обязательный", ACCENT), "preferred": ("желательный", MUTED)}
    f = Frame(s, 1, "Критерии задаёт рекрутер. Возраст, пол и фото программа критериями не примет")
    y = f.tool(TOP + 8, "recruiter_card_save", f"vacancy_id={scenario.VACANCY} · версия 1")
    f.box(X0, y, X1, y + 70 + 56 * len(card["criteria"]))
    f.text(X0 + 20, y + 18, f"Карточка критериев: {card['title']}", 19, TEXT, bold=True)
    ry = y + 64
    for c in card["criteria"]:
        label, color = kinds[c["kind"]]
        if c["weight"]:
            label += f" · {c['weight']} %"
        w = f.badge(X0 + 20, ry + 4, label, color)
        f.text(X0 + 36 + max(w, 190), ry + 4, c["label"], 18, TEXT)
        ry += 56
    f.fits(ry + 6)
    yield f, 5.0


def fit_card(f: Frame, y: float, fit: dict, title_of: str, highlight: bool) -> float:
    rows = fit["criteria"]
    height = 96 + sum(46 + 30 * len(c["quotes"]) for c in rows) + 4
    f.box(X0, y, X1, y + height)
    f.text(X0 + 22, y + 18, fit["candidate"], 21, TEXT, bold=True)
    f.text(X0 + 22, y + 50, title_of, 15, MUTED)
    outcome = OUTCOMES[fit["outcome"]]
    color = {"scored": GREEN, "review": AMBER, "knockout": RED}.get(fit["outcome"], MUTED)
    w = f.badge(X1 - 22 - f.width(outcome, 14, True) - 16, y + 52, outcome, color, 14)
    score = str(fit["score"]) if fit["score"] is not None else "—"
    sw = f.width("/100", 18)
    f.text(X1 - 22 - sw - w - 20, y + 10, score, 40, TEXT, bold=True, anchor="ra")
    f.text(X1 - 22 - w - 20 - sw, y + 28, "/100", 18, MUTED)
    f.text(X1 - 22 - w - 20, y + 64, "балл считает программа", 13, MUTED, anchor="ra")
    ry = y + 96
    for c in rows:
        x = X0 + 22 + f.badge(X0 + 22, ry, c["status"], status_color(c["status"]))
        x += 12 + f.text(x + 12, ry + 1, c["label"], 17, TEXT, bold=True)
        f.text(x + 12, ry + 3, c["kind"], 14, MUTED)
        ry += 38
        for q in c["quotes"]:
            qtext = f"«{q['text']}»"
            qw = f.text(X0 + 40, ry, qtext, 16, TEXT if q["found"] else MUTED)
            if q["found"]:
                f.text(X0 + 52 + qw, ry + 1, "✓ найдена в резюме", 14, GREEN)
            else:
                f.d.line([((X0 + 40) * f.s, (ry + 10) * f.s), ((X0 + 40 + qw) * f.s, (ry + 10) * f.s)],
                         fill=RED, width=max(1, round(2 * f.s)))
                f.text(X0 + 52 + qw, ry + 1, "⚠ не найдена в резюме", 14, RED, bold=True)
                if highlight:
                    f.box(X0 + 30, ry - 6, X0 + 64 + qw + f.width("⚠ не найдена в резюме", 14, True), ry + 24,
                          fill=None, outline=RED, radius=6, line=2)
            ry += 30
        ry += 8
    return f.fits(y + height + 12)


def scoring(s: float, story: dict):
    fits = {f["negotiation_id"]: f for f in story["fits"]}
    titles = {r["negotiation_id"]: r["title"] for r in story["responses"]}
    first, second = fits[scenario.N1], fits[scenario.N2]
    chip = ("recruiter_fit_prepare → модель → recruiter_submit", "")

    f = Frame(s, 2, "Модель ставит статус и приводит цитату. Цитату ищет в резюме и балл считает программа")
    y = f.tool(TOP + 8, *chip)
    fit_card(f, y, first, titles[scenario.N1], False)
    yield f, 6.0

    for highlight, seconds in ((False, 1.2), (True, 6.8)):
        f = Frame(s, 2, "Цитаты нет в резюме — программа её не засчитала: критерий ушёл на ручную проверку")
        y = f.tool(TOP + 8, *chip)
        fit_card(f, y, second, titles[scenario.N2], highlight)
        yield f, seconds


def shortlist(s: float, story: dict):
    matrix = story["matrix"]
    f = Frame(s, 3, "Knock-out — только предложение отказа. Решение остаётся за рекрутером")
    y = f.tool(TOP + 8, "recruiter_matrix", "сортировка: балл")
    cols = [("#", 20), ("Кандидат", 70)] + [(c["column"], 0) for c in matrix["criteria"]] + [("Балл", 0), ("Итог", 0)]
    xs = [X0 + 24, X0 + 70, X0 + 520, X0 + 600, X0 + 680, X0 + 780, X0 + 880]
    rows = matrix["rows"]
    bottom = y + 56 + 50 * len(rows) + 30 * len(matrix["criteria"]) + 20
    f.box(X0, y, X1, bottom)
    for (name, _), x in zip(cols, xs):
        f.text(x, y + 18, name, 15, MUTED, bold=True)
    ry = y + 56
    for row in rows:
        f.text(xs[0], ry, str(row["rank"]), 18, MUTED)
        f.text(xs[1], ry, row["candidate"], 18, TEXT, bold=True)
        for c, x in zip(matrix["criteria"], xs[2:5]):
            mark, color = MARKS[row["statuses"][c["id"]]]
            f.text(x + 8, ry, mark, 20, color, bold=True)
        f.text(xs[5], ry, str(row["score"]) if row["score"] is not None else "—", 18, TEXT, bold=True)
        color = {"scored": GREEN, "review": AMBER, "knockout": RED}.get(row["outcome"], MUTED)
        f.badge(xs[6], ry - 2, OUTCOMES[row["outcome"]], color, 14)
        ry += 50
    ry += 6
    for c in matrix["criteria"]:
        share = f", {c['share']:g} %" if c["share"] else ""
        f.text(xs[0], ry, f"{c['column']} — {c['label']} ({KINDS[c['kind']]}{share})", 14, MUTED)
        ry += 30
    f.fits(bottom)
    yield f, 4.5

    f = Frame(s, 3, "В шортлисте нет контактов и возраста: его можно отдать клиенту, в PDF — в бренде агентства")
    y = f.tool(TOP + 8, "recruiter_shortlist", f"format=pdf → {story['shortlist']['file']}")
    document_page(f, y, story)
    yield f, 4.5


def document_page(f: Frame, y: float, story: dict):
    """The shortlist document (Markdown from the tool) drawn as a page in the demo brand's name and colours."""
    brand = story["brand"]
    x0, x1, bottom = X0 + 120, X1 - 120, BOTTOM + 8
    f.box(x0, y, x1, bottom, fill="#ffffff", outline=None, radius=4)
    f.text(x0 + 30, y + 18, brand["name"], 18, brand["color"], bold=True)
    f.text(x1 - 30, y + 22, brand["contacts"][0], 13, brand["muted"], anchor="ra")
    f.d.line([((x0 + 30) * f.s, (y + 48) * f.s), ((x1 - 30) * f.s, (y + 48) * f.s)], fill=brand["color"],
             width=max(1, round(2 * f.s)))
    ty = y + 62
    lines = story["shortlist"]["document"].splitlines()
    for line in lines:
        if line.startswith("# "):
            f.text(x0 + 30, ty, line[2:], 19, "#1b1f24", bold=True)
            ty += 32
        elif line.startswith("## "):
            ty += 6
            f.text(x0 + 30, ty, line[3:], 17, brand["color"], bold=True)
            ty += 28
        elif line.startswith("- "):
            text = line[2:]
            mark, rest = text.split(" ", 1)
            label = rest.split(":", 1)[0]
            f.text(x0 + 44, ty, EMOJI.get(mark, mark), 15, "#1b1f24", bold=True)
            f.text(x0 + 70, ty, label, 15, "#1b1f24")
            ty += 23
        elif line.startswith("Вывод: "):
            ty = f.para(x0 + 44, ty, line, 15, x1 - x0 - 90, brand["muted"], leading=1.35)
    f.text(x0 + 30, bottom - 26, brand["footer"], 12, brand["muted"])
    f.fits(ty, bottom - 30)


def draft(s: float, story: dict):
    d = story["draft"]
    caption = "Черновик ничего не отправляет: отправка — отдельный шаг с подтверждением человека"

    def draw(typed: str, card: bool) -> Frame:
        f = Frame(s, 4, caption)
        y = f.user(TOP + 8, typed, story["invite_ask"])
        if card:
            y = f.tool(y, "hh_message_draft", f"negotiation_id={d['negotiation_id']}")
            text_lines = f.wrap(d["text"], 18, X1 - X0 - 182)
            bottom = y + 150 + 27 * len(text_lines)
            f.box(X0, y, X1, bottom)
            f.text(X0 + 22, y + 18, "Черновик сообщения", 19, TEXT, bold=True)
            f.text(X1 - 22, y + 20, f"живёт {d['expires_in_seconds'] // 60} минут", 15, MUTED, anchor="ra")
            ry = y + 58
            for label, value in (("Кому", d["candidate"]), ("Вакансия", d["vacancy"])):
                f.text(X0 + 22, ry, label, 16, MUTED)
                f.text(X0 + 160, ry, value, 17, TEXT)
                ry += 30
            f.text(X0 + 22, ry, "Текст", 16, MUTED)
            f.para(X0 + 160, ry - 1, d["text"], 18, X1 - X0 - 182, TEXT, leading=1.5)
            f.fits(bottom)
            sy = bottom + 16
            writes = story["writes_after_draft"]
            f.badge(X0, sy, f"запросов на запись в hh.ru: {writes}", GREEN if writes == 0 else RED, 15)
            f.fits(sy + 26)
        return f

    for part, t in typing(story["invite_ask"], 0.8):
        yield draw(part, False), t
    yield draw(story["invite_ask"], False), 0.4
    yield draw(story["invite_ask"], True), 5.4


def approval(s: float, story: dict):
    d = story["draft"]
    caption = "О подтверждении спрашивает сервер, а ответ приходит из окна клиента, не от модели"

    def asked(ticked: bool, pressed: bool) -> Frame:
        f = Frame(s, 5, caption)
        y = f.tool(TOP + 8, "hh_message_confirm", f"draft_id={d['draft_id'][:8]}…")
        f.im = Image.blend(f.im, Image.new("RGB", f.im.size, "#000000"), 0.15)
        f.d = ImageDraw.Draw(f.im)
        mx0, mx1 = 230, W - 230
        lines = f.wrap(story["question"], 16, mx1 - mx0 - 60)
        my0 = y + 6
        my1 = my0 + 70 + 23 * len(lines) + 120
        f.box(mx0, my0, mx1, my1, fill="#1b2230", outline=ACCENT, radius=12, line=2)
        f.text(mx0 + 30, my0 + 20, "Сервер hermes-recruiter спрашивает", 18, TEXT, bold=True)
        ty = my0 + 62
        for line in lines:
            f.text(mx0 + 30, ty, line, 16, TEXT)
            ty += 23
        ty += 14
        f.box(mx0 + 30, ty, mx0 + 54, ty + 24, fill=ACCENT if ticked else "#0d1117", outline=ACCENT, radius=4)
        if ticked:
            f.text(mx0 + 42, ty + 12, "✓", 17, "#0d1117", bold=True, anchor="mm")
        f.text(mx0 + 66, ty + 2, "Подтверждаю", 17, TEXT, bold=True)
        f.text(mx0 + 66 + f.width("Подтверждаю", 17, True) + 14, ty + 5, "Отметьте, чтобы выполнить действие", 14,
               MUTED)
        by = my1 - 54
        f.box(mx1 - 290, by, mx1 - 160, by + 36, fill="#1b2230", outline=BORDER, radius=8)
        f.text(mx1 - 225, by + 18, "Отклонить", 16, TEXT, anchor="mm")
        f.box(mx1 - 146, by, mx1 - 30, by + 36, fill="#2f81f7" if pressed else ACCENT, outline=TEXT if pressed else None,
              radius=8, line=2)
        f.text(mx1 - 88, by + 18, "Принять", 16, "#0d1117", bold=True, anchor="mm")
        f.fits(my1)
        f.text(W / 2, my1 + 22, "форма приходит от сервера в окно MCP-клиента; её вид зависит от клиента", 14, MUTED,
               anchor="mm")
        return f

    yield asked(False, False), 4.6
    yield asked(True, False), 1.4
    yield asked(True, True), 0.6

    f = Frame(s, 5, "Сообщение ушло только после «Принять»: одно сообщение, один черновик")
    y = f.tool(TOP + 8, "hh_message_confirm", f"→ sent: {str(story['sent']['sent']).lower()}")
    chat = story["chat"]
    f.box(X0, y, X1, y + 72 + 90 * len(chat))
    f.text(X0 + 22, y + 18, f"Чат кандидата на hh.ru (фейк из тестов) · сообщений: {len(chat)}", 17, MUTED)
    ry = y + 58
    for message in chat:
        lines = f.wrap(message, 18, 760)
        f.box(X0 + 22, ry, X0 + 22 + 800, ry + 20 + 27 * len(lines), fill=USER, outline=None, radius=14)
        f.para(X0 + 42, ry + 10, message, 18, 760, leading=1.5)
        ry += 90
    f.fits(y + 72 + 90 * len(chat))
    yield f, 3.4


def ending(s: float, story: dict):
    f = Frame(s)
    f.text(W / 2, 200, "Запись в MCP выключена по умолчанию", 34, TEXT, bold=True, anchor="mm")
    y = f.para(220, 250, "Пока владелец не включил канал подтверждения (форму в проверенном клиенте или свой "
                         "Telegram-бот), сервер только читает. Клиенту без канала он отвечает:", 19, W - 440, MUTED)
    lines = f.wrap(refusal(story), 17, W - 560)
    f.box(260, y + 12, W - 260, y + 40 + 25 * len(lines), fill=PANEL)
    f.para(290, y + 26, refusal(story), 17, W - 560, TEXT, leading=1.45)
    f.text(W / 2, y + 120 + 25 * len(lines), REPO, 22, ACCENT, bold=True, anchor="mm")
    f.text(W / 2, y + 158 + 25 * len(lines), "Python · MCP · плагин Hermes · MIT", 16, MUTED, anchor="mm")
    f.fits(y + 170 + 25 * len(lines))
    yield f, 5.0


SCENES = (title, responses, criteria, scoring, shortlist, draft, approval, ending)


def frames(story: dict, scale: float = 1.5):
    for scene in SCENES:
        for frame, seconds in scene(scale, story):
            yield frame.im, seconds


# ── encoding ─────────────────────────────────────────────────────────────────

def encode(story: dict, out: Path, scale: float, gif_width: int) -> dict:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg is not on PATH: it encodes the GIF and the MP4")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        listing, total, last = [], 0.0, None
        for i, (image, seconds) in enumerate(frames(story, scale)):
            name = f"f{i:04d}.png"
            image.save(tmp / name)
            listing += [f"file '{name}'", f"duration {seconds:.3f}"]
            total, last = total + seconds, name
        # The concat demuxer drops the duration of the last entry: repeat it, so the GIF holds the last frame;
        # the MP4 (constant frame rate) is cut at the total instead.
        listing.append(f"file '{last}'")
        (tmp / "frames.txt").write_text("\n".join(listing) + "\n", encoding="utf-8")
        src = ["-f", "concat", "-safe", "0", "-i", str(tmp / "frames.txt")]
        run = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
        subprocess.run(run + src + ["-vf", "fps=25,format=yuv420p", "-c:v", "libx264", "-preset", "slow", "-crf", "24",
                                    "-tune", "stillimage", "-movflags", "+faststart", "-t", f"{total:.2f}",
                                    str(out / "demo.mp4")],
                       check=True, stdin=subprocess.DEVNULL)
        gif = (f"scale={gif_width}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=full[p];"
               f"[b][p]paletteuse=dither=none")
        subprocess.run(run + src + ["-filter_complex", gif, "-loop", "0", str(out / "demo.gif")], check=True,
                       stdin=subprocess.DEVNULL)
    return {"seconds": round(total, 1), "frames": len(listing) // 2}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=HERE, help="folder for demo.gif and demo.mp4")
    parser.add_argument("--scale", type=float, default=1.5, help="1.5 draws 1920×1080 frames")
    parser.add_argument("--gif-width", type=int, default=960)
    args = parser.parse_args()
    logging.disable(logging.ERROR)          # the SDK logs the read-only refusal the story asks for on purpose
    info = encode(scenario.run(), args.out, args.scale, args.gif_width)
    for name in ("demo.gif", "demo.mp4"):
        print(f"{args.out / name}: {(args.out / name).stat().st_size / 1e6:.2f} MB")
    print(f"{info['seconds']} s, {info['frames']} frames")
    return 0


if __name__ == "__main__":
    sys.exit(main())
