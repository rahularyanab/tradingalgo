"""
Offline tests for the public plans' own daily stop (config.PLAN_DAILY_STOP; publish/signal_feed.py decides it, X, the
Telegram channel, the day card and the executor instructions apply it). Nothing is sent anywhere: X and Telegram are
faked, the clock is simulated, every file lives in a temp dir.

The main scenario is Rahul's real 11 Dec 2026: a strangle at 2 lots a side stopped out (CE +₹2,738, PE −₹4,713), then a
STRONG call sell the bot held with 1 lot while the 3/2/1 plan showed 3, which lost ₹14,490 for the plan.
Run from the repo root:   python3 tests/test_plan_stop.py          (add -v to print every post)
"""
import json, os, sys, tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.getcwd())
os.environ["TELEGRAM_BOT_TOKEN"] = os.environ["TELEGRAM_CHAT_ID"] = ""
import config, main
from publish import signal_feed as feed, x_poster as X, telegram_live as T, day_card as DC, executor_feed as EX
from signals.trade_monitor import TradeState

VERBOSE = "-v" in sys.argv
TMP = Path(tempfile.mkdtemp())
LOT = feed.NIFTY_LOT_SIZE
IST = X.IST
PASS, FAIL = [], []
CLOCK = [datetime(2026, 12, 11, 8, 0, tzinfo=IST)]
feed._now = lambda: CLOCK[0]
X.now_ist = lambda: CLOCK[0]
X.DELAY_MIN = 0
LEAN_DEFAULTS = (X.DAILY_CAP, X.POST_ENTRIES, X.USE_HASHTAGS, X.POST_QUOTE)    # what ships (2026-12-17)
X.DAILY_CAP, X.POST_GREETING, X.POST_SCAN, X.POST_HOURLY, X.CLOSE_ALWAYS = 20, False, False, True, True
X.POST_ENTRIES = X.USE_HASHTAGS = X.POST_QUOTE = True      # sections 1–8 test the earlier plan; [9] the lean one
X.QUOTE_FROM = X.QUOTE_UNTIL = X.dtime(0, 0)
X.HOLIDAYS_FILE = TMP / "holidays.txt"
X.HOLIDAYS_FILE.write_text("2026-12-25\n")
CH = "@ch"
LIMITS = dict(feed.PLAN_DAILY_STOP)


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok  " if cond else "  FAIL") + f"  {name}" + (f"   — {detail}" if detail and not cond else ""))


class FakeTG(T.TG):
    def __init__(self):
        super().__init__("TEST")
        self.username, self.sent = "ThetaDeskBot", []

    def call(self, method, **p):
        if method == "sendMessage":
            self.sent.append((CLOCK[0].strftime("%H:%M"), str(p["chat_id"]), p["text"]))
        return {"ok": True, "result": {}}


class World:
    """The real feed writing an outbox, and every publisher reading it."""

    def __init__(self, tag, limits=None):
        self.tag = tag
        feed.PLAN_DAILY_STOP = dict(LIMITS if limits is None else limits)
        feed.OUTBOX = X.OUTBOX = T.OUTBOX = DC.OUTBOX = TMP / f"{tag}_outbox.jsonl"
        feed.STATE = TMP / f"{tag}_feed.json"
        X.CURSOR, X.DRYRUN_LOG = TMP / f"{tag}_cur.json", TMP / f"{tag}_dry.log"
        T.STATE, T.SUBS, T.DRYRUN_LOG = TMP / f"{tag}_tg.json", TMP / f"{tag}_subs.json", TMP / f"{tag}_tgdry.log"
        feed._mark = None
        self.tg = FakeTG()
        self.pub = T.Publisher(self.tg, {"channel": CH, "live": True, "token": "TEST", "delay_min": 0, "owner_id": "1",
                                         "bot_on": False})
        self.x = []
        self.at(9, 0)
        self.tick()

    def at(self, hh, mm, d=11):
        CLOCK[0] = datetime(2026, 12, d, hh, mm, tzinfo=IST)

    def post(self, text, creds, quote_id=None):
        self.x.append((CLOCK[0].strftime("%H:%M"), text, quote_id))
        return True, False, str(1000 + len(self.x))

    def tick(self):
        X.run_once({}, True, poster=self.post, now=CLOCK[0])
        self.pub.run_once(CLOCK[0])
        if VERBOSE:
            for m in self.x[getattr(self, "_shown", 0):]:
                print("      X " + m[0] + " | " + m[1].replace("\n", " / "))
            self._shown = len(self.x)

    def events(self, kind=None):
        ev = [json.loads(l) for l in feed.OUTBOX.read_text().splitlines()] if feed.OUTBOX.exists() else []
        return [e for e in ev if kind is None or e["type"] == kind]

    def x_new(self, since):
        return [m[1] for m in self.x[since:]]

    def ch(self, since=0):
        return [m[2] for m in self.tg.sent if m[1] == CH][since:]


