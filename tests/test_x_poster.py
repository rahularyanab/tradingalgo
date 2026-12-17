"""
Offline tests for the X poster (publish/x_poster.py). Nothing is ever sent to X: the poster is
given a fake send function, every file lives in a temp dir, and the clock is simulated.

Run from the repo root:   python3 tests/test_x_poster.py          (add -v to print every post)
"""
import json, os, sys, tempfile, urllib.parse
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, os.getcwd())
os.environ["TELEGRAM_BOT_TOKEN"] = os.environ["TELEGRAM_CHAT_ID"] = ""
from publish import signal_feed as feed, x_poster as xp
from signals.trade_monitor import TradeState

VERBOSE = "-v" in sys.argv
TMP = Path(tempfile.mkdtemp())
LOT = feed.NIFTY_LOT_SIZE
IST = xp.IST
PASS, FAIL = [], []
CLOCK = [datetime(2026, 11, 27, 8, 0, tzinfo=IST)]
feed._now = lambda: CLOCK[0]                     # feed events are stamped with the simulated clock
DEFAULTS = (xp.DAILY_CAP, xp.POST_ENTRIES, xp.USE_HASHTAGS, xp.POST_QUOTE)    # what ships (lean plan, 2026-12-17)
LEAN = (12, False, False, False, False)                  # the earlier lean plan (2026-11-30 … 12-16): cap 12, entry + exit posts
ALL_TRADES = (xp.POST_ADDS, xp.POST_PARTIALS)
xp.POST_ENTRIES = xp.USE_HASHTAGS = xp.POST_QUOTE = True    # sections 1–7 test the earlier plan; section 8 the lean one
xp.DAILY_CAP, xp.POST_GREETING, xp.POST_SCAN, xp.POST_HOURLY, xp.CLOSE_ALWAYS = 10, True, True, True, True
xp.POST_ADDS = xp.POST_PARTIALS = False          # sections 2–7 test the full plan's hourly lines; adds/bookings in 7c
                                                     # the older full plan; the last section tests the lean one
xp.DELAY_MIN = 0                                     # trade-post scenarios run in real time; section 7c tests the delay
QUOTE_WINDOW = (xp.QUOTE_FROM, xp.QUOTE_UNTIL)
xp.QUOTE_FROM = xp.QUOTE_UNTIL = xp.dtime(0, 0)     # off in the trade-post scenarios; section 6b turns it on
xp.HOLIDAYS_FILE = TMP / "holidays.txt"
xp.HOLIDAYS_FILE.write_text("2026-12-25  # Christmas\n")


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok  " if cond else "  FAIL") + f"  {name}" + (f"   — {detail}" if detail and not cond else ""))


SENT = []


QUOTED = {}                                      # post id → the id it quoted


def fake_send(text, creds, quote_id=None):
    SENT.append((CLOCK[0].strftime("%H:%M"), text))
    pid = f"{1000 + len(SENT)}"
    if quote_id:
        QUOTED[pid] = quote_id
    return True, False, pid


def reset(tag):
    feed.OUTBOX = xp.OUTBOX = TMP / f"{tag}_outbox.jsonl"
    feed.STATE = TMP / f"{tag}_state.json"
    xp.CURSOR = TMP / f"{tag}_cursor.json"
    xp.DRYRUN_LOG = TMP / f"{tag}_dry.log"
    feed._mark = None
    SENT.clear()


def at(y, m, d, hh, mm):
    CLOCK[0] = datetime(y, m, d, hh, mm, tzinfo=IST)


def tick(poster=fake_send, live=True):
    return xp.run_once({}, live, poster=poster, now=CLOCK[0])


def texts():
    return [t for _, t in SENT]


def directional(lots=6, strike=24500, action="CALL_SELL"):
    leg = "CE" if action == "CALL_SELL" else "PE"
    return TradeState(action=action, strike=strike, symbol=f"NIFTY{strike}{leg}", entry_time=CLOCK[0],
                      entry_premium=100.0, entry_spot=24300, sl_spot_level=24450 if leg == "CE" else 24150,
                      expiry="2026-12-01", lots=lots * LOT, hedge_symbol=f"NIFTY24800{leg}", hedge_strike=24800,
                      hedge_entry_premium=10.0)


def scan(action="CALL_SELL", score=2):
    feed.scan_result(NS(action=action, strength="MODERATE", score=score, pcr=0.82, resistance_level=24450.4,
                        support_level=24100.2, call_wall=24500, put_wall=24000), 24312.5)


def snapshot(realised, trade, label="HOURLY"):
    feed.pnl_snapshot(realised, trade, label=label)


# ── 1. OAuth 1.0a signature, against golden values produced by oauthlib ──────────
print("oauth signing")
creds = {"api_key": "ck123", "api_secret": "cs/+=456", "access_token": "t-789", "access_secret": "ts&%abc"}


def sig(extra):
    h = xp.oauth_header("POST", "https://api.x.com/2/tweets", creds, extra_params=extra,
                        nonce="abcNONCE123", timestamp="1700000000")
    return urllib.parse.unquote([p for p in h.split(", ") if p.startswith("oauth_signature=")][0].split('"')[1])


check("signature = oauthlib's (JSON post, no params)", sig({}) == "NpZ24zXuLnVyheOQP1y3IcFQUp4=", sig({}))
q = {"q": "₹ 24,500 CE ~ * ' ( ) !"}
check("signature = oauthlib's (unicode + reserved characters)", sig(q) == "sY+6vxJk5+IWyp+1+szr9My1YBg=", sig(q))

# ── 2. a normal day: the plan Rahul asked for ─────────────────────────────────
print("normal day (Fri 27 Nov)")
reset("normal")
at(2026, 11, 27, 8, 50); tick()                                  # poster already running before 9:00
check("nothing before 9:00", SENT == [])
at(2026, 11, 27, 9, 0); tick()
at(2026, 11, 27, 9, 5); tick()
check("9:00 greeting, once, explains the fixed sizes", len(SENT) == 1 and SENT[0][0] == "09:00" and "Follow @ThetaDeskIN" in SENT[0][1]
      and "Size: 3 lots strong · 2 moderate · 1/leg strangle" in SENT[0][1] and SENT[0][1].endswith(xp.HASHTAGS), SENT)
check("greeting names the Telegram channel as plain text (no link fee, no @-tag of a stranger)",
      "Real-time + 1-lot alerts: ThetaDeskIN on Telegram" in SENT[0][1] and "t.me" not in SENT[0][1]
      and "@ThetaDeskINbot" not in SENT[0][1] and "…" not in SENT[0][1], SENT[0][1])
check("_fit: dropping hashtags is enough → no stray '…'", xp._fit("a" * 270 + "\n" + "#x" * 10) == "a" * 270)
check("_fit: still too long → cut to 280 with '…'", len(xp._fit("x" * 300)) == 280 and xp._fit("x" * 300).endswith("…"))
at(2026, 11, 27, 9, 15); scan(); tick()
at(2026, 11, 27, 9, 30); scan("STRANGLE"); tick()                # second pre-10:00 scan: not posted
check("9:15 first scan, once", len(SENT) == 2 and "First scan 09:15" in SENT[1][1]
      and "Bearish — favours selling calls (2/3)" in SENT[1][1] and "trading starts 10:00 sharp" in SENT[1][1], SENT[-1])
