"""
Offline tests for the Telegram service (publish/telegram_live.py) and the shared whole-lot ledger
(publish/follow.py). Nothing reaches Telegram or Zerodha: both are faked, the clock is simulated,
and every file lives in a temp dir.

The main scenario replays Rahul's REAL trades of 26 Nov 2026 (both entries were margin-cut to 2 lots):
  10:30 CALL_SELL 26000 MODERATE, 2 lots @167.80 → 12:00 trailing lock, net −₹812
  12:15 CALL_SELL 26000 STRONG,   2 lots @180.00 → 14:00 book 1 lot +₹5,346 → 14:45 last lot +₹1,732
Run from the repo root:   python3 tests/test_telegram_live.py          (add -v to print messages)
"""
import json, os, re, sys, tempfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, os.getcwd())
os.environ["TELEGRAM_BOT_TOKEN"] = os.environ["TELEGRAM_CHAT_ID"] = ""
from publish import signal_feed as feed, x_poster as X, telegram_live as T, follow as F
from signals.trade_monitor import TradeState

VERBOSE = "-v" in sys.argv
TMP = Path(tempfile.mkdtemp())
LOT = feed.NIFTY_LOT_SIZE
IST = X.IST
PASS, FAIL = [], []
CLOCK = [datetime(2026, 11, 27, 8, 0, tzinfo=IST)]
feed._now = lambda: CLOCK[0]
X.now_ist = lambda: CLOCK[0]                     # the bot's access clock follows the simulated clock too
X.DELAY_MIN = 0                                  # X's own delay is tested in test_x_poster.py
X.CLOSE_ALWAYS = True                            # keep the text close so its total can be checked against the channel
X.HOLIDAYS_FILE = TMP / "holidays.txt"
X.HOLIDAYS_FILE.write_text("2026-12-25\n")
CH = "@ThetaDeskLive"


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok  " if cond else "  FAIL") + f"  {name}" + (f"   — {detail}" if detail and not cond else ""))


class FakeTG(T.TG):
    def __init__(self):
        super().__init__("TEST")
        self.username = "ThetaDeskBot"
        self.sent, self.fail_next = [], {}

    def call(self, method, **p):
        if method == "sendMessage":
            chat = str(p["chat_id"])
            if self.fail_next.get(chat):
                code = self.fail_next[chat].pop(0)
                if not self.fail_next[chat]:
                    del self.fail_next[chat]
                return {"ok": False, "error_code": code, "description": "fake"}
            self.sent.append((CLOCK[0].strftime("%H:%M"), chat, p["text"], p.get("reply_markup")))
        return {"ok": True, "result": {}}


OWNER = "900"


def reset(tag, live=True, delay=0):
    feed.OUTBOX = T.OUTBOX = TMP / f"{tag}_outbox.jsonl"
    feed.STATE = TMP / f"{tag}_feed.json"
    T.STATE, T.SUBS, T.DRYRUN_LOG = TMP / f"{tag}_tg.json", TMP / f"{tag}_subs.json", TMP / f"{tag}_dry.log"
    feed._mark = None
    tg = FakeTG()
    return tg, T.Publisher(tg, {"channel": CH, "live": live, "token": "TEST", "delay_min": delay, "owner_id": OWNER,
                                "trial_delay_min": 0})      # the 5-min free-month delay has its own section


def at(d, hh, mm):
    CLOCK[0] = datetime(2026, 11, d, hh, mm, tzinfo=IST) if d > 0 else CLOCK[0]


def msgs(tg, chat):
    """What the user reads: the HTML-escaped text as sent, with &amp; shown as &."""
    return [m[2].replace("&amp;", "&") for m in tg.sent if m[1] == chat]


def call_sell(lots, strike=26000, prem=180.0, hedge=27050, hprem=5.0, sl=26050):
    return TradeState(action="CALL_SELL", strike=strike, symbol=f"NIFTY26D01{strike}CE", entry_time=CLOCK[0],
                      entry_premium=prem, entry_spot=25945, sl_spot_level=sl, expiry="01-Dec-2026",
                      lots=lots * LOT, hedge_symbol=f"NIFTY26D01{hedge}CE", hedge_strike=hedge, hedge_entry_premium=hprem)


def subscribe(chat, plan, name="A"):
    T.reply_for("/start", chat, name, {"channel": CH})
    T.on_callback(f"plan:{plan}", chat)


# ── 1. the shared ledger on its own ───────────────────────────────────────────
print("whole-lot ledger")
check("target: exact half rounds DOWN (book the extra lot)", F.target(3, 1, 2) == 1 and F.target(5, 1, 2) == 2)
check("target: never below 1 while the owner holds", F.target(1, 1, 6) == 1 and F.target(2, 1, 6) == 1)
check("target: 0 once the owner is flat", F.target(3, 0, 2) == 0)
check("target: proportional adds", F.target(3, 12, 6) == 6 and F.target(2, 6, 4) == 3)

# ── 2. Rahul's real day, through the channel and DMs ──────────────────────────
print("real day: 26 Nov trades replayed on Fri 27 Nov")
tg, pub = reset("real")
at(27, 8, 0); pub.run_once(CLOCK[0])                             # service already running
subscribe("111", "small", "Asha"); subscribe("222", "standard", "Ravi")
at(27, 9, 15)
feed.scan_result(NS(action="CALL_SELL", strength="MODERATE", score=2, pcr=0.84, resistance_level=25966,
                    support_level=25680, call_wall=26000, put_wall=25500), 25917)
pub.run_once(CLOCK[0])
check("09:15 first scan → channel only", len(msgs(tg, CH)) == 1 and "First scan 09:15" in msgs(tg, CH)[0]
      and not msgs(tg, "111"), msgs(tg, CH))

at(27, 10, 30); t1 = call_sell(2, prem=167.80, hedge=27100, hprem=5.30, sl=26020)
feed.trade_entry(t1, 25917, strength="MODERATE"); pub.run_once(CLOCK[0])
ch = msgs(tg, CH)[-1]
check("channel entry: moderate → 2 lots (owner filled 2 of 4)", "Sell <b>2 lots</b> 26000 CE @ ₹167.80" in ch
      and "Hedge: buy <b>2 lots</b> 27100 CE" in ch and "above 26,020" in ch, ch)
btn = [m[3] for m in tg.sent if m[1] == CH][-1]
check("every channel post carries the bot button (deep link)", all(
      m[3] and m[3]["inline_keyboard"][0][0]["url"] == "https://t.me/ThetaDeskBot?start=channel"
      for m in tg.sent if m[1] == CH), btn)