def call(lots, prem=95.15, strike=25800, sl=25820.8):
    return TradeState(action="CALL_SELL", strike=strike, symbol=f"NIFTY26D15{strike}CE", entry_time=CLOCK[0],
                      entry_premium=prem, entry_spot=25670, sl_spot_level=sl, expiry="15-Dec-2026", lots=lots * LOT,
                      hedge_symbol="NIFTY26D1526450CE", hedge_strike=26450, hedge_entry_premium=5.1)


def strangle_entry(lots=2):
    t = TradeState(action="STRANGLE", strike=26000, symbol="NIFTY26D1526000CE", entry_time=CLOCK[0], entry_premium=171.0,
                   entry_spot=25742, sl_spot_level=26005.7, expiry="15-Dec-2026", lots=lots * LOT, sl_put=25637.5)
    feed.trade_entry(t, 25742, strength="STRANGLE",
                     strangle={"ce_strike": 26000, "ce_symbol": "NIFTY26D1526000CE", "ce_price": 60.45,
                               "pe_strike": 25650, "pe_symbol": "NIFTY26D1525650PE", "pe_price": 110.55})
    return t


def strangle_leg_exit(leg, price, pnl, lots=2):
    t = TradeState(action=f"STRANGLE_{leg}", strike=26000 if leg == "CE" else 25650, symbol="x", entry_time=CLOCK[0],
                   entry_premium=60.45 if leg == "CE" else 110.55, entry_spot=25742, sl_spot_level=26005.7,
                   expiry="15-Dec-2026", lots=lots * LOT)
    feed.trade_exit(t, price, pnl, "SL_HIT", 25637.5)


def friday(w):
    """Strangle out at a loss, then the 11:00 call sell. Returns the call trade."""
    w.at(10, 0); strangle_entry(); w.tick()
    w.at(10, 48); strangle_leg_exit("CE", 38.1, 2738.0); strangle_leg_exit("PE", 147.05, -4713.0); w.tick()
    w.at(11, 0); t = call(1); feed.trade_entry(t, 25670, strength="STRONG"); w.tick()
    return t


def mark_call(w, t, ltp, hh, mm):
    w.at(hh, mm)
    feed.mark((t.entry_premium - ltp) * t.lots, 25760, {"CE": ltp})
    w.tick()


print("\n[1] 11 Dec replayed: the 3/2/1 plan is told to exit at its ₹5,000 stop; the bot's trade runs on")
check("shipped limits: ₹5,000 for both plans", config.PLAN_DAILY_STOP == {"standard": 5000, "small": 5000}, str(config.PLAN_DAILY_STOP))
w = World("fri"); t = friday(w)
mark_call(w, t, 110.0, 11, 30)
check("−₹988 booked and −₹2,896 open (3 lots): −₹3,884, inside the limit, nothing fires", not w.events("PLAN_STOP"), str(w.events("PLAN_STOP")))
nx, nc = len(w.x), len(w.ch())
mark_call(w, t, 116.0, 12, 22)
ev = w.events("PLAN_STOP")
check("at 116 the plan's day is −₹5,054: one stop, for the standard plan only", len(ev) == 1 and ev[0]["plan"] == "standard"
      and ev[0]["day_pnl"] == -5054 and ev[0]["legs"][0]["lots"] == 3 and ev[0]["legs"][0]["price"] == 116.0, str(ev))