check("scan shows no strike or premium", "24500 CE" not in SENT[1][1] and "₹" not in SENT[1][1])
at(2026, 11, 27, 10, 0); t = directional(6); feed.trade_entry(t, 24300, strength="STRONG"); tick()
check("10:00 entry posted at the MODEL size: strong = 3 lots (owner filled 6)",
      len(SENT) == 3 and SENT[2][0] == "10:00" and "Sold 3 lots 24500 CE @ ₹100.00" in SENT[2][1]
      and "strong signal" in SENT[2][1] and "Hedge: bought 3 lots 24800 CE" in SENT[2][1], SENT[-1])
at(2026, 11, 27, 10, 15); feed.mark(-650, 24310); snapshot(0, t); tick()
check("10:15 hourly skipped (trade post 15 min ago)", len(SENT) == 3)
at(2026, 11, 27, 10, 40); t.lots = 12 * LOT; t.entry_premium = 95.0
feed.trade_add(t, 6 * LOT, [{"leg": "CE", "strike": 24500, "price": 90.0}]); tick()
check("pyramid add: no post", len(SENT) == 3)
at(2026, 11, 27, 11, 15); feed.mark(13000, 24250); snapshot(0, t); tick()
check("11:15 hourly at model size (13000/6 × 3)", len(SENT) == 4 and "Day P&L: +₹6,500" in SENT[3][1], SENT[-1])
at(2026, 11, 27, 11, 40); feed.trade_exit(replace(t, lots=4 * LOT), 60.0, 9100.0, "PROFIT_BOOK", 24250); tick()
check("partial booking: no post", len(SENT) == 4)
at(2026, 11, 27, 12, 15); feed.mark(9000, 24255); snapshot(9100, t); tick()
check("12:15 hourly: booked part of the open trade + open, model size",
      "Day P&L: +₹9,050" in SENT[-1][1] and "Booked +₹4,550 · Open +₹4,500" in SENT[-1][1], SENT[-1])
at(2026, 11, 27, 12, 50); t.lots = 8 * LOT; feed.trade_exit(t, 70.0, 13000.0, "SIGNAL_EXIT", 24260); tick()
check("12:50 close posted: whole trade's result at 3 lots (22100/6 × 3)",
      SENT[-1][0] == "12:50" and "TRADE CLOSED" in SENT[-1][1] and "Trade result: +₹11,050 (3 lots)" in SENT[-1][1], SENT[-1])
at(2026, 11, 27, 13, 15); snapshot(22100, None); tick()
check("13:15 hourly skipped (25 min after the close post)", SENT[-1][0] == "12:50")
for hh in (14, 15):
    at(2026, 11, 27, hh, 15); snapshot(22100, None); tick()
at(2026, 11, 27, 15, 35); snapshot(22100, None, label="CLOSE"); tick()
close = SENT[-1][1]
check("15:35 day close with stats", "Day closed" in close and "Day P&L: +₹11,050" in close
      and "Trades: 1 · ✅ 1 · ❌ 0" in close and "Nov so far: +₹11,050 (1 day)" in close, close)
check("whole day = 9 posts, under the cap of 10", len(SENT) == 9, [s[0] for s in SENT])
check("post times", [s[0] for s in SENT] == ["09:00", "09:15", "10:00", "11:15", "12:15", "12:50", "14:15", "15:15", "15:35"],
      [s[0] for s in SENT])
check("owner's real ₹ amounts never posted", not any(x in s for s in texts() for x in ("9,100", "13,000", "22,100")))
check("owner's real lot counts never posted", not any(x in s for s in texts() for x in ("6 lots", "12 lots", "4 lots")))
check("no links", not any("http" in s or "www." in s for s in texts()))
check("every post fits in 280", all(xp._weight(s) <= 280 for s in texts()), [xp._weight(s) for s in texts()])
check("every post carries hashtags (exits too)", all("#Nifty" in s for s in texts()), [s[:40] for s in texts() if "#Nifty" not in s])
if VERBOSE:
    print("\n" + "\n\n".join(f"[{a}]\n{b}" for a, b in SENT) + "\n")

# ── 3. a busy day: the cap holds, nothing is left dangling ───────────────────
print("busy day: 6 round trips")
reset("busy")
at(2026, 11, 30, 8, 59); tick()
at(2026, 11, 30, 9, 0); tick()
at(2026, 11, 30, 9, 15); scan(); tick()
entries_posted = 0
for i, hh in enumerate((10, 11, 12, 13, 14, 15)):
    at(2026, 11, 30, hh, 0); t = directional(4, strike=24500 + 50 * i); feed.trade_entry(t, 24300); tick()
    at(2026, 11, 30, hh, 15); feed.mark(1000, 24300); snapshot(0, t); tick()
    at(2026, 11, 30, hh, 50); feed.trade_exit(t, 80.0, 5200.0 if i % 2 == 0 else -2600.0, "SL_HIT" if i % 2 else "TARGET", 24300); tick()
at(2026, 11, 30, 15, 35); snapshot(0, None, label="CLOSE"); tick()
ts_ = texts()
n_entries = sum("NEW TRADE" in s for s in ts_)
n_exits = sum("TRADE CLOSED" in s for s in ts_)
check("never more than 10 posts", len(SENT) <= 10, len(SENT))
check("every announced entry has its exit", n_entries == n_exits and n_entries >= 1, (n_entries, n_exits))
check("day close still posted, last", "Day closed" in ts_[-1])
check("close counts ALL 6 trades, even unannounced ones", "Trades: 6 · ✅ 3 · ❌ 3" in ts_[-1], ts_[-1])
check("unknown grade → 2 lots; day = sum of trades (3×2600 − 3×1300)", "Day P&L: +₹3,900" in ts_[-1]
      and "Best +₹2,600 · Worst −₹1,300" in ts_[-1], ts_[-1])
check("busy day posts nothing beyond what fits", len(SENT) == 2 + 2 * n_entries + 1 + sum("⏱" in s for s in ts_))
if VERBOSE:
    print("\n" + "\n\n".join(f"[{a}]\n{b}" for a, b in SENT) + "\n")

# ── 3b. model size ignores what the owner actually got filled ──────────────────
print("model size, not the owner's fills")
reset("model")
at(2026, 12, 4, 8, 0); tick()
at(2026, 12, 4, 10, 0); t = directional(2); feed.trade_entry(t, 24300, strength="STRONG"); tick()   # margin: 6 → 2 lots
at(2026, 12, 4, 11, 0); feed.trade_exit(t, 80.0, 2600.0, "TARGET", 24200); tick()
check("STRONG signal filled at only 2 lots: X still shows 3 lots", "Sold 3 lots 24500 CE" in SENT[0][1], SENT[0][1])
check("…and the result scales to 3 lots (2600/2 × 3)", "Trade result: +₹3,900 (3 lots)" in SENT[1][1], SENT[1][1])
at(2026, 12, 4, 14, 10); t = directional(1, action="PUT_SELL"); feed.trade_entry(t, 24300, strength="MODERATE"); tick()  # 14:00 half size
at(2026, 12, 4, 14, 50); feed.trade_exit(t, 80.0, -650.0, "SL_HIT", 24200); tick()
check("MODERATE signal cut to 1 lot by the 14:00 rule: X shows 2 lots", "Sold 2 lots 24500 PE" in SENT[2][1]
      and "Stop: spot below" in SENT[2][1], SENT[2][1])