check("DMs don't carry it", all(m[3] is None for m in tg.sent if m[1] != CH))
txt, _ = T.reply_for("/start channel", "777", "Kiran", {"channel": CH})
check("deep link '/start channel' gets the welcome", "Welcome, Kiran" in txt)
check("small DM: 1 lot", "Sell <b>1 lot</b> 26000 CE" in msgs(tg, "111")[-1], msgs(tg, "111")[-1])
check("standard DM: 2 lots", "Sell <b>2 lots</b> 26000 CE" in msgs(tg, "222")[-1])

at(27, 12, 0); feed.trade_exit(t1, 172.80, -812.0, "PROFIT_LOCK", 25935); pub.run_once(CLOCK[0])
ch = msgs(tg, CH)[-1]
check("trade 1 closed: buy back 2 lots, −₹812 at 2 lots", "TRADE CLOSED" in ch and "Buy back <b>2 lots</b>" in ch
      and "Trade result: <b>−₹812</b> (2 lots)" in ch, ch)
check("small DM: −₹406 at 1 lot", "Trade result: <b>−₹406</b> (1 lot)" in msgs(tg, "111")[-1], msgs(tg, "111")[-1])

at(27, 12, 15); t2 = call_sell(2)
feed.trade_entry(t2, 25945, strength="STRONG"); pub.run_once(CLOCK[0])
check("trade 2: strong → 3 lots on the channel (owner filled 2 of 6)", "Sell <b>3 lots</b> 26000 CE @ ₹180.00" in msgs(tg, CH)[-1]
      and "strong signal" in msgs(tg, CH)[-1], msgs(tg, CH)[-1])

at(27, 13, 15); feed.mark(6000.0, 25850); feed.pnl_snapshot(-812.0, t2); pub.run_once(CLOCK[0])
ch = msgs(tg, CH)[-1]
check("hourly: −₹812 booked + open 6000/2×3 = +₹9,000 → +₹8,188", "Day P&L: <b>+₹8,188</b>" in ch
      and "Open +₹9,000" in ch, ch)

at(27, 14, 0); feed.trade_exit(replace(t2, lots=1 * LOT), 96.20, 5346.0, "PROFIT_BOOK", 25780); pub.run_once(CLOCK[0])
ch, small = msgs(tg, CH)[-1], msgs(tg, "111")[-1]
check("owner books 1 of 2: channel books 2 of 3 (the extra lot), +₹10,692", "Buy back <b>2 lots</b>" in ch
      and "Booked: +₹10,692" in ch and "<b>1 lot</b> still open" in ch, ch)
check("small follower holds its single lot", "No action at your size — keep your 1 lot" in small, small)

at(27, 14, 45); t2.lots = 1 * LOT; feed.trade_exit(t2, 151.25, 1732.0, "PROFIT_LOCK", 25908); pub.run_once(CLOCK[0])
ch, small = msgs(tg, CH)[-1], msgs(tg, "111")[-1]
check("trade 2 result at 3 lots: 2×5,346 + 1×1,732 = +₹12,424", "Trade result: <b>+₹12,424</b> (3 lots)" in ch, ch)
check("small: closes its lot at the last exit, +₹1,732", "Buy back <b>1 lot</b>" in small and "+₹1,732</b> (1 lot)" in small, small)

at(27, 15, 35); feed.pnl_snapshot(6266.0, None, label="CLOSE"); pub.run_once(CLOCK[0])
ch = msgs(tg, CH)[-1]
check("channel close: +₹11,612, 2 trades", "Day P&L: <b>+₹11,612</b>" in ch and "Trades: 2 · ✅ 1 · ❌ 1" in ch
      and "Best +₹12,424 · Worst −₹812" in ch, ch)
check("personal close (small): −406 + 1,732 = +₹1,326", "Your day" in msgs(tg, "111")[-1]
      and "+₹1,326" in msgs(tg, "111")[-1], msgs(tg, "111")[-1])
check("owner's real figures never shown (₹6,266 day, ₹7,078 trade)",
      not any(x in m[2] for m in tg.sent for x in ("6,266", "7,078", "5,346</")))
if VERBOSE:
    print("\n" + "\n\n".join(f"[{a} → {c}]\n{t}" for a, c, t, _ in tg.sent) + "\n")

# ── 3. X shows the same rupees as the channel ─────────────────────────────────
print("X and Telegram agree")
X.OUTBOX, X.CURSOR, X.DRYRUN_LOG = T.OUTBOX, TMP / "real_xcursor.json", TMP / "real_xdry.log"
xsent = []
CLOCK[0] = datetime(2026, 11, 27, 8, 0, tzinfo=IST)
X.run_once({}, True, poster=lambda t, c: (xsent.append(t) or (True, False, "id")), now=CLOCK[0])
X.CURSOR.write_text(json.dumps({"seq": 0, "book": {}, "history": {}}))       # replay today's outbox into X
CLOCK[0] = datetime(2026, 11, 27, 15, 40, tzinfo=IST)
X.run_once({}, True, poster=lambda t, c: (xsent.append(t) or (True, False, "id")), now=CLOCK[0])
check("X trade 2 result = channel's +₹12,424", any("Trade result: +₹12,424 (3 lots)" in t for t in xsent), xsent)
check("X day close = channel's +₹11,612", any("Day P&L: +₹11,612" in t for t in xsent), [t[:60] for t in xsent])

# ── 4. the bot's buttons ──────────────────────────────────────────────────────
print("bot buttons")
tg, pub = reset("bot")
at(27, 8, 0); pub.run_once(CLOCK[0])
txt, kb = T.reply_for("hello", "333", "Meera", {"channel": CH})
check("anyone who messages is welcomed and offered sizes, Small first", "Welcome, Meera" in txt and "Pick your size" in txt
      and kb["inline_keyboard"][0][0]["callback_data"] == "plan:small"
      and kb["inline_keyboard"][1][0]["callback_data"] == "plan:standard", txt)
check("welcome: capital guidance, 1% aim, watch first, paid plan only when confident",
      "₹2 lakh → Small · 1 lot" in txt and "₹1.05–1.1 lakh" in txt and "₹5 lakh → Standard · 3/2/1" in txt
      and "about 1% of capital" in txt and "Follow the trades for a few weeks" in txt
      and "paid plan only once you're confident" in txt, txt)
