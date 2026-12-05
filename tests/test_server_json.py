"""server.json describes the MCP server for the official MCP registry (registry.modelcontextprotocol.io).

What a user relies on: the registry proves the PyPI package is ours by finding `mcp-name: <server name>` in the
package README (README.md, pyproject's `readme`); a client installs the package and version server.json names and
starts it with `mcp`; the settings it offers to fill in are ones the server really reads, and a secret is marked as
one so the client hides it.
"""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET_WORDS = ("SECRET", "TOKEN", "KEY")


class ServerJson(unittest.TestCase):
    def setUp(self):
        self.server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
        self.pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    def project(self, key: str) -> str:
        return re.search(rf'^{key} = "([^"]+)"$', self.pyproject, re.MULTILINE).group(1)

    def test_the_package_readme_names_the_server_for_the_registry(self):
        self.assertEqual(self.project("readme"), "README.md")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        # the registry needs a boundary after the name: whitespace, a tag or the comment close
        self.assertEqual(re.findall(r"mcp-name: (\S+?)(?=\s|-->|<|$)", readme), [self.server["name"]])
        self.assertEqual(self.server["name"], "io.github.itpartypattaya/hermes-recruiter")

    def test_the_package_and_version_are_the_ones_pyproject_builds(self):
        version = self.project("version")
        [package] = self.server["packages"]
        self.assertEqual((self.server["version"], package["version"]), (version, version))
        self.assertEqual((package["registryType"], package["identifier"]), ("pypi", self.project("name")))
        self.assertEqual(package["transport"], {"type": "stdio"})
        self.assertEqual([(a["type"], a["value"]) for a in package["packageArguments"]], [("positional", "mcp")])

    def test_every_setting_offered_is_read_by_the_code_and_secrets_are_marked(self):
        code = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "recruiter").rglob("*.py"))
        [package] = self.server["packages"]
        names = [v["name"] for v in package["environmentVariables"]]
        self.assertEqual(len(names), len(set(names)))
        for var in package["environmentVariables"]:
            self.assertIn(f'"{var["name"]}"', code, var["name"])
            self.assertEqual(bool(var.get("isSecret")), any(w in var["name"] for w in SECRET_WORDS), var["name"])
            self.assertTrue(var.get("description"), var["name"])


if __name__ == "__main__":
    unittest.main()