check("…loss scales to 2 lots (−650/1 × 2)", "Trade result: −₹1,300 (2 lots)" in SENT[3][1], SENT[3][1])
s_ = TradeState(action="STRANGLE", strike=24600, symbol="x", entry_time=CLOCK[0], entry_premium=80.0, entry_spot=24300,
                sl_spot_level=24650, sl_put=23950, expiry="2026-12-08", lots=4 * LOT)
reset("strangle")
at(2026, 12, 4, 8, 0); tick()
at(2026, 12, 4, 10, 0)
feed.trade_entry(s_, 24300, strength="STRANGLE", strangle={"ce_strike": 24600, "ce_symbol": "C", "ce_price": 45.0,
                                                          "pe_strike": 24000, "pe_symbol": "P", "pe_price": 35.0}); tick()
at(2026, 12, 4, 11, 0); feed.trade_exit(replace(s_, action="STRANGLE_CE", strike=24600), 70.0, -6500.0, "SL_HIT", 24660); tick()
at(2026, 12, 4, 15, 20); feed.trade_exit(replace(s_, action="STRANGLE_PE", strike=24000), 5.0, 7800.0, "EOD", 24640); tick()
check("strangle: 1 lot each leg (3/2/1)", "Sold 1 lot each: 24600 CE @ ₹45.00 + 24000 PE @ ₹35.00" in SENT[0][1], SENT[0][1])
check("first leg's stop-out is not a separate post", len(SENT) == 2, [t[:40] for t in texts()])
check("strangle result nets both legs at 1 lot ((−6500+7800)/4 × 1)", "Trade result: +₹325 (1 lot each leg)" in SENT[1][1]
      and "Nifty strangle, last leg 24000 PE" in SENT[1][1], SENT[1][1])
check("all posts fit in 280", all(xp._weight(x) <= 280 for x in texts()))
if VERBOSE:
    print("\n" + "\n\n".join(f"[{a}]\n{b}" for a, b in SENT) + "\n")

# ── 4. no-trade day, holiday, weekend ────────────────────────────────────────
print("quiet days")
reset("notrade")
at(2026, 12, 1, 9, 0); tick()
at(2026, 12, 1, 9, 15); scan("NO_SIGNAL", 0); tick()
for hh in (10, 11, 12, 13, 14, 15):
    at(2026, 12, 1, hh, 15); snapshot(0, None); tick()
at(2026, 12, 1, 15, 35); snapshot(0, None, label="CLOSE"); tick()
check("no-trade day: greeting, scan, close — 3 posts", len(SENT) == 3, [s[0] for s in SENT])
check("scan says no clear edge", "No clear edge yet" in SENT[1][1], SENT[1][1])
check("close explains the day out", "No trade today" in SENT[2][1] and "Dec so far: +₹0 (1 day)" in SENT[2][1], SENT[2][1])

reset("holiday")
at(2026, 12, 25, 9, 0); tick()
at(2026, 12, 25, 9, 15); scan(); tick()
at(2026, 12, 25, 15, 35); snapshot(0, None, label="CLOSE"); tick()
check("NSE holiday (25 Dec): nothing posted", SENT == [])

reset("weekend")
at(2026, 11, 28, 9, 0); tick()
check("Saturday: no greeting", SENT == [])

# ── 5. restarts, late starts, old events ─────────────────────────────────────
print("restarts")
reset("first")
at(2026, 12, 2, 10, 0); feed.trade_entry(directional(), 24300)
at(2026, 12, 2, 10, 5); tick()
check("first start replays nothing", SENT == [] and json.loads(xp.CURSOR.read_text())["seq"] == 1)
reset("late")
at(2026, 12, 2, 9, 20); tick()
check("poster started after 9:15: no greeting", SENT == [])
at(2026, 12, 2, 9, 50); scan(); tick()
check("scan after 9:45: not posted as 'first scan'", SENT == [])
reset("yday")
at(2026, 12, 2, 8, 0); tick()
at(2026, 12, 2, 14, 0); t = directional(); feed.trade_entry(t, 24300)
at(2026, 12, 3, 9, 30); tick()                                    # poster was down overnight
check("yesterday's event is not posted today", SENT == [])

# ── 6. retries and month totals ──────────────────────────────────────────────
print("retries")
reset("retry")
at(2026, 12, 3, 8, 0); tick()
at(2026, 12, 3, 10, 0); t = directional(); feed.trade_entry(t, 24300); tick()
at(2026, 12, 3, 11, 0); feed.trade_exit(t, 50.0, 19500.0, "TARGET", 24200)
calls = {"n": 0}


def flaky(text, c, quote_id=None):
    calls["n"] += 1
    if calls["n"] == 1:
        return False, True, "HTTP 429"
    return fake_send(text, c, quote_id)


tick(poster=flaky)
check("429: nothing counted, cursor not advanced", len(SENT) == 1 and json.loads(xp.CURSOR.read_text())["seq"] == 1)
tick(poster=flaky)
check("retry posts once, result not double counted", len(SENT) == 2 and "+₹6,500 (2 lots)" in SENT[1][1], SENT[-1])
check("post counter = 2", json.loads(xp.CURSOR.read_text())["day"]["posts"] == 2)

reset("month")
for d, pnl in ((7, 6500.0), (8, -1300.0)):
    at(2026, 12, d, 8, 0); tick()
    at(2026, 12, d, 10, 0); t = directional(); feed.trade_entry(t, 24300); tick()
    at(2026, 12, d, 12, 0); feed.trade_exit(t, 50.0, pnl, "TARGET", 24200); tick()
    at(2026, 12, d, 15, 35); snapshot(pnl, None, label="CLOSE"); tick()
# 6500/6×2 = 2166.67 → posted +₹2,167; −1300/6×2 = −433.33 → posted −₹433; month = +₹1,734 (what a follower can add up)
check("month so far = the sum of the posted day totals", "Dec so far: +₹1,734 (2 days)" in SENT[-1][1], SENT[-1][1])

reset("dry")
at(2026, 12, 9, 9, 0); xp.run_once({}, False, poster=fake_send, now=CLOCK[0])
check("dry run: nothing sent, text in the log, counted toward the cap",
      SENT == [] and "Good morning" in xp.DRYRUN_LOG.read_text()
      and json.loads(xp.CURSOR.read_text())["day"]["posts"] == 1)