J = TMP / "journal.csv"
J.write_text("lots,net_pnl\n" + "".join(f"65,{p}\n" for p in [1500] * 18 + [-800, -2841, -1000]))
T._stats_cache.clear()
s = T.risk_stats(J)
check("risk stats from the journal, per lot", s == {"trades": 21, "avg_loss": (-800 - 2841 - 1000) / 3, "worst": -2841, "over_2000": 1}, s)
T._paths.JOURNAL_FILE = J; T._stats_cache.clear()
txt2 = T.welcome_text("Meera", CH)
check("welcome shows the real record next to the 1% aim", "over 21 trades" in txt2 and "₹1,547 per lot on average" in txt2
      and "the worst cost ₹2,841" in txt2, txt2)
real_logs = T._paths.LOGS_DIR
T._paths.LOGS_DIR = TMP                                   # never the real logs (on the server the page IS published)
check("no track-record line before the page is published", "Every trade, wins and losses" not in T.welcome_text("Meera", CH))
(TMP / "telegraph.json").write_text(json.dumps({"url": "https://telegra.ph/Theta-Desk--live-track-record-11-26"}))
check("published: welcome links the track record", "📊 Every trade, wins and losses: https://telegra.ph/Theta-Desk--live-track-record-11-26"
      in T.welcome_text("Meera", CH))
T._paths.LOGS_DIR = real_logs
J.write_text("lots,net_pnl\n65,-500\n"); T._stats_cache.clear()
check("too few trades: no record line rather than a misleading one", "Our record" not in T.welcome_text("M", CH))
check("…and starts on Standard with alerts on", T.load_subs()["333"]["plan"] == "standard" and T.load_subs()["333"]["alerts"])
check("size button → Small", "Small · 1 lot" in T.on_callback("plan:small", "333") and T.load_subs()["333"]["plan"] == "small")
txt, _ = T.reply_for("📍 Trade & SL", "333", "Meera", {})
check("no open trade: says when trading happens", "No open trade" in txt and "10:00" in txt, txt)
at(27, 10, 0); t = call_sell(4, prem=150.0); feed.trade_entry(t, 25900, strength="STRONG"); pub.run_once(CLOCK[0])
txt, _ = T.reply_for("📍 Trade & SL", "333", "Meera", {})
check("open trade at your size + stop", "Short <b>1 lot</b> 26000 CE" in txt and "Stop: exit if Nifty spot goes above 26,050" in txt, txt)


class FakeKite:
    def __init__(self):
        self.orders = None

    def basket_order_margins(self, orders, consider_positions=False, mode=None):
        self.orders = orders
        return {"final": {"total": 31234.5 * orders[0]["quantity"] / 65}}


fk = FakeKite()
T._kite = lambda: fk
T._margin_cache.clear()
txt, _ = T.reply_for("💰 Margin", "333", "Meera", {})
check("margin: Zerodha's figure for your lots, hedge bought first", "₹31,234" in txt and "1 lot" in txt
      and [o["transaction_type"] for o in fk.orders] == ["BUY", "SELL"] and fk.orders[1]["quantity"] == 65, txt)
T.on_callback("plan:standard", "333"); T._margin_cache.clear()
txt, _ = T.reply_for("💰 Margin", "333", "Meera", {})
check("standard plan: 3 lots (strong)", "3 lots" in txt and "₹93,704" in txt and fk.orders[1]["quantity"] == 195, txt)
T._kite = lambda: (_ for _ in ()).throw(RuntimeError("today's Zerodha login hasn't happened yet"))
T._margin_cache.clear()
txt, _ = T.reply_for("💰 Margin", "333", "Meera", {})
check("margin unavailable: says so, no crash", "Couldn't get live margin" in txt, txt)
txt, _ = T.reply_for("🧾 Charges", "333", "Meera", {})
c = T.charges_for(F.new_position({"legs": [{"leg": "CE", "strike": 26000, "price": 150.0}], "entry_lots": 4,
                                  "strength": "STRONG", "structure": "CALL_SELL",
                                  "hedge": {"strike": 27050, "symbol": "H", "price": 5.0}}), 3)
check("charges: 4 orders, ₹80 brokerage, STT on sells only", c["orders"] == 4 and c["brokerage"] == 80
      and abs(c["stt"] - (150 + 5) * 195 * 0.001) < 1e-6, c)
check("charges reply shows the total as an estimate", f"Total ≈ ₹{c['total']:,.0f}" in txt and "Estimate" in txt, txt)
txt, _ = T.reply_for("🔔 Alerts", "333", "Meera", {})
check("alerts toggle off", "off" in txt and T.load_subs()["333"]["alerts"] is False)
at(27, 11, 0); feed.trade_exit(t, 100.0, 13000.0, "TARGET", 25800); pub.run_once(CLOCK[0])
check("alerts off → no DM", not msgs(tg, "333")[-1:] or "TRADE CLOSED" not in (msgs(tg, "333") or [""])[-1])
txt, _ = T.reply_for("📈 P&L", "333", "Meera", {})
check("P&L at your size: 13000/(4×65) × 65 × 3 = +₹9,750", "Today: <b>+₹9,750</b>" in txt, txt)

# ── 5. delivery rules ─────────────────────────────────────────────────────────
print("delivery")
tg, pub = reset("deliv")
at(27, 8, 0); pub.run_once(CLOCK[0])
subscribe("444", "small"); subscribe("555", "small")
tg.fail_next = {CH: [429], "555": [403]}
at(27, 10, 0); feed.trade_entry(call_sell(2), 25900, strength="MODERATE")
pub.run_once(CLOCK[0])
check("channel 429: DM still goes out at once, channel post stays queued",
      len(msgs(tg, "444")) == 1 and not msgs(tg, CH) and len(json.loads(T.STATE.read_text())["channel_queue"]) == 1)
pub.run_once(CLOCK[0])
check("retried: channel once, DM not repeated", len(msgs(tg, CH)) == 1 and len(msgs(tg, "444")) == 1)
check("user who blocked the bot (403) is switched off", T.load_subs()["555"].get("blocked") is True)
check("safe_html escapes P&L but keeps tags and entities",
      T.safe_html("<b>P&L</b> &amp; &lt;") == "<b>P&amp;L</b> &amp; &lt;")
check("every message would parse: no bare '&'",
      all("&" not in T.safe_html(m[2]).replace("&amp;", "").replace("&lt;", "").replace("&gt;", "") for m in tg.sent))

