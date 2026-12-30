"""The README's quick start runs as printed, and prints what the README says it prints."""

import re
from pathlib import Path

from pydantic_ai import models

models.ALLOW_MODEL_REQUESTS = False

ROOT = Path(__file__).parent.parent
BLOCK = re.compile(r"```\w*\n(.*?)```", re.DOTALL)


def test_the_quick_start_prints_what_it_says(capsys):
    readme = (ROOT / "README.md").read_text()
    section = readme.split("\n## Quick start\n")[1].split("\n## ")[0]
    code, printed = BLOCK.findall(section)[:2]

    exec(compile(code, "README.md", "exec"), {"__name__": "quick_start"})

    assert _lines(capsys.readouterr().out) == _lines(printed)


def test_every_guide_the_readme_links_to_exists():
    readme = (ROOT / "README.md").read_text()
    guides = re.findall(r"AgenticFSM/blob/main/(docs/[\w-]+\.md)", readme)

    assert guides
    assert [guide for guide in guides if not (ROOT / guide).exists()] == []


def _lines(text: str) -> list[str]:
    return [line.rstrip() for line in text.strip().splitlines()]