posts = w.x_new(nx)
check("X: one post, buy back 3 lots 25800 CE at the price, with the hedge, no more trades",
      len(posts) == 1 and "DAILY STOP" in posts[0] and "Buy back 3 lots 25800 CE @ ~" in posts[0] and "116" in posts[0]
      and "(+ hedge)" in posts[0] and "no more trades today" in posts[0] and "5,054" in posts[0], str(posts))
check("... quoting the entry post, inside X's length limit with nothing cut off",
      w.x[-1][2] is not None and X._weight(posts[0]) <= X.MAX_LEN and "…" not in posts[0] and "no more trades today" in posts[0],
      str((X._weight(posts[0]), w.x[-1])))
tgm = w.ch(nc)
check("Telegram channel: the same instruction", len(tgm) == 1 and "DAILY STOP" in tgm[0] and "3 lots" in tgm[0]
      and "sell the same lots of the hedge" in tgm[0], str(tgm))
mark_call(w, t, 130.0, 12, 30)
check("it fires once", len(w.events("PLAN_STOP")) == 1, str(w.events("PLAN_STOP")))
nx, nc = len(w.x), len(w.ch())
w.at(12, 31); feed.pnl_snapshot(-2337.0, t); w.tick()
check("no hourly post for a stopped day", not w.x_new(nx) and not w.ch(nc), str(w.x_new(nx) + w.ch(nc)))
w.at(12, 38); t.lots = LOT; feed.trade_exit(t, 172.15, -4830.0, "SL_HIT", 25821); w.tick()
check("the bot's own stop-out at 12:38 is not posted for the plan", not w.x_new(nx) and not w.ch(nc), str(w.x_new(nx) + w.ch(nc)))
ev = w.events("PLAN_STOP")
check("the 1-lot plan (−₹988 − ₹4,830 = −₹5,818, already flat) is closed for the day too, with nothing to exit",
      len(ev) == 2 and ev[1]["plan"] == "small" and ev[1]["legs"] == [] and ev[1]["day_pnl"] == -5818, str(ev[1:]))

nx, nc = len(w.x), len(w.ch())
w.at(14, 0); feed.pnl_snapshot(-7167.0, None); w.tick()
check("... nor an hourly one long after the stop", not w.x_new(nx) and not w.ch(nc), str(w.x_new(nx) + w.ch(nc)))

print("\n[2] ... a later trade that day is not the plans'; the day totals are what the plans really had")
nx, nc = len(w.x), len(w.ch())
w.at(13, 15); t2 = call(2, prem=80.0, strike=25900, sl=25900); feed.trade_entry(t2, 25800, strength="STRONG"); w.tick()
w.at(13, 20); feed.mark(500.0, 25790, {"CE": 76.0}); feed.trade_exit(t2, 60.0, 2600.0, "TARGET", 25700); w.tick()
check("ENTRY says both plans sit it out", w.events("ENTRY")[-1].get("stopped_plans") == ["standard", "small"], str(w.events("ENTRY")[-1]))
check("X and the channel post neither its entry nor its exit", not w.x_new(nx) and not w.ch(nc), str(w.x_new(nx) + w.ch(nc)))
nx, nc = len(w.x), len(w.ch())
w.at(15, 35); feed.pnl_snapshot(263.0, None, label="CLOSE"); w.tick()
xc, tc = w.x_new(nx), w.ch(nc)
check("X day close: the same −₹5,054, 2 trades (the skipped one is not counted), stop noted",
      len(xc) == 1 and "5,054" in xc[0] and "Trades: 2 " in xc[0] and "Daily stop hit" in xc[0], str(xc))