tg, pub = reset("dry", live=False)
at(27, 8, 0); pub.run_once(CLOCK[0]); subscribe("666", "small")
at(27, 10, 0); feed.trade_entry(call_sell(2), 25900, strength="STRONG"); pub.run_once(CLOCK[0])
check("dry run: nothing sent, channel + DM text in the log", tg.sent == []
      and "Sell <b>3 lots</b>" in T.DRYRUN_LOG.read_text() and "Sell <b>1 lot</b>" in T.DRYRUN_LOG.read_text())

tg, pub = reset("hol")
CLOCK[0] = datetime(2026, 12, 25, 8, 0, tzinfo=IST); pub.run_once(CLOCK[0])
CLOCK[0] = datetime(2026, 12, 25, 10, 0, tzinfo=IST); feed.trade_entry(call_sell(2), 25900); pub.run_once(CLOCK[0])
check("NSE holiday: nothing posted", tg.sent == [])

tg, pub = reset("first")
at(27, 10, 0); feed.trade_entry(call_sell(2), 25900)
pub.run_once(CLOCK[0])
check("first start replays nothing", tg.sent == [] and json.loads(T.STATE.read_text())["seq"] == 1)

# ── 6. access: free month, then paid ─────────────────────────────────────────
print("access rules")
from publish import access as A
now = datetime(2026, 12, 1, 10, 0, tzinfo=IST)
sub = {"joined": now.isoformat()}
A.ensure_trial(sub, now)
check("trial = 30 days from joining", A.access_until(sub) == datetime(2026, 12, 31, 10, 0, tzinfo=IST)
      and A.status(sub, now) == "trial" and A.days_left(sub, now) == 30)
later = datetime(2026, 12, 31, 10, 0, tzinfo=IST)
check("expired at the end", A.status(sub, later) == "expired" and A.days_left(sub, later) == 0)
check("owner never expires", A.status(sub, datetime(2030, 1, 1, tzinfo=IST), is_owner=True) == "owner")
A.add_paid(sub, datetime(2026, 12, 20, tzinfo=IST), 1, 999, "owner")
check("paying during the trial adds a month after the trial end", A.access_until(sub) == datetime(2027, 1, 30, 10, 0, tzinfo=IST)
      and A.status(sub, datetime(2027, 1, 5, tzinfo=IST)) == "paid", A.access_until(sub))
A.add_paid(sub, datetime(2027, 3, 1, tzinfo=IST), 2, 1998, "owner")
check("paying after expiry starts from the payment day", A.access_until(sub) == datetime(2027, 4, 30, tzinfo=IST))
check("payments recorded", [p["amount"] for p in sub["payments"]] == [999, 1998])
A.revoke(sub, datetime(2027, 3, 5, tzinfo=IST))
check("revoke ends access now", A.status(sub, datetime(2027, 3, 5, 0, 1, tzinfo=IST)) == "expired")
subs_ = {"1": {"name": "Asha", "username": "asha_k"}, "2": {"name": "Ashok"}, "3": {"name": "Ravi"}}
check("find: id, @username, name prefix, ambiguity",
      A.find(subs_, "3") == ["3"] and A.find(subs_, "@asha_k") == ["1"] and A.find(subs_, "rav") == ["3"]
      and sorted(A.find(subs_, "ash")) == ["1", "2"] and A.find(subs_, "zz") == [])
n = {"joined": datetime(2026, 12, 1, 10, 0, tzinfo=IST).isoformat()}
A.ensure_trial(n, now)
seq = [(datetime(2026, 12, 25, 10, 0, tzinfo=IST), None), (datetime(2026, 12, 26, 11, 0, tzinfo=IST), 5),
       (datetime(2026, 12, 26, 15, 0, tzinfo=IST), None), (datetime(2026, 12, 30, 23, 0, tzinfo=IST), None),
       (datetime(2026, 12, 31, 9, 30, tzinfo=IST), 1), (datetime(2026, 12, 31, 12, 0, tzinfo=IST), 0),
       (datetime(2027, 1, 2, 10, 0, tzinfo=IST), None)]
got = [A.due_notice(n, t) for t, _ in seq]
check("reminders: 5 days, never at night, 1 day, then the expiry notice once",
      got == [e for _, e in seq], got)

print("bot access flow")
tg, pub = reset("access")
CLOCK[0] = datetime(2026, 12, 1, 9, 0, tzinfo=IST); pub.run_once(CLOCK[0])
side = []
send = lambda cid, text, markup=None: side.append((cid, text, markup))
ST = {"channel": CH, "owner_id": OWNER, "delay_min": 15}
txt, kb = T.reply_for("/start", "501", "Asha", ST, "asha_k", send)
check("new user: welcome + free access line", "Free access until <b>31 Dec 2026</b> (30 days left)" in txt, txt[-120:])
T.reply_for("/start", OWNER, "Rahul", ST, "", send)
CLOCK[0] = datetime(2026, 12, 1, 10, 0, tzinfo=IST)
feed.trade_entry(call_sell(2), 25900, strength="STRONG"); pub.run_once(CLOCK[0])
check("in trial: live DM", any("NEW TRADE" in m for m in msgs(tg, "501")))
CLOCK[0] = datetime(2026, 12, 26, 11, 0, tzinfo=IST); pub.run_once(CLOCK[0])
check("day 25: 5-day reminder with a pay button", any("5 days left" in m[2] and m[3] == T.pay_button()
                                                     for m in tg.sent if m[1] == "501"))
check("owner gets no reminders", not any("left" in m for m in msgs(tg, OWNER)))
CLOCK[0] = datetime(2027, 1, 1, 10, 0, tzinfo=IST); pub.run_once(CLOCK[0])
check("expiry notice sent", any("Live trade alerts are paused" in m for m in msgs(tg, "501")))
before = len(msgs(tg, "501"))
feed.trade_exit(call_sell(2), 50.0, 3000.0, "TARGET", 25800); pub.run_once(CLOCK[0])
check("expired: no live DMs", len(msgs(tg, "501")) == before, msgs(tg, "501")[-1:])
check("owner still gets them", any("TRADE CLOSED" in m for m in msgs(tg, OWNER)))
txt, kb = T.reply_for("💰 Margin", "501", "Asha", ST, "asha_k", send)
check("expired: buttons answer with how to continue", "Live trade alerts are paused" in txt and kb == T.pay_button(), txt)
ans = T.on_callback("pay:request", "501", ST, send)
check("'I want to continue' → owner is told who, with ready commands", side and side[-1][0] == OWNER
      and "Asha" in side[-1][1] and "@asha_k" in side[-1][1] and "/paid 501 1" in side[-1][1] and "We've got your request" in ans, side[-1:])
