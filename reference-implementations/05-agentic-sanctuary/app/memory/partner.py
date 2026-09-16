"""The partner model — `vault/soul/USER.md` (SPEC §6.3).

Her theory of *you*: durable, small, always injected whole (§7.1 block 5).
After each exchange the utility model extracts durable facts as ops against
the *current* USER.md (so it updates rather than duplicates), under a strict
JSON schema. Low-confidence claims are QUARANTINED — kept out of USER.md until
a second turn corroborates. Promotion, not capture, is the trust boundary
(→ ch. 15).

USER.md stays human-readable and human-editable markdown: the user can open
it, fix it, delete from it. It is their file (§4.2).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from app import vaultgit

HELPS = "What helps, and what doesn't"
SECTIONS = ("Stable", "Ongoing", "Don't forget", HELPS)
# The model types "What helps" as readily as the full heading; an exact-string
# match dropped those ops (live GLM-5.2 put how-they-asked-her-to-be there).
_CANON = {
    "stable": "Stable",
    "ongoing": "Ongoing",
    "don t forget": "Don't forget",
    "dont forget": "Don't forget",
    "what helps": HELPS,
    "what helps and what doesn t": HELPS,
    "what helps and what does not": HELPS,
    "what helps and what doesnt": HELPS,
}


def _norm_heading(heading: str) -> str:
    text = re.sub(r"\{\{.*?\}\}", " ", str(heading or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def canon_section(heading: str) -> str | None:
    return _CANON.get(_norm_heading(heading))


QUARANTINE_CONFIDENCE = 0.6   # below this, an op waits for corroboration (§6.3)
UNSCORED_CONFIDENCE = 0.0     # a claim the model returned with NO confidence must
                              # be corroborated before it lands — "unsure" fails
                              # safe, matching the quarantine stance (§6.3). Do NOT
                              # default this high: a missing score is not certainty.
CORROBORATION_OVERLAP = 0.5   # token-overlap that counts as "the same claim again"
KEY_MATCH_OVERLAP = 0.5       # Jaccard over content tokens: same *slot* when
                              # topic keys disagree (a paraphrase without a
                              # quoted name). Containment-over-min ate unrelated
                              # short bullets ("Likes blue." vs "Likes dogs.").

EXTRACT_SYSTEM = """\
You maintain a memory file about THE USER (the human), from a chat transcript.

The transcript has two speakers:
  - the user — lines beginning "you:"
  - the companion (the AI) — lines beginning with the companion's name (e.g. "yuri:")

Extract only DURABLE facts THE USER stated ABOUT THEMSELVES, worth remembering
across sessions: their identity/name, stable preferences, ongoing situations or
goals, explicit "remember this" items. This is a revision, not a log: if a new
claim restates or contradicts a line already in USER.md, use update or remove.
Rules:
  - Use ONLY the user's ("you:") lines as the source of facts.
  - NEVER record the companion's self-description as a fact about the user. If the
    companion says "My name is Yuri", that is the COMPANION's name, not the user's.
  - Identity, tastes, job → "Stable". Current situations → "Ongoing".
    Explicit "remember this" → "Don't forget".
  - How they want to be treated, and how they asked YOU to be →
    "What helps, and what doesn't".
  - If the user only asked a question or stated nothing durable about themselves,
    return {"ops": []}.
  - Ignore ephemeral chit-chat and roleplay stage directions.

Return JSON, nothing else:
{ "ops": [ { "section": "Stable"|"Ongoing"|"Don't forget"|"What helps, and what doesn't",
            "text": string, "op": "add"|"update"|"remove", "confidence": 0..1 } ] }