# ── 6b. daily trading-wisdom line at 09:05 ───────────────────────────────────
print("daily quote")
from publish.quotes import QUOTES
xp.QUOTE_FROM, xp.QUOTE_UNTIL = QUOTE_WINDOW
reset("quote")
at(2026, 12, 14, 8, 50); tick()
at(2026, 12, 14, 9, 0); tick()
check("09:00 greeting only, no quote yet", len(SENT) == 1 and "Good morning" in SENT[0][1])
at(2026, 12, 14, 9, 5); tick(); tick()
check("09:05 the first quote, once", len(SENT) == 2 and SENT[1][1].startswith(QUOTES[0]) and "— Theta Desk · Mon 14 Dec" in SENT[1][1])
for d in (15, 16):
    at(2026, 12, d, 9, 5); tick()
qs = [x[1] for x in SENT if "— Theta Desk ·" in x[1]]
check("rotates day by day", [q.split("\n")[0] for q in qs] == QUOTES[:3], [q[:30] for q in qs])
at(2026, 12, 19, 9, 5); tick()
check("no quote on Saturday", not SENT[-1][1].startswith(QUOTES[3]) or SENT[-1][0] != "09:05" or "19 Dec" not in SENT[-1][1])
at(2026, 12, 25, 9, 5); tick()
check("no quote on an NSE holiday (25 Dec)", "25 Dec" not in SENT[-1][1])
n = len(SENT)
at(2026, 12, 21, 9, 20); tick()
check("missed the 9:05–9:15 window: skipped, not posted late", len(SENT) == n)
at(2026, 12, 22, 9, 6); tick()
check("…and the rotation continues where it left off", SENT[-1][1].startswith(QUOTES[3]))
c = json.loads(xp.CURSOR.read_text())
check("quote counts toward the daily cap", c["day"]["posts"] == 2)
check("all 25 quotes fit in 280 with their footer", all(xp._weight(xp.quote_text(i, xp.date(2026, 12, 30))) <= 280
      and xp.quote_text(i, xp.date(2026, 12, 30)).startswith(QUOTES[i]) for i in range(len(QUOTES))))
check("after 25 it starts again from the first", xp.quote_text(25, xp.date(2027, 1, 4)).startswith(QUOTES[0]))
check("theme hashtags: theta, risk, discipline, honesty — each ends with them, #Nifty always",
      xp.quote_text(0, xp.date(2026, 12, 30)).endswith("#OptionSelling #Theta #Nifty")
      and xp.quote_text(7, xp.date(2026, 12, 30)).endswith("#RiskManagement #StopLoss #Nifty")
      and xp.quote_text(13, xp.date(2026, 12, 30)).endswith("#AlgoTrading #TradingDiscipline #Nifty")
      and xp.quote_text(24, xp.date(2026, 12, 30)).endswith("#TradingPsychology #TrackRecord #Nifty")
      and all(xp.quote_text(i, xp.date(2026, 12, 30)).endswith("#Nifty") for i in range(25)))

# ── 7c. X runs 5 minutes behind the trades ────────────────────────────────────
print("X 5 minutes late")
xp.DELAY_MIN = 5
xp.QUOTE_FROM = xp.QUOTE_UNTIL = xp.dtime(0, 0)
reset("delay")
at(2026, 12, 10, 8, 50); tick()
at(2026, 12, 10, 9, 0); tick()
check("09:00 greeting is NOT delayed", len(SENT) == 1 and "Good morning" in SENT[0][1])
at(2026, 12, 10, 9, 15); scan(); tick()
check("09:15 scan held", len(SENT) == 1)
at(2026, 12, 10, 9, 20); tick()
check("09:20 scan posted, titled with its real time", len(SENT) == 2 and "First scan 09:15" in SENT[1][1])
at(2026, 12, 10, 10, 0); t = directional(); feed.trade_entry(t, 24300, strength="STRONG"); tick()
at(2026, 12, 10, 10, 3); feed.trade_exit(t, 70.0, 11700.0, "TARGET", 24200); tick()
check("10:03: neither entry nor exit out yet", len(SENT) == 2)
at(2026, 12, 10, 10, 5); tick()
check("10:05: entry out, real time + 'posted 5 min late', not marked '(delayed)'", len(SENT) == 3
      and "10:00 IST · posted 5 min late" in SENT[2][1] and "(delayed)" not in SENT[2][1], SENT[-1])
at(2026, 12, 10, 10, 8); tick()
check("10:08: exit follows in order", len(SENT) == 4 and "TRADE CLOSED" in SENT[3][1]
      and "10:03 IST · posted 5 min late" in SENT[3][1], SENT[-1])
at(2026, 12, 10, 15, 35); feed.pnl_snapshot(11700.0, None, label="CLOSE"); tick()
check("15:35 close held", "Day closed" not in SENT[-1][1])
at(2026, 12, 10, 15, 40); tick()
check("15:40 close posted", "Day closed" in SENT[-1][1])
check("all within 280", all(xp._weight(x) <= 280 for x in texts()))
xp.DELAY_MIN = 0

# ── 7b. the default plan (2026-11-29 lean; 2026-11-30 every trade, ≤10 a day with the card) ──
print("default plan")
FULL = (xp.DAILY_CAP, xp.POST_GREETING, xp.POST_SCAN, xp.POST_HOURLY, xp.CLOSE_ALWAYS)
xp.DAILY_CAP, xp.POST_GREETING, xp.POST_SCAN, xp.POST_HOURLY, xp.CLOSE_ALWAYS = LEAN
xp.POST_ADDS, xp.POST_PARTIALS = ALL_TRADES
check("earlier lean plan: cap 12 (+ card = 13), no greeting / scan / hourly, close only on no-trade days",
      LEAN == (12, False, False, False, False), LEAN)
check("defaults: adds and partial bookings are posted", ALL_TRADES == (True, True), ALL_TRADES)
xp.QUOTE_FROM, xp.QUOTE_UNTIL = QUOTE_WINDOW
reset("lean")
at(2026, 12, 14, 8, 50); tick()
at(2026, 12, 14, 9, 0); tick()
check("09:00: no greeting", SENT == [])
at(2026, 12, 14, 9, 5); tick()
check("09:05: the quote", len(SENT) == 1 and "— Theta Desk" in SENT[0][1])
at(2026, 12, 14, 9, 15); scan(); tick()
check("09:15: no scan post", len(SENT) == 1)
at(2026, 12, 14, 10, 0); t = directional(); feed.trade_entry(t, 24300, strength="STRONG"); tick()
check("10:00: entry posted", len(SENT) == 2 and "NEW TRADE" in SENT[1][1])
at(2026, 12, 14, 11, 15); snapshot(0.0, t); tick()
check("11:15: no hourly line", len(SENT) == 2)
at(2026, 12, 14, 11, 40); feed.trade_exit(t, 70.0, 11700.0, "TARGET", 24200); tick()
at(2026, 12, 14, 12, 0); t2 = directional(); feed.trade_entry(t2, 24300, strength="MODERATE"); tick()
at(2026, 12, 14, 13, 0); feed.trade_exit(t2, 60.0, 9000.0, "TARGET", 24200); tick()
check("two trades: quote + 2 entries + 2 exits = 5", len(SENT) == 5
      and [("NEW" in x) for _, x in SENT[1:]] == [True, False, True, False], [s[1][:20] for s in SENT])