txt, _ = T.reply_for("/paid 501 1 999", "501", "Asha", ST, "asha_k", send)
check("non-owner can't run /paid", "Live trade alerts are paused" in txt)
txt, _ = T.reply_for("/paid @asha_k 1 999", OWNER, "Rahul", ST, "", send)
check("owner /paid: recorded, member told", "Asha: paid 1 month (₹999)" in txt and "31 Jan 2027" in txt
      and side[-1][0] == "501" and "Payment received" in side[-1][1], txt)
check("paid member gets live DMs again", T.reply_for("📍 Trade & SL", "501", "Asha", ST)[0].startswith("No open trade")
      or "Open trade" in T.reply_for("📍 Trade & SL", "501", "Asha", ST)[0])
txt, _ = T.reply_for("/members", OWNER, "Rahul", ST, "", send)
check("/members lists status, end date and amount paid", "<code>501</code> Asha @asha_k" in txt and "<b>paid</b>" in txt
      and "paid ₹999" in txt and "<b>owner</b>" in txt, txt)
txt, _ = T.reply_for("/msg ash Your UPI ID is abc@upi", OWNER, "Rahul", ST, "", send)
check("/msg relays through the bot", side[-1][0] == "501" and "abc@upi" in side[-1][1] and "Sent to Asha" in txt)
txt, _ = T.reply_for("/revoke 501", OWNER, "Rahul", ST, "", send)
check("/revoke ends access", "access ended now" in txt and not A.has_access(T.load_subs()["501"], CLOCK[0]))
txt, _ = T.reply_for("/extend 501 7", OWNER, "Rahul", ST, "", send)
check("/extend gives days back", "+7 days" in txt and A.status(T.load_subs()["501"], CLOCK[0]) == "paid", txt)

print("subscribe button")
tg, pub = reset("subscribe")
CLOCK[0] = datetime(2026, 12, 5, 11, 0, tzinfo=IST)
side = []
send = lambda cid, text, markup=None: side.append((cid, text, markup))
ST = {"channel": CH, "owner_id": OWNER, "delay_min": 0}
T.reply_for("/start", "801", "Kiran", ST, "kiran_r", send)
check("keyboard has 💳 Subscribe, menu has /subscribe", "💳 Subscribe" in T.BUTTONS[3]
      and T.COMMANDS[1]["command"] == "subscribe" and T._keyboard()["keyboard"][3][0]["text"] == "💳 Subscribe")
CLOCK[0] = datetime(2026, 12, 8, 11, 0, tzinfo=IST)                    # day 3 of the free month
txt, kb = T.reply_for("💳 Subscribe", "801", "Kiran", ST, "kiran_r", send)
check("on day 3 of the trial: thanks, free month kept until its end, owner pinged",
      "free month continues until <b>4 Jan 2027</b>" in txt and "don't lose any free days" in txt
      and side[-1][0] == OWNER and "Payment request" in side[-1][1] and "/paid 801 1" in side[-1][1]
      and "Free access until" in side[-1][1], (txt, side[-1:]))
check("…and the member keeps the normal keyboard", kb == T._keyboard())
from publish import access as A_
sub = T.load_subs()["801"]
end = A_.add_paid(sub, CLOCK[0], 1, 999, "owner")
check("paying early adds the month after the free month", end == datetime(2027, 2, 3, 11, 0, tzinfo=IST), end)
subs_ = T.load_subs(); subs_["801"] = sub; T.save_subs(subs_)
txt, _ = T.reply_for("/subscribe", "801", "Kiran", ST, "kiran_r", send)
check("paid member: shows their end date, can extend", "subscribed until <b>3 Feb 2027</b>" in txt and side[-1][0] == OWNER)
A_.revoke(sub, CLOCK[0]); subs_["801"] = sub; T.save_subs(subs_)
txt, _ = T.reply_for("💳 Subscribe", "801", "Kiran", ST, "kiran_r", send)
check("expired member: /subscribe still works (not blocked by the paywall)", "get your live trade alerts back on" in txt
      and side[-1][0] == OWNER)
T.reply_for("/start", OWNER, "Rahul", ST, "", send)
txt, _ = T.reply_for("/subscribe", OWNER, "Rahul", ST, "", send)
check("owner: no request to self", "You're the owner" in txt)

print("referrals")
tg, pub = reset("referral")
CLOCK[0] = datetime(2026, 12, 5, 11, 0, tzinfo=IST)
side = []
send = lambda cid, text, markup=None: side.append((cid, text, markup))
ST = {"channel": CH, "owner_id": OWNER, "delay_min": 0, "bot_username": "ThetaDeskINbot"}
T.reply_for("/start", OWNER, "Rahul", ST, "", send)
T.reply_for("/start", "901", "Asha", ST, "asha_k", send)
txt, _ = T.reply_for("🎁 Invite friends", "901", "Asha", ST, "asha_k", send)
link = re.search(r"https://t\.me/ThetaDeskINbot\?start=ref_([0-9a-f]{8})", txt)
check("invite button: personal link + the rule + counts", link and "30 days free" in txt and "0 joined · 0 subscribed" in txt, txt)
check("menu has /invite; keyboard row 4 = Subscribe + Invite", any(c["command"] == "invite" for c in T.COMMANDS)
      and [b_["text"] for b_ in T._keyboard()["keyboard"][3]] == ["💳 Subscribe", "🎁 Invite friends"])
T.reply_for(f"/start ref_{link.group(1)}", "902", "Ravi", ST, "ravi_s", send)
check("friend joins via the link → linked, inviter told", T.load_subs()["902"].get("referred_by") == "901"
      and side[-1][0] == "901" and "Ravi" in side[-1][1] and "joined through your invite" in side[-1][1])
T.reply_for(f"/start ref_{link.group(1)}", "902", "Ravi", ST, "ravi_s", send)
T.reply_for(f"/start ref_{T.ref_code('902')}", "901", "Asha", ST, "asha_k", send)
check("existing members can't be re-referred; no self/loop referral", T.load_subs()["902"]["referred_by"] == "901"
      and "referred_by" not in T.load_subs()["901"])
