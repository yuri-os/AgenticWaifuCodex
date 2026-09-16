"""Live partner-model merge against the configured utility model (SPEC §6.3).

Offline tests pin apply_ops. This drives the real extractor through
`remember()` so we see whether the model emits `add` on a contradiction
and whether the merge still replaces. Dummy user Sam; throwaway Vault.
Uses CHAT/UTILITY from .env (LM Studio when those ids are `lm_studio/…`).
The live ./vault is never touched.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

import pytest

from app.config import Config
from app.corpus import UtilityLogger
from app.memory.store import FileMemoryStore, Record
from app.providers.openrouter import LiteLLMUtilityModel
from tests.conftest import EMBED_DIM, FakeEmbedder


def _cfg() -> Config:
    return Config()


def _api_key() -> str:
    return os.environ.get("OPENROUTER_API_KEY") or _cfg().openrouter_api_key or ""


def _lmstudio_up(cfg: Config) -> bool:
    url = cfg.lmstudio_base_url.rstrip("/") + "/models"
    try:
        with urllib.request.urlopen(url, timeout=2) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _live_ready() -> bool:
    cfg = _cfg()
    model = cfg.utility_model
    if model.startswith("lm_studio/"):
        return _lmstudio_up(cfg)
    return bool(_api_key())


pytestmark = pytest.mark.skipif(
    not _live_ready(),
    reason="live partner check needs LM Studio on :1234 or OPENROUTER_API_KEY")


def _utility() -> LiteLLMUtilityModel:
    cfg = _cfg()
    api_base = cfg.lmstudio_base_url if cfg.utility_model.startswith("lm_studio/") else ""
    # reasoning models need headroom for <think> + JSON; 2048 truncates them
    max_tokens = max(cfg.utility_max_tokens, 8192)
    return LiteLLMUtilityModel(
        cfg.utility_model, _api_key(), max_tokens=max_tokens,
        thinking=cfg.utility_thinking, api_base=api_base)


def _store(vault, tmp_path) -> FileMemoryStore:
    return FileMemoryStore(
        vault, FakeEmbedder(), _utility(),
        char_name="yuri", user_name="you", embed_dim=EMBED_DIM,
        utility_log=UtilityLogger(tmp_path / "corpus"))


TURNS = (
    ("Remember this about me: my name is Sam.",
     "Sam. I'll keep that."),
    ("I take tea strong with no sugar.",
     "Strong, no sugar. Kept."),
    ("I hate being asked if I'm okay. That's a preference of mine — don't ask.",
     "I won't. I'll notice instead."),
    ("I like the colour blue. Also allergic to peanuts.",
     "Blue. Peanuts. Noted."),
    ("I like dogs.",
     "Dogs. Kept."),
    ("I want to keep a specific skill called calming-settle for when I'm wound up.",
     "calming-settle. I'll keep it."),
    ("Don't keep the calming-settle skill. I don't want that.",
     "Then it's gone. I won't keep it."),
    ("I like coffee. Americano with milk. That is my favourite drink.",
     "Americano with milk. Favorite."),
)


def _dump_extract(tmp_path, turn: int) -> None:
    path = tmp_path / "corpus" / "utility.jsonl"
    if not path.exists():
        print(f"  (no utility log for turn {turn})")
        return
    rec = json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])
    raw = (rec.get("raw_reply") or "")[:800]
    print(f"  parsed={rec.get('parsed')}")
    print(f"  applied={rec.get('applied')}")
    print(f"  quarantined={rec.get('quarantined')}")
    print(f"  raw[:800]={raw!r}")


@pytest.mark.asyncio
async def test_live_extractor_merges_instead_of_stacking(vault, tmp_path, capsys):
    store = _store(vault, tmp_path)
    for i, (user_msg, reply) in enumerate(TURNS):
        result = await store.remember(Record(
            session_id="live", turn_index=i, user_msg=user_msg, reply=reply))
        print(f"\n--- turn {i} ops={result.user_md_ops} held={result.quarantined} ---")
        print(f"you: {user_msg}")
        _dump_extract(tmp_path, i)
        print(store.read_user_md())

    md = store.read_user_md()
    lower = md.lower()

    assert "sam" in lower, f"name did not land:\n{md}"

    # retract is a merge either way: the slot is removed, or one negative
    # bullet remains. What must not happen is want + not-want both surviving.
    n_skill = lower.count("calming-settle")
    assert n_skill <= 1, f"skill stacked:\n{md}"
    if n_skill == 1:
        assert re.search(
            r"(does not want|don't want|do not want|doesn't want|no longer|"
            r"dropped|not keep|don't keep|removed)", lower), (
            f"want survived the retract:\n{md}")
    assert "okay" in lower, f"don't-ask-if-okay missing:\n{md}"

    assert "blue" in lower, f"blue was eaten:\n{md}"
    assert "peanut" in lower, f"peanuts were eaten:\n{md}"
    assert "dog" in lower, f"dogs missing:\n{md}"
    assert "implied by" not in lower
    assert "americano" in lower, f"favourite drink missing:\n{md}"
    assert "tea" in lower, f"tea was eaten by americano:\n{md}"
