"""What her files repeat, she repeats (→ ch. 14).

Her room used to be described in five of these files, rain and window and plant
each time, and she brought it up unasked. So the shipped text names one window
and one plant, in the scenario, and no rain. This is a rule for the text, never
for her: nothing filters what she says.
"""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = [p for p in sorted(HERE.glob("*.md")) if p.name != "README.md"]


def _named(word: str) -> list[str]:
    found = re.compile(rf"\b{word}\b", re.I)
    return [p.name for p in FILES for _ in found.finditer(p.read_text(encoding="utf-8"))]


def test_her_room_is_described_once():
    assert _named(r"rain(?:s|ed|ing|y|fall)?") == []
    assert _named(r"windows?(?:ill)?") == ["SCENARIO.md"]
    assert _named(r"plants?") == ["SCENARIO.md"]