T.reply_for("/start ref_deadbeef", "903", "Dev", ST, "", send)
check("unknown code: joins normally, no link", "referred_by" not in T.load_subs()["903"])
before = A_.access_until(T.load_subs()["901"])
txt, _ = T.reply_for("/paid ravi 1 999", OWNER, "Rahul", ST, "", send)
after = A_.access_until(T.load_subs()["901"])
check("friend's first payment → inviter +30 days, both told, owner sees it", (after - before).days == 30
      and "Referral: Asha got 30 free days" in txt and any(m[0] == "901" and "30 days free" in m[1] for m in side), txt)
T.reply_for("/paid ravi 1 999", OWNER, "Rahul", ST, "", send)
check("only the FIRST payment rewards", A_.access_until(T.load_subs()["901"]) == after)
txt, _ = T.reply_for("/invite", "901", "Asha", ST, "asha_k", send)
check("counts update", "1 joined · 1 subscribed · 30 free days earned" in txt, txt)
txt, _ = T.reply_for("/members", OWNER, "Rahul", ST, "", send)
check("/members shows who brought whom", "Ravi @ravi_s" in txt and "via Asha" in txt, txt)

print("refund clock")
tg, pub = reset("refund")
CLOCK[0] = datetime(2026, 12, 1, 9, 0, tzinfo=IST); pub.run_once(CLOCK[0])
side = []
send = lambda cid, text, markup=None: side.append((cid, text, markup))
ST = {"channel": CH, "owner_id": OWNER, "delay_min": 0}
T.reply_for("/start", OWNER, "Rahul", ST, "", send)
T.reply_for("/start", "551", "Meera", ST, "meera_p", send)
T.reply_for("/start", "552", "Neel", ST, "", send)
txt, _ = T.reply_for("/refund", "551", "Meera", ST, "meera_p", send)
check("refund before paying: explained, owner not pinged", "haven't paid yet" in txt and not side, txt)
txt, _ = T.reply_for("/refund 551", OWNER, "Rahul", ST, "", send)
check("owner /refund on a never-paid member is refused", "never paid" in txt, txt)
CLOCK[0] = datetime(2026, 12, 10, 11, 0, tzinfo=IST)             # pays on day 9 of the free month
txt, _ = T.reply_for("/paid 551 1 1999", OWNER, "Rahul", ST, "", send)
sub = T.load_subs()["551"]
check("first payment opens a 14-day window", sub.get("refund_until") == "2026-12-24T11:00:00+05:30", sub.get("refund_until"))
check("…and the member is told about the money-back promise", side[-1][0] == "551" and "Money-back promise" in side[-1][1]
      and "24 Dec 2026" in side[-1][1] and "subscription fee only" in side[-1][1]
      and "One refund per person" in side[-1][1], side[-1][1])
T.reply_for("/paid 551 1 1999", OWNER, "Rahul", ST, "", send)
check("a second payment doesn't move the window or repeat the promise",
      T.load_subs()["551"]["refund_until"] == "2026-12-24T11:00:00+05:30" and "Money-back" not in side[-1][1])
txt, _ = T.reply_for("/members", OWNER, "Rahul", ST, "", send)
check("/members shows the open window", "refund open → 24 Dec 2026" in txt and "REQUESTED" not in txt, txt)
CLOCK[0] = datetime(2026, 12, 21, 23, 0, tzinfo=IST); pub.run_once(CLOCK[0])
check("no reminder at night", not any("money-back window" in m for m in msgs(tg, "551")))
CLOCK[0] = datetime(2026, 12, 22, 10, 0, tzinfo=IST); pub.run_once(CLOCK[0])
rem = [m for m in tg.sent if m[1] == "551" and "money-back window closes on 24 Dec 2026" in m[2]]
check("day 12: one reminder with a Request refund button", len(rem) == 1 and rem[0][3] == T.refund_button(), rem)
check("…stating the terms: fee only, one per person", rem and "full subscription fee back" in rem[0][2]
      and "profits and losses in your own trading account stay yours" in rem[0][2], rem)
pub.run_once(CLOCK[0]); CLOCK[0] = datetime(2026, 12, 23, 10, 0, tzinfo=IST); pub.run_once(CLOCK[0])
check("…sent only once", len([m for m in tg.sent if m[1] == "551" and "money-back window" in m[2]]) == 1)
check("never-paid members get no refund reminder", not any("money-back" in m for m in msgs(tg, "552")))
side.clear()
ans = T.on_callback("refund:request", "551", ST, send)
check("member taps Request refund → owner gets a ready command", "Refund requested" in ans and "subscription fee (₹3,998)" in ans and side[-1][0] == OWNER
      and "/refund 551" in side[-1][1] and "paid ₹3,998" in side[-1][1] and "Meera" in side[-1][1], (ans, side[-1:]))
check("access continues until approved", A.status(T.load_subs()["551"], CLOCK[0]) == "paid")
txt, _ = T.reply_for("/members", OWNER, "Rahul", ST, "", send)
check("/members flags the request", "(REQUESTED)" in txt, txt)
txt, _ = T.reply_for("/refund 551 abc", OWNER, "Rahul", ST, "", send)
check("bad amount → usage", "Usage: /refund" in txt)
txt, _ = T.reply_for("/refund @meera_p", OWNER, "Rahul", ST, "", send)
sub = T.load_subs()["551"]
check("owner /refund: full amount recorded, reminder to send money", "refund of ₹3,998 recorded" in txt
      and "Now send ₹3,998 back" in txt, txt)
check("…member told it's approved", side[-1][0] == "551" and "refund of ₹3,998 is approved" in side[-1][1], side[-1][1])
check("…paid access ended now, the free month's last days kept", sub["paid_until"] == CLOCK[0].isoformat(timespec="seconds")
      and A.status(sub, CLOCK[0]) == "trial" and "free days continue until <b>31 Dec 2026</b>" in side[-1][1], side[-1][1])
check("…ledger: two payments and one refund, net zero", [p.get("amount") for p in sub["payments"]] == [1999, 1999, -3998]
      and A.refundable_amount(sub) == 0 and A.refund_state(sub, CLOCK[0]) == "used")