at(2026, 12, 14, 14, 0); t3 = directional(); feed.trade_entry(t3, 24300, strength="MODERATE"); tick()
check("a third trade is announced too (cap 12)", len(SENT) == 6 and "NEW TRADE" in SENT[5][1])
at(2026, 12, 14, 14, 30); feed.trade_exit(t3, 60.0, 20700.0, "TARGET", 24200); tick()
at(2026, 12, 14, 15, 35); feed.pnl_snapshot(20700.0, None, label="CLOSE"); tick()
check("trade day: no text close (the day card is the summary)", len(SENT) == 7 and not any("Day closed" in x for x in texts()))
cur = json.loads(xp.CURSOR.read_text())
check("…but the day is still recorded for the month total", "2026-12-14" in cur.get("history", {}), cur.get("history"))
reset("lean_busy")
at(2026, 12, 15, 9, 5); tick()
for k, (hh, ex) in enumerate([(10, 10), (11, 11), (12, 12), (13, 13)]):
    at(2026, 12, 15, hh, 0); tb = directional(); feed.trade_entry(tb, 24300, strength="MODERATE"); tick()
    at(2026, 12, 15, ex, 30); feed.trade_exit(tb, 60.0, 9000.0, "TARGET", 24200); tick()
at(2026, 12, 15, 14, 0); tb = directional(); feed.trade_entry(tb, 24300, strength="MODERATE"); tick()
check("busy day (2026-12-15): the 5th trade is still announced", len(SENT) == 10 and "NEW TRADE" in SENT[9][1], len(SENT))
at(2026, 12, 15, 15, 15); feed.trade_exit(tb, 60.0, 9000.0, "PROFIT_LOCK", 24200); tick()
check("…and its exit too (11 text posts, under the cap)", len(SENT) == 11 and "NEW TRADE" not in SENT[10][1], len(SENT))
reset("lean_quiet")
at(2026, 12, 15, 9, 5); tick()
at(2026, 12, 15, 9, 15); scan("NO_SIGNAL", 0); tick()
at(2026, 12, 15, 15, 35); feed.pnl_snapshot(0.0, None, label="CLOSE"); tick()
check("no-trade day: quote + 'Day closed' = 2 posts", len(SENT) == 2 and "Day closed" in SENT[1][1]
      and "No trade today" in SENT[1][1], [s[1][:25] for s in SENT])
reset("lean_one")
at(2026, 12, 16, 9, 5); tick()
at(2026, 12, 16, 10, 0); t = directional(); feed.trade_entry(t, 24300, strength="STRONG"); tick()
at(2026, 12, 16, 11, 0); feed.trade_exit(t, 70.0, 11700.0, "TARGET", 24200); tick()
at(2026, 12, 16, 15, 35); feed.pnl_snapshot(11700.0, None, label="CLOSE"); tick()
check("typical one-trade day: 3 text posts (+ the card = 4)", len(SENT) == 3, [s[1][:20] for s in SENT])

# ── 7c. every trade on X: adds and partial bookings (Rahul, 2026-11-30) ─────
print("every trade: adds and bookings")
reset("every")
at(2026, 12, 17, 9, 5); tick()
at(2026, 12, 17, 10, 0); t = directional(6); feed.trade_entry(t, 24300, strength="STRONG"); tick()
at(2026, 12, 17, 10, 40); t.lots = 12 * LOT; t.entry_premium = 95.0
feed.trade_add(t, 6 * LOT, [{"leg": "CE", "strike": 24500, "price": 90.0}]); tick()
check("add posted at model size: 3 → 6 lots", len(SENT) == 3 and "➕ ADDED" in SENT[2][1]
      and "Sold 3 more lots 24500 CE @ ₹90.00 (+ hedge)" in SENT[2][1] and "Now short 6 lots 24500 CE" in SENT[2][1], SENT[-1])
at(2026, 12, 17, 11, 40); feed.trade_exit(replace(t, lots=4 * LOT), 60.0, 9100.0, "PROFIT_BOOK", 24250); tick()
check("partial booking posted: 2 of 6 model lots, ₹ scaled (9100/4 × 2)", len(SENT) == 4 and "💰 PROFIT BOOKED" in SENT[3][1]
      and "Bought back 2 lots 24500 CE @ ₹60.00" in SENT[3][1] and "Booked +₹4,550" in SENT[3][1]
      and "Still open: 4 lots 24500 CE" in SENT[3][1], SENT[-1])
at(2026, 12, 17, 12, 50); t.lots = 8 * LOT; feed.trade_exit(t, 70.0, 13000.0, "SIGNAL_EXIT", 24260); tick()
check("close: the whole trade's result at model size", len(SENT) == 5 and "TRADE CLOSED" in SENT[4][1]
      and "Trade result: +₹11,050" in SENT[4][1], SENT[-1])
check("owner's real lots and ₹ never posted", not any(x in s_ for s_ in texts() for x in ("12 lots", "9,100", "13,000")))
check("all hashtagged, all within 280", all("#Nifty" in x and xp._weight(x) <= 280 for x in texts()))
reset("every_strangle")
at(2026, 12, 17, 8, 0); tick()
at(2026, 12, 17, 10, 0)
feed.trade_entry(s_, 24300, strength="STRANGLE", strangle={"ce_strike": 24600, "ce_symbol": "C", "ce_price": 45.0,
                                                          "pe_strike": 24000, "pe_symbol": "P", "pe_price": 35.0}); tick()
at(2026, 12, 17, 11, 0); feed.trade_exit(replace(s_, action="STRANGLE_CE", strike=24600), 70.0, -6500.0, "SL_HIT", 24660); tick()
check("strangle: the first leg's stop-out now gets its own post", len(SENT) == 2 and "STOP-LOSS HIT" in SENT[1][1]
      and "Bought back 1 lot 24600 CE @ ₹70.00" in SENT[1][1] and "Still open: 1 lot 24000 PE" in SENT[1][1], SENT[-1])
at(2026, 12, 17, 15, 20); feed.trade_exit(replace(s_, action="STRANGLE_PE", strike=24000), 5.0, 7800.0, "EOD", 24640); tick()
check("…and the close nets both legs", len(SENT) == 3 and "Trade result: +₹325 (1 lot each leg)" in SENT[2][1], SENT[-1])
reset("every_busy")
at(2026, 12, 18, 9, 5); tick()
for i, hh in enumerate((10, 11, 12, 13, 14)):
    at(2026, 12, 18, hh, 0); t = directional(6, strike=24500 + 50 * i); feed.trade_entry(t, 24300, strength="STRONG"); tick()
    at(2026, 12, 18, hh, 20); feed.trade_exit(replace(t, lots=2 * LOT), 70.0, 3900.0, "PROFIT_BOOK", 24250); tick()
    at(2026, 12, 18, hh, 50); t.lots = 4 * LOT; feed.trade_exit(t, 60.0, 5200.0, "TARGET", 24200); tick()
