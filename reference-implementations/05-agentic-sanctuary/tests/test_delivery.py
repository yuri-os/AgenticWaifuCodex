"""Deciding to speak isn't delivering (SPEC §2.6, §18.3).

Every other mind test hands the loop a PostRecorder where the host hands it
`Runtime.post_message`, so everything after that call was mocked by the whole
suite and exercised by none of it. These build the real Runtime, let the real
mind reach out into an empty room, and read what a page would be given.
"""
from __future__ import annotations

import subprocess

import pytest

pytest.importorskip("fastapi")
from starlette.testclient import TestClient                   # noqa: E402

from world.clock import VirtualClock                          # noqa: E402
from world.main import Runtime, create_app                    # noqa: E402

from .conftest import SIM_START, CannedChat, FakeEmbedder, FakeUtility  # noqa: E402

LINE = "Hey — how did it go?"


def _house(cfg, vault, clock):
    """The app as it starts, minus the wall-clock task: the test ticks her mind."""
    cfg = cfg.model_copy(update={
        "vault_dir": vault, "embed_dim": FakeEmbedder.dim, "mind_seed": 7,
        "tools_backend": "off", "mind_enabled": False})
    app = create_app(cfg, chat_model=CannedChat(f"[tender] {LINE}"),
                     utility_model=FakeUtility(), embedder=FakeEmbedder(),
                     clock=clock)
    return app, app.state.rt


def _mind(rt):
    from mind.loop import MindLoop
    return MindLoop(rt.cfg, rt.clock, bus=rt.signals, brain=rt.brain,
                    controller=rt.controller, timers=rt.timers, hub=rt.hub,
                    speak=rt.speak_ambient, post_message=rt.post_message)


def _shown(app) -> list[str]:
    """What a page is given when it opens the chat."""
    return [m["text"] for m in TestClient(app).get("/api/history").json()["messages"]]


async def _reach_out(rt) -> None:
    mind = _mind(rt)
    mind.goals.add("how the interview went", kind="reach_out", priority=1.0)
    rt.clock.advance(6 * 3600)                      # 15:00, and she has waited
    for _ in range(4):
        await mind.tick()
        rt.clock.advance(60)
    assert mind.interrupts["count"] == 1, "she decided, and spent an interrupt on it"


async def test_a_reach_out_into_an_empty_room_survives_a_restart(cfg, seeded_vault):
    clock = VirtualClock(start=SIM_START.timestamp())
    _, rt = _house(cfg, seeded_vault, clock)
    await _reach_out(rt)

    app, _ = _house(cfg, seeded_vault, clock)       # the host restarts
    assert _shown(app) == [LINE]
    assert _shown(app) == [LINE], "a reload still shows it"

    app, _ = _house(cfg, seeded_vault, clock)       # seen, so no longer owed
    assert _shown(app) == []


async def test_the_inbox_stays_out_of_the_vaults_history(cfg, seeded_vault):
    from app import vaultgit
    clock = VirtualClock(start=SIM_START.timestamp())
    _, rt = _house(cfg, seeded_vault, clock)
    await _reach_out(rt)
    assert rt.inbox.pending()
    vaultgit.commit(seeded_vault, "whatever commit fires next")
    tracked = subprocess.run(["git", "-C", str(seeded_vault), "ls-files"],
                             capture_output=True, text=True).stdout.split()
    assert "state/inbox.json" not in tracked