Return {"ops": []} if nothing durable was stated."""


@dataclass
class Op:
    section: str
    text: str
    op: str = "add"            # add | update | remove
    confidence: float = UNSCORED_CONFIDENCE


def parse_ops(raw: str) -> list[Op]:
    """Tolerant parse of the utility model's reply (§6.2: malformed output is
    logged and dropped, never fatal to the turn)."""
    # a reasoning model (qwen3, r1, …) may prepend a <think>…</think> block; the
    # JSON we want is after it. Strip any think block before hunting for the object.
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE)
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < 0:
        return []
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return []
    ops = []
    for o in data.get("ops", []):
        if not isinstance(o, dict):
            continue
        section = canon_section(o.get("section", ""))
        if section is None:
            continue
        text = str(o.get("text", "")).strip()
        if not text:
            continue
        ops.append(Op(section=section, text=text,
                      op=o.get("op", "add"),
                      # a missing confidence is treated as UNSCORED (fails safe to
                      # the quarantine), never as certainty (§6.3).
                      confidence=float(o.get("confidence", UNSCORED_CONFIDENCE))))
    return ops


async def extract_ops(utility, user_md: str, exchange: str) -> tuple[str, list[Op]]:
    """One cheap utility-model call per exchange (§6.2 step 3). Returns the raw
    reply *and* the parsed ops so the caller can log both (the raw reply is the
    only faithful record of what the model actually proposed — §6.3)."""
    raw = await utility.complete([
        {"role": "system", "content": EXTRACT_SYSTEM},
        {"role": "user", "content":
            f"Current USER.md:\n\n{user_md}\n\n---\nLast exchange:\n\n{exchange}"},
    ])
    return raw, parse_ops(raw)


# --- merging ops into USER.md ------------------------------------------------
# The extractor will emit `add`. Same-slot add becomes update in *this* function;
# "merge, don't duplicate" is not a hope the model will pick `op: update`.

_STOP = frozenset("""
    a an the to of and or is are was be been being for with that this these those
    they their them she her he his him i my me we our you your yuri user
    prefers prefer likes like wants want does did do doing not never always
    really just also currently working on in at from about as it its
    """.split())
_NEG = re.compile(
    r"\b(not|never|don't|doesn't|does not|do not|no longer|hate|hates|"
    r"won't|will not|stop|stopped)\b",
    re.I)
_PROVENANCE = re.compile(
    r"\s*\((?:implied by|from|see|source:?|cf\.)[^)]*\)",
    re.I)
_PLACEHOLDER = re.compile(r"^_+\(.*\)_+\s*$")
_BULLET_MARKER = re.compile(r"^(?:[-*•]\s+)+")


def scrub(text: str) -> str:
    """Facts, not citations, not markup the renderer will add again."""
    text = _PROVENANCE.sub("", text or "").strip()
    text = re.sub(r"\s+", " ", text)
    text = _BULLET_MARKER.sub("", text).strip()
    if _PLACEHOLDER.match(text):
        return ""
    return text


def _tokens(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9']+", s.lower()))


def _content_tokens(s: str) -> set[str]:
    return _tokens(s) - _STOP


def _overlap(a: str, b: str) -> float:
    """Jaccard over content tokens. Containment-over-min made every short
    bullet a subset of every longer one sharing a word."""
    ta, tb = _content_tokens(a), _content_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _containment(a: str, b: str) -> float:
    ta, tb = _content_tokens(a), _content_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def topic_key(text: str) -> str:
    """A stable slot so 'wants X' and 'does not want X' collide."""
    quoted = re.findall(r"[\"'']([^\"'']+)[\"'']", text)
    if quoted:
        return quoted[0].lower().strip()
    hyph = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)+", text.lower())
    if hyph:
        return hyph[0]
    words = [w for w in re.findall(r"[a-z0-9']+", text.lower())
             if w not in _STOP and len(w) > 2]
    words = sorted(set(words), key=lambda w: (-len(w), w))[:3]
    return " ".join(sorted(words))


def polarity(text: str) -> int:
    return -1 if _NEG.search(text or "") else 1


def same_slot(a: str, b: str, *, loose: bool = False) -> bool:
    """Do these two bullets occupy the same slot?

    Strict by default: this is what *deletes* a bullet. 'Likes blue.' and
    'Likes dogs.' share a head word and nothing else — they must both survive.
    `loose=True` is for an explicit update/remove, where the model named a line.
    """
    if not a or not b:
        return False
    if topic_key(a) and topic_key(a) == topic_key(b):
        return True
    if loose:
        return _containment(a, b) >= KEY_MATCH_OVERLAP
    return _overlap(a, b) >= KEY_MATCH_OVERLAP


def apply_ops(user_md: str, ops: list[Op]) -> str:
    """Merge, don't blindly append (§6.3): same-slot `add` becomes update,
    a contradiction replaces, `remove` drops the slot. Sections are created
    on demand — the seeded USER.md's narrative sections are left untouched
    alongside them."""
    lines = user_md.splitlines()
    for op in ops:
        text = scrub(op.text)
        if not text and op.op != "remove":
            continue
        header = f"## {op.section}"
        if header not in lines:
            if lines and lines[-1].strip():
                lines.append("")
            lines.extend([header, ""])
        start = lines.index(header) + 1
        end = start
        while end < len(lines) and not lines[end].startswith("## "):
            end += 1
        bullet_idx = [i for i in range(start, end) if lines[i].lstrip().startswith("- ")]
        loose = op.op in ("update", "remove")
        idx = next((i for i in bullet_idx
                    if same_slot(lines[i].lstrip("- ").strip(), text, loose=loose)),
                   None)

        if op.op == "remove":
            if idx is not None:
                lines.pop(idx)
        elif op.op == "update" or (op.op == "add" and idx is not None):
            if idx is not None:
                lines[idx] = f"- {text}"
            else:
                lines.insert(end, f"- {text}")
        else:  # add, no slot yet
            lines.insert(end, f"- {text}")
    return "\n".join(lines).rstrip() + "\n"


# --- the quarantine (§6.3) ----------------------------------------------------

class Quarantine:
    """Low-confidence claims wait here (state/quarantine.json) until a second
    turn corroborates them; only then are they promoted into USER.md."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.items: list[dict] = []
        if self.path.exists():
            self.items = json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self) -> None:
        vaultgit.atomic_write(self.path, json.dumps(self.items, indent=2))

    def triage(self, ops: list[Op]) -> tuple[list[Op], list[Op]]:
        """Split ops into (apply_now, newly_quarantined). An op that matches a
        quarantined claim corroborates it → promote (apply now, clear entry)."""
        apply_now: list[Op] = []
        held: list[Op] = []
        for op in ops:
            if op.op == "remove":       # removals are always honored
                apply_now.append(op)
                continue
            match = next((q for q in self.items
                          if q["section"] == op.section
                          and _overlap(q["text"], op.text) >= CORROBORATION_OVERLAP),
                         None)
            if match is not None:       # second sighting — promote (§6.3)
                self.items.remove(match)
                apply_now.append(op)
            elif op.confidence < QUARANTINE_CONFIDENCE:
                self.items.append({"section": op.section, "text": op.text,
                                   "confidence": op.confidence})
                held.append(op)
            else:
                apply_now.append(op)
        self._save()
        return apply_now, held
