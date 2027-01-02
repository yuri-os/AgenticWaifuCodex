"""The tick loop's mechanics (SPEC §15) — one intention per tick, the trace,
the ENGAGED preempt, the goal store, and the strings it inherited from the
idle machine it replaced.
"""
from __future__ import annotations

import subprocess

from mind.goals import extract_promises
from mind.loop import MURMUR_VOICE, SELF_TALK_CUES

from .conftest import make_mind, run_mind


async def test_one_intention_per_tick_and_the_trace_shape(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    trace = await rig.mind.tick()
    for key in ("tick_id", "activity_state", "sensed", "appraised",
                "decided", "acted", "interrupt"):
        assert key in trace
    assert trace["decided"]["intention"] == "REST"         # a quiet room rests
    # the trace file is the same record
    assert rig.mind.trace.tail(1)[0]["tick_id"] == trace["tick_id"]


async def test_user_message_preempts_to_engaged(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.mind.activity.state = "DORMANT"
    rig.say("hey")
    trace = await rig.mind.tick()
    assert rig.mind.activity.state == "ENGAGED"
    assert any(s["type"] == "user_message" for s in trace["sensed"])


async def test_proactive_turn_does_not_preempt_activity_state(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.mind.activity.state = "IDLE"

    rig.mind.turn_started(proactive=True)

    assert rig.mind.activity.state == "IDLE"
    assert rig.mind._turns_in_flight == 1
    rig.mind.turn_ended()


async def test_new_document_gets_read_and_journaled(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    ref = seeded_vault / "knowledge" / "reference"
    ref.mkdir(parents=True)
    (ref / "manual.md").write_text("The kettle whistles at 93 degrees.\n")
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"] == "ingest"
    assert rig.mind.knowledge.search("kettle degrees", k=1)
    # journaled — the act is visible in her day file
    day_files = list((seeded_vault / "memory" / "episodic").glob("*.md"))
    assert any("read and shelved manual.md" in p.read_text() for p in day_files)


async def test_every_dirty_tick_is_one_commit(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)

    def commits():
        out = subprocess.run(["git", "-C", str(seeded_vault), "log", "--oneline"],
                             capture_output=True, text=True).stdout
        return out.strip().splitlines()

    before = len(commits())
    await rig.mind.tick()                                  # a REST tick: no commit
    assert len(commits()) == before
    rig.say("hi")                                          # observe() dirties state
    await rig.mind.tick()
    after = commits()
    assert len(after) == before + 1
    assert after[0].split(" ", 1)[1].startswith("tick ")


async def test_self_talk_needs_company_and_a_long_quiet(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = True
    rig.mind.bus.post("user_present", {}, source="frontend")
    await rig.mind.tick()
    rig.mind.activity.state = "IDLE"
    rig.mind._last_turn_end = rig.clock.now() - 600        # long past settle
    rig.clock.advance(400)                                 # past the talk window
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"] == "self_talk"
    assert any("yourself" in c["cue"] for c in rig.speak.calls)

    # …and never into an empty room: with the user absent it doesn't even appraise
    rig.mind.bus.post("user_absent", {}, source="frontend")
    rig.mind._next_self_talk = rig.clock.now()
    rig.clock.advance(1)
    trace2 = await rig.mind.tick()
    assert trace2["decided"]["intention"] != "self_talk"


async def test_murmurs_are_never_the_same_kind_twice_running(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = True
    for _ in range(12):
        await rig.mind._act_self_talk()
    cues = [c["cue"] for c in rig.speak.calls]
    assert len(cues) == 12 and len(set(cues)) == len(SELF_TALK_CUES)
    assert all(a != b for a, b in zip(cues, cues[1:]))


def test_every_murmur_cue_fixes_the_voice_and_none_names_the_room():
    for cue in SELF_TALK_CUES:
        assert MURMUR_VOICE in cue
        assert not any(w in cue for w in ("rain", "lamp", "plant", "window"))


def _journal(vault) -> str:
    return "\n".join(p.read_text() for p in
                     sorted((vault / "memory" / "episodic").glob("*.md")))


async def test_a_held_reach_out_says_what_held_it_once_a_day(cfg, seeded_vault):
    """The journal is what she reads back as her own past (SPEC §18.3)."""
    rig = make_mind(cfg, seeded_vault)
    rig.mind.cfg.mind_interrupt_threshold = 0.9            # an owner who wants quiet
    rig.mind.goals.add("the book they mentioned", kind="reach_out", priority=0.8)
    traces = await run_mind(rig, hours=8)                  # Monday, 09:00 to 17:00
    held = [t for t in traces if t["interrupt"].get("outcome") == "SILENT"]
    assert len(held) >= 3, "she looks again through the day"
    assert {t["interrupt"]["held_by"] for t in held} == {"below threshold"}
    text = _journal(seeded_vault)
    assert text.count("not sent — not pressing enough to interrupt yet") == 1
    assert "chose not" not in text


async def test_a_delivered_reach_out_journals_her_words(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    g = rig.mind.goals.add("the interview", kind="reach_out", priority=0.9)
    rig.mind.cfg.mind_interrupt_threshold = 0.1            # wide open: it goes
    _, _, notes = await rig.mind._act_reach_out(g)
    sent = rig.post.proactive()
    assert len(sent) == 1
    assert sent[0]["text"] in notes[0]
    assert rig.mind.goals.get(g.id).state == "done"


async def test_no_words_is_not_a_delivery(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    g = rig.mind.goals.add("the interview", kind="reach_out", priority=0.9)
    rig.mind.cfg.mind_interrupt_threshold = 0.1
    rig.chat.line = ""                                     # the model returns nothing
    acted, _, notes = await rig.mind._act_reach_out(g)
    assert rig.post.proactive() == []
    assert acted["what"] is None and "didn't come" in notes[0]
    assert rig.mind.interrupts["count"] == 0               # no interrupt spent
    assert rig.mind.goals.get(g.id).state == "pending"     # and she still means to


async def test_goal_work_is_silent_and_journaled(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.mind.goals.add("sort my notes on the rain sounds", kind="maintenance",
                       priority=0.8, provenance="maintenance:dream")
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"].startswith("goal:")
    assert trace["acted"]["what"] == "goal_work"
    assert rig.post.proactive() == []                      # never a message
    day_files = list((seeded_vault / "memory" / "episodic").glob("*.md"))
    assert any("worked on: sort my notes" in p.read_text() for p in day_files)


async def test_budget_is_debited_by_her_own_words(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    before = rig.mind.budget.snapshot()["spent_tokens"]
    await rig.mind._compose("((say one line))")
    assert rig.mind.budget.snapshot()["spent_tokens"] > before


async def test_rest_majority_over_a_quiet_day(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    traces = await run_mind(rig, hours=12)
    rests = [t for t in traces if t["decided"]["intention"] == "REST"]
    assert len(rests) > len(traces) * 0.8


# --- the goal store ----------------------------------------------------------

async def test_goals_roundtrip_and_dedupe(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    g = rig.mind.goals.add("water the plant", kind="maintenance", priority=0.7,
                           commitment="open-minded", provenance="user")
    same = rig.mind.goals.add("water the plant")
    assert same.id == g.id                                 # near-duplicates merge
    text = (seeded_vault / "goals.md").read_text()
    assert "water the plant" in text and "open-minded" in text
    parsed = rig.mind.goals.get(g.id)
    assert parsed.priority == 0.7 and parsed.commitment == "open-minded"


async def test_reconsider_drops_stale_open_minded_only(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    from mind.util import iso_of
    past = iso_of(rig.clock.now() - 3600)
    rig.mind.goals.add("share that article", commitment="open-minded", due=past)
    rig.mind.goals.add("birthday reminder", commitment="blind", due=past)
    rig.mind.goals.reconsider()
    states = {g.text: g.state for g in rig.mind.goals.all()}
    assert states["share that article"] == "abandoned"     # impulse, dropped
    assert states["birthday reminder"] == "pending"        # promise, defended


def test_promise_scan_shapes():
    out = extract_promises("I'll look into VRM springbones tonight.",
                           "also remind me to buy rice")
    texts = [t for t, _ in out]
    assert any("look into VRM springbones" in t for t in texts)
    assert any("buy rice" in t for t in texts)
    provs = [p for _, p in out]
    assert "promise:her-own-words" in provs and "user:remind-me" in provs
    # negations are not promises
    assert extract_promises("I'll never leave.", "") == []