at(2026, 12, 18, 15, 35); feed.pnl_snapshot(0.0, None, label="CLOSE"); tick()
ts_ = texts()
check("busy day: never more than 12 text posts", len(SENT) <= 12, len(SENT))
check("busy day: every announced entry still has its exit",
      sum("NEW TRADE" in x for x in ts_) == sum("TRADE CLOSED" in x for x in ts_) >= 3,
      (sum("NEW TRADE" in x for x in ts_), sum("TRADE CLOSED" in x for x in ts_)))
check("busy day: bookings give way first, exits never do", sum("PROFIT BOOKED" in x for x in ts_) < 5)

# ── 7d. not green by 2 PM: the model trades minimum size too (Rahul, 2026-12-01) ─
print("minimum size after a red morning")
reset("minsize")
at(2026, 12, 21, 9, 5); tick()
at(2026, 12, 21, 14, 30); t = directional(2); feed.trade_entry(t, 24300, strength="STRONG", min_size=True); tick()
e = SENT[-1][1]
check("flagged entry: 1 lot on X, not the strong 3", "Sold 1 lot 24500 CE" in e and "3 lots" not in e, e)
check("…hedge 1 lot too, and the post says why", "Hedge: bought 1 lot 24800" in e and xp.MIN_SIZE_NOTE in e, e)
check("…within 280", xp._weight(e) <= 280, xp._weight(e))
at(2026, 12, 21, 15, 0); feed.trade_exit(t, 120.0, -2600.0, "SL_HIT", 24460); tick()
check("its result is 1 lot's share (−2600 / 2)", "Trade result: −₹1,300 (1 lot)" in SENT[-1][1], SENT[-1][1])
at(2026, 12, 22, 14, 30); t = directional(2); feed.trade_entry(t, 24300, strength="STRONG"); tick()
check("unflagged late entry keeps the model size and no note", "Sold 3 lots" in SENT[-1][1] and xp.MIN_SIZE_NOTE not in SENT[-1][1], SENT[-1][1])
from publish import follow as F_
pos_ = F_.new_position({"position_id": "x", "strength": "STRONG", "structure": "CALL_SELL", "entry_lots": 2, "min_size": True,
                        "legs": [{"leg": "CE", "strike": 24500, "price": 100.0}]})
check("ledger: every plan opens at 1 lot when flagged", pos_["sizes"]["standard"]["n"] == 1 and pos_["sizes"]["small"]["n"] == 1)
check("signal feed writes the flag only when set", '"min_size": true' in feed.OUTBOX.read_text()
      and feed.OUTBOX.read_text().count('"min_size"') == 1)

xp.DAILY_CAP, xp.POST_GREETING, xp.POST_SCAN, xp.POST_HOURLY, xp.CLOSE_ALWAYS = FULL
xp.QUOTE_FROM = xp.QUOTE_UNTIL = xp.dtime(0, 0)

# ── 8. quote chain: close quotes its entry; X refusing a quote falls back to a reply ──
print("quote chain")
check("no quote id → one plain body", xp.link_variants({"text": "t"}, None) == [{"text": "t"}])
check("dry-run id is never quoted", xp.link_variants({"text": "t"}, "dry-seq-3-ENTRY") == [{"text": "t"}])
v = xp.link_variants({"text": "t"}, "123")
check("quote, then reply, then plain", v == [{"text": "t", "quote_tweet_id": "123"},
                                             {"text": "t", "reply": {"in_reply_to_tweet_id": "123"}}, {"text": "t"}], v)


class _R:
    def __init__(self, code, body=None): self.status_code, self._b, self.text = code, body or {}, json.dumps(body or {})
    def json(self): return self._b


class _HTTP:
    def __init__(self, codes): self.codes, self.bodies = list(codes), []
    def post(self, url, json=None, **kw):
        self.bodies.append(json); c = self.codes.pop(0)
        return _R(c, {"data": {"id": "77"}} if c in (200, 201) else {"detail": "no"})


creds = {"api_key": "k", "api_secret": "s", "access_token": "t", "access_secret": "u"}
h = _HTTP([201]); ok = xp.send_json({"text": "x"}, creds, "55", http=h)
check("quote accepted first time", ok == (True, False, "77") and h.bodies == [{"text": "x", "quote_tweet_id": "55"}])
h = _HTTP([400, 201]); ok = xp.send_json({"text": "x"}, creds, "55", http=h)
check("quote refused (400) → posted as a reply", ok[0] and h.bodies[1] == {"text": "x", "reply": {"in_reply_to_tweet_id": "55"}})
h = _HTTP([403, 400, 201]); ok = xp.send_json({"text": "x"}, creds, "55", http=h)
check("quote and reply refused → posted on its own", ok[0] and h.bodies[2] == {"text": "x"})
h = _HTTP([429]); ok = xp.send_json({"text": "x"}, creds, "55", http=h)
check("rate limit → retry later, no fallback post", ok[:2] == (False, True) and len(h.bodies) == 1)
h = _HTTP([401]); ok = xp.send_json({"text": "x"}, creds, "55", http=h)
check("auth error → no fallback, not retried", ok[:2] == (False, False) and len(h.bodies) == 1)

# live run: an announced trade's close quotes the entry post; the day remembers the close id
reset("quote"); QUOTED.clear()
at(2026, 12, 14, 10, 0)
cur = {"seq": 0, "book": {}, "history": {}}
xp._today(cur, CLOCK[0])
day_ev = lambda seq, **kw: {"seq": seq, "ts": CLOCK[0].isoformat(), **kw}
entry = day_ev(1, type="ENTRY", position_id="P1", structure="DIRECTIONAL", strength="MODERATE", spot=26000,
               sl_spot=26100, legs=[{"leg": "CE", "strike": 26100, "price": 80.0, "qty": 130}],
               hedge={"strike": 26700, "price": 5.0})
try:
    xp._handle(entry, cur, CLOCK[0], set(), creds, True, fake_send)
    entry_id = cur["book"]["P1"].get("post_id")
    at(2026, 12, 14, 11, 0)
    exit_ev = day_ev(2, type="EXIT", position_id="P1", structure="DIRECTIONAL", leg="CE", strike=26100,
                     exit_price=40.0, reason="PROFIT_BOOK", points=40.0, position_closed=True, qty=130)
    xp._handle(exit_ev, cur, CLOCK[0], set(), creds, True, fake_send)
    close_id = f"{1000 + len(SENT)}"                     # the fake's id for the last post sent
    check("entry post id kept for the close", entry_id == "1001", entry_id)
    check("close post quotes the entry post", QUOTED.get(close_id) == entry_id, (close_id, QUOTED))
except Exception as e:                                         # noqa: BLE001
    check(f"live quote chain ran ({e!r})", False)

# ── 9. the lean plan that ships (2026-12-17): X flagged the account as spam ─────
print("lean plan: one post per closed trade, no hashtags, no quote, cap 4")
check("shipped defaults: cap 4, no entry posts, no hashtags, no daily quote",
      DEFAULTS == (4, False, False, False), DEFAULTS)