check("Telegram day close says the same", len(tc) == 1 and "5,054" in tc[0] and "Trades: 2 " in tc[0] and "daily stop" in tc[0], str(tc))
card = DC.build(DC.day_events("2026-12-11"))
check("day card: −₹5,054 over 2 trades; the call closed at 12:22 at 116, the later trade absent",
      card["pnl"] == -5054 and len(card["trades"]) == 2 and card["trades"][1]["closed"] == "12:22"
      and card["trades"][1]["legs"][0]["exit"] == 116.0 and card["trades"][1]["lots"] == 3, str((card["pnl"], card["trades"])))

print("\n[3] executor instructions: only the stopped plan is closed; nothing is opened for it afterwards")
st = {"positions": {}}
ins = [i for i in (EX.build(e, st) for e in w.events()) if i]
stop = [i for i in ins if i["reason"] == "DAILY_STOP"]
orders = stop[0]["plans"] if stop else {}
check("one DAILY_STOP instruction: ADJUST (not CLOSE) with the standard plan's buy-back and hedge sale only",
      len(stop) == 1 and stop[0]["kind"] == "ADJUST"
      and [(o["side"], o["role"], o["lots"]) for o in orders["standard"]["orders"]] == [("BUY", "main", 3), ("SELL", "hedge", 3)]
      and orders["small"]["orders"] == [] and orders["small"]["open_after"] == {"CE": 1}, str(stop))
later = [i for i in ins if i["ts"] >= "2026-12-11T13"]
check("no orders at all for the trade after the stop", later and not [o for i in later for p in i["plans"].values() for o in p["orders"]], str(later))

print("\n[4] the next day starts clean")
nx = len(w.x)
w.at(10, 0, d=14); t3 = call(2); feed.trade_entry(t3, 25670, strength="STRONG"); w.tick()
check("entry carries no stopped plans and is posted at 3 lots",
      "stopped_plans" not in w.events("ENTRY")[-1] and len(w.x_new(nx)) == 1 and "3 lots" in w.x_new(nx)[0], str(w.x_new(nx)))

print("\n[5] a strangle stopped out by the daily stop: both legs, one post")
w = World("str")
w.at(10, 0); t = strangle_entry(); w.tick()
nx = len(w.x)
w.at(10, 30); feed.mark((60.45 - 40) * t.lots + (110.55 - 215) * t.lots, 25560, {"CE": 40.0, "PE": 215.0}); w.tick()
ev = w.events("PLAN_STOP")
check("1 lot a leg: (20.45 − 104.45) × 65 = −₹5,460 → both plans stop, each leg listed",
      len(ev) == 2 and {e["plan"] for e in ev} == {"standard", "small"} and ev[0]["day_pnl"] == -5460
      and [(l["leg"], l["lots"]) for l in ev[0]["legs"]] == [("CE", 1), ("PE", 1)], str(ev))
p = w.x_new(nx)
check("one X post with both buy-backs, no hedge wording", len(p) == 1 and "26000 CE" in p[0] and "25650 PE" in p[0] and "hedge" not in p[0], str(p))
longest = X.stop_text(ev[0], True)
check("even marked delayed, the two-leg stop post fits X without losing a line",
      X._weight(longest) <= X.MAX_LEN and "…" not in longest and "no more trades today" in longest, str((X._weight(longest), longest)))

print("\n[6] the bot's own exit gets past the limit before any mark: a notice, no exit instruction")
w = World("gap")
w.at(10, 0); t = call(1); feed.trade_entry(t, 25670, strength="STRONG"); w.tick()
nx = len(w.x)
w.at(10, 20); feed.trade_exit(t, 130.0, -2265.0, "SL_HIT", 25821); w.tick()
ev = w.events("PLAN_STOP")
check("3 lots × −₹2,265 = −₹6,795: standard done for the day, no legs; 1-lot plan still fine",
      len(ev) == 1 and ev[0]["plan"] == "standard" and ev[0]["legs"] == [] and ev[0]["day_pnl"] == -6795, str(ev))
