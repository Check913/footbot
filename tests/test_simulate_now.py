# -*- coding: utf-8 -*-
"""Mode simulation du cycle CI : FOOTBOT_SIMULATE_NOW (input workflow_dispatch).

Permet de rejouer une journee de matchs (ex. 2026-12-26T09:00:00Z) lors d'un
run `ci-once` : cycle complet + push Telegram reel des recommandations.
"""
import os
import sys
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from footbot.models import parse_iso_utc

UTC9 = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


def test_parse_iso_utc_z():
    assert parse_iso_utc("2026-12-26T09:00:00Z") == UTC9


def test_parse_iso_utc_offset_normalised_to_utc():
    assert parse_iso_utc("2026-12-26T10:00:00+01:00") == UTC9


def test_parse_iso_utc_naive_assumed_utc():
    assert parse_iso_utc("2026-12-26T09:00") == UTC9


def test_parse_iso_utc_empty_or_invalid_is_none():
    assert parse_iso_utc("") is None
    assert parse_iso_utc(None) is None
    assert parse_iso_utc("   ") is None
    assert parse_iso_utc("pas une date") is None
    assert parse_iso_utc("26/12/2026") is None


def test_ci_workflow_exposes_simulate_now_input():
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     ".github", "workflows", "footbot.yml")
    txt = open(p, encoding="utf-8").read()
    assert "simulate_now" in txt
    assert "FOOTBOT_SIMULATE_NOW" in txt


def _run_ci_once(env_value):
    import main as m

    calls = {}

    class FakeBot:
        def push_pending(self, now=None):
            calls["push_now"] = now
            return 0

        def push_combo(self, now=None):
            calls["combo_now"] = now
            return 0

    class FakeVH:
        def maybe_digest(self, bot, now=None):
            calls["digest"] = True
            return False

    class FakeDB:
        def kv_set(self, *a, **k):
            return None

        def kv_get(self, *a, **k):
            return None

    class FakePipe:
        def __init__(self):
            self.db = FakeDB()
            self.valuehunt = FakeVH()

        def run_cycle(self, now=None):
            calls["cycle_now"] = now
            return {"ok": True}

    class FakeCommands:
        def __init__(self, *a, **k):
            pass

        def poll(self):
            return 0

    pipe, bot = FakePipe(), FakeBot()
    env = {} if env_value is None else {"FOOTBOT_SIMULATE_NOW": env_value}
    with mock.patch.object(m, "build_app", return_value=(None, None, pipe, bot)), \
            mock.patch("footbot.commands.Commands", FakeCommands), \
            mock.patch.dict(os.environ, env, clear=False):
        if env_value is None:
            os.environ.pop("FOOTBOT_SIMULATE_NOW", None)
        m.cmd_ci_once(mock.Mock(), mock.Mock(), mock.Mock())
    return calls


def test_ci_once_simulation_passes_now_and_skips_digest():
    calls = _run_ci_once("2026-12-26T09:00:00Z")
    assert calls["cycle_now"] == UTC9
    assert calls["push_now"] == UTC9
    assert calls["combo_now"] == UTC9  # combiné du jour au meme instant simule
    assert "digest" not in calls  # marqueur du jour non consomme


def test_ci_once_without_env_keeps_real_time_behaviour():
    calls = _run_ci_once(None)
    assert calls["cycle_now"] is None
    assert calls["push_now"] is None
    assert calls["combo_now"] is None
    assert calls.get("digest") is True


def test_ci_once_invalid_env_falls_back_to_real_time():
    calls = _run_ci_once("n importe quoi")
    assert calls["cycle_now"] is None
    assert calls["push_now"] is None
    assert calls["combo_now"] is None
