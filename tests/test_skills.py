"""The agent skills shipped with the package.

Requirements:
- Every skill is a folder with SKILL.md whose front matter names it as the folder and says when to use it.
- The TenHunter skill (plan v0.6) automates nothing: it is text only, and no code of the plugin reaches TenChat —
  TenChat allows work only through its web interface (terms of TenHunter, p. 4.5 and 4.7).
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
SKILLS = ROOT / "skills"


def front_matter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, f"{path} has no front matter"
    return dict(line.split(": ", 1) for line in m.group(1).splitlines() if ": " in line)


class Skills(unittest.TestCase):
    def test_every_skill_names_itself_and_says_when_to_use_it(self):
        folders = [p for p in SKILLS.iterdir() if p.is_dir()]
        self.assertGreaterEqual(len(folders), 3)
        for folder in folders:
            meta = front_matter(folder / "SKILL.md")
            self.assertEqual(meta.get("name"), folder.name)
            self.assertIn("Use when", meta.get("description", ""), folder.name)

    def test_the_tenhunter_skill_is_text_only_and_no_code_reaches_tenchat(self):
        folder = SKILLS / "recruiter-tenhunter"
        self.assertEqual(sorted(p.name for p in folder.rglob("*") if p.is_file()), ["SKILL.md"])
        for path in (ROOT / "recruiter").rglob("*.py"):
            self.assertNotRegex(path.read_text(encoding="utf-8").lower(), r"tenchat|tenhunter", str(path))
        text = (folder / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Never automates TenChat", text)


if __name__ == "__main__":
    unittest.main()