xp.DAILY_CAP, xp.POST_ENTRIES, xp.USE_HASHTAGS, xp.POST_QUOTE = DEFAULTS
xp.POST_GREETING = xp.POST_SCAN = xp.POST_HOURLY = xp.CLOSE_ALWAYS = False
xp.POST_ADDS, xp.POST_PARTIALS = ALL_TRADES
xp.QUOTE_FROM, xp.QUOTE_UNTIL = QUOTE_WINDOW
reset("lean_new")
at(2026, 12, 18, 9, 5); tick()
check("09:05: no quote post", SENT == [])
outcomes = [("TARGET", 70.0, 11700.0), ("PROFIT_LOCK", 80.0, 4000.0), ("SL_HIT", 140.0, -7000.0), ("SIGNAL_EXIT", 95.0, 600.0)]
for i, (hh, (why, px, pnl)) in enumerate(zip((10, 11, 12, 13), outcomes)):
    at(2026, 12, 18, hh, 0); t = directional(6, strike=24500 + 50 * i); feed.trade_entry(t, 24300, strength="STRONG"); tick()
    n_before = len(SENT)
    check(f"{hh}:00 entry: nothing posted", len(SENT) == (i if i else 0), len(SENT))
    at(2026, 12, 18, hh, 40); feed.trade_exit(t, px, pnl, why, 24250); tick()
    check(f"{hh}:40 {why}: one post at close", len(SENT) == i + 1, [x[:30] for x in texts()])
ts_ = texts()
check("each ending has its own wording",
      "Target reached" in ts_[0] and "profit lock" in ts_[1] and "Stop-loss hit" in ts_[2] and "signal turned" in ts_[3], [x[:40] for x in ts_])
check("a post says what was sold, the exit and the result at model size (strong = 3 lots)",
      "24500 CE short (10:00–10:40)" in ts_[0] and "Sold @ ₹100.00" in ts_[0] and "out @ ₹70.00" in ts_[0]
      and "+₹11,700" not in ts_[0] and "3 lots, 3/2/1 plan" in ts_[0], ts_[0])
check("stop-loss post names the spot level that was crossed", "spot went through 24,450" in ts_[2], ts_[2])
check("no hashtags, no 'NEW TRADE' / 'TRADE CLOSED' template, all within 280",
      not any("#" in x or "NEW TRADE" in x or "TRADE CLOSED" in x for x in ts_) and all(xp._weight(x) <= 280 for x in ts_), ts_)
at(2026, 12, 18, 14, 0); t = directional(6, strike=24700); feed.trade_entry(t, 24300, strength="STRONG"); tick()
at(2026, 12, 18, 14, 40); feed.trade_exit(t, 70.0, 5000.0, "EOD_FLATTEN", 24250); tick()
check("a 5th trade is past the cap of 4: not posted (Telegram and the day card still show it)", len(SENT) == 4, len(SENT))
at(2026, 12, 18, 15, 35); feed.pnl_snapshot(0.0, None, label="CLOSE"); tick()
check("trade day: no text close", len(SENT) == 4 and "2026-12-18" in json.loads(xp.CURSOR.read_text()).get("history", {}))
reset("lean_strangle")
at(2026, 12, 21, 8, 0); tick()
at(2026, 12, 21, 10, 0)
feed.trade_entry(s_, 24300, strength="STRANGLE", strangle={"ce_strike": 24600, "ce_symbol": "C", "ce_price": 45.0,
                                                          "pe_strike": 24000, "pe_symbol": "P", "pe_price": 35.0}); tick()
at(2026, 12, 21, 11, 0); feed.trade_exit(replace(s_, action="STRANGLE_CE", strike=24600), 70.0, -6500.0, "SL_HIT", 24660); tick()
at(2026, 12, 21, 15, 20); feed.trade_exit(replace(s_, action="STRANGLE_PE", strike=24000), 5.0, 7800.0, "EOD", 24640); tick()
check("strangle: entry and the first leg's stop are silent; ONE post when the last leg closes, netting both",
      len(SENT) == 1 and SENT[0][1].startswith("Strangle 24600 CE + 24000 PE is closed")
      and "Sold CE @ ₹45.00 and PE @ ₹35.00" in SENT[0][1] and "1 lot each leg" in SENT[0][1] and "+₹325" in SENT[0][1], SENT)

# ── 10. manual mode: drafts to Telegram with a Post-on-X button, never the X API ─────
print("manual mode (X_MODE=manual)")
import requests as _rq


class FakeTG:
    def __init__(self, status=200, boom=None):
        self.calls, self.status, self.boom = [], status, boom

    def post(self, url, data=None, files=None, timeout=None, **kw):
        self.calls.append((url, data, files))
        if self.boom:
            raise self.boom
        st = self.status

        class R:
            status_code = st
            def json(s):
                return {"ok": True, "result": {"message_id": 100 + len(self_.calls)}} if st == 200 else {"ok": False, "description": "bad"}
        self_ = self
        return R()


xp.ENV_FILE = TMP / "x_manual.env"
xp.DRAFT_ENV = TMP / "draft.env"
xp.ENV_FILE.write_text("X_MODE=manual\n")
check("manual mode with no draft bot configured → dry run (nothing sent anywhere)", xp.load_env()[1] is False and xp.MANUAL)
xp.DRAFT_ENV.write_text("TELEGRAM_BOT_TOKEN=123:SECRETTOKEN\nTELEGRAM_CHAT_ID=77\n")
creds_, live_ = xp.load_env()
check("manual mode needs only the draft bot, no X keys; no planned delay; no cap",
      live_ is True and xp.MANUAL and xp.DELAY_MIN == 0 and xp._cap() == xp.MANUAL_CAP, (live_, xp.DELAY_MIN))
tg = FakeTG()
text = "Target reached on the Nifty 24500 CE short (10:00–10:40).\nSold @ ₹100.00; out @ ₹70.00 (+25.0 pts).\nResult +₹11,700 on 3 lots, 3/2/1 plan."
ok, retry, mid = xp.send_draft(text, {}, None, http=tg)
url, data, _f = tg.calls[0]
btn = json.loads(data["reply_markup"])["inline_keyboard"][0][0]
check("draft: sendMessage to the draft chat, text exactly as it would be posted, no parse mode",
      ok and url.endswith("/sendMessage") and "SECRETTOKEN" in url and data["chat_id"] == "77" and data["text"] == text
      and "parse_mode" not in data, (url[-12:], data))
check("draft: the button opens the X composer with exactly that text",
      btn["text"] == "Post on X" and btn["url"].startswith("https://x.com/intent/post?text=")
      and urllib.parse.unquote(btn["url"].split("text=", 1)[1]) == text, btn)
long_text = "₹" * 270
check("a text too long for a URL button is still sent, just without the button",
      xp.intent_url(long_text) is None and "reply_markup" not in xp._draft_data(long_text, "text"))
