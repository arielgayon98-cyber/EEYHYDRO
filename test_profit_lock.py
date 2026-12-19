"""Smart profit lock must work on NET ROI (after entry + exit fees)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "test_profit_lock.db"))
import app  # noqa: E402

FEE = 0.0004
MARGIN, LEV, ENTRY = 50.0, 20, 100.0
QTY = MARGIN * LEV / ENTRY


def price_for_net_roi(side, roi):
    """Exit price that gives exactly `roi`% net ROI (solve gross - entry fee - exit fee = roi% of margin)."""
    sgn = 1 if side == "LONG" else -1
    target = roi / 100 * MARGIN + QTY * ENTRY * FEE
    # sgn*(p-ENTRY)*QTY - QTY*p*FEE = target
    return (target / QTY + sgn * ENTRY) / (sgn - FEE)


def chk(side, peak_roi, now_roi, **kw):
    return app.profit_lock_check(side, ENTRY, QTY, MARGIN, price_for_net_roi(side, peak_roi), price_for_net_roi(side, now_roi), fee_rate=FEE, **kw)


def test_not_armed_below_activation():
    hit, peak, locked, _ = chk("LONG", 0.9, -5.0)
    assert not hit and locked is None and abs(peak - 0.9) < 1e-6


def test_breakeven_lock_is_net_of_fees():
    # peak +1.5% net -> lock = 0% NET. Still +0.2% net must NOT close; falling to 0% net closes (never a net loss by design).
    assert not chk("LONG", 1.5, 0.2)[0]
    hit, _, locked, cur = chk("LONG", 1.5, 0.0)
    assert hit and locked == 0.0 and abs(cur) < 1e-6
    # the old gross-based lock closed at gross 0% = about -1.6% net at 20x; that price must close here, not be waited for
    assert chk("LONG", 1.5, -0.5)[0]


def test_ladder_default_giveback():
    for peak, locked in ((2, 1), (3, 2), (5, 4), (10, 8)):
        _, _, lk, _ = chk("LONG", peak, peak)
        assert abs(lk - locked) < 1e-6, (peak, lk)
        assert not chk("LONG", peak, locked + 0.05)[0]
        assert chk("LONG", peak, locked)[0]


def test_giveback_setting_is_used():
    _, _, lk, _ = chk("LONG", 3, 3, giveback=1.5)
    assert abs(lk - 1.5) < 1e-6


def test_short_mirrors_long():
    assert chk("SHORT", 1.5, 0.0)[0] and not chk("SHORT", 1.5, 0.2)[0]
    _, _, lk, _ = chk("SHORT", 5, 5)
    assert abs(lk - 4) < 1e-6
