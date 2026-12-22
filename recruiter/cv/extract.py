"""Text of a resume file (PDF, DOCX, TXT/MD), read locally: nothing leaves the machine here.

The same reader checks a finished client version: `everything()` adds what a reader of the file can see besides
the page text — the document properties (author, title), the headers and footers of a DOCX and the targets of its
links — so a contact hidden in any of them blocks the file too.
"""
from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 40
KINDS = {".pdf": "pdf", ".docx": "docx", ".txt": "txt", ".md": "txt"}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
DOCX_TEXT = re.compile(r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml")
DOCX_PROPS = ("docProps/core.xml", "docProps/app.xml", "docProps/custom.xml")
DOCX_RELS = re.compile(r"word/_rels/[^/]+\.rels")
DATES = ("/CreationDate", "/ModDate")


class ExtractError(ValueError):
    """The file cannot be read as a resume; the text says what to give instead."""


@dataclass(frozen=True)
class FileText:
    name: str          # the file name only, for the human; never put into the output
    kind: str
    text: str
    digest: str        # sha256 of the bytes: a task is checked against the same file


def read(path: str | Path) -> FileText:
    path = Path(path).expanduser()
    kind = KINDS.get(path.suffix.lower())
    if kind is None:
        raise ExtractError(f"a resume file must be PDF, DOCX, TXT or MD, not {path.suffix or 'a file without one'}")
    try:
        if path.stat().st_size > MAX_BYTES:
            raise ExtractError("the file is over 10 MB: a resume that big is not a resume to rewrite")
        with path.open("rb") as f:
            data = f.read(MAX_BYTES + 1)
    except FileNotFoundError:
        raise ExtractError(f"no file {path}") from None
    except OSError as exc:
        raise ExtractError(f"the file cannot be read: {exc.strerror or exc}") from None
    if len(data) > MAX_BYTES:
        raise ExtractError("the file is over 10 MB: a resume that big is not a resume to rewrite")
    text = {"pdf": _pdf, "docx": _docx, "txt": _txt}[kind](data)
    text = _tidy(text)
    if len(re.sub(r"\W", "", text)) < 40:
        raise ExtractError("no readable text in the file (a scan or an image?): give the resume as a text PDF, "
                           "DOCX or TXT")
    return FileText(path.name, kind, text, hashlib.sha256(data).hexdigest())


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("­", "").replace(" ", " ")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in text.split("\n"))).strip()


def _pdf(data: bytes) -> str:
    import io

    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExtractError("the PDF is password-protected: give an unprotected copy")
        if len(reader.pages) > MAX_PAGES:
            raise ExtractError(f"the PDF has over {MAX_PAGES} pages: that is not one resume")
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except PdfReadError as exc:
        raise ExtractError(f"the PDF is damaged: {exc}") from None


def _own(node):
    """The nodes of a paragraph in order, without the paragraphs inside it (a text box): they are read on their own."""
    for child in node:
        if child.tag != W + "p":
            yield child
            yield from _own(child)


def _paragraphs(xml: bytes) -> list[str]:
    root = ElementTree.fromstring(xml)
    for both in root.iter(MC + "AlternateContent"):         # a text box is written twice: for a new Word and an old one
        if both.find(MC + "Choice") is not None:
            for old in both.findall(MC + "Fallback"):
                both.remove(old)
    out = []
    for p in root.iter(W + "p"):
        parts = []
        for node in _own(p):
            if node.tag == W + "t" and node.text:
                parts.append(node.text)
            elif node.tag == W + "tab":
                parts.append("\t")
            elif node.tag in (W + "br", W + "cr"):
                parts.append("\n")
        out.append("".join(parts))
    return out


MAX_DOCX_XML_BYTES = 30 * 1024 * 1024


def _docx(data: bytes) -> str:
    import io
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            if "word/document.xml" not in names:
                raise ExtractError("the DOCX has no document body")
            order = ["word/document.xml"] + sorted(n for n in names if DOCX_TEXT.fullmatch(n)
                                                   and n != "word/document.xml")
            remaining = MAX_DOCX_XML_BYTES
            lines: list[str] = []
            for name in order:
                info = z.getinfo(name)
                if info.file_size > remaining:
                    raise ExtractError("the DOCX is too large when unpacked: that is not one resume")
                with z.open(info) as f:
                    raw = f.read(remaining + 1)
                if len(raw) > remaining:
                    raise ExtractError("the DOCX is too large when unpacked: that is not one resume")
                remaining -= len(raw)
                lines += _paragraphs(raw)
            return "\n".join(lines)
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError) as exc:
        raise ExtractError(f"the DOCX is damaged: {exc}") from None


def _txt(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):          # UTF-16 with its byte order mark (Notepad's «Unicode»)
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            raise ExtractError("the text file is damaged UTF-16: save it as UTF-8") from None
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ExtractError("the text file is in an unknown encoding: save it as UTF-8")


def everything(path: str | Path) -> str:
    """All a reader of a finished file can see: page text, headers and footers, properties, link targets."""
    path = Path(path)
    data = path.read_bytes()
    if path.suffix.lower() == ".pdf":
        import io

        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        parts = [page.extract_text() or "" for page in reader.pages]
        parts += [str(v) for k, v in (reader.metadata or {}).items() if k not in DATES]   # a date is not a phone
        for page in reader.pages:
            for annot in page.get("/Annots") or []:
                action = (annot.get_object().get("/A") or {})
                if action.get("/URI"):
                    parts.append(str(action["/URI"]))
        return "\n".join(parts)
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        parts = [line for name in names if DOCX_TEXT.fullmatch(name) for line in _paragraphs(z.read(name))]
        for name in names:
            if name in DOCX_PROPS:
                parts.append(" ".join(t.strip() for t in ElementTree.fromstring(z.read(name)).itertext() if t.strip()))
            elif DOCX_RELS.fullmatch(name):
                for rel in ElementTree.fromstring(z.read(name)):
                    if rel.get("TargetMode") == "External":
                        parts.append(rel.get("Target") or "")
        return "\n".join(parts)