p = w.x_new(nx)
check("X: the exit, then the notice", len(p) == 2 and "TRADE CLOSED" in p[0] and "DAILY STOP" in p[1] and "no more trades today" in p[1], str(p))

print("\n[7] partial booking before the stop, pyramid add after it, and a winning day")
w = World("part")
w.at(10, 0); t = call(3, prem=100.0); feed.trade_entry(t, 25670, strength="STRONG"); w.tick()
w.at(10, 30); t.lots = 2 * LOT; feed.trade_exit(t, 90.0, 1300.0, "TARGET_PARTIAL", 25600); w.tick()      # +₹1,300 booked
t.lots = LOT
w.at(11, 0); feed.mark((100.0 - 190.0) * LOT, 25800, {"CE": 190.0}); w.tick()                              # 1 lot left: −₹5,850
ev = [e for e in w.events("PLAN_STOP") if e["plan"] == "standard"]
check("booked profit widens the room: +₹1,300 − ₹5,850 = −₹4,550, the 3/2/1 plan stays in", not ev, str(ev))
ev = w.events("PLAN_STOP")
check("... while the 1-lot plan, which booked nothing (it holds through partials), stops at −₹5,850",
      len(ev) == 1 and ev[0]["plan"] == "small" and ev[0]["day_pnl"] == -5850, str(ev))
w.at(11, 5); feed.mark((100.0 - 200.0) * LOT, 25810, {"CE": 200.0}); w.tick()                              # −₹5,200
ev = [e for e in w.events("PLAN_STOP") if e["plan"] == "standard"]
check("at −₹5,200 the remaining lot is stopped", ev and ev[0]["plan"] == "standard" and ev[0]["day_pnl"] == -5200 and ev[0]["legs"][0]["lots"] == 1, str(ev))
nx, nc = len(w.x), len(w.ch())
w.at(11, 10); t.lots = 2 * LOT; feed.trade_add(t, LOT, [{"leg": "CE", "strike": 25800, "price": 150.0}]); w.tick()
check("the bot adding a lot is not posted for the stopped plan", not w.x_new(nx) and not w.ch(nc), str(w.x_new(nx) + w.ch(nc)))
feed.mark(-9000.0, 25810, {"CE": 200.0})
check("... and no second stop", len([e for e in w.events("PLAN_STOP") if e["plan"] == "standard"]) == 1, str(w.events("PLAN_STOP")))
print("\n[7b] the bot books part, then closes, after the plan was stopped: the plan's figure does not move")
w = World("after")
w.at(10, 0); t = call(3, prem=100.0); feed.trade_entry(t, 25670, strength="STRONG"); w.tick()
w.at(10, 30); feed.mark((100.0 - 130.0) * 3 * LOT, 25760, {"CE": 130.0}); w.tick()                          # 3 lots: −₹5,850
nx, nc = len(w.x), len(w.ch())
w.at(10, 40); t.lots = 2 * LOT; feed.trade_exit(t, 110.0, -1300.0, "TARGET_PARTIAL", 25700); w.tick()
w.at(11, 0); t.lots = LOT; feed.trade_exit(t, 40.0, 3900.0, "TARGET", 25550); w.tick()
w.at(15, 35); feed.pnl_snapshot(2600.0, None, label="CLOSE"); w.tick()
xc = w.x_new(nx)
check("neither exit is posted; the day closes at the stop's −₹5,850, not moved by what the bot did later",
      len(xc) == 1 and "Day closed" in xc[0] and "5,850" in xc[0] and len(w.ch(nc)) == 1 and "5,850" in w.ch(nc)[0], str(xc + w.ch(nc)))
st = {"positions": {}}
ins = [i for i in (EX.build(e, st) for e in w.events()) if i]
check("executor: nothing is re-opened or re-closed for the stopped plan",
      not [o for i in ins if i["ts"] >= "2026-12-11T10:35" for o in i["plans"]["standard"]["orders"]], str(ins))