txt, _ = T.reply_for("/refund 551", OWNER, "Rahul", ST, "", send)
check("one refund per person", "already had their one refund" in txt, txt)
ans = T.on_callback("refund:request", "551", ST, send)
check("member asking again: already processed", "already been processed" in ans)
T.reply_for("/paid 551 1 1999", OWNER, "Rahul", ST, "", send)
check("paying again later: no new window", "refund_until" not in T.load_subs()["551"] and "Money-back" not in side[-1][1])
txt, _ = T.reply_for("/members", OWNER, "Rahul", ST, "", send)
check("/members shows refunded", "↩️ refunded" in txt, txt)
CLOCK[0] = datetime(2027, 1, 2, 10, 0, tzinfo=IST)
T.reply_for("/paid 552 1 1499", OWNER, "Rahul", ST, "", send)
CLOCK[0] = datetime(2027, 1, 17, 10, 0, tzinfo=IST)               # day 15
ans = T.on_callback("refund:request", "552", ST, send)
check("after 14 days: window closed, member told", "closed on 16 Jan 2027" in ans, ans)
txt, _ = T.reply_for("/refund 552", OWNER, "Rahul", ST, "", send)
check("owner refused after the window…", "window closed on 16 Jan 2027" in txt and "force" in txt, txt)
txt, _ = T.reply_for("/refund 552 750 force", OWNER, "Rahul", ST, "", send)
sub = T.load_subs()["552"]
check("…but 'force' with a partial amount works", "refund of ₹750 recorded" in txt and sub["payments"][-1]["amount"] == -750
      and A.status(sub, CLOCK[0]) == "expired", txt)
check("/refund is in the menu", any(c["command"] == "refund" for c in T.COMMANDS))

print("free-only mode")
tg, pub = reset("free")
CLOCK[0] = datetime(2026, 12, 1, 9, 0, tzinfo=IST); pub.run_once(CLOCK[0])
A.FREE = True
try:
    side = []
    send = lambda cid, text, markup=None: side.append((cid, text, markup))
    ST = {"channel": CH, "owner_id": OWNER, "delay_min": 0}
    T.reply_for("/start", OWNER, "Rahul", ST, "", send)
    txt, _ = T.reply_for("/start", "561", "Ekta", ST, "", send)
    check("free: welcome is a trading journal, free, no plan or capital advice", "public trading journal" in txt
          and "It's free" in txt and "Not SEBI registered" in txt and "🎁 Free access" in txt
          and not any(w in txt for w in ("subscri", "paid plan", "lakh", "free month", "1% of capital")), txt)
    sb = T._size_buttons()["inline_keyboard"]
    check("free: size buttons have no capital labels", [r[0]["text"] for r in sb] == ["Small · 1 lot", "Standard · 3/2/1"])
    kb = T._keyboard()["keyboard"]
    check("free: keyboard has no Subscribe / Invite row", len(kb) == 3 and not any("Subscribe" in b_["text"] for r in kb for b_ in r))
    check("free: menu has no subscribe / refund / invite", not {c["command"] for c in T.commands()} & {"subscribe", "refund", "invite"}
          and any(c["command"] == "trade" for c in T.commands()))
    for c in ("💳 Subscribe", "/refund", "/invite"):
        txt, _ = T.reply_for(c, "561", "Ekta", ST, "", send)
        check(f"free: {c} explains it's free, owner not pinged", "Theta Desk is free" in txt and not side, (txt, side))
    check("free: old inline buttons answer the same", "Theta Desk is free" in T.on_callback("pay:request", "561", ST, send)
          and "Theta Desk is free" in T.on_callback("refund:request", "561", ST, send) and not side)
    CLOCK[0] = datetime(2027, 2, 15, 10, 0, tzinfo=IST)            # long after the old 30-day end
    sub = T.load_subs()["561"]
    check("free: access never lapses", A.has_access(sub, CLOCK[0]) and A.status(sub, CLOCK[0]) == "trial")
    pub.run_once(CLOCK[0])
    check("free: no expiry reminders or notices", not any("ends on" in m or "ended on" in m for m in msgs(tg, "561")), msgs(tg, "561"))
    txt, _ = T.reply_for("📈 P&L", "561", "Ekta", ST, "", send)
    check("free: buttons keep working after day 30", "P&L at your size" in txt or "No trades recorded" in txt, txt)
    check("free: executor API still sees no paid access", A.status(sub, CLOCK[0]) != "paid")
    txt, _ = T.reply_for("/members", OWNER, "Rahul", ST, "", send)
    check("free: owner commands still work", "members" in txt)
finally:
    A.FREE = False
check("paid mode restored: keyboard back to 4 rows", len(T._keyboard()["keyboard"]) == 4)

print("bot switched off: channel only, live")
tg, pub = reset("botoff")
CLOCK[0] = datetime(2026, 12, 3, 9, 0, tzinfo=IST); pub.run_once(CLOCK[0])
T.reply_for("/start", OWNER, "Rahul", {"owner_id": OWNER})
T.reply_for("/start", "591", "Member", {"owner_id": OWNER})
pub.settings["bot_on"] = False
pub.settings["trial_delay_min"] = 5
CLOCK[0] = datetime(2026, 12, 3, 10, 0, tzinfo=IST)
t = call_sell(2); feed.trade_entry(t, 25900, strength="STRONG"); pub.run_once(CLOCK[0])
ch = [m for m in tg.sent if m[1] == CH and "NEW TRADE" in m[2]]
check("bot off: entry reaches the channel at once (delay 0)", len(ch) == 1 and "Posted" not in ch[0][2], ch)
check("…without the open-the-bot button", ch and ch[0][3] is None, ch[0][3] if ch else None)
check("bot off: no DMs to members or owner", not msgs(tg, "591") and not msgs(tg, OWNER))
CLOCK[0] = datetime(2026, 12, 3, 10, 10, tzinfo=IST); pub.run_once(CLOCK[0])
check("bot off: nothing queued for later either", not msgs(tg, "591") and json.loads(T.STATE.read_text())["dm_queue"] == [])
CLOCK[0] = datetime(2026, 12, 3, 11, 0, tzinfo=IST); feed.trade_exit(t, 90.0, 5850.0, "TARGET", 25850); pub.run_once(CLOCK[0])
check("bot off: exit live on the channel too", any("TRADE CLOSED" in m[2] for m in tg.sent if m[1] == CH))
check("load_settings: TG_BOT_ENABLED=0 turns the bot off, default on",
      (lambda: (os.environ.__setitem__("TG_BOT_ENABLED", "0"), T.load_settings()["bot_on"])[1])() is False
      and (lambda: (os.environ.__setitem__("TG_BOT_ENABLED", ""), T.load_settings()["bot_on"])[1])() is True)
A.FREE = False                                   # load_settings also sets free mode; later sections test paid mode

