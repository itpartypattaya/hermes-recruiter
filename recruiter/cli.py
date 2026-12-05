"""Command line: `hermes-recruiter <command>` (also installed as `recruiter`).

    mcp                         run the MCP server over stdio (what MCP clients start)
    auth url | exchange <code> | check     sign in to hh.ru as an employer
    auth superjob url | exchange <code> | check   sign in to SuperJob (experimental)
    doctor                      check the setup; exit code 0 when ready
    watch [--report]            access watch for a scheduler; empty output means all is well
    etalon sample|run|report    check the fit check against the recruiter's own decisions (see recruiter.etalon)
    setup-guide                 print the guide to register an hh.ru app (Russian)
    skills install [--dest DIR] copy the agent skills into ~/.agents/skills (or DIR)
    version
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from recruiter import __version__


def _configure_stdout() -> None:
    # Windows consoles default to a legacy code page; the CLI prints Russian and emoji
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def _skills_source() -> Path:
    packaged = Path(__file__).parent / "_data" / "skills"
    return packaged if packaged.exists() else Path(__file__).resolve().parents[1] / "skills"


def skills_install(argv: list[str]) -> int:
    if not argv or argv[0] != "install":
        print("usage: recruiter skills install [--dest DIR]", file=sys.stderr)
        return 2
    dest = Path(argv[argv.index("--dest") + 1]) if "--dest" in argv else Path.home() / ".agents" / "skills"
    src = _skills_source()
    for skill in sorted(p for p in src.iterdir() if (p / "SKILL.md").exists()):
        shutil.copytree(skill, dest / skill.name, dirs_exist_ok=True)
        print(f"✅ {skill.name} → {dest / skill.name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    if command == "mcp":
        from recruiter.mcp.server import main as mcp_main
        return mcp_main()
    _configure_stdout()
    if command == "auth":
        if rest and rest[0] == "superjob":
            from recruiter.boards.superjob.auth import main as superjob_auth
            return superjob_auth(rest[1:])
        from recruiter.boards.hh import auth
        return auth.main(rest)
    if command == "doctor":
        from recruiter import doctor
        from recruiter.boards.hh.oauth import HHConfig
        from recruiter.core.home import load_settings
        from recruiter.mcp.approval import SETTING, parse_clients
        cfg = HHConfig.load()
        settings = load_settings(cfg.home)
        ok, lines = doctor.run(cfg, confirm_clients=parse_clients(settings.get(SETTING, "")), settings=settings)
        print("\n".join(lines))
        return 0 if ok else 1
    if command == "watch":
        from recruiter.boards.hh import watch
        return watch.main(rest)
    if command == "etalon":
        from recruiter.etalon import main as etalon_main
        return etalon_main(rest)
    if command == "setup-guide":
        from recruiter.service import setup_guide_text
        print(setup_guide_text())
        return 0
    if command == "skills":
        return skills_install(rest)
    if command in ("version", "--version"):
        print(__version__)
        return 0
    print(__doc__, file=sys.stderr)
    return 2
