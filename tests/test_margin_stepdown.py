"""
Offline tests for "refused for margin -> retry at once with one lot fewer, down to 1 lot" (main._enter_with_stepdown and its
three callers: new entry, reversal re-entry, strangle). A fake broker refuses a SELL above a per-symbol lot cap with Zerodha's
own wording ("Insufficient funds. Margin required: ..."); main.run_scan runs for real against it.
python3 tests/test_margin_stepdown.py        — every state file is redirected to a temp dir.
"""
import json
import os
import random
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))
os.environ["TELEGRAM_BOT_TOKEN"] = os.environ["TELEGRAM_CHAT_ID"] = ""     # tests must never post to the live Telegram bot (the local .env holds its token)
os.environ["SIGNAL_FEED"] = "0"                                        # fake trades must never reach the public signal outbox (logs/signal_outbox.jsonl)
os.environ.pop("ALGO_USER_DIR", None)

import paths                                                      # noqa: E402
TMP = Path(tempfile.mkdtemp())
paths.PAUSE_FILE = TMP / ".paused"; paths.GLOBAL_PAUSE_FILE = TMP / "pause_all.flag"
paths.STATE_FILE = TMP / "state.json"; paths.ENTRY_FAILS_FILE = TMP / ".entry_fails"

import config                                                     # noqa: E402
import userprofile                                                # noqa: E402
import entry_guard                                                # noqa: E402
import data.sr_database as _srdb                                  # noqa: E402
_srdb._DB_FILE = TMP / "sr.json"
import main                                                       # noqa: E402
config.MARGIN_TIER_SIZING = False
main._set_size(2)                 # these cases are written at the ₹10 lakh tier: 6/4/2 lots, ₹10,000 a day
import broker.angel as A                                          # noqa: E402
from data import option_chain as ocmod                            # noqa: E402
from signals.combiner import FinalSignal                          # noqa: E402
from fakes_angel import FakeAngel, make_client, sym, opt_price, BY_SYMBOL, EXP1, SPOT, Resp   # noqa: E402

LOT = config.NIFTY_LOT_SIZE
PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  PASS  " if cond else "  FAIL  ") + name + (f"   {extra}" if extra and not cond else ""))


MARGIN_MSG = "Insufficient funds. Margin required: 717681.61. Margin available: 713351.84. Add 4329.77 to place this order."

print("[1] the margin-error detector")
for msg in (MARGIN_MSG, "RMS:Margin Exceeds, Required:1,23,000", "Insufficient margin", "not enough margin for this order"):
    check(f"margin wording recognised: {msg[:40]!r}", main._is_margin_error(msg))
for msg in ("Order rejected: price out of range", "Hedge buy failed", "network error calling placeOrder", "", None, "Invalid token"):
    check(f"NOT a margin error: {msg!r}", not main._is_margin_error(msg))

OWNER_STEP = (config.MARGIN_STEP_LOTS, config.MARGIN_FLOOR_LOTS)
check("the owner's shipped defaults are step 2, floor 2 (6 -> 4 -> 2) and the bot reads them", OWNER_STEP == (2, 2) and (main.MARGIN_STEP_LOTS, main.MARGIN_FLOOR_LOTS) == (2, 2))
main.MARGIN_STEP_LOTS = main.MARGIN_FLOOR_LOTS = 1       # sections [2]-[4] test the PROFILE-instance rule: one lot at a time, down to 1 (section [5]: the owner's)

print("\n[2] _enter_with_stepdown on its own (profile rule: step 1, floor 1)")
posts = []
main._post = lambda t: posts.append(t) or True