print("free month: trade DMs 5 min late")
tg, pub = reset("trialdelay")
CLOCK[0] = datetime(2026, 12, 7, 9, 0, tzinfo=IST); pub.run_once(CLOCK[0])
pub.settings["trial_delay_min"] = 5
T.reply_for("/start", OWNER, "Rahul", {"owner_id": OWNER})
T.reply_for("/start", "711", "Trial", {"owner_id": OWNER})
T.reply_for("/start", "712", "Paid", {"owner_id": OWNER})
subs_ = T.load_subs(); subs_["712"]["paid_until"] = "2027-03-01T00:00:00+05:30"; T.save_subs(subs_)
CLOCK[0] = datetime(2026, 12, 7, 10, 0, tzinfo=IST)
t = call_sell(2); feed.trade_entry(t, 25900, strength="STRONG"); pub.run_once(CLOCK[0])
check("10:00 entry: paid member and owner get it live", any("NEW TRADE" in m for m in msgs(tg, "712"))
      and any("NEW TRADE" in m for m in msgs(tg, OWNER)))
check("…the free-month member doesn't yet", not any("NEW TRADE" in m for m in msgs(tg, "711")))
CLOCK[0] = datetime(2026, 12, 7, 10, 3, tzinfo=IST)
feed.trade_exit(t, 90.0, 5850.0, "TARGET", 25850); pub.run_once(CLOCK[0])
check("10:03 exit: still nothing for the free member", not msgs(tg, "711"))
CLOCK[0] = datetime(2026, 12, 7, 10, 5, tzinfo=IST); pub.run_once(CLOCK[0])
fm = msgs(tg, "711")
check("10:05: the entry arrives, with the 5-min note", len(fm) == 1 and "NEW TRADE" in fm[0]
      and "Sent 5 min after the trade during your free month" in fm[0], fm)
CLOCK[0] = datetime(2026, 12, 7, 10, 8, tzinfo=IST); pub.run_once(CLOCK[0])
check("10:08: the exit follows, in order, once", [("NEW TRADE" in m, "TRADE CLOSED" in m) for m in msgs(tg, "711")]
      == [(True, False), (False, True)])
check("paid member's messages carry no delay note", not any("min after the trade" in m for m in msgs(tg, "712")))
check("delay survives restarts (queue kept in state)", json.loads(T.STATE.read_text())["dm_queue"] == [])
check("welcome explains it", "During your free month they arrive 5 minutes after each trade" in T.welcome_text("X", CH))

print("channel runs 15 min late")
tg, pub = reset("delay", delay=15)
CLOCK[0] = datetime(2026, 12, 2, 8, 0, tzinfo=IST); pub.run_once(CLOCK[0])
T.reply_for("/start", "601", "Dev", {"channel": CH, "owner_id": OWNER})
CLOCK[0] = datetime(2026, 12, 2, 9, 15, tzinfo=IST)
feed.scan_result(NS(action="PUT_SELL", strength="MODERATE", score=2, pcr=1.1, resistance_level=26000,
                    support_level=25700, call_wall=26000, put_wall=25600), 25800)
pub.run_once(CLOCK[0])
check("09:15 scan not in the channel yet", not msgs(tg, CH))
CLOCK[0] = datetime(2026, 12, 2, 10, 0, tzinfo=IST)
t = call_sell(2); feed.trade_entry(t, 25900, strength="STRONG"); pub.run_once(CLOCK[0])
check("10:00: the DM is live, the channel only has the 09:15 scan (posted at 09:30+)",
      any("NEW TRADE" in m for m in msgs(tg, "601")) and len(msgs(tg, CH)) == 1 and "First scan" in msgs(tg, CH)[0])
CLOCK[0] = datetime(2026, 12, 2, 10, 5, tzinfo=IST); feed.trade_exit(t, 90.0, 5850.0, "TARGET", 25850); pub.run_once(CLOCK[0])
check("10:05: exit DM live, channel still waiting", any("TRADE CLOSED" in m for m in msgs(tg, "601")) and len(msgs(tg, CH)) == 1)
CLOCK[0] = datetime(2026, 12, 2, 10, 15, tzinfo=IST); pub.run_once(CLOCK[0])
check("10:15: entry reaches the channel, exit not yet", len(msgs(tg, CH)) == 2 and "NEW TRADE" in msgs(tg, CH)[1]
      and "🕒 Posted 15 min after the trade" in msgs(tg, CH)[1] and "⏰ 10:00 IST" in msgs(tg, CH)[1])
CLOCK[0] = datetime(2026, 12, 2, 10, 20, tzinfo=IST); pub.run_once(CLOCK[0])
check("10:20: exit follows, order kept", len(msgs(tg, CH)) == 3 and "TRADE CLOSED" in msgs(tg, CH)[2])
tg.fail_next = {CH: [429]}
CLOCK[0] = datetime(2026, 12, 2, 15, 35, tzinfo=IST); feed.pnl_snapshot(5850.0, None, label="CLOSE"); pub.run_once(CLOCK[0])
CLOCK[0] = datetime(2026, 12, 2, 15, 50, tzinfo=IST); pub.run_once(CLOCK[0])
check("channel 429 keeps the post queued", len(msgs(tg, CH)) == 3)
pub.run_once(CLOCK[0])
check("…and sends it on the next pass", len(msgs(tg, CH)) == 4 and "Day closed" in msgs(tg, CH)[3])
check("queue survives a restart (kept in state)", json.loads(T.STATE.read_text())["channel_queue"] == [])

print("\nminimum size after a red morning (channel)")
ev_ = {"type": "ENTRY", "position_id": "m1", "structure": "CALL_SELL", "strength": "STRONG", "entry_lots": 2, "min_size": True,
       "legs": [{"leg": "CE", "strike": 24500, "symbol": "S", "price": 100.0}], "hedge": {"strike": 24800, "price": 10.0},
       "spot": 24300, "sl_spot": 24450, "expiry": "2026-12-22", "ts": "2026-12-21T14:30:00+05:30"}
pos_ = T.F.new_position(ev_)
m_ = T.entry_msg(ev_, pos_, "standard")
check("flagged entry: channel says 1 lot and why", "Sell <b>1 lot</b> 24500 CE" in m_ and "buy <b>1 lot</b> 24800" in m_
      and T.X.MIN_SIZE_NOTE in m_, m_)
ev_.pop("min_size"); pos_ = T.F.new_position(ev_)
check("unflagged: standard strong 3 lots, no note", "Sell <b>3 lots</b>" in T.entry_msg(ev_, pos_, "standard")
      and T.X.MIN_SIZE_NOTE not in T.entry_msg(ev_, pos_, "standard"))

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
