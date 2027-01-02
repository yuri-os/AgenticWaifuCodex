"""What she is still waiting to tell you (SPEC §2.6, §18.3).

Gate 2 decides whether she reaches out. It doesn't decide whether the words
arrive, and for a while this build let it: a reach-out into an empty room went
onto the in-memory transcript and nowhere else, so a restart before you next
looked lost it — after she had spent one of her daily interrupts on it, closed
the goal and journaled that she'd told you.

So a line she starts herself is also kept here, on disk, until a page has
loaded the chat. The transcript is what a page shows; the inbox is what is
owed to you.

It is delivery state, not memory: what she *said* is already in the journal.
The file flips every time you look, so it is kept out of the Vault's history by
an ignore file beside it (a Vault's root .gitignore is written once, when it is
seeded, and would never reach one that already exists).
"""
from __future__ import annotations

from pathlib import Path

from app.vaultgit import atomic_write
from mind.util import read_json, write_json

#: More than this undelivered means something upstream is wrong; the oldest go.
MAX_ENTRIES = 100


class Inbox:
    def __init__(self, path: Path):
        self.path = Path(path)

    def pending(self) -> list[dict]:
        """Lines no page has shown yet, oldest first."""
        held = read_json(self.path, [])
        return held if isinstance(held, list) else []

    def add(self, entry: dict) -> None:
        ignore = self.path.parent / ".gitignore"
        if not ignore.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(ignore, "# delivery state, not memory\n" + self.path.name + "\n")
        write_json(self.path, (self.pending() + [entry])[-MAX_ENTRIES:])

    def seen(self, ids: set[str]) -> None:
        """A page has loaded these, so they are no longer owed."""
        held = self.pending()
        left = [e for e in held if e.get("id") not in ids]
        if len(left) != len(held):
            write_json(self.path, left)