def stepper(cap_lots, err=MARGIN_MSG, clean=True):
    tried = []

    def attempt(q):
        tried.append(q // LOT)
        return (True, None, True) if q // LOT <= cap_lots else (False, err, clean)
    return attempt, tried


att, tried = stepper(3)
check("fits at once: one attempt, no message", main._enter_with_stepdown(3 * LOT, att, "X") == (True, 3 * LOT, None) and tried == [3] and not posts)
att, tried = stepper(2); posts.clear()
check("3 refused -> 2 fits: tries [3, 2], enters 2 lots", main._enter_with_stepdown(3 * LOT, att, "X")[:2] == (True, 2 * LOT) and tried == [3, 2], str(tried))
check("it tells you, once: 'entered 2 of 3 lot(s)'", len(posts) == 1 and "2 of 3 lot(s)" in posts[0] and posts[0].count("*") % 2 == 0, str(posts))
att, tried = stepper(1); posts.clear()
check("3 -> 2 -> 1: tries [3, 2, 1], enters 1 lot", main._enter_with_stepdown(3 * LOT, att, "X")[:2] == (True, LOT) and tried == [3, 2, 1], str(tried))
att, tried = stepper(0); posts.clear()
ok, q, err = main._enter_with_stepdown(3 * LOT, att, "X")
check("nothing fits: stops after 1 lot with the broker's own error", not ok and tried == [3, 2, 1] and q == LOT and "Insufficient funds" in err and not posts, str((tried, posts)))
att, tried = stepper(0, err="Order rejected: price out of range")
check("a refusal that is NOT about margin is not retried", main._enter_with_stepdown(3 * LOT, att, "X")[0] is False and tried == [3])
att, tried = stepper(0, clean=False)
check("a refusal that left a position behind is not retried (would stack on the orphan)", main._enter_with_stepdown(3 * LOT, att, "X")[0] is False and tried == [3])
att, tried = stepper(0)
check("1 lot refused: one attempt, as before (nothing to reduce)", main._enter_with_stepdown(LOT, att, "X")[0] is False and tried == [1])

main.ENTRY_MARGIN_RETRIES = 0           # sections [3]-[6] test the step-down on its own; [7] tests the same-size retry
main.HEDGE_ADD_STEP_LOTS = 0            # ...and with the old hedge rule (bought once); [9] tests adding hedge before stepping down
main.ENTRY_MARGIN_RETRY_SEC = 0
print("\n[3] real scans against a fake broker that caps lots")
random.seed(4)
walk, px = [], SPOT - 150
base = datetime(2026, 10, 19, 9, 15)
for i in range(150):
    o = px; px += random.uniform(-14, 15); h = max(o, px) + random.uniform(0, 8); l = min(o, px) - random.uniform(0, 8)
    day, slot = divmod(i, 25)
    walk.append([(base + timedelta(days=day, minutes=15 * slot)).strftime("%Y-%m-%dT%H:%M:%S+0530"), o, h, l, px, 0])

main.send_error_alert = lambda t: alerts.append(t)
main.send_signal = lambda *a, **k: None
main._is_market_open = lambda: True
main._entry_allowed = lambda: True
main._STATE_FILE = TMP / "main_state.json"
# run_scan applies the "from 14:00 entries are half size" rule with the REAL clock, so after 14:00 these
# 3-lot entries became 1 lot and ~26 checks failed. This file tests margin step-down, not late sizing:
# pin that rule's clock to a morning time so the results don't depend on when the test is run.
_real_late_sizing = main._apply_late_entry_sizing
main._apply_late_entry_sizing = lambda final, now=None: _real_late_sizing(final, now=now or datetime(2026, 10, 19, 11, 0))
_real_red_day = main._late_red_day
main._late_red_day = lambda now=None: _real_red_day(now or datetime(2026, 10, 19, 11, 0))
alerts = []


class Broker:
    """A FakeAngel whose SELLs are refused (Zerodha wording) above caps[symbol] lots; fail_sells[symbol] refuses every SELL of it."""
    def __init__(self, caps, fail_sells=(), other_error=None, buy_caps=None, fail_buys=()):
        self.f = FakeAngel(); self.f.spot = walk[-1][4]
        self.caps, self.fail_sells, self.other_error, self.log, self.placed = caps, set(fail_sells), other_error, [], []     # log = every attempt, placed = accepted only
        orig = self.f.request

        def req(method, url, headers=None, timeout=None, data=None):
            if url.endswith("getCandleData"):
                self.f.calls.append((url.replace(A.ROOT_URL, ""), json.loads(data), method, headers or {}))
                return Resp({"status": True, "message": "SUCCESS", "errorcode": "", "data": walk})
            if url.endswith("placeOrder"):
                p = json.loads(data); s, side, n = p["tradingsymbol"], p["transactiontype"], int(p["quantity"])
                self.log.append((s, side, n // LOT))
                if side == "BUY" and s in (buy_caps or {}) and n > buy_caps[s] * LOT:
                    return Resp({"status": False, "message": MARGIN_MSG, "errorcode": "AB4036", "data": None})
                if side == "BUY" and s in fail_buys:
                    return Resp({"status": False, "message": "gateway timeout", "errorcode": "AB1000", "data": None})
                if side == "SELL" and s in self.fail_sells:
                    return Resp({"status": False, "message": "gateway timeout", "errorcode": "AB1000", "data": None})
                if side == "SELL" and s in self.caps and n > self.caps[s] * LOT:
                    return Resp({"status": False, "message": self.other_error or MARGIN_MSG, "errorcode": "AB4036", "data": None})
                self.placed.append((s, side, n // LOT))
            return orig(method, url, headers=headers, timeout=timeout, data=data)
        self.f.request = req
        self.client = make_client(self.f, paper=False)[0]

    def net(self, symbol):                         # lots sold minus bought, accepted orders only
        return sum((n if side == "SELL" else -n) for s, side, n in self.placed if s == symbol)


def run(signal, broker):
    main.combine_signals = lambda **kw: signal
    main._get_kite = lambda: broker.client
    saved = ocmod._fetch_with_retry
    ocmod._fetch_with_retry = lambda: (_ for _ in ()).throw(RuntimeError("NSE blocked"))
    ocmod._kite_instruments_cache.clear(); ocmod._oi_snapshot.clear()
    main.monitor.clear_trade(); main.strangle_legs = None
    posts.clear(); alerts.clear()
    entry_guard.reset()
    main.run_scan()
    ocmod._fetch_with_retry = saved


f0 = FakeAngel(); f0.spot = walk[-1][4]
K = round(f0.spot / 50) * 50 + 100
CE = sym(EXP1, K, "CE"); HCE = sym(EXP1, K + 700, "CE"); PE = sym(EXP1, K - 300, "PE"); HPE = sym(EXP1, K - 1000, "PE")


def directional(lots, hedged):
    kw = dict(hedge_call_symbol=HCE, hedge_call_strike=K + 700, hedge_call_ltp=opt_price(BY_SYMBOL[HCE], f0.spot)) if hedged else {}
    return FinalSignal(action="CALL_SELL", strength="STRONG", score=3, lots=lots, strike=K, symbol=CE, premium=opt_price(BY_SYMBOL[CE], f0.spot),
                       sl_spot_level=f0.spot + 60, expiry=EXP1.strftime("%d-%b-%Y"), spot_price=f0.spot, **kw)


config.ENTRY_FAIL_LIMIT = 2
for hedged in (False, True):
    tag = "hedged" if hedged else "naked"
    b = Broker({CE: 2}); run(directional(3, hedged), b)
    sells = [n for s, side, n in b.log if s == CE and side == "SELL"]
    check(f"[{tag}] 3 lots refused, 2 fit: SELL attempts {sells} -> trade is 2 lots", sells == [3, 2] and main.monitor.trade is not None and main.monitor.trade.lots == 2 * LOT, str(b.log))
    check(f"[{tag}] the trade records its real size, and will not pyramid on top of a margin-limited entry", main.monitor.trade.entry_lots == 2 * LOT and main.monitor.trade.pyramid_disabled)
    check(f"[{tag}] net short is exactly 2 lots; no failed-entry count, no alert; one 'Margin short' note", b.net(CE) == 2 and entry_guard.count() == 0 and not alerts and sum("2 of 3 lot(s)" in m for m in posts) == 1, str((b.log, alerts, posts)))
    if hedged:
        check("[hedged] the hedge is bought ONCE for the 3 lots asked for and kept: one hedge order, 3 lots held", [x for x in b.log if x[0] == HCE] == [(HCE, "BUY", 3)] and main.monitor.trade.hedge_qty == 3 * LOT, str(b.log))
        check("[hedged] the trade carries the hedge", main.monitor.trade.hedge_symbol == HCE)
    b = Broker({CE: 1}); run(directional(3, hedged), b)
    check(f"[{tag}] only 1 lot fits: attempts 3, 2, 1 -> trade is 1 lot", [n for s, side, n in b.log if s == CE and side == "SELL"] == [3, 2, 1] and main.monitor.trade.lots == LOT and b.net(CE) == 1, str(b.log))
    b = Broker({CE: 0}); run(directional(3, hedged), b)
    check(f"[{tag}] nothing fits: stops after the 1-lot try, no trade, nothing left open", main.monitor.trade is None and b.net(CE) == 0 and (not hedged or b.net(HCE) == 0), str(b.log))
    check(f"[{tag}] ...and that is ONE failed entry (not three), one alert", entry_guard.count() == 1 and len(alerts) == 1 and "Insufficient funds" in alerts[0], str((entry_guard.count(), alerts)))
    b = Broker({CE: 5}); run(directional(3, hedged), b)
    check(f"[{tag}] enough margin: one attempt at full size, pyramiding stays as it was", [n for s, side, n in b.log if s == CE and side == "SELL"] == [3] and main.monitor.trade.lots == 3 * LOT and not main.monitor.trade.pyramid_disabled and not posts)
    b = Broker({CE: 0}, other_error="Order rejected: price out of range"); run(directional(3, hedged), b)
    check(f"[{tag}] a non-margin refusal is NOT retried (one attempt)", [n for s, side, n in b.log if s == CE and side == "SELL"] == [3] and main.monitor.trade is None)
    b = Broker({CE: 0}); run(directional(1, hedged), b)
    check(f"[{tag}] a 1-lot signal is attempted once, exactly as before", [n for s, side, n in b.log if s == CE and side == "SELL"] == [1] and entry_guard.count() == 1)

b = Broker({CE: 0}, fail_sells=[HCE]); run(directional(3, True), b)
check("hedged: nothing sells AND the hedge cannot be sold back -> still steps down, then the loud alert",
      [n for s, side, n in b.log if s == CE and side == "SELL"] == [3, 2, 1] and any("UNWIND FAILED" in a for a in alerts) and main.monitor.trade is None and entry_guard.count() == 1, str((b.log, alerts)))

print("\n[4] strangle: both legs, partial fills unwound before the retry")
ce_p, pe_p = opt_price(BY_SYMBOL[CE], f0.spot), opt_price(BY_SYMBOL[PE], f0.spot)
strangle = FinalSignal(action="STRANGLE", strength="MODERATE", score=2, lots=0, strike=K, symbol=CE, premium=ce_p, sl_spot_level=f0.spot + 60,
                       expiry=EXP1.strftime("%d-%b-%Y"), spot_price=f0.spot, call_strike=K, put_strike=K - 300, call_symbol=CE, put_symbol=PE,
                       call_premium=ce_p, put_premium=pe_p, call_sl=f0.spot + 60, put_sl=f0.spot - 60, strangle_lots=3)
main._strangle_entry_allowed = lambda: True
b = Broker({CE: 3, PE: 2}); run(strangle, b)
check("CE fits 3 but PE only 2: attempt 1 puts CE on then PE is refused -> CE is bought back, attempt 2 enters both at 2 lots",
      main.monitor.trade is not None and main.monitor.trade.lots == 2 * LOT and b.net(CE) == 2 and b.net(PE) == 2, str(b.log))
check("strangle: the entered size is recorded, pyramiding off, one note", main.monitor.trade.pyramid_disabled and sum("2 of 3 lot(s)" in m for m in posts) == 1 and entry_guard.count() == 0, str(posts))
b = Broker({CE: 0, PE: 0}); run(strangle, b)
check("strangle, nothing fits: ends flat (no leg left open), one failed entry, one alert", main.monitor.trade is None and b.net(CE) == 0 and b.net(PE) == 0 and entry_guard.count() == 1 and len(alerts) == 1, str((b.log, alerts)))
b = Broker({CE: 5, PE: 5}); run(strangle, b)
check("strangle, enough margin: unchanged — 3 lots, one attempt per leg", main.monitor.trade.lots == 3 * LOT and not main.monitor.trade.pyramid_disabled and len([1 for s, side, n in b.log if side == "SELL"]) == 2)

print("\n[5] the owner's rule: 6 -> 4 -> 2 (step 2, floor 2)")
main.MARGIN_STEP_LOTS, main.MARGIN_FLOOR_LOTS = OWNER_STEP
for cap, want in ((6, [6]), (4, [6, 4]), (3, [6, 4, 2]), (2, [6, 4, 2])):
    att, tried = stepper(cap); posts.clear()
    ok, q, err = main._enter_with_stepdown(6 * LOT, att, "X")
    check(f"6 lots, {cap} fit: tries {want}, enters {want[-1]}", ok and q == want[-1] * LOT and tried == want, str(tried))
for cap in (1, 0):
    att, tried = stepper(cap); posts.clear()
    ok, q, err = main._enter_with_stepdown(6 * LOT, att, "X")
    check(f"6 lots, only {cap} fits: tries 6, 4, 2 and then STOPS — no 1-lot try, no trade", not ok and tried == [6, 4, 2] and "Insufficient funds" in err and not posts, str(tried))
att, tried = stepper(0)
check("a 2-lot (or 1-lot) signal is attempted once — nothing below the floor", main._enter_with_stepdown(2 * LOT, att, "X")[0] is False and tried == [2])
att, tried = stepper(0)
check("a 1-lot signal (protected mode) is attempted once", main._enter_with_stepdown(LOT, att, "X")[0] is False and tried == [1])
att, tried = stepper(2)
check("a 3-lot signal (e.g. a late entry) tries 3 then 2, never 1", main._enter_with_stepdown(3 * LOT, att, "X")[:2] == (True, 2 * LOT) and tried == [3, 2], str(tried))
att, tried = stepper(0)
check("5 lots: 5 -> 3 -> 2", main._enter_with_stepdown(5 * LOT, att, "X")[0] is False and tried == [5, 3, 2], str(tried))
att, tried = stepper(0, err="Order rejected: price out of range")
check("a non-margin refusal is still not retried", main._enter_with_stepdown(6 * LOT, att, "X")[0] is False and tried == [6])
att, tried = stepper(0, clean=False)
check("a refusal that left something open is still not retried", main._enter_with_stepdown(6 * LOT, att, "X")[0] is False and tried == [6])

config.ENTRY_FAIL_LIMIT = 2
for hedged in (False, True):
    tag = "hedged" if hedged else "naked"
    b = Broker({CE: 4}); run(directional(6, hedged), b)
    check(f"[{tag}] 6 refused, 4 fit: SELL attempts [6, 4] -> a 4-lot trade, no pyramiding, one note",
          [n for s, side, n in b.log if s == CE and side == "SELL"] == [6, 4] and main.monitor.trade.lots == 4 * LOT and main.monitor.trade.pyramid_disabled
          and b.net(CE) == 4 and entry_guard.count() == 0 and sum("4 of 6 lot(s)" in m for m in posts) == 1
          and (not hedged or ([x for x in b.log if x[0] == HCE] == [(HCE, "BUY", 6)] and main.monitor.trade.hedge_qty == 6 * LOT and any("Hedge held: *6 lot(s)*" in m for m in posts))), str((b.log, posts)))
    b = Broker({CE: 2}); run(directional(6, hedged), b)
    check(f"[{tag}] only 2 fit: attempts 6, 4, 2 -> a 2-lot trade, flat hedge book", [n for s, side, n in b.log if s == CE and side == "SELL"] == [6, 4, 2]
          and main.monitor.trade.lots == 2 * LOT and b.net(CE) == 2 and (not hedged or ([x for x in b.log if x[0] == HCE] == [(HCE, "BUY", 6)] and main.monitor.trade.hedge_qty == 6 * LOT)), str(b.log))
    b = Broker({CE: 1}); run(directional(6, hedged), b)
    check(f"[{tag}] only 1 fits: attempts 6, 4, 2 then NO trade (floor is 2), nothing open, ONE failed entry, one alert",
          [n for s, side, n in b.log if s == CE and side == "SELL"] == [6, 4, 2] and main.monitor.trade is None and b.net(CE) == 0 and (not hedged or b.net(HCE) == 0)
          and entry_guard.count() == 1 and len(alerts) == 1, str((b.log, alerts)))
    b = Broker({CE: 9}); run(directional(6, hedged), b)
    check(f"[{tag}] enough margin: one attempt at 6 lots, pyramiding unchanged", [n for s, side, n in b.log if s == CE and side == "SELL"] == [6] and main.monitor.trade.lots == 6 * LOT and not main.monitor.trade.pyramid_disabled and not posts)
strangle4 = FinalSignal(**{**strangle.__dict__, "strangle_lots": 4})
b = Broker({CE: 4, PE: 2}); run(strangle4, b)
check("strangle 4 lots/leg: CE fits 4 but PE only 2 -> CE unwound, retried at 2 lots on both legs", main.monitor.trade is not None and main.monitor.trade.lots == 2 * LOT and b.net(CE) == 2 and b.net(PE) == 2, str(b.log))
b = Broker({CE: 0, PE: 0}); run(strangle4, b)
check("strangle, nothing fits: 4 then 2, ends flat, one failed entry", main.monitor.trade is None and b.net(CE) == 0 and b.net(PE) == 0 and entry_guard.count() == 1
      and sorted({n for s, side, n in b.log if side == "SELL"}) == [2, 4], str(b.log))

print("\n[6] hedge bought once: the hedge purchase itself, and strangles")
b = Broker({CE: 9}, buy_caps={HCE: 4}); run(directional(6, True), b)
check("hedge refused at 6 -> bought at 4, and 4 are sold", [x for x in b.log] == [(HCE, "BUY", 6), (HCE, "BUY", 4), (CE, "SELL", 4)] and main.monitor.trade.lots == 4 * LOT and main.monitor.trade.hedge_qty == 4 * LOT and main.monitor.trade.pyramid_disabled, str(b.log))
b = Broker({CE: 9}, buy_caps={HCE: 0}); run(directional(6, True), b)
check("hedge cannot be bought at all -> nothing is sold, one failed entry", not [x for x in b.log if x[1] == "SELL"] and main.monitor.trade is None and entry_guard.count() == 1, str(b.log))
b = Broker({CE: 0}); run(directional(6, True), b)
check("nothing sells: exactly one hedge buy of 6 and one sale of 6", [x for x in b.log if x[0] == HCE] == [(HCE, "BUY", 6), (HCE, "SELL", 6)] and b.net(HCE) == 0, str(b.log))
hstrangle = FinalSignal(**{**strangle4.__dict__, "hedge_call_symbol": HCE, "hedge_call_strike": K + 700, "hedge_call_ltp": opt_price(BY_SYMBOL[HCE], f0.spot),
                           "hedge_put_symbol": HPE, "hedge_put_strike": K - 1000, "hedge_put_ltp": opt_price(BY_SYMBOL[HPE], f0.spot)})
hlog = lambda b: [x for x in b.log if x[0] in (HCE, HPE)]
b = Broker({CE: 4, PE: 2}); run(hstrangle, b)
check("strangle: both hedges bought once at 4 and kept while the legs step down to 2", hlog(b) == [(HCE, "BUY", 4), (HPE, "BUY", 4)] and main.monitor.trade.lots == 2 * LOT
      and main.strangle_legs.hedge_ce_qty == 4 * LOT and main.strangle_legs.hedge_pe_qty == 4 * LOT and b.net(CE) == 2 and b.net(PE) == 2, str(b.log))
b = Broker({CE: 0, PE: 0}); run(hstrangle, b)
check("strangle, nothing sells: both hedges sold back, flat", b.net(HCE) == 0 and b.net(HPE) == 0 and b.net(CE) == 0 and main.monitor.trade is None and entry_guard.count() == 1, str(b.log))
b = Broker({PE: 0}, fail_buys=[CE]); run(hstrangle, b)
check("strangle: a sold leg that cannot be bought back -> hedges KEPT to cover it, no retry, loud alert", b.net(HCE) == -4 and b.net(HPE) == -4 and [x for x in b.log if x[:2] == (CE, "SELL")] == [(CE, "SELL", 4)]
      and any("hedges KEPT" in a for a in alerts) and main.monitor.trade is None, str((b.log, alerts)))
b = Broker({CE: 9, PE: 9}, buy_caps={HPE: 2}); run(hstrangle, b)
check("strangle: second hedge refused at 4 -> first released, both bought at 2", main.monitor.trade.lots == 2 * LOT and b.net(HCE) == -2 and b.net(HPE) == -2, str(b.log))

print("\n[7] a hedge that registers late: the SELL is retried at the SAME size before stepping down")
main.HEDGE_ADD_STEP_LOTS = config.HEDGE_ADD_STEP_LOTS
check("shipped default (10 Dec): NO same-size retries", config.ENTRY_MARGIN_RETRIES == 0)
main.ENTRY_MARGIN_RETRIES = config.ENTRY_MARGIN_RETRIES
naps_ = []
_s = main.time.sleep
main.time.sleep = lambda s: naps_.append(s)
b = Broker({CE: 2}); run(directional(3, True), b)
main.time.sleep = _s
check("a margin refusal adds hedge at once: SELL 3 x, +hedge, SELL 3 x, ... no 2 s waits",
      [(side, n) for s_, side, n in b.log][:4] == [("BUY", 3), ("SELL", 3), ("BUY", 2), ("SELL", 3)] and config.ENTRY_MARGIN_RETRY_SEC not in naps_, str((b.log, naps_)))
main.HEDGE_ADD_STEP_LOTS = 0
main.ENTRY_MARGIN_RETRIES = 2                          # the mechanism itself, still available by setting
naps = []
_sleep = main.time.sleep
main.time.sleep = lambda s: naps.append(s)


class LateBroker(Broker):
    """Refuses the first `late` SELLs for margin whatever their size — the hedge bought a moment ago is not counted yet."""
    def __init__(self, late, caps=None):
        super().__init__(caps or {})
        inner, left = self.f.request, [late]

        def req(method, url, headers=None, timeout=None, data=None):
            if url.endswith("placeOrder"):
                p = json.loads(data)
                if p["transactiontype"] == "SELL" and p["tradingsymbol"] == CE and left[0] > 0:
                    left[0] -= 1
                    self.log.append((CE, "SELL", int(p["quantity"]) // LOT))
                    return Resp({"status": False, "message": MARGIN_MSG, "errorcode": "AB4036", "data": None})
            return inner(method, url, headers=headers, timeout=timeout, data=data)
        self.f.request = req
        self.client = make_client(self.f, paper=False)[0]


ce_sells = lambda b: [n for s, side, n in b.log if s == CE and side == "SELL"]
for late in (1, 2):
    b = LateBroker(late); run(directional(3, True), b)
    check(f"hedge counted after {late} refusal(s): sells {ce_sells(b)} -> the full 3 lots, pyramiding unchanged",
          ce_sells(b) == [3] * (late + 1) and main.monitor.trade.lots == 3 * LOT and not main.monitor.trade.pyramid_disabled and not posts, str((b.log, posts)))
b = Broker({CE: 2}); run(directional(3, True), b)
check("a real shortage: two same-size retries, then the usual step-down", ce_sells(b) == [3, 3, 3, 2] and main.monitor.trade.lots == 2 * LOT, str(b.log))
b = Broker({CE: 0}); run(directional(3, True), b)
check("the retries are spent once per entry, not at every size", ce_sells(b) == [3, 3, 3, 2] and main.monitor.trade is None, str(ce_sells(b)))
check("...and the hedge is bought once and sold back", [x[1:] for x in b.log if x[0] == HCE] == [("BUY", 3), ("SELL", 3)], str(b.log))
b = Broker({CE: 2}); run(directional(3, False), b)
check("a naked sell has no hedge to wait for: no same-size retry", ce_sells(b) == [3, 2], str(b.log))
b = Broker({CE: 0}, other_error="Order rejected: price out of range"); run(directional(3, True), b)
check("a refusal that is not about margin is still not retried", ce_sells(b) == [3], str(b.log))
main.time.sleep = _sleep
main.ENTRY_MARGIN_RETRIES = 0

print("\n[8] a day already in loss: a new trade must fit the room left under the daily limit")
main.MARGIN_STEP_LOTS, main.MARGIN_FLOOR_LOTS = OWNER_STEP
today = datetime.now().date()


def day(realised):
    main._day_realised_pnl, main._day_profit_locked, main._day_pnl_reset_date, main._day_loss_alerted = realised, False, today, False
    main._room_skip_alerted.clear()


per_lot = 60 * config.PROTECTED_DELTA_EST * LOT            # the test signal's stop is 60 points away
sold = lambda b: [n for s, side, n in b.log if s == CE and side == "SELL"]
day(0.0); b = Broker({CE: 99}); run(directional(6, True), b)
check("flat day: size untouched", sold(b) == [6] and not main.monitor.trade.pyramid_disabled, str(b.log))
day(1500.0); b = Broker({CE: 99}); run(directional(6, True), b)
check("green day: size untouched", sold(b) == [6], str(b.log))
room_for_2 = -(config.DAILY_MAX_LOSS - 2.5 * per_lot)
day(room_for_2); b = Broker({CE: 99}); run(directional(6, True), b)
check("loss day with room for 2 lots: buys 2 hedge, sells 2, no pyramiding", sold(b) == [2] and [x[1:] for x in b.log if x[0] == HCE] == [("BUY", 2)]
      and main.monitor.trade.lots == 2 * LOT and main.monitor.trade.pyramid_disabled, str(b.log))
day(-100.0); b = Broker({CE: 99}); run(directional(1, True), b)
check("a size that already fits is left alone", sold(b) == [1] and not main.monitor.trade.pyramid_disabled, str(b.log))
day(-9614.0); b = Broker({CE: 99}); run(directional(6, True), b)
check("3 Dec case (₹386 of room): NO order at all, no failed-entry count", b.log == [] and main.monitor.trade is None and entry_guard.count() == 0 and not alerts, str((b.log, alerts)))
check("…and you are told once, in valid markdown", len([p for p in posts if "Trade skipped" in p]) == 1 and "₹386 left" in [p for p in posts if "Trade skipped" in p][0]
      and all(p.count("*") % 2 == 0 and p.count("_") % 2 == 0 for p in posts), str(posts))
posts.clear(); main.combine_signals = lambda **kw: directional(6, True); main._get_kite = lambda: b.client
saved = ocmod._fetch_with_retry; ocmod._fetch_with_retry = lambda: (_ for _ in ()).throw(RuntimeError("NSE blocked"))
main.run_scan(); ocmod._fetch_with_retry = saved
check("the next scan with the same signal does not repeat the message", not [p for p in posts if "Trade skipped" in p] and b.log == [], str(posts))


def sized(sig, realised):
    day(realised); posts.clear()
    out, pyr = main._apply_loss_room_sizing(sig, f0.spot, False)
    return out, pyr


s_ = FinalSignal(**{**strangle.__dict__, "strangle_lots": 4, "call_sl": f0.spot + 60, "put_sl": f0.spot - 120})
out, pyr = sized(s_, -(config.DAILY_MAX_LOSS - 2.1 * (120 * config.PROTECTED_DELTA_EST * LOT)))
check("strangle: the wider stop decides (2 lots a side)", out.strangle_lots == 2 and out.action == "STRANGLE" and pyr, str((out.strangle_lots, pyr)))
p_ = FinalSignal(action="PUT_SELL", strength="STRONG", score=3, lots=6, strike=K, symbol=PE, premium=100.0, sl_spot_level=f0.spot - 150,
                 expiry=EXP1.strftime("%d-%b-%Y"), spot_price=f0.spot)
out, _p = sized(p_, -4901.0)
check("put sell, 30 Nov-like: ₹5,099 of room and a 150-point stop -> skipped (1 lot risks ₹5,850)", out.action == "NO_SIGNAL" and out.lots == 0, str((out.action, out.lots)))
main.LOSS_ROOM_SIZING = False
out, pyr = sized(directional(6, True), -9614.0)
check("switched off: untouched", out.lots == 6 and out.action == "CALL_SELL" and not pyr)
main.LOSS_ROOM_SIZING = True
day(0.0)

print("\n[9] more hedge before less size: hedge 6 -> 8 -> 10 -> 12, then 4 sold with 8 kept")
main.HEDGE_ADD_STEP_LOTS = config.HEDGE_ADD_STEP_LOTS
main.MARGIN_STEP_LOTS, main.MARGIN_FLOOR_LOTS = OWNER_STEP
check("owner settings: add 2 hedge lots at a time, up to 2x the sold lots; profiles add 1", (config.HEDGE_ADD_STEP_LOTS, config.HEDGE_MAX_MULTIPLE) == (2, 2)
      and userprofile.build(userprofile.parse('[broker]\nname = "zerodha"\n[capital]\ntotal = 1300000\n'), {"MAX_START_LOTS": 3}).config_values["HEDGE_ADD_STEP_LOTS"] == 1)


class MarginBroker(Broker):
    """Refuses a SELL of the main strike unless fits(sold_lots_after, hedge_lots_held) — more hedge lowers the margin."""
    def __init__(self, fits, refuse_hedge_buys_after=None, fail_sells=()):
        super().__init__({}, fail_sells=fail_sells)
        inner, buys = self.f.request, [0]

        def req(method, url, headers=None, timeout=None, data=None):
            if url.endswith("placeOrder"):
                p_ = json.loads(data); s_, side, n = p_["tradingsymbol"], p_["transactiontype"], int(p_["quantity"]) // LOT
                if side == "BUY" and s_ == HCE:
                    buys[0] += 1
                    if refuse_hedge_buys_after is not None and buys[0] > refuse_hedge_buys_after:
                        self.log.append((s_, side, n))
                        return Resp({"status": False, "message": MARGIN_MSG, "errorcode": "AB4036", "data": None})
                if side == "SELL" and s_ == CE and not fits(self.net(CE) + n, -self.net(HCE)):
                    self.log.append((s_, side, n))
                    return Resp({"status": False, "message": MARGIN_MSG, "errorcode": "AB4036", "data": None})
            return inner(method, url, headers=headers, timeout=timeout, data=data)
        self.f.request = req
        self.client = make_client(self.f, paper=False)[0]


flow = lambda b: [(("H" if x[0] == HCE else "S"), x[1], x[2]) for x in b.log if x[0] in (CE, HCE)]
b = MarginBroker(lambda sold, hedge: hedge >= 10); run(directional(6, True), b)
check("6 fit once the hedge is 10: BUY 6, SELL 6 x, +2, SELL 6 x, +2, SELL 6 ok", flow(b) == [("H", "BUY", 6), ("S", "SELL", 6), ("H", "BUY", 2), ("S", "SELL", 6), ("H", "BUY", 2), ("S", "SELL", 6)], str(flow(b)))
check("...a 6-lot trade holding 10 hedge lots, pyramiding still allowed, one message", main.monitor.trade.lots == 6 * LOT and main.monitor.trade.hedge_qty == 10 * LOT
      and not main.monitor.trade.pyramid_disabled and sum("More hedge" in m for m in posts) == 1 and all(m.count("*") % 2 == 0 for m in posts), str((posts, main.monitor.trade)))
b = MarginBroker(lambda sold, hedge: sold <= 4 and hedge >= 8); run(directional(6, True), b)
check("6 never fits: hedge up to 12, then 4 sold and 4 hedge lots sold back (keep 8)",
      flow(b) == [("H", "BUY", 6), ("S", "SELL", 6), ("H", "BUY", 2), ("S", "SELL", 6), ("H", "BUY", 2), ("S", "SELL", 6), ("H", "BUY", 2), ("S", "SELL", 6), ("S", "SELL", 4), ("H", "SELL", 4)], str(flow(b)))
check("...trade 4 lots, hedge 8, no pyramiding, 'margin short' note says 8", main.monitor.trade.lots == 4 * LOT and main.monitor.trade.hedge_qty == 8 * LOT and main.monitor.trade.pyramid_disabled
      and b.net(HCE) == -8 and any("4 of 6" in m and "8 lot" in m and "Sold back 4" in m for m in posts), str((posts, b.log)))
b = MarginBroker(lambda sold, hedge: True); run(directional(4, True), b)
check("moderate 4 that fits with 4 hedge: just BUY 4, SELL 4, nothing else", flow(b) == [("H", "BUY", 4), ("S", "SELL", 4)] and main.monitor.trade.hedge_qty == 4 * LOT and not posts, str(flow(b)))
b = MarginBroker(lambda sold, hedge: hedge >= 8); run(directional(4, True), b)
check("moderate 4 that needs 8 hedge: 4 -> 6 -> 8, then 4 sold", flow(b) == [("H", "BUY", 4), ("S", "SELL", 4), ("H", "BUY", 2), ("S", "SELL", 4), ("H", "BUY", 2), ("S", "SELL", 4)]
      and main.monitor.trade.lots == 4 * LOT and main.monitor.trade.hedge_qty == 8 * LOT, str(flow(b)))
b = MarginBroker(lambda sold, hedge: False); run(directional(6, True), b)
check("nothing fits: hedge to 12, sells tried 6, 4, 2, then ALL 12 hedge lots sold back, no trade, one failed entry",
      [x for x in flow(b) if x[0] == "S"] == [("S", "SELL", 6)] * 4 + [("S", "SELL", 4), ("S", "SELL", 2)] and b.net(HCE) == 0 and flow(b)[-1] == ("H", "SELL", 12)
      and main.monitor.trade is None and entry_guard.count() == 1, str(flow(b)))
b = MarginBroker(lambda sold, hedge: sold <= 4, refuse_hedge_buys_after=1); run(directional(6, True), b)
check("more hedge refused: steps the size down at once, nothing extra to sell back", flow(b) == [("H", "BUY", 6), ("S", "SELL", 6), ("H", "BUY", 2), ("S", "SELL", 4)]
      and main.monitor.trade.lots == 4 * LOT and main.monitor.trade.hedge_qty == 6 * LOT, str(flow(b)))
b = MarginBroker(lambda sold, hedge: sold <= 2, refuse_hedge_buys_after=1); run(directional(6, True), b)
check("...and does not ask for more hedge again at the smaller sizes; 2 sold, hedge trimmed 6 -> 4",
      flow(b) == [("H", "BUY", 6), ("S", "SELL", 6), ("H", "BUY", 2), ("S", "SELL", 4), ("S", "SELL", 2), ("H", "SELL", 2)] and main.monitor.trade.hedge_qty == 4 * LOT, str(flow(b)))
b = MarginBroker(lambda sold, hedge: sold <= 4 and hedge >= 8, fail_sells=[HCE]); run(directional(6, True), b)
check("surplus hedge cannot be sold back: kept (sold at the close) and you are told", main.monitor.trade.lots == 4 * LOT and main.monitor.trade.hedge_qty == 12 * LOT
      and any("could not be sold back" in m for m in posts), str((posts, flow(b))))
b = MarginBroker(lambda sold, hedge: False); run(directional(6, False), b)
check("no hedge found (naked): plain step-down as before, nothing bought", [x for x in flow(b)] == [("S", "SELL", 6), ("S", "SELL", 4), ("S", "SELL", 2)], str(flow(b)))

print("\n[10] strangles: the same rule, both hedges together (4 per leg: hedges 4 -> 6 -> 8, then 2 per leg with 4 kept)")


class StrangleMarginBroker(Broker):
    """Refuses a SELL of either leg unless fits(leg_lots_after, hedge_lots_held_each_side)."""
    def __init__(self, fits, refuse_second_hedge_after=None):
        super().__init__({})
        inner, buys = self.f.request, [0]

        def req(method, url, headers=None, timeout=None, data=None):
            if url.endswith("placeOrder"):
                p_ = json.loads(data); s_, side, n = p_["tradingsymbol"], p_["transactiontype"], int(p_["quantity"]) // LOT
                if side == "BUY" and s_ == HPE:
                    buys[0] += 1
                    if refuse_second_hedge_after is not None and buys[0] > refuse_second_hedge_after:
                        self.log.append((s_, side, n))
                        return Resp({"status": False, "message": MARGIN_MSG, "errorcode": "AB4036", "data": None})
                if side == "SELL" and s_ in (CE, PE) and not fits(self.net(s_) + n, min(-self.net(HCE), -self.net(HPE))):
                    self.log.append((s_, side, n))
                    return Resp({"status": False, "message": MARGIN_MSG, "errorcode": "AB4036", "data": None})
            return inner(method, url, headers=headers, timeout=timeout, data=data)
        self.f.request = req
        self.client = make_client(self.f, paper=False)[0]


hbuys = lambda b, sym: [x[2] for x in b.log if x[0] == sym and x[1] == "BUY"]
b = StrangleMarginBroker(lambda sold, hedge: True); run(hstrangle, b)
check("fits at once: each hedge bought once at 4, both legs sold at 4, nothing else", hbuys(b, HCE) == [4] and hbuys(b, HPE) == [4]
      and main.monitor.trade.lots == 4 * LOT and (main.strangle_legs.hedge_ce_qty, main.strangle_legs.hedge_pe_qty) == (4 * LOT, 4 * LOT) and not posts, str(b.log))
b = StrangleMarginBroker(lambda sold, hedge: hedge >= 8); run(hstrangle, b)
check("fits once both hedges are 8: 4 -> 6 -> 8, then 4 per leg sold", hbuys(b, HCE) == [4, 2, 2] and hbuys(b, HPE) == [4, 2, 2]
      and main.monitor.trade.lots == 4 * LOT and b.net(CE) == 4 and b.net(PE) == 4, str(b.log))
check("...the trade records 8 of each hedge, pyramiding allowed, one 'more hedge' message", (main.strangle_legs.hedge_ce_qty, main.strangle_legs.hedge_pe_qty) == (8 * LOT, 8 * LOT)
      and not main.monitor.trade.pyramid_disabled and sum("More hedge" in m for m in posts) == 1 and all(m.count("*") % 2 == 0 for m in posts), str(posts))
b = StrangleMarginBroker(lambda sold, hedge: sold <= 2 and hedge >= 4); run(hstrangle, b)
check("4 never fits: hedges to 8, then 2 per leg sold and each hedge trimmed back to 4", main.monitor.trade.lots == 2 * LOT and b.net(CE) == 2 and b.net(PE) == 2
      and b.net(HCE) == -4 and b.net(HPE) == -4 and (main.strangle_legs.hedge_ce_qty, main.strangle_legs.hedge_pe_qty) == (4 * LOT, 4 * LOT), str(b.log))
check("...no pyramiding, and the note says 2 of 4 per leg", main.monitor.trade.pyramid_disabled and any("2 of 4" in m and "per leg" in m for m in posts), str(posts))
b = StrangleMarginBroker(lambda sold, hedge: False); run(hstrangle, b)
check("nothing fits: both hedges (8 each) sold back, both legs flat, no trade, one failed entry", b.net(HCE) == 0 and b.net(HPE) == 0 and b.net(CE) == 0 and b.net(PE) == 0
      and hbuys(b, HCE) == [4, 2, 2] and main.monitor.trade is None and entry_guard.count() == 1, str(b.log))
b = StrangleMarginBroker(lambda sold, hedge: sold <= 2, refuse_second_hedge_after=1); run(hstrangle, b)
check("put hedge refused when adding: the extra call hedge is sold back, hedges stay even (4 each), size steps down", main.monitor.trade.lots == 2 * LOT
      and b.net(HCE) == -4 and b.net(HPE) == -4 and hbuys(b, HCE) == [4, 2], str(b.log))
strangle6 = FinalSignal(**{**hstrangle.__dict__, "strangle_lots": 6})
b = StrangleMarginBroker(lambda sold, hedge: sold <= 2, refuse_second_hedge_after=1); run(strangle6, b)
check("...and it does not ask for more hedge again at the smaller sizes (6 -> 4 -> 2 per leg, hedges trimmed 6 -> 4)", main.monitor.trade.lots == 2 * LOT
      and hbuys(b, HCE) == [6, 2] and b.net(HCE) == -4 and b.net(HPE) == -4, str(b.log))

print("\n[11] profit is booked at the real fill prices, not the prices the bot saw (10 Dec 2026)")
import csv
from types import SimpleNamespace as NS
from execution import order_manager as OM
main.JOURNAL_PATH = TMP / "journal_fills.csv"
main.send_trade_journal_entry = lambda *a, **k: True
main.HEDGE_COVER_WAIT_SEC = 1
journal = lambda: list(csv.DictReader(open(main.JOURNAL_PATH)))


def with_fills(broker, price_of):
    """The broker's order book: every accepted order filled in full at price_of(symbol, side)."""
    OM._PLACED.clear(); main._accounted.clear()          # each fake broker restarts its order numbers; Zerodha never repeats one
    start = 0

    def orders():
        return [{"order_id": oid, "tradingsymbol": sy, "status": "COMPLETE", "filled_quantity": n * LOT, "average_price": price_of(sy, side)}
                for (oid, sy, side), (_, _, n) in zip(OM._PLACED[start:], broker.placed)]
    broker.client.orders = orders
    return broker


sig = FinalSignal(action="CALL_SELL", strength="MODERATE", score=2, lots=4, strike=K, symbol=CE, premium=120.60, sl_spot_level=f0.spot + 60,
                  expiry=EXP1.strftime("%d-%b-%Y"), spot_price=f0.spot, hedge_call_symbol=HCE, hedge_call_strike=K + 700, hedge_call_ltp=5.60)
FILL = {(CE, "SELL"): 118.70, (HCE, "BUY"): 5.65, (CE, "BUY"): 114.525, (HCE, "SELL"): 5.50}
chain = NS(call_data={K: NS(ltp=114.60), K + 700: NS(ltp=5.55)}, put_data={}, weekly_expiry_date=EXP1.strftime("%d-%b-%Y"))
main._day_realised_pnl, main._day_profit_locked = 0.0, False
main._day_pnl_reset_date = datetime.now().date()
b = with_fills(Broker({}), lambda sy, side: FILL[(sy, side)])
run(sig, b)
t = main.monitor.trade
check("entry premium and hedge price are the fills (118.70 and 5.65), not the signal's 120.60 and 5.60", abs(t.entry_premium - 118.70) < 1e-6 and abs(t.hedge_entry_premium - 5.65) < 1e-6, str((t.entry_premium, t.hedge_entry_premium)))
main._get_kite = lambda: b.client
main._close_directional_slice(t, b.client, f0.spot, chain, t.lots, "EOD_FLATTEN", "x")
row = journal()[-1]
want_main, want_hedge = (118.70 - 114.525) * 4 * LOT, (5.50 - 5.65) * 4 * LOT
check("exit and hedge exit are the fills too", row["exit_premium"] in ("114.52", "114.53") and row["hedge_exit_premium"] == "5.50", str(row))
check("journal P&L = what Zerodha shows", abs(float(row["main_pnl"]) - want_main) <= 1 and abs(float(row["hedge_pnl"]) - want_hedge) <= 1 and abs(float(row["net_pnl"]) - (want_main + want_hedge)) <= 1, str(row))
check("the day's total (what arms the protection and the loss limit) uses it", abs(main._day_realised_pnl - (want_main + want_hedge)) < 0.01, str(main._day_realised_pnl))
check("...which is less than the signal prices would have booked", main._day_realised_pnl < (120.60 - 114.60) * 4 * LOT + (5.55 - 5.60) * 4 * LOT)

main._day_realised_pnl = 0.0
b = Broker({})
b.client.orders = lambda: (_ for _ in ()).throw(RuntimeError("order book unavailable"))
run(sig, b)
check("fills unreadable: the trade is still recorded, at the signal's prices", main.monitor.trade is not None and abs(main.monitor.trade.entry_premium - 120.60) < 1e-6 and abs(main.monitor.trade.hedge_entry_premium - 5.60) < 1e-6)

main.HEDGE_ADD_STEP_LOTS = config.HEDGE_ADD_STEP_LOTS
sig6 = FinalSignal(**{**sig.__dict__, "lots": 6})
FILL2 = {(CE, "SELL"): 118.70, (HCE, "BUY"): 6.00, (CE, "BUY"): 100.0, (HCE, "SELL"): 5.00}
main._day_realised_pnl = 0.0
b = with_fills(MarginBroker(lambda sold, hedge: sold <= 4 and hedge >= 8), lambda sy, side: FILL2[(sy, side)])
run(sig6, b)
t = main.monitor.trade
trim = 4 * LOT * (5.00 - 6.00)
check("surplus hedge sold back at a loss during the entry is remembered", abs(t.entry_hedge_pnl - trim) < 0.01 and t.hedge_qty == 8 * LOT, str((t.entry_hedge_pnl, t.hedge_qty)))
main._get_kite = lambda: b.client
main._close_directional_slice(t, b.client, f0.spot, chain, t.lots, "EOD_FLATTEN", "x")
row = journal()[-1]
want = (118.70 - 100.0) * 4 * LOT + (5.00 - 6.00) * 8 * LOT + trim
check("...and booked once with the first exit: net equals every fill added up", abs(float(row["net_pnl"]) - want) <= 1 and abs(main._day_realised_pnl - want) < 0.01 and t.entry_hedge_pnl == 0, str((row["net_pnl"], want)))

main._day_realised_pnl = 0.0
b = with_fills(MarginBroker(lambda sold, hedge: False), lambda sy, side: {(HCE, "BUY"): 6.00, (HCE, "SELL"): 5.00}[(sy, side)])
run(sig6, b)
check("entry that never happens: the hedge bought and sold back is still booked in the day", main.monitor.trade is None and abs(main._day_realised_pnl - 12 * LOT * -1.0) < 0.01, str(main._day_realised_pnl))
main.HEDGE_ADD_STEP_LOTS = 0

main._day_realised_pnl = 0.0
hs = FinalSignal(**{**hstrangle.__dict__, "call_premium": 120.0, "put_premium": 65.0, "hedge_call_ltp": 5.0, "hedge_put_ltp": 5.0})
b = with_fills(Broker({}), lambda sy, side: {(CE, "SELL"): 118.0, (PE, "SELL"): 63.5, (HCE, "BUY"): 5.4, (HPE, "BUY"): 5.6}[(sy, side)])
run(hs, b)
t, legs = main.monitor.trade, main.strangle_legs
check("strangle: both legs and both hedges at their fills", t is not None and abs(t.entry_premium - 181.5) < 1e-6 and (legs.ce_entry_premium, legs.pe_entry_premium) == (118.0, 63.5)
      and abs(legs.hedge_ce_entry_premium - 5.4) < 1e-6 and abs(legs.hedge_pe_entry_premium - 5.6) < 1e-6, str((t, legs)))
main._day_realised_pnl = 0.0
b = with_fills(Broker({}), lambda sy, side: FILL[(sy, side)])
run(sig, b)
t = main.monitor.trade
main._get_kite = lambda: b.client
posted, real_exit = [], main._feed.trade_exit
main._feed.trade_exit = lambda trade, exit_price, pnl, reason, spot: posted.append((exit_price, pnl))
main._handle_management_decision(main.ManagementDecision(action=main.PROFIT_BOOK, lots=2, reason="step", score=0), t, f0.spot, None, None, None, chain, None)
main._feed.trade_exit = real_exit
booked = (118.70 - 114.525) * 2 * LOT
check("partial booking: P&L at the fill; the public figure keeps the value of the hedge that is kept", abs(main._day_realised_pnl - booked) < 0.01
      and abs(posted[0][0] - 114.525) < 1e-6 and abs(posted[0][1] - (booked + (5.55 - 5.65) * 2 * LOT)) < 0.01, str((main._day_realised_pnl, posted)))
main.HEDGE_COVER_WAIT_SEC = config.HEDGE_COVER_WAIT_SEC

print("\n[12] protection never cuts below 2 lots for the owner (sizes are 2/4/6); 1 for profile instances")
main._day_profit_locked, main._day_realised_pnl = True, 5317.0
check("10 Dec 12:45: 6 asked, Rs 5,317 booked, stop 150.6 pts -> 2 lots (was 1)", config.PROTECTED_MIN_LOTS == 2 and main._protected_lots(6, 150.6) == 2, str(main._protected_lots(6, 150.6)))
check("a bigger cushion still allows more (up to 4)", main._protected_lots(6, 20.0) == 4 and main._protected_lots(4, 20.0) == 4)
check("a 1-lot signal is not raised", main._protected_lots(1, 150.6) == 1)
main.PROTECTED_MIN_LOTS = 1
check("profile rule: down to 1", main._protected_lots(6, 150.6) == 1
      and userprofile.build(userprofile.parse('[broker]\nname = "zerodha"\n[capital]\ntotal = 1300000\n'), {"MAX_START_LOTS": 3}).config_values["PROTECTED_MIN_LOTS"] == 1)
main.PROTECTED_MIN_LOTS = config.PROTECTED_MIN_LOTS
main._day_profit_locked, main._day_realised_pnl = False, 0.0
check("normal mode untouched", main._protected_lots(6, 150.6) == 6)

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