check("Telegram 500 → retry later; 400 → give up",
      xp.send_draft(text, {}, None, http=FakeTG(500))[:2] == (False, True) and xp.send_draft(text, {}, None, http=FakeTG(400))[:2] == (False, False))
res = xp.send_draft(text, {}, None, http=FakeTG(boom=_rq.ConnectionError("HTTPSConnectionPool bot123:SECRETTOKEN/sendMessage")))
check("a network error is retryable and never carries the bot token", res[:2] == (False, True) and "SECRETTOKEN" not in res[2], res)
tg = FakeTG()
check("photo draft: sendPhoto with the card and the post text as caption",
      xp.send_draft_photo(b"\x89PNG", "caption", http=tg).isdigit() and tg.calls[0][0].endswith("/sendPhoto")
      and tg.calls[0][1]["caption"] == "caption" and "photo" in tg.calls[0][2])
# three versions of each closed-trade post: the same facts, different words
F_ = xp.F
def _pos(structure="CALL_SELL"):
    legs = [{"leg": "CE", "strike": 24500, "price": 100.0, "symbol": "S"}]
    if structure == "STRANGLE":
        legs = [{"leg": "CE", "strike": 24600, "price": 45.0, "symbol": "C"}, {"leg": "PE", "strike": 24000, "price": 35.0, "symbol": "P"}]
    return F_.new_position({"position_id": "x", "strength": "STRONG", "structure": structure, "entry_lots": 6, "legs": legs,
                            "sl_spot": 24450, "sl_spot_put": 23950, "ts": "2026-12-22T10:00:00+05:30"})
def _exit(reason, leg="CE"):
    return {"type": "EXIT", "ts": "2026-12-22T15:25:00+05:30", "leg": leg, "strike": 24500, "exit_price": 92.15,
            "points": -10.6 if reason in ("SL_HIT", "EOD_FLATTEN") else 10.6, "reason": reason}
bad = []
seen_reasons = ("TARGET", "PROFIT_LOCK", "PROFIT_BOOK", "SL_HIT", "SIGNAL_EXIT", "EOD_FLATTEN", "MANUAL_EXIT")
for structure in ("CALL_SELL", "STRANGLE"):
    for r in seen_reasons:
        vs = xp.closed_variants(_exit(r), _pos(structure), -1378 if r in ("SL_HIT", "EOD_FLATTEN") else 1378, 2, False)
        facts = ["₹92.15", "3/2/1 plan", "10:00", "15:25", "10.6 pts", "1,378"] + (["₹100.00"] if structure == "CALL_SELL" else ["₹45.00", "₹35.00"])
        if r == "SL_HIT" and structure == "CALL_SELL":
            facts.append("24,450")
        ok_ = (len(vs) == 3 and len(set(vs)) == 3 and all(xp._weight(v) <= 280 and "…" not in v and "#" not in v for v in vs)
               and all(all(f in v for f in facts) for v in vs))
        if not ok_:
            bad.append((structure, r, [[f for f in facts if f not in v] for v in vs], [xp._weight(v) for v in vs]))
check("every ending, directional and strangle: 3 different wordings, same facts (entry, exit, points, ₹, times, plan), ≤280, no hashtags",
      not bad, bad)
check("the loss is not softened: a stop-loss version says stop-loss / stopped out and the minus figures",
      all(("Stop-loss" in v or "Stopped out" in v) and "−₹1,378" in v and "−10.6 pts" in v
          for v in xp.closed_variants(_exit("SL_HIT"), _pos(), -1378, 2, False)))
vs = xp.closed_variants(_exit("TARGET"), _pos(), 1378, 2, False)
tg = FakeTG()
ok, retry, mid = xp.send_draft(vs[0], {}, None, variants=vs, http=tg)
data = tg.calls[0][1]
row = json.loads(data["reply_markup"])["inline_keyboard"][0]
check("draft with versions: one message showing all three, three buttons, each opening X with its own version",
      ok and all(f"Version {i}\n{v}" in data["text"] for i, v in enumerate(vs, 1)) and [b["text"] for b in row] == ["Post v1", "Post v2", "Post v3"]
      and all(urllib.parse.unquote(b["url"].split("text=", 1)[1]) == v for b, v in zip(row, vs)), (data["text"][:80], row))
# end to end: the poster in manual mode sends every closed trade (no cap of 4), through the default poster
tg = FakeTG()
real_requests = xp.requests
xp.requests = type("R", (), {"post": staticmethod(tg.post), "RequestException": _rq.RequestException})
xp.DAILY_CAP, xp.POST_ENTRIES, xp.USE_HASHTAGS, xp.POST_QUOTE = DEFAULTS
reset("manual_day")
at(2026, 12, 22, 8, 0); xp.run_once({}, True, now=CLOCK[0])
for i, hh in enumerate((10, 11, 12, 13, 14, 15)):
    at(2026, 12, 22, hh, 0); t = directional(6, strike=24500 + 50 * i); feed.trade_entry(t, 24300, strength="STRONG")
    xp.run_once({}, True, now=CLOCK[0])
    at(2026, 12, 22, hh, 20); feed.trade_exit(t, 70.0, 3000.0, "TARGET", 24250); xp.run_once({}, True, now=CLOCK[0])
check("manual: all 6 closed trades are sent as drafts (the cap of 4 is an API-mode rule); entries are not",
      len(tg.calls) == 6 and all(c[0].endswith("/sendMessage") for c in tg.calls), len(tg.calls))
check("…each with three versions and three buttons", all("Version 3" in c[1]["text"] and len(json.loads(c[1]["reply_markup"])["inline_keyboard"][0]) == 3
                                                          for c in tg.calls))
xp.requests = real_requests
xp.ENV_FILE.write_text("X_LIVE=0\n"); xp.load_env()
check("back to API mode when X_MODE is not manual", xp.MANUAL is False and xp._cap() == xp.DAILY_CAP)
xp.DAILY_CAP, xp.POST_ENTRIES, xp.USE_HASHTAGS, xp.POST_QUOTE = LEAN[0], True, True, True

# ── 7. credentials ────────────────────────────────────────────────────────────
print("credentials")
xp.ENV_FILE = TMP / "x.env"
for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET", "X_LIVE"):
    os.environ.pop(k, None)
xp.ENV_FILE.write_text("X_API_KEY=a\nX_API_SECRET=b\nX_ACCESS_TOKEN=c\nX_ACCESS_SECRET=d\n")
check("keys present but X_LIVE unset → dry run", xp.load_env()[1] is False)
xp.ENV_FILE.write_text("X_API_KEY=a\nX_API_SECRET=b\nX_ACCESS_TOKEN=c\nX_ACCESS_SECRET=\nX_LIVE=1\n")
check("X_LIVE=1 with a missing key → still dry run", xp.load_env()[1] is False)
xp.ENV_FILE.write_text("X_API_KEY=a\nX_API_SECRET=b\nX_ACCESS_TOKEN=c\nX_ACCESS_SECRET=d\nX_LIVE=1\n")
check("all keys + X_LIVE=1 → live", xp.load_env()[1] is True)

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
