"""A restart in the middle of the day must not lose an open trade, its stop-loss or today's loss."""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import main                                                          # noqa: E402

LEGS = dict(ce_strike=24650, ce_symbol="CE", ce_entry_premium=120.0, pe_strike=24450, pe_symbol="PE", pe_entry_premium=107.0,
            ce_active=True, pe_active=True, hedge_ce_strike=25300, hedge_ce_symbol="HCE", hedge_ce_entry_premium=5.0,
            hedge_pe_strike=23850, hedge_pe_symbol="HPE", hedge_pe_entry_premium=5.0, hedge_ce_qty=65, hedge_pe_qty=65)


class Kite:
    waiting = ()
    def __init__(self, **q): self.q = q
    def orders(self): return [{"tradingsymbol": s, "status": "OPEN"} for s in self.waiting]
    def positions(self): return {"net": [{"tradingsymbol": s, "quantity": n} for s, n in self.q.items()]}


@pytest.fixture
def said(tmp_path, monkeypatch):
    out = []
    monkeypatch.setattr(main, "_STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(main, "_post", lambda t, *a, **k: out.append(t)); monkeypatch.setattr(main, "send_error_alert", out.append)
    monkeypatch.setattr(main, "_is_market_open", lambda: True); monkeypatch.setattr(main, "_pause_reminder", lambda: None)
    monkeypatch.setattr(main, "_restore_due", False); monkeypatch.setattr(main, "_day_realised_pnl", 0.0)
    main.monitor.clear_trade(); main.strangle_legs = None
    yield out
    main.monitor.clear_trade(); main.strangle_legs = None


def on_file(action="STRANGLE", symbol="CE + PE", legs=None, **day):
    now = datetime.now()
    trade = dict(action=action, strike=24650, symbol=symbol, entry_time=f"{now:%Y-%m-%d} 10:15:00", entry_premium=227.0, entry_spot=24565.0,
                 sl_spot_level=24700.0, expiry="29-Dec-2026", lots=65)
    main._STATE_FILE.write_text(json.dumps({"date": f"{now:%Y-%m-%d}", "trade": trade, "strangle_legs": legs, **day}))


@pytest.mark.parametrize("closed,left", [("pe", {"CE": -65, "HCE": 65}), ("ce", {"PE": -65, "HPE": 65})])
def test_half_closed_strangle_is_kept(said, monkeypatch, closed, left):
    on_file(legs=LEGS | {f"{closed}_active": False})
    monkeypatch.setattr(main, "_get_kite", lambda: Kite(**left))
    main._restore_positions_from_kite()
    assert main.monitor.trade.action == "STRANGLE" and main.strangle_legs.remaining_leg == ("CE" if closed == "pe" else "PE")


def test_a_trade_closed_by_hand_is_still_dropped(said, monkeypatch):
    on_file(legs=LEGS)
    monkeypatch.setattr(main, "_get_kite", lambda: Kite(CE=0, HPE=65))
    main._restore_positions_from_kite()
    assert main.monitor.trade is None and "not found live" in said[0]


def test_one_side_closed_by_hand_keeps_the_other(said, monkeypatch):
    on_file(legs=LEGS)
    monkeypatch.setattr(main, "_get_kite", lambda: Kite(PE=-65, HPE=65, HCE=65))
    main._restore_positions_from_kite()
    assert main.monitor.trade.action == "STRANGLE" and main.strangle_legs.pe_active


@pytest.mark.parametrize("waiting", [(), ("H",)])
def test_missing_hedge_keeps_the_sold_option(said, monkeypatch, waiting):
    on_file("CALL_SELL", "CE")
    d = json.loads(main._STATE_FILE.read_text()); d["trade"].update(hedge_symbol="H", hedge_strike=25300, hedge_entry_premium=5.0, hedge_qty=65)
    main._STATE_FILE.write_text(json.dumps(d))
    k = Kite(CE=-65); k.waiting = waiting
    monkeypatch.setattr(main, "_get_kite", lambda: k)
    main._restore_positions_from_kite()
    assert main.monitor.trade.symbol == "CE" and main.monitor.trade.hedge_symbol == ("H" if waiting else None)
    assert any("without a hedge" in t for t in said) != bool(waiting)


def test_a_sale_still_waiting_to_fill_is_kept(said, monkeypatch):
    on_file("CALL_SELL", "CE")
    k = Kite(); k.waiting = ("CE",)
    monkeypatch.setattr(main, "_get_kite", lambda: k)
    main._restore_positions_from_kite()
    assert main.monitor.trade.symbol == "CE"


def test_no_connection_keeps_the_trade_and_tries_again(said, monkeypatch):
    on_file("CALL_SELL", "CE", day_realised_pnl=-1200.0)
    def down(): raise ConnectionError("down")
    monkeypatch.setattr(main, "_get_kite", down)
    main._restore_positions_from_kite(); main.guard_check(); main._save_state()
    assert main.monitor.trade is None and json.loads(main._STATE_FILE.read_text())["trade"]["symbol"] == "CE"
    assert sum("Restarted with a trade open" in t for t in said) == 1
    monkeypatch.setattr(main, "_get_kite", lambda: Kite(CE=-65)); monkeypatch.setattr(main, "_reconcile_open_trade", lambda k: "FLAT")
    main.guard_check()
    assert main.monitor.trade.symbol == "CE" and main._day_realised_pnl == -1200.0


def test_a_stop_loss_inside_a_scan_is_saved(said, monkeypatch):
    on_file("CALL_SELL", "CE")
    monkeypatch.setattr(main, "_get_kite", lambda: Kite(CE=-65)); main._restore_positions_from_kite()
    monkeypatch.setattr(main, "_day_pnl_reset_date", datetime.now().date())
    for n in ("_size_for_today", "analyse_trendlines", "analyse_rsi_divergence", "fetch_nifty_candles"): monkeypatch.setattr(main, n, lambda *a: type("X", (), dict(resistance_level=1, support_level=1)))
    monkeypatch.setattr(main, "get_current_nifty_price", lambda k: 24710.0); monkeypatch.setattr(main, "fetch_option_chain", lambda **k: object())
    monkeypatch.setattr(main, "analyse_option_signal", lambda **k: None); monkeypatch.setattr(main, "_reconcile_open_trade", lambda k: "OPEN")
    monkeypatch.setattr(main, "_fetch_oc_for_trade", lambda k, e, oc_nearest=None: oc_nearest)
    def stopped(*a, **k): main._day_realised_pnl = -3000.0; main.monitor.clear_trade(); return True
    monkeypatch.setattr(main, "_check_sl_hit", stopped)
    main.run_scan()
    d = json.loads(main._STATE_FILE.read_text())
    assert d["trade"] is None and d["day_realised_pnl"] == -3000.0
