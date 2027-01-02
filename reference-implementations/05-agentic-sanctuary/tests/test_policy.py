"""Activity states + the two salience gates (SPEC §17, §18) — the make-or-break
component, unit-tested. The scenario battery proves the behaviour; these pin
the mechanics: the preempt, the drift, the quiet-hours gate, the daily cap.
"""
from __future__ import annotations

import datetime

import pytest

from mind.policy import (DORMANT, DREAM, ENGAGED, IDLE, ActivityController,
                         appraise_signal, score_interrupt)
from mind.signals import Signal
from world.clock import VirtualClock
from world.config import Config

from .conftest import SIM_START


@pytest.fixture
def clock():
    return VirtualClock(start=SIM_START.timestamp())      # Monday 09:00 local


@pytest.fixture
def activity(tmp_path, clock):
    cfg = Config(_env_file=None)
    return ActivityController(tmp_path / "state", clock, cfg)


def test_preempt_wins_from_any_state(activity, clock):
    activity.state = DORMANT
    activity.preempt_engaged()
    assert activity.state == ENGAGED
    assert activity.cadence() == 2.0


def test_drift_down_the_cost_ladder(activity, clock):
    activity.preempt_engaged()
    clock.advance(200)                                     # > engaged_timeout
    assert activity.update(dream_backlog=False, budget_pressure=0) == IDLE
    clock.advance(3700)                                    # > idle_timeout
    assert activity.update(dream_backlog=False, budget_pressure=0) == DORMANT
    assert activity.cadence() == 900.0


def test_dream_only_from_dormant_inside_the_window(activity, clock):
    activity.state = DORMANT
    # 09:00 — outside the 02:00–06:00 window
    assert activity.update(dream_backlog=True, budget_pressure=0) == DORMANT
    clock.advance(18 * 3600)                               # Tuesday 03:00
    assert activity.update(dream_backlog=True, budget_pressure=0) == DREAM
    # backlog done → back to DORMANT
    assert activity.update(dream_backlog=False, budget_pressure=0) == DORMANT


def test_budget_pressure_sheds_idle(activity, clock):
    activity.preempt_engaged()
    clock.advance(200)
    activity.update(dream_backlog=False, budget_pressure=0.5)
    assert activity.state == IDLE
    assert activity.update(dream_backlog=False, budget_pressure=1.2) == DORMANT


def test_restart_resumes_in_place(tmp_path, clock):
    cfg = Config(_env_file=None)
    a = ActivityController(tmp_path / "state", clock, cfg)
    a.preempt_engaged()
    b = ActivityController(tmp_path / "state", clock, cfg)  # a fresh process
    assert b.state == ENGAGED
    assert b.last_user_msg == a.last_user_msg


# --- gate 1 --------------------------------------------------------------------

def test_nothing_outranks_the_person_speaking(clock):
    msg = Signal(id="1", type="user_message", ts="", payload={})
    fs = Signal(id="2", type="fs_event", ts="", payload={})
    assert appraise_signal(msg).score > appraise_signal(fs).score
    assert appraise_signal(msg).score == 1.0


def test_surprise_raises_salience(clock):
    ev = Signal(id="3", type="fs_event", ts="", payload={})
    assert appraise_signal(ev, surprise=1.0).score > appraise_signal(ev).score


# --- gate 2 --------------------------------------------------------------------

def _score(clock, **kw):
    args = dict(clock=clock, relevance=0.8, time_sensitivity=1.0,
                last_contact_out=None, interrupts_today=0,
                max_interrupts_per_day=3, threshold=0.75)
    args.update(kw)
    return score_interrupt(**args)


def test_a_due_relevant_goal_speaks_in_daytime(clock):
    d = _score(clock)                                      # Monday 09:00
    assert d.outcome == "SPEAK" and d.score >= d.threshold
    assert d.held_by == ""                                 # nothing held it


def test_quiet_hours_are_a_gate_not_a_weight(clock):
    clock.advance(17 * 3600)                               # Tuesday 02:00
    d = _score(clock)
    assert d.outcome == "SILENT", "3am is silent no matter the score"
    assert d.held_by == "quiet hours"


def test_the_daily_cap_is_hard(clock):
    d = _score(clock, interrupts_today=3)
    assert d.score == 0.0 and d.outcome == "SILENT"
    assert d.held_by == "daily cap"


def test_low_time_sensitivity_stays_silent(clock):
    d = _score(clock, time_sensitivity=0.2, relevance=0.5,
               last_contact_out=clock.now() - 3600)        # spoke an hour ago
    assert d.outcome == "SILENT"
    assert d.factors["contact_license"] < 0.1              # recent contact, no license
    assert d.held_by == "below threshold"


def test_the_factors_are_shown(clock):
    d = _score(clock)
    for k in ("relevance", "time_sensitivity", "contact_license",
              "availability", "welcome"):
        assert k in d.factors                              # auditable, not vibes


# ---- too much silence is a failure too (SPEC §18.2) --------------------------

def _undated(clock, **over):
    args = dict(clock=clock, relevance=0.5, time_sensitivity=0.2,
                last_contact_out=None, interrupts_today=0,
                max_interrupts_per_day=3, threshold=0.6)
    args.update(over)
    return score_interrupt(**args)


def test_an_undated_intention_gets_its_chance_by_waiting():
    afternoon = VirtualClock(start=datetime.datetime(2026, 7, 7, 14, 0).timestamp())
    assert _undated(afternoon).held_by == "below threshold"
    assert _undated(afternoon, waiting_hours=12).outcome != "SILENT"
    # bounded: a month of waiting is worth no more than a day
    assert (_undated(afternoon, waiting_hours=720).score
            == _undated(afternoon, waiting_hours=24).score)
    # and it never outranks the hard gates
    night = VirtualClock(start=datetime.datetime(2026, 7, 7, 3, 0).timestamp())
    assert _undated(night, waiting_hours=720).held_by == "quiet hours"
    assert _undated(afternoon, waiting_hours=720,
                    interrupts_today=3).held_by == "daily cap"


def test_a_dated_intention_waits_for_its_moment():
    afternoon = VirtualClock(start=datetime.datetime(2026, 7, 7, 14, 0).timestamp())
    early = _undated(afternoon, relevance=1.0, too_early=True)
    assert early.score >= 0.6 and early.outcome == "SILENT"
    assert early.held_by == "too early"