check("day card: the same −₹5,850", DC.build(DC.day_events("2026-12-11"))["pnl"] == -5850)

w = World("win")
w.at(10, 0); t = call(1); feed.trade_entry(t, 25670, strength="STRONG"); w.tick()
w.at(10, 30); feed.mark(3000.0, 25600, {"CE": 49.0}); w.tick()
w.at(11, 0); feed.trade_exit(t, 40.0, 3500.0, "TARGET", 25550); w.tick()
check("a winning day: no stop, entry and exit posted as before", not w.events("PLAN_STOP") and len(w.x) == 2 and "10,500" in w.x[-1][1], str(w.x_new(0)))

print("\n[8] switched off, and it can never disturb the bot")
w = World("off", limits={}); t = friday(w)
mark_call(w, t, 200.0, 12, 22)
check("PLAN_DAILY_STOP = {}: no stop events", not w.events("PLAN_STOP"), str(w.events("PLAN_STOP")))
w = World("bad"); t = friday(w)
s = json.loads(feed.STATE.read_text()); s["position"]["book"] = {"sizes": 5}; feed.STATE.write_text(json.dumps(s))
try:
    feed.mark(-9000.0, 25800, {"CE": 230.0}); ok = True
except Exception:                                        # noqa: BLE001
    ok = False
check("a broken ledger never raises into the bot", ok)
w = World("old"); t = friday(w)
s = json.loads(feed.STATE.read_text()); s["position"].pop("book"); s["day"].pop("plans"); feed.STATE.write_text(json.dumps(s))
feed.mark(-9000.0, 25800, {"CE": 230.0})
check("a position opened before this was deployed is left alone", not w.events("PLAN_STOP"))
t_s = TradeState(action="STRANGLE", strike=1, symbol="x", entry_time=CLOCK[0], entry_premium=1, entry_spot=1, sl_spot_level=1, expiry="x", lots=LOT)
check("the bot passes its leg prices: call → CE, put → PE, strangle → both",
      main._mark_prices(call(1), 50.0, None, None) == {"CE": 50.0}
      and main._mark_prices(TradeState(**{**call(1).__dict__, "action": "PUT_SELL"}), 40.0, None, None) == {"PE": 40.0}
      and main._mark_prices(t_s, None, 3.0, 4.0) == {"CE": 3.0, "PE": 4.0})

print("\n[9] lean plan (shipped 2026-12-17): the same Friday — no entry posts, one post per closed trade, the stop still posts")
check("shipped defaults: cap 4, no entry posts, no hashtags, no daily quote", LEAN_DEFAULTS == (4, False, False, False), str(LEAN_DEFAULTS))
X.DAILY_CAP, X.POST_ENTRIES, X.USE_HASHTAGS, X.POST_QUOTE = LEAN_DEFAULTS
w = World("fri_lean"); t = friday(w)
check("strangle closed + call entered: ONE post (the strangle's close), nothing for the 11:00 entry",
      len(w.x) == 1 and w.x[0][1].startswith("Strangle 26000 CE + 25650 PE is closed") and "Result" in w.x[0][1], str(w.x))
nx = len(w.x)
mark_call(w, t, 116.0, 12, 22)
posts = w.x_new(nx)
check("the daily stop is posted although its entry never was; nothing to quote",
      len(posts) == 1 and "DAILY STOP" in posts[0] and "Buy back 3 lots 25800 CE" in posts[0] and w.x[-1][2] is None, str(w.x[nx:]))
w.at(12, 38); t.lots = LOT; feed.trade_exit(t, 172.15, -4830.0, "SL_HIT", 25821); w.tick()
check("the bot's own exit after the plan's stop is not posted", len(w.x) == nx + 1, str(w.x[nx:]))
check("no post carries a hashtag", not any("#" in m[1] for m in w.x), str([m[1][:30] for m in w.x]))

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
