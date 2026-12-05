"""The brand a client version is made in: RECRUITER_HOME/brand/brand.json (and a logo next to it).

    {"name": "Demo Recruiting", "footer": "Подготовлено Demo Recruiting", "color": "#24549A",
     "muted": "#687386", "logo": "logo.png", "contacts": ["hello@example.com", "+7 (000) 000-00-09"]}

Without the file a client version is neutral: no name, no logo, page numbers only. The brand's contacts are
printed by the program in the header and are the only contacts the release scan lets through. A cleanup (L0)
is never branded: it is the candidate's resume without the removed parts, not the agency's document.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

HEX = re.compile(r"#?([0-9A-Fa-f]{6})")
LOGO_TYPES = (".png", ".jpg", ".jpeg")
MAX_LOGO = 1024 * 1024


class BrandError(ValueError):
    """The brand file is wrong; the text says what to fix."""


@dataclass(frozen=True)
class Brand:
    name: str = ""
    footer: str = ""
    color: str = "24549A"
    muted: str = "687386"
    logo: Path | None = None
    contacts: tuple[str, ...] = ()


NEUTRAL = Brand()


def _text(data: dict, key: str, limit: int) -> str:
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > limit or "\n" in value:
        raise BrandError(f"brand.json: {key} must be one line of up to {limit} characters")
    return value.strip()


def _color(data: dict, key: str, default: str) -> str:
    value = data.get(key, default)
    m = HEX.fullmatch(str(value).strip()) if isinstance(value, str) else None
    if m is None:
        raise BrandError(f"brand.json: {key} must be a colour like #24549A")
    return m.group(1).upper()


def load(home: Path) -> Brand:
    folder = Path(home) / "brand"
    path = folder / "brand.json"
    if not path.exists():
        return NEUTRAL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BrandError(f"{path} is not readable JSON: {exc}") from None
    if not isinstance(data, dict):
        raise BrandError(f"{path} must hold one JSON object")
    logo = None
    if data.get("logo"):
        logo = (folder / str(data["logo"])).resolve()
        if logo.parent != folder.resolve() or logo.suffix.lower() not in LOGO_TYPES or not logo.is_file():
            raise BrandError("brand.json: logo must be a PNG or JPEG file in the brand folder")
        if logo.stat().st_size > MAX_LOGO:
            raise BrandError("brand.json: the logo must be under 1 MB")
    contacts = data.get("contacts", [])
    if not isinstance(contacts, list) or len(contacts) > 3 or not all(isinstance(c, str) and 0 < len(c) <= 80
                                                                      for c in contacts):
        raise BrandError("brand.json: contacts must be a list of up to 3 short strings")
    return Brand(_text(data, "name", 60), _text(data, "footer", 120), _color(data, "color", "#24549A"),
                 _color(data, "muted", "#687386"), logo, tuple(c.strip() for c in contacts))
