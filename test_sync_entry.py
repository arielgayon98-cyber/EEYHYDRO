"""1m EMA cross entries are synced to the 3m candle close (no immediate entry mid 3m candle)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "test_sync_entry.db"))
import app  # noqa: E402

S = 180


def run(events):
    """events: list of (t_close, cross, rel). Returns list of (t_close, fire)."""
    pend, fired = None, []
    for t, cross, rel in events:
        pend, fire = app.sync_entry_step(pend, t, cross, rel, S)
        if fire:
            fired.append((t, fire))
    return fired, pend


def test_cross_mid_window_waits_for_3m_close():
    fired, pend = run([(60, "LONG", "UP"), (120, None, "UP")])
    assert fired == [] and pend is not None                  # no entry on the cross candle or the next one
    fired, pend = run([(60, "LONG", "UP"), (120, None, "UP"), (180, None, "UP")])
    assert fired == [(180, "LONG")] and pend is None


def test_cross_on_boundary_candle_enters_immediately():
    fired, _ = run([(180, "SHORT", "DOWN")])
    assert fired == [(180, "SHORT")]


def test_cross_that_reverses_before_3m_close_is_dropped():
    fired, pend = run([(60, "LONG", "UP"), (120, None, "DOWN"), (180, None, "DOWN")])
    assert fired == [] and pend is None
    fired, _ = run([(60, "LONG", "UP"), (120, None, "UP"), (180, None, "DOWN")])   # reversed exactly at the boundary
    assert fired == []


def test_opposite_cross_replaces_pending():
    fired, _ = run([(60, "LONG", "UP"), (120, "SHORT", "DOWN"), (180, None, "DOWN")])
    assert fired == [(180, "SHORT")]


def test_stale_pending_expires_after_missed_boundary():
    pend, fire = app.sync_entry_step({"signal": "LONG", "cross_close": 60}, 240, None, "UP", S)   # boundary 180 was never evaluated
    assert pend is None and fire is None


def test_one_entry_per_cross_and_next_window_works():
    fired, _ = run([(120, "LONG", "UP"), (180, None, "UP"), (240, None, "UP"), (300, None, "UP"), (360, None, "UP")])
    assert fired == [(180, "LONG")]                          # fires once, never again without a new cross
    fired, _ = run([(120, "LONG", "UP"), (180, None, "UP"), (240, "SHORT", "DOWN"), (300, None, "DOWN"), (360, None, "DOWN")])
    assert fired == [(180, "LONG"), (360, "SHORT")]
