"""
Offline tests: a hedge is sold only AFTER its short's buy-back has filled (30 Nov 2026: sent 0.09 s after the buy-back, the
broker refused it for margin and the hedge stayed open), plus the owner's late-entry size (2 lots after 14:00).
python3 tests/test_hedge_cover.py        — everything external is faked; no real orders are possible from here.
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["TELEGRAM_BOT_TOKEN"] = os.environ["TELEGRAM_CHAT_ID"] = ""     # tests must never post to the live Telegram bot (the local .env holds its token)
os.environ["SIGNAL_FEED"] = "0"
os.environ.pop("ALGO_USER_DIR", None)
import config                                                     # noqa: E402
import userprofile                                                # noqa: E402
import main                                                       # noqa: E402
config.MARGIN_TIER_SIZING = False
main._set_size(2)                 # these cases are written at the ₹10 lakh tier: 6/4/2 lots, ₹10,000 a day
main.LATE_RED_DAY_LOTS = 1        # ...and with a 1-lot red-day minimum (it scales with the tier: test_margin_tier.py)

TMP = Path(tempfile.mkdtemp())
main.JOURNAL_PATH = TMP / "journal.csv"
main._STATE_FILE = TMP / "state.json"
POSTS, ERRS = [], []
main._post = lambda t: POSTS.append(t) or True
main.send_error_alert = lambda t: ERRS.append(t)
main.send_trade_journal_entry = lambda *a, **k: True
main._is_market_open = lambda: True
main._fresh_ltp = lambda kite, sym: 4.0

PASS, FAIL = [], []
MARGIN = "Insufficient funds. This order will create a higher margin requirement than available. Margin required: 571631.59."
S, H = "NIFTY26D0126000CE", "NIFTY26D0126400CE"


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"   {extra}"))


class Clock:
    """Replaces main.time: sleeping just advances the clock."""
    def __init__(self): self.t, self.slept = 0.0, 0.0
    def monotonic(self): return self.t
    def sleep(self, s): self.t += s; self.slept += s


class Broker:
    """fill_after: order-book reads before a buy-back shows COMPLETE (None = never). refuse: how many hedge sales are refused first."""
    def __init__(self, fill_after=0, refuse=0, buy_ok=True, error=MARGIN, live=None):
        self.fill_after, self.refuse, self.buy_ok, self.error = fill_after, refuse, buy_ok, error
        self.log, self.reads, self.book = [], 0, {}
        self.live = live if live is not None else {S: -260, H: 260}

    def buy(self, kite, sym, qty, product="NRML", price=None, exchange=None):
        self.log.append(("BUY", sym, qty))
        if not self.buy_ok:
            return main.OrderResult(False, None, "rejected", sym, "BUY", qty, product)
        oid = f"B{len(self.log)}"
        self.book[oid] = "OPEN"
        return main.OrderResult(True, oid, None, sym, "BUY", qty, product)

    def sell(self, kite, sym, qty, product="NRML", price=None, exchange=None):
        filled = all(v == "COMPLETE" for v in self.book.values())
        self.log.append(("SELL", sym, qty, "after-fill" if filled else "TOO-EARLY"))
        if self.refuse > 0:
            self.refuse -= 1
            return main.OrderResult(False, None, self.error, sym, "SELL", qty, product)
        return main.OrderResult(True, f"S{len(self.log)}", None, sym, "SELL", qty, product)

    def orders(self):
        self.reads += 1
        if self.fill_after is not None and self.reads > self.fill_after:
            for k in self.book:
                self.book[k] = "COMPLETE"
        return [{"order_id": k, "status": v} for k, v in self.book.items()]

    def positions(self):
        return {"net": [{"tradingsymbol": s, "quantity": q} for s, q in self.live.items()]}

    def ltp(self, keys): return {k: {"last_price": 4.0} for k in keys}

    def sells(self, sym=H): return [x for x in self.log if x[0] == "SELL" and x[1] == sym]


def setup(b, lots=260, hedge_qty=None):
    POSTS.clear(); ERRS.clear(); main._pending_hedges.clear()
    main.monitor.clear_trade(); main.strangle_legs = None
    main.time = Clock()
    main._get_kite = lambda: b
    main.place_buy_order, main.place_sell_order = b.buy, b.sell
    main._is_market_open = lambda: True
    if main.JOURNAL_PATH.exists():
        main.JOURNAL_PATH.unlink()
    t = main.TradeState(action="CALL_SELL", strike=26000, symbol=S, entry_time=datetime.now() - timedelta(hours=2), entry_premium=46.9,
                        entry_spot=25900.0, sl_spot_level=26020.0, expiry="01-Dec-2026", lots=lots, hedge_symbol=H, hedge_strike=26400,
                        hedge_entry_premium=5.4, hedge_qty=hedge_qty or lots)
    main.monitor.set_trade(t)
    return t


OC = lambda: NS(call_data={26000: NS(ltp=65.75), 26400: NS(ltp=5.1)}, put_data={25800: NS(ltp=60.0), 25350: NS(ltp=5.0)}, weekly_expiry_date="01-Dec-2026")
signal_exit = lambda: main.ManagementDecision(action=main.EXIT_FULL, reason="Bullish 2/3", reasons=["x"], score=0)
run_exit = lambda t: main._handle_management_decision(signal_exit(), t, 25970.0, None, None, None, OC(), None)
journal_hedge = lambda: main.JOURNAL_PATH.read_text().splitlines()[-1].split(",")

print("[1] the normal close waits for the fill")
b = Broker(fill_after=3); t = setup(b); run_exit(t)
check("hedge sold once, only after the buy-back shows filled", b.sells() == [("SELL", H, 260, "after-fill")] and b.log[0][0] == "BUY" and 0 < main.time.slept <= main.HEDGE_COVER_WAIT_SEC, str((b.log, main.time.slept)))
check("trade closed, nothing queued, no alert", main.monitor.trade is None and not main._pending_hedges and not ERRS, str(ERRS))

print("\n[2] 30 Nov: the broker still refuses for margin right after the fill")
b = Broker(refuse=2); t = setup(b); run_exit(t)
check("retried until accepted (3 attempts), no alert, nothing queued", len(b.sells()) == 3 and not ERRS and not main._pending_hedges and main.time.slept >= 2 * main.HEDGE_SELL_RETRY_SEC, str((b.log, ERRS)))
check("the journal records the hedge sale", journal_hedge()[journal_hedge().index("SIGNAL_EXIT") - 6] not in ("", None) and "5.10" in ",".join(journal_hedge()), str(journal_hedge()))

print("\n[3] refused every time -> queued, sold by the minute check")
b = Broker(refuse=1 + config.HEDGE_SELL_RETRIES); t = setup(b); run_exit(t)
check("first try + 4 retries, then queued with ONE alert", len(b.sells()) == 1 + config.HEDGE_SELL_RETRIES and len(main._pending_hedges) == 1 and len(ERRS) == 1 and "NOT sold yet" in ERRS[0], str((len(b.sells()), ERRS)))
b.live = {S: 0, H: 260}; main.sell_pending_hedges()
check("minute check: short flat -> hedge sold, queue empty, you are told", b.sells()[-1][2] == 260 and not main._pending_hedges and any("Hedge sold" in p for p in POSTS), str((b.log, POSTS)))

print("\n[4] buy-back still resting -> the hedge is NOT sold")
b = Broker(fill_after=None); t = setup(b); run_exit(t)
check("waited, sold nothing, queued, alerted once", not b.sells() and len(main._pending_hedges) == 1 and len(ERRS) == 1 and main.time.slept >= config.HEDGE_COVER_WAIT_SEC, str((b.log, ERRS)))
main.sell_pending_hedges()
check("minute check while still short: still nothing sold", not b.sells() and len(main._pending_hedges) == 1, str(b.log))
b.live = {S: 0, H: 260}; main.sell_pending_hedges()
check("once the short is gone: sold", len(b.sells()) == 1 and not main._pending_hedges, str(b.log))

print("\n[5] buy-back refused -> hedge kept as cover")
b = Broker(buy_ok=False); t = setup(b); run_exit(t)
check("no hedge sale; queued", not b.sells() and len(main._pending_hedges) == 1 and any("buy-back was refused" in e for e in ERRS), str((b.log, ERRS)))

print("\n[6] the minute check never oversells")
def queued(live, **kw):
    b = Broker(fill_after=None, **kw); t = setup(b, lots=130, hedge_qty=390); run_exit(t); b.live = live; return b
b = queued({S: 0, H: 0}); main.sell_pending_hedges()
check("you sold it yourself -> nothing sent, dropped", not b.sells() and not main._pending_hedges and any("nothing left to sell" in p for p in POSTS), str((b.log, POSTS)))
b = queued({S: 0, H: 65}); main.sell_pending_hedges()
check("you sold part of it -> only what is left (65) is sold", [x[2] for x in b.sells()] == [65], str(b.log))
b = queued({S: -130, H: 390})                      # 260 left over from the old trade + 130 belonging to the new one
b.book = {k: "COMPLETE" for k in b.book}
main.monitor.set_trade(main.TradeState(action="CALL_SELL", strike=26000, symbol=S, entry_time=datetime.now(), entry_premium=60.0, entry_spot=25900.0,
                                       sl_spot_level=26020.0, expiry="01-Dec-2026", lots=130, hedge_symbol=H, hedge_strike=26400, hedge_entry_premium=5.0, hedge_qty=130))
main.sell_pending_hedges()
check("a NEW trade uses the same strike: its 130 of hedge are left alone, only the other 260 sold", [x[2] for x in b.sells()] == [260], str(b.log))

print("\n[7] giving up")
b = queued({S: -130, H: 390}); main.sell_pending_hedges(datetime.now() + timedelta(minutes=config.HEDGE_PENDING_GIVE_UP_MIN + 1))
check("still short after 15 min -> 'sell it by hand', dropped, nothing sold", not b.sells() and not main._pending_hedges and any("sell it by hand" in e for e in ERRS), str(ERRS))
b = queued({S: 0, H: 390}); main._is_market_open = lambda: False; main.sell_pending_hedges()
check("after the close -> no order, 'sell it by hand'", not b.sells() and not main._pending_hedges and any("sell it by hand" in e for e in ERRS), str(ERRS))

print("\n[8] a refusal that is not about margin")
b = Broker(refuse=1, error="gateway timeout"); t = setup(b); run_exit(t)
check("not retried, not queued, the usual 'square it off' alert", len(b.sells()) == 1 and not main._pending_hedges and any("NOT sold" in e and "manually" in e for e in ERRS), str((b.log, ERRS)))

print("\n[9] every exit path waits")
def paths_check(name, run, hedges):
    b = Broker(fill_after=2); t = setup(b); run(t)
    ok = [x for x in b.log if x[0] == "SELL" and x[1] in hedges]
    check(f"{name}: hedge sale only after the fill", len(ok) == len(hedges) and all(x[3] == "after-fill" for x in ok), str(b.log))
paths_check("stop-loss", lambda t: main._check_sl_hit(main._get_kite(), t, 26050.0, oc=OC()), [H])
paths_check("3:25 flatten", lambda t: main._close_directional_slice(t, main._get_kite(), 25970.0, OC(), t.lots, "EOD_FLATTEN", "x"), [H])
paths_check("reversal", lambda t: main._handle_management_decision(main.ManagementDecision(action=main.REVERSE_PUT_SELL, reason="r", reasons=["r"], score=0), t, 25970.0, None, None, None, OC(), None), [H])


def strangle(run, hedges, **kw):
    b = Broker(**kw); setup(b)
    st = main.TradeState(action="STRANGLE", strike=26000, symbol=f"{S} + P", entry_time=datetime.now() - timedelta(hours=1), entry_premium=100.0,
                         entry_spot=25900.0, sl_spot_level=26020.0, sl_put=25780.0, expiry="01-Dec-2026", lots=130)
    main.monitor.set_trade(st)
    main.strangle_legs = main.StrangleLegState(ce_strike=26000, ce_symbol=S, ce_entry_premium=50.0, pe_strike=25800, pe_symbol="P", pe_entry_premium=50.0,
                                               hedge_ce_strike=26400, hedge_ce_symbol=H, hedge_ce_entry_premium=5.0, hedge_pe_strike=25350,
                                               hedge_pe_symbol="HP", hedge_pe_entry_premium=5.0, hedge_ce_qty=390, hedge_pe_qty=390)
    run(st)
    return b


dec = lambda a: (lambda st: main._handle_management_decision(main.ManagementDecision(action=a, reason="Target hit", reasons=["r"], score=0), st, 25900.0, None, None, None, OC(), None))
for name, run, hedges in (("strangle stop-loss", lambda st: main._check_sl_hit(main._get_kite(), st, 26050.0, oc=OC()), [H, "HP"]),
                          ("strangle full exit", dec(main.EXIT_FULL), [H, "HP"]), ("strangle reversal", dec(main.REVERSE_PUT_SELL), [H, "HP"]),
                          ("CE leg exit", dec(main.EXIT_CE_LEG), [H]), ("PE leg exit", dec(main.EXIT_PE_LEG), ["HP"])):
    b = strangle(run, hedges, fill_after=2)
    got = [x for x in b.log if x[0] == "SELL"]
    check(f"{name}: sells {len(hedges)} hedge(s) of 390, only after the fill", sorted((x[1], x[2], x[3]) for x in got) == sorted((h, 390, "after-fill") for h in hedges), str(b.log))
    b = strangle(run, hedges, fill_after=None)
    check(f"{name}: buy-back resting -> no hedge sale, queued", not [x for x in b.log if x[0] == "SELL"] and len(main._pending_hedges) == len(hedges), str((b.log, main._pending_hedges)))

print("\n[10] releasing a hedge after a failed entry retries a margin refusal too")
b = Broker(refuse=2); setup(b)
ok, note = main._release_hedge(b, H, 390, 5.0)
check("accepted on the third try", ok and len(b.sells()) == 3, str((ok, note, b.log)))

print("\n[11] the minute check is scheduled")
src = (ROOT / "main.py").read_text()
check("sell_pending_hedges runs on the guard interval", "schedule.every(GUARD_INTERVAL_SECONDS).seconds.do(sell_pending_hedges)" in src)

print("\n[12] late entries: 2 lots after 14:00 for the owner's bot")
check("shipped default is 2 lots", config.LATE_ENTRY_LOTS == 2 and main.LATE_ENTRY_LOTS == 2)
main._day_realised_pnl = 1500.0          # a green day: only the plain late cut applies


def late(action, lots, hour, minute=0):
    sig = NS(action=action, lots=lots, strangle_lots=lots, reasons=[])
    main._apply_late_entry_sizing(sig, now=datetime(2026, 12, 1, hour, minute))
    return sig.strangle_lots if action == "STRANGLE" else sig.lots


check("14:00 onward: strong 6 -> 2, moderate 4 -> 2, strangle 4 -> 2", (late("CALL_SELL", 6, 14), late("PUT_SELL", 4, 14, 45), late("STRANGLE", 4, 14, 30)) == (2, 2, 2))
check("never raises a smaller signal: 2 -> 2, 1 -> 1", (late("CALL_SELL", 2, 14), late("CALL_SELL", 1, 14)) == (2, 1))
check("13:59 is unchanged", (late("CALL_SELL", 6, 13, 59), late("PUT_SELL", 4, 10)) == (6, 4))
st = userprofile.build(userprofile.parse('[broker]\nname = "zerodha"\n[capital]\ntotal = 1300000\n'), {"MAX_START_LOTS": 3})
check("profile instances (Angel, index paper bots) keep the factor rule", st.config_values["LATE_ENTRY_LOTS"] == 0)
main.LATE_ENTRY_LOTS = 0
check("factor rule: 3 -> 1, 2 -> 1, 1 -> 1", (late("CALL_SELL", 3, 14), late("CALL_SELL", 2, 14), late("CALL_SELL", 1, 14)) == (1, 1, 1))

main.LATE_ENTRY_LOTS = 2

print("\n[13] not green by 14:00: minimum size, no pyramiding")
check("1-lot minimum in force", main.LATE_RED_DAY_LOTS == 1)
for pnl, label in ((-5598.0, "red day"), (0.0, "flat day")):
    main._day_realised_pnl = pnl
    check(f"{label}: 14:00 onward strong 6 -> 1, moderate 4 -> 1, strangle 4 -> 1",
          (late("CALL_SELL", 6, 14), late("PUT_SELL", 4, 14, 30), late("STRANGLE", 4, 15)) == (1, 1, 1))
    check(f"{label}: before 14:00 is unchanged", late("CALL_SELL", 6, 13, 59) == 6)
    check(f"{label}: _late_red_day true from 14:00 only",
          main._late_red_day(datetime(2026, 12, 1, 14, 0)) and not main._late_red_day(datetime(2026, 12, 1, 13, 59)))
sig = NS(action="CALL_SELL", lots=6, strangle_lots=6, reasons=[])
main._apply_late_entry_sizing(sig, now=datetime(2026, 12, 1, 14, 30))
check("the signal says why (red-day note, not the plain late note)", any("not green" in r for r in sig.reasons) and not any("Late entry" in r for r in sig.reasons))
check("no-trade signals are left alone", main._apply_late_entry_sizing(NS(action="NO_TRADE", lots=0, reasons=[]), now=datetime(2026, 12, 1, 14)).lots == 0)
main._day_realised_pnl = 1.0
check("green by ₹1: back to the plain late cut (6 -> 2) and no red-day flag",
      late("CALL_SELL", 6, 14) == 2 and not main._late_red_day(datetime(2026, 12, 1, 14, 30)))
main._day_realised_pnl = -3000.0
main.LATE_RED_DAY_LOTS = 0
check("LATE_RED_DAY_LOTS = 0 switches it off", late("CALL_SELL", 6, 14) == 2 and not main._late_red_day(datetime(2026, 12, 1, 14, 30)))
main.LATE_RED_DAY_LOTS = 1
main.LATE_ENTRY_LOTS = 0
check("profile instances (factor rule) also drop to 1 on a red day", late("CALL_SELL", 4, 14) == 1)
main.LATE_ENTRY_LOTS = 2
main._day_realised_pnl = 0.0

print("\n[entry] a hedge BUY must show filled before anything is sold against it (1 and 3 Dec 2026: sold ~0.1 s later)")
for fill_after in (0, 3):
    b = Broker(fill_after=fill_after); setup(b); main.monitor.clear_trade()
    ok, sold, hedge, err = main._enter_hedged(b, S, 46.9, H, 5.4, 260, "CALL SELL 26000")
    check(f"hedge seen filled after {fill_after} unfilled read(s): sell goes only then", ok and b.log == [("BUY", H, 260), ("SELL", S, 260, "after-fill")], str(b.log))
check("...and it waited while the book showed it unfilled", b.reads > 3 and main.time.slept > 0, str((b.reads, main.time.slept)))
b = Broker(fill_after=None); setup(b); main.monitor.clear_trade()
ok, sold, hedge, err = main._enter_hedged(b, S, 46.9, H, 5.4, 260, "CALL SELL 26000")
check("a hedge never seen filled delays the sell by HEDGE_COVER_WAIT_SEC at most, never blocks it", ok and b.log[-1][:3] == ("SELL", S, 260)
      and config.HEDGE_COVER_WAIT_SEC <= main.time.slept <= config.HEDGE_COVER_WAIT_SEC + 1, str((b.log, main.time.slept)))
b = Broker(fill_after=2); setup(b); main.monitor.clear_trade()
held, _ = main._top_up_hedge(b, OC(), "CE", H, 26400, 5.4, 130, 260, "add")
check("adding lots: the hedge top-up is awaited too", held == 260 and b.reads > 2 and all(v == "COMPLETE" for v in b.book.values()), str((held, b.reads, b.book)))

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
