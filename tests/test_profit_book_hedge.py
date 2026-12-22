"""
Offline tests for the hedge on exits: a profit booking buys back only the sold lots and KEEPS the whole hedge; every
close of the trade sells ALL the hedge held (which can be more than the sold lots), and nothing is ever left stranded.

Run from the repo root:   python3 tests/test_profit_book_hedge.py
Everything external is faked (Kite, Telegram, journal CSV, state file) — no real orders are
possible from here.
"""
import csv, os, re, sys, tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, os.getcwd())
os.environ["TELEGRAM_BOT_TOKEN"] = os.environ["TELEGRAM_CHAT_ID"] = ""     # tests must never post to the live Telegram bot (the local .env holds its token)
os.environ["SIGNAL_FEED"] = "0"                                        # fake trades must never reach the public signal outbox (logs/signal_outbox.jsonl)
import main
import config
config.MARGIN_TIER_SIZING = False
main._set_size(2)                 # these cases are written at the ₹10 lakh tier: 6/4/2 lots, ₹10,000 a day

TMP = Path(tempfile.mkdtemp())
main.JOURNAL_PATH = TMP / "journal.csv"
main._STATE_FILE = TMP / "state.json"
POSTS, ERRS, ORDERS = [], [], []

main._post = lambda text: POSTS.append(text) or True
main.send_error_alert = lambda text: ERRS.append(text)
main.send_trade_journal_entry = lambda *a, **k: True
main._is_market_open = lambda: True
main._get_kite = lambda: object()          # order functions are faked below, so the client is never used
_ok = lambda: NS(success=True, error=None)
main.place_buy_order = lambda kite, sym, qty, product="NRML", price=None, exchange=None: (ORDERS.append(("BUY", sym, qty)) or _ok())
PRICES = []


def _fake_sell(kite, sym, qty, product="NRML", price=None, exchange=None):
    ORDERS.append(("SELL", sym, qty)); PRICES.append(price)
    return _ok()


main.place_sell_order = _fake_sell
REAL_BUY, REAL_SELL = main.place_buy_order, main.place_sell_order

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"   {extra}"))


def md_ok(text):
    """Legacy Telegram Markdown only parses if _ * ` come in pairs (outside code spans)."""
    if text.count("`") % 2:
        return False
    plain = re.sub(r"`[^`]*`", "", text)
    return plain.count("_") % 2 == 0 and plain.count("*") % 2 == 0


def reset():
    POSTS.clear(); ERRS.clear(); ORDERS.clear(); PRICES.clear()
    main._get_kite = lambda: object()
    main.monitor.clear_trade(); main.strangle_legs = None
    main._day_realised_pnl = 0.0; main._day_profit_locked = False
    main.place_buy_order, main.place_sell_order = REAL_BUY, REAL_SELL
    for p in (main.JOURNAL_PATH, main._STATE_FILE):
        if p.exists():
            p.unlink()


def journal():
    return list(csv.DictReader(open(main.JOURNAL_PATH))) if main.JOURNAL_PATH.exists() else []


def oc(call=None, put=None):
    mk = lambda d: {k: NS(ltp=v) for k, v in (d or {}).items()}
    return NS(call_data=mk(call), put_data=mk(put), weekly_expiry_date="19-Oct-2026")


def decision(lots=2):
    return main.ManagementDecision(action=main.PROFIT_BOOK, lots=lots, reason="Unrealised hit step-1", score=0)


def call_trade(lots=195, hedge=True):
    t = main.TradeState(
        action="CALL_SELL", strike=22600, symbol="NIFTY26O1922600CE", entry_time=datetime.now() - timedelta(hours=1),
        entry_premium=149.37, entry_spot=22550.0, sl_spot_level=22616.2, expiry="19-Oct-2026", lots=lots,
        hedge_symbol="NIFTY26O1923200CE" if hedge else None, hedge_strike=23200 if hedge else None,
        hedge_entry_premium=6.15 if hedge else None)
    main.monitor.set_trade(t)
    return t


HSYM = "NIFTY26O1923200CE"
OC = lambda: oc(call={22600: 100.0, 23200: 4.0})

FEED = []
main._feed.trade_exit = lambda trade, exit_price, pnl, reason, spot: FEED.append((reason, trade.lots, pnl))

print("\n[1] 3 lots of short + 3 lots of hedge, book 2: only the short is bought back")
reset()
t = call_trade()
main._handle_management_decision(decision(2), t, 22580.0, None, None, None, OC(), None)
check("BUY 130 short, and NO hedge order", ORDERS == [("BUY", "NIFTY26O1922600CE", 130)], str(ORDERS))
check("1 lot (65) still tracked, all 195 of hedge still held", t.lots == 65 and t.hedge_qty == 195, str((t.lots, t.hedge_qty)))
r = journal()[-1] if journal() else {}
check("journal row: no hedge exit, hedge P&L 0, net = short only",
      r.get("exit_reason") == "PROFIT_BOOK" and r.get("hedge_exit_premium") == "" and float(r["hedge_pnl"]) == 0 and float(r["net_pnl"]) == float(r["main_pnl"]), str(r))
check("day realised P&L is what really happened", abs(main._day_realised_pnl - float(r["net_pnl"])) < 2, str(main._day_realised_pnl))
check("public feed values a MATCHING 2-lot hedge slice", FEED and abs(FEED[-1][2] - ((149.37 - 100.0) * 130 + (4.0 - 6.15) * 130)) < 0.01, str(FEED))
tg = [p for p in POSTS if "PROFIT BOOKED" in p]
check("Telegram message says the hedge is kept, valid markdown", len(tg) == 1 and "kept (3 lots)" in tg[0] and md_ok(tg[0]), str(tg))

print("\n[2] the later full exit sells ALL the hedge")
ORDERS.clear()
main._close_directional_slice(t, object(), 22560.0, OC(), t.lots, "EOD_FLATTEN", "x")
check("BUY 65 short, then SELL all 195 of hedge", ORDERS == [("BUY", "NIFTY26O1922600CE", 65), ("SELL", HSYM, 195)], str(ORDERS))
r = journal()[-1]
check("journal: hedge P&L is on all 195 held", abs(float(r["hedge_pnl"]) - (4.0 - 6.15) * 195) < 2, str(r))
check("public feed over both slices = a hedge matched to the 3 sold lots", abs(sum(f[2] for f in FEED[-2:]) - ((149.37 - 100.0) * 195 + (4.0 - 6.15) * 195)) < 0.01, str(FEED[-2:]))

print("\n[3] a rejected buy-back must not touch the hedge")
reset()
t = call_trade()
main.place_buy_order = lambda kite, sym, qty, product="NRML", price=None, exchange=None: (ORDERS.append(("BUY", sym, qty)) or NS(success=False, error="rejected"))
main._handle_management_decision(decision(2), t, 22580.0, None, None, None, OC(), None)
check("no hedge SELL, lots unchanged, nothing journaled", not [o for o in ORDERS if o[0] == "SELL"] and t.lots == 195 and not journal(), str(ORDERS))

print("\n[4] a rejected hedge sell on the close → loud alert; the short side is still closed and journaled")
reset()
t = call_trade()
main.place_sell_order = lambda kite, sym, qty, product="NRML", price=None, exchange=None: (ORDERS.append(("SELL", sym, qty)) or NS(success=False, error="margin"))
main._close_directional_slice(t, object(), 22560.0, OC(), t.lots, "EOD_FLATTEN", "x")
check("alert says the HEDGE was NOT sold, valid markdown",
      any("HEDGE" in e and "NOT sold" in e for e in ERRS) and all(md_ok("⚠️ *Bot Error*\n`" + e + "`") for e in ERRS), str(ERRS))
check("trade closed and hedge P&L recorded as 0", main.monitor.trade is None and journal() and float(journal()[-1]["hedge_pnl"]) == 0, str(journal()))

print("\n[5] a trade with no hedge behaves exactly as before")
reset()
t = call_trade(hedge=False)
main._handle_management_decision(decision(2), t, 22580.0, None, None, None, OC(), None)
check("only the short is bought back", ORDERS == [("BUY", "NIFTY26O1922600CE", 130)] and t.lots == 65, str(ORDERS))

print("\n[6] PUT_SELL")
reset()
pt = main.TradeState(action="PUT_SELL", strike=22400, symbol="NIFTY26O1922400PE", entry_time=datetime.now() - timedelta(hours=1),
                     entry_premium=100.0, entry_spot=22550.0, sl_spot_level=22434.0, expiry="19-Oct-2026", lots=195,
                     hedge_symbol="NIFTY26O1921700PE", hedge_strike=21700, hedge_entry_premium=6.0)
main.monitor.set_trade(pt)
main._handle_management_decision(decision(2), pt, 22600.0, None, None, None, oc(put={22400: 60.0, 21700: 4.5}), None)
check("BUY 130 PE short, PE hedge kept", ORDERS == [("BUY", "NIFTY26O1922400PE", 130)] and pt.hedge_qty == 195, str(ORDERS))

print("\n[7] STRANGLE: both legs' hedges")
reset()
st = main.TradeState(action="STRANGLE", strike=22600, symbol="NIFTY26O1922600CE + NIFTY26O1922300PE",
                     entry_time=datetime.now() - timedelta(hours=1), entry_premium=190.0, entry_spot=22450.0,
                     sl_spot_level=22650.0, sl_put=22250.0, expiry="19-Oct-2026", lots=195)
LEGS = lambda: main.StrangleLegState(
    ce_strike=22600, ce_symbol="NIFTY26O1922600CE", ce_entry_premium=100.0, pe_strike=22300, pe_symbol="NIFTY26O1922300PE", pe_entry_premium=90.0,
    hedge_ce_strike=23200, hedge_ce_symbol="NIFTY26O1923200CE", hedge_ce_entry_premium=6.0,
    hedge_pe_strike=21700, hedge_pe_symbol="NIFTY26O1921700PE", hedge_pe_entry_premium=6.0)
OCS = lambda: oc(call={22600: 70.0, 23200: 4.0}, put={22300: 60.0, 21700: 4.5})
main.monitor.set_trade(st); main.strangle_legs = LEGS()
main._handle_management_decision(decision(2), st, 22450.0, None, None, None, OCS(), None)
check("both shorts bought back, NO hedge orders", [o[0] for o in ORDERS] == ["BUY", "BUY"] and all(o[2] == 130 for o in ORDERS), str(ORDERS))
check("65 shares still running; hedges untouched in the journal; feed values matching slices", st.lots == 65 and float(journal()[-1]["hedge_pnl"]) == 0
      and abs(FEED[-1][2] - ((100 - 70) * 130 + (90 - 60) * 130 + (4.0 - 6.0) * 130 + (4.5 - 6.0) * 130)) < 0.01, str((FEED[-1], journal()[-1])))

print("\n[8] strangle with one buy-back rejected → no hedge orders at all")
reset()
st.lots = 195
main.monitor.set_trade(st); main.strangle_legs = LEGS()
main.place_buy_order = lambda kite, sym, qty, product="NRML", price=None, exchange=None: (
    ORDERS.append(("BUY", sym, qty)) or NS(success=(sym != "NIFTY26O1922300PE"), error="rejected"))
main._handle_management_decision(decision(2), st, 22450.0, None, None, None, OCS(), None)
check("hedges untouched, lots unchanged", not [o for o in ORDERS if o[0] == "SELL"] and st.lots == 195, str(ORDERS))


class QuoteKite:
    """Fake broker client that can price an option the chain doesn't have."""
    def __init__(self, quotes=None, fail=False): self.quotes, self.fail = quotes or {}, fail
    def ltp(self, keys):
        if self.fail: raise RuntimeError("quote unavailable")
        return {k: {"last_price": self.quotes[k]} for k in keys}


def exit_decision(reason="Bearish 2/3 for 2 consecutive candles — exiting CALL SELL to protect P&L"):
    return main.ManagementDecision(action=main.EXIT_FULL, reason=reason, reasons=[reason], score=0)


print("\n[9] signal exit (the path that failed on Oct 27): hedge sold at the same price as before")
reset()
t = call_trade()
main._handle_management_decision(exit_decision(), t, 22580.0, None, None, None, OC(), None)
check("BUY 195 short, then SELL 195 hedge", ORDERS == [("BUY", "NIFTY26O1922600CE", 195), ("SELL", HSYM, 195)], str(ORDERS))
check("hedge price unchanged from before (LTP 4.0 − 1 = 3.0)", PRICES and abs(PRICES[-1] - 3.0) < 1e-6, str(PRICES))
check("trade closed", main.monitor.trade is None)

print("\n[10] hedge strike missing from the option chain → priced from the live quote")
reset()
t = call_trade()
main._get_kite = lambda: QuoteKite({f"NFO:{HSYM}": 4.2})
chain_without_hedge = oc(call={22600: 100.0})                    # 23200 not in the chain, exactly like Oct 27
main._handle_management_decision(exit_decision(), t, 22580.0, None, None, None, chain_without_hedge, None)
check("hedge IS sold (was silently rejected as a market order)", ("SELL", HSYM, 195) in ORDERS, str(ORDERS))
check("with a real limit price from the quote (≈3.20), never None", PRICES and PRICES[-1] is not None and abs(PRICES[-1] - 3.2) < 0.06, str(PRICES))
check("no error alert on the happy fallback", not ERRS, str(ERRS))

print("\n[11] no chain price AND no quote → no doomed market order, loud alert")
reset()
t = call_trade()
main._get_kite = lambda: QuoteKite(fail=True)
main._handle_management_decision(exit_decision(), t, 22580.0, None, None, None, chain_without_hedge, None)
check("no hedge order sent", not [o for o in ORDERS if o[0] == "SELL"], str(ORDERS))
check("alert names the hedge, says NOT sold + square off, valid markdown",
      any(HSYM in e and "NOT sold" in e and "manually" in e for e in ERRS) and all(md_ok("⚠️ *Bot Error*\n`" + e + "`") for e in ERRS), str(ERRS))
check("the short was still bought back and the trade closed", ORDERS and ORDERS[0][0] == "BUY" and main.monitor.trade is None, str(ORDERS))

print("\n[12] stop-loss exit also unwinds the hedge with the same checks")
reset()
t = call_trade()
closed = main._check_sl_hit(object(), t, 22650.0, oc=OC())
check("SL fired: BUY 195 short then SELL 195 hedge @3.0", closed and ORDERS == [("BUY", "NIFTY26O1922600CE", 195), ("SELL", HSYM, 195)]
      and abs(PRICES[-1] - 3.0) < 1e-6, str((closed, ORDERS, PRICES)))
reset()
t = call_trade()
main.place_sell_order = lambda kite, sym, qty, product="NRML", price=None, exchange=None: NS(success=False, error="rejected")
main._check_sl_hit(object(), t, 22650.0, oc=OC())
check("SL exit with a rejected hedge sell → alert (was silent)", any("HEDGE" in e and "NOT sold" in e for e in ERRS), str(ERRS))
main.place_sell_order = REAL_SELL

print("\n[13] EOD flatten slice")
reset()
t = call_trade()
main._close_directional_slice(t, object(), 22560.0, chain_without_hedge, t.lots, "EOD_FLATTEN", "x")
check("EOD with the hedge strike missing: hedge sell not lost (no quote available → alert, not silence)",
      any(HSYM in e and "NOT sold" in e for e in ERRS), str(ERRS))

H = 390                                              # 6 lots of hedge bought once, only 2 lots could be sold


def surplus():
    reset(); FEED.clear()
    t = call_trade(lots=130); t.hedge_qty = H
    return t


print("\n[14] surplus hedge (6 held, 2 sold): EVERY way of closing sells all 6")
want = [("BUY", "NIFTY26O1922600CE", 130), ("SELL", HSYM, H)]
t = surplus(); main._handle_management_decision(exit_decision(), t, 22580.0, None, None, None, OC(), None)
check("signal exit", ORDERS == want and main.monitor.trade is None, str(ORDERS))
r = journal()[-1]
check("journal: 2 lots sold, hedge P&L on 6 lots; day total is the real one", r["lots"] == "130" and abs(float(r["hedge_pnl"]) - (4.0 - 6.15) * H) < 2 and abs(main._day_realised_pnl - float(r["net_pnl"])) < 2, str(r))
check("public feed: hedge matched to the 2 sold lots, not 6", abs(FEED[-1][2] - ((149.37 - 100.0) * 130 + (4.0 - 6.15) * 130)) < 0.01, str(FEED))
t = surplus(); main._check_sl_hit(object(), t, 22650.0, oc=OC())
check("stop-loss", ORDERS == want and abs(float(journal()[-1]["hedge_pnl"]) - (4.0 - 6.15) * H) < 2, str(ORDERS))
t = surplus(); main._close_directional_slice(t, object(), 22560.0, OC(), t.lots, "EOD_FLATTEN", "x")
check("3:25 flatten", ORDERS == want, str(ORDERS))
t = surplus(); main._handle_management_decision(main.ManagementDecision(action=main.REVERSE_PUT_SELL, reason="r", reasons=["r"], score=0), t, 22580.0, None, None, None, OC(), None)
check("reversal exit", ORDERS == want and main.monitor.trade is None, str(ORDERS))
t = surplus(); main._handle_management_decision(decision(1), t, 22580.0, None, None, None, OC(), None)
check("profit booking: hedge stays at 6 even with 1 sold lot left", ORDERS == [("BUY", "NIFTY26O1922600CE", 65)] and t.hedge_qty == H and t.lots == 65, str(ORDERS))

print("\n[15] strangle with surplus hedges")
def strangle(lots=130):
    reset()
    st = main.TradeState(action="STRANGLE", strike=22600, symbol="NIFTY26O1922600CE + NIFTY26O1922300PE", entry_time=datetime.now() - timedelta(hours=1),
                         entry_premium=190.0, entry_spot=22450.0, sl_spot_level=22650.0, sl_put=22250.0, expiry="19-Oct-2026", lots=lots)
    main.monitor.set_trade(st); legs = LEGS(); legs.hedge_ce_qty = legs.hedge_pe_qty = H; main.strangle_legs = legs
    return st
sells = lambda: sorted((o[1], o[2]) for o in ORDERS if o[0] == "SELL")
both = sorted([("NIFTY26O1923200CE", H), ("NIFTY26O1921700PE", H)])
for label, act in (("EXIT_CE_LEG", main.EXIT_CE_LEG), ("EXIT_PE_LEG", main.EXIT_PE_LEG)):
    st = strangle(); main._handle_management_decision(main.ManagementDecision(action=act, reason="r", reasons=["r"], score=0), st, 22450.0, None, None, None, OCS(), None)
    side = "NIFTY26O1923200CE" if act == main.EXIT_CE_LEG else "NIFTY26O1921700PE"
    check(f"{label}: sells that side's whole hedge only", sells() == [(side, H)], str(ORDERS))
st = strangle(); main._handle_management_decision(exit_decision("Target hit"), st, 22450.0, None, None, None, OCS(), None)
check("full strangle exit sells both hedges in full", sells() == both and abs(float(journal()[-1]["hedge_pnl"]) - (4.5 - 6.0) * H) < 2, str(ORDERS))
st = strangle(); main._check_sl_hit(object(), st, 22700.0, oc=OCS())
check("strangle stop-loss sells both hedges in full", sells() == both, str(ORDERS))
st = strangle(); main._handle_management_decision(main.ManagementDecision(action=main.REVERSE_PUT_SELL, reason="r", reasons=["r"], score=0), st, 22450.0, None, None, None, OCS(), None)
check("strangle reversal sells both hedges in full", sells() == both, str(ORDERS))

print("\n[16] adding size buys only the hedge shortfall")
main._paused_now = lambda: False
add = lambda lots: main.ManagementDecision(action=main.PYRAMID_ADD, lots=lots, reason="cushioned", score=3)
t = surplus(); main._handle_management_decision(add(4), t, 22580.0, None, None, None, OC(), None)
check("add 4 on top of 2 with 6 held: sell 260, buy NO hedge", ORDERS == [("SELL", "NIFTY26O1922600CE", 260)] and t.lots == H and t.hedge_qty == H, str((ORDERS, t.lots, t.hedge_qty)))
reset(); t = call_trade(lots=130); t.hedge_qty = 195
main._handle_management_decision(add(2), t, 22580.0, None, None, None, OC(), None)
check("add 2 on 2 with 3 held: buys just 65 more hedge, price blended", ORDERS == [("SELL", "NIFTY26O1922600CE", 130), ("BUY", HSYM, 65)] and t.hedge_qty == 260
      and abs(t.hedge_entry_premium - (6.15 * 195 + 4.0 * 65) / 260) < 1e-6, str((ORDERS, t.hedge_qty, t.hedge_entry_premium)))
reset(); t = call_trade(lots=130)
main.place_buy_order = lambda *a, **k: NS(success=False, error="margin")
main._handle_management_decision(add(2), t, 22580.0, None, None, None, OC(), None)
check("shortfall buy refused: held count unchanged and a loud alert", t.hedge_qty == 130 and any("unhedged" in e for e in ERRS), str((t.hedge_qty, ERRS)))

print("\n[17] closed by hand: only the hedge actually sold is booked, and the rest is reported")
class HandKite:
    def __init__(self, hedge_sold): self.hs = hedge_sold
    def ltp(self, keys): return {k: {"last_price": 22580.0} for k in keys}
    def orders(self):
        now = datetime.now()
        o = [dict(status="COMPLETE", order_timestamp=now, tradingsymbol="NIFTY26O1922600CE", transaction_type="BUY", filled_quantity=130, average_price=100.0)]
        if self.hs:
            o.append(dict(status="COMPLETE", order_timestamp=now, tradingsymbol=HSYM, transaction_type="SELL", filled_quantity=self.hs, average_price=4.0))
        return o
for sold in (H, 130, 0):
    t = surplus()
    left = main._journal_external_close(HandKite(sold), t, main._trade_leg_specs(t)[0])
    r = journal()[-1]
    check(f"hand close, {sold} of {H} hedge sold", abs(float(r["hedge_pnl"]) - ((4.0 - 6.15) * sold)) < 2 and left == ("" if sold == H else f"{HSYM} x{H - sold}"), str((left, r["hedge_pnl"])))

print("\n[17b] closed by hand after other hand trades in the same option: only the NEWEST fills, up to the bot's quantity")
CE = "NIFTY26O1922600CE"


def fill(sym, side, qty, price, mins_ago, **extra):
    return {"status": "COMPLETE", "order_timestamp": datetime.now() - timedelta(minutes=mins_ago), "tradingsymbol": sym,
            "transaction_type": side, "filled_quantity": qty, "average_price": price, **extra}


# 1 Dec 2026: entry, then an unrelated hand sell (184.75) and buy (168.80), then the real exit at 131.00
dec1 = [fill(CE, "SELL", 65, 155.2, 50), fill(CE, "SELL", 65, 184.75, 30), fill(CE, "BUY", 65, 168.8, 25), fill(CE, "BUY", 65, 131.0, 1)]
reset()
t = call_trade(lots=65, hedge=False); t.entry_premium = 155.8
main._journal_external_close(NS(ltp=HandKite(0).ltp, orders=lambda: dec1), t, main._trade_leg_specs(t)[0])
r = journal()[-1]
check("1 Dec case: exit is 131.00, not the 149.90 average", float(r["exit_premium"]) == 131.0 and abs(float(r["main_pnl"]) - (155.8 - 131.0) * 65) < 1, str(r))
check("…and the day's realised P&L follows it", abs(main._day_realised_pnl - (155.8 - 131.0) * 65) < 1, str(main._day_realised_pnl))


def priced(orders, qty, held=0):
    leg = {"symbol": CE, "hedge_symbol": HSYM if held else None}
    px, hpx, got, hgot = main._external_close_fills(NS(orders=lambda: orders), leg, datetime.now() - timedelta(minutes=60), qty, held)
    return (None if px is None else round(px, 4)), (None if hpx is None else round(hpx, 4)), got, hgot


two = [fill(CE, "BUY", 65, 140.0, 20), fill(CE, "BUY", 65, 130.0, 2)]
check("closed in two pieces: both count", priced(two, 130) == (135.0, None, 130, 0), str(priced(two, 130)))
check("order-book order does not matter", priced(two[::-1], 65) == (130.0, None, 65, 0) and priced(two, 65) == (130.0, None, 65, 0), str(priced(two[::-1], 65)))
part = [fill(CE, "BUY", 130, 168.0, 25), fill(CE, "BUY", 65, 131.0, 1)]
check("only the part of an older order that is still needed", priced(part, 130) == (149.5, None, 130, 0), str(priced(part, 130)))
big = [fill(CE, "BUY", 65, 168.0, 25), fill(CE, "BUY", 195, 120.0, 1)]
check("one bigger buy covers it: nothing older is mixed in", priced(big, 130) == (120.0, None, 130, 0), str(priced(big, 130)))
check("fewer bought than the bot held: that quantity only", priced([fill(CE, "BUY", 65, 131.0, 1)], 130) == (131.0, None, 65, 0))
ignored = [fill(CE, "BUY", 65, 99.0, 90), fill(CE, "BUY", 65, 98.0, 1, status="REJECTED"), fill(HSYM, "BUY", 65, 97.0, 1)]
check("before the entry, not complete, or another option: ignored", priced(ignored, 65) == (None, None, 0, 0), str(priced(ignored, 65)))
stamp = lambda mins: (datetime.now() - timedelta(minutes=mins)).strftime("%Y-%m-%d %H:%M:%S")
resting = [fill(CE, "BUY", 65, 131.0, 40, exchange_update_timestamp=stamp(1)), fill(CE, "BUY", 65, 168.8, 10, exchange_update_timestamp=stamp(10))]
check("a limit order placed early but filled last is the newest", priced(resting, 65) == (131.0, None, 65, 0), str(priced(resting, 65)))
hedges = [fill(CE, "BUY", 65, 131.0, 1), fill(HSYM, "SELL", 65, 9.0, 30), fill(HSYM, "SELL", 130, 4.7, 1)]
check("hedge: newest sells only, up to the hedge held", priced(hedges, 65, 130) == (131.0, 4.7, 65, 130), str(priced(hedges, 65, 130)))

print("\n[18] the held count survives a restart; older saved state means 'same as the short'")
import json as _json
t = surplus(); main._save_state()
saved = _json.loads(main._STATE_FILE.read_text())["trade"]
check("saved state carries hedge_qty", saved["hedge_qty"] == H, str(saved.get("hedge_qty")))
old = call_trade(lots=130)
check("a trade with a hedge but no recorded count = as many as the short", old.hedge_qty == 130)
check("no hedge: count stays 0", call_trade(hedge=False).hedge_qty == 0)
t = surplus(); main._save_state(); main.monitor.clear_trade()
main._get_kite = lambda: NS(positions=lambda: {"net": [{"tradingsymbol": "NIFTY26O1922600CE", "quantity": -130}, {"tradingsymbol": HSYM, "quantity": H}]})
main._restore_positions_from_kite()
check("restored after restart with all 6 hedge lots", main.monitor.trade is not None and main.monitor.trade.hedge_qty == H and main.monitor.trade.lots == 130, str(main.monitor.trade))
st = strangle(); main._save_state()
sv = _json.loads(main._STATE_FILE.read_text())["strangle_legs"]
check("strangle state carries both hedge counts", sv["hedge_ce_qty"] == H and sv["hedge_pe_qty"] == H, str(sv))

st = strangle(lots=195); main.strangle_legs.hedge_ce_qty = main.strangle_legs.hedge_pe_qty = 0; main._save_state()
_s = _json.loads(main._STATE_FILE.read_text()); _s["strangle_legs"].pop("hedge_ce_qty"); _s["strangle_legs"].pop("hedge_pe_qty"); main._STATE_FILE.write_text(_json.dumps(_s))     # as the OLD code saved it
main.monitor.clear_trade(); main.strangle_legs = None
main._get_kite = lambda: NS(positions=lambda: {"net": [{"tradingsymbol": s, "quantity": q} for s, q in (("NIFTY26O1922600CE", -195), ("NIFTY26O1922300PE", -195), ("NIFTY26O1923200CE", 195), ("NIFTY26O1921700PE", 195))]})
main._restore_positions_from_kite(); st = main.monitor.trade; ORDERS.clear()
main._handle_management_decision(decision(2), st, 22450.0, None, None, None, OCS(), None)
main._handle_management_decision(exit_decision("Target hit"), st, 22450.0, None, None, None, OCS(), None)
check("strangle saved by the OLD code: after a booking, the close still sells all 3 lots of each hedge", sells() == sorted([("NIFTY26O1923200CE", 195), ("NIFTY26O1921700PE", 195)]), str(ORDERS))

print("\n[19] end of day: exit at 3:25, retry at 3:27, fill checks at 3:26 and 3:29")
check("flatten and retry times", main._eod_flatten_times() == ["15:25", "15:27"] and main._EOD_LABEL == "3:25 PM", str(main._eod_flatten_times()))
check("fill checks: one right after, one a minute before the close", main._eod_verify_times() == ["15:26", "15:29"], str(main._eod_verify_times()))
nxt = [main._next_eod_check(datetime(2026, 12, 8, 15, m)) for m in (26, 29)]
check("the alert names the next check", nxt == ["15:29", "15:29"], str(nxt))
check("no entry can follow the flatten", main.FORCE_EXIT_HOUR * 60 + main.FORCE_EXIT_MIN < 15 * 60 + 25)
check("no entry can follow the flatten", main.FORCE_EXIT_HOUR * 60 + main.FORCE_EXIT_MIN < 15 * 60 + 15
      and main.STRANGLE_CUTOFF_HOUR * 60 + main.STRANGLE_CUTOFF_MIN < 15 * 60 + 15)

print("\n[20] the trailing profit lock runs in the every-minute guard")
PRICE = [149.37]
main._reconcile_open_trade = lambda kite: "OK"
main.get_current_nifty_price = lambda kite: 22500.0
main._sl_crossed = lambda trade, spot: False
main._leg_ltps = lambda kite, trade: (PRICE[0], None, None)
main._fetch_oc_for_trade = lambda kite, expiry, oc_nearest=None: oc(call={22600: PRICE[0], 23200: 4.0})


def guard(price):
    PRICE[0] = price
    main.guard_check()


def fresh(lots=195):
    reset()
    return call_trade(lots=lots)


at_profit = lambda t, rs: t.entry_premium - rs / t.entry_lots          # the option price at which the trade shows Rs `rs`
t = fresh(); guard(at_profit(t, 2900)); guard(at_profit(t, 500))
check("below Rs 3,000 the lock is not armed: no exit however much is given back", not ORDERS and main.monitor.trade is t and abs(t.peak_unrealised - 2900) < 1, str((ORDERS, t.peak_unrealised)))
t = fresh(); guard(at_profit(t, 4800))
saved = __import__("json").loads(main._STATE_FILE.read_text())["trade"]
check("the high-water mark is taken between scans and saved for a restart", abs(t.peak_unrealised - 4800) < 1 and abs(saved["peak_unrealised"] - 4800) < 1 and not ORDERS, str((t.peak_unrealised, saved.get("peak_unrealised"))))
guard(at_profit(t, 3200))
check("a smaller dip than 35% holds (floor Rs 3,120)", not ORDERS and main.monitor.trade is t)
guard(at_profit(t, 2850))
check("35% given back: the guard exits the whole trade, hedge included", ORDERS == [("BUY", "NIFTY26O1922600CE", 195), ("SELL", HSYM, 195)] and main.monitor.trade is None, str(ORDERS))
check("journaled and tagged as a profit lock", journal()[-1]["exit_reason"] == "PROFIT_LOCK" and float(journal()[-1]["main_pnl"]) > 2700, str(journal()[-1:]))

print("\n[21] after 2 of 3 lots are booked, the last lot keeps the same lock")
t = fresh(); guard(at_profit(t, 10500))
main._handle_management_decision(decision(2), t, 22580.0, None, None, None, oc(call={22600: PRICE[0], 23200: 4.0}), None)
t = main.monitor.trade; ORDERS.clear()
check("1 lot left, mark and original size unchanged", t.lots == 65 and t.entry_lots == 195 and abs(t.peak_unrealised - 10500) < 1, str((t.lots, t.entry_lots, t.peak_unrealised)))
guard(at_profit(t, 7000))
check("a third of the best move given back: still held (floor is 65% of the peak)", not ORDERS)
guard(at_profit(t, 6800))
check("35% given back: the last lot is closed with all the hedge", ORDERS == [("BUY", "NIFTY26O1922600CE", 65), ("SELL", HSYM, 195)] and main.monitor.trade is None, str(ORDERS))

print("\n[22] adding lots does not trip the lock by itself")
t = fresh(260); guard(at_profit(t, 6500)); price = PRICE[0]
main._paused_now = lambda: False
main._handle_management_decision(main.ManagementDecision(action=main.PYRAMID_ADD, lots=4, reason="cushioned", score=3), t, 22500.0, None, None, None, oc(call={22600: price, 23200: 4.0}), None)
t = main.monitor.trade; ORDERS.clear()
check("the mark is re-measured from the blended entry (half, for 4 added to 4)", t.lots == 520 and abs(t.peak_unrealised - 3250) < 1, str((t.lots, t.peak_unrealised)))
guard(price)
check("the next minute at the same price: still in the trade", not ORDERS and main.monitor.trade is t, str(ORDERS))
guard(t.entry_premium - (t.peak_unrealised * 0.64) / t.entry_lots)
check("a real 35% give-back from the new entry still exits all 8 lots", ORDERS and ORDERS[0] == ("BUY", "NIFTY26O1922600CE", 520) and main.monitor.trade is None, str(ORDERS))

print("\n[23] the day floor still comes first, and strangles have no trailing lock")
t = fresh(); main._day_realised_pnl = -9800.0; guard(at_profit(t, -400))
check("daily loss limit: still the daily-loss breaker", journal()[-1]["exit_reason"] == "DAILY_LOSS_BREAKER", str(journal()[-1:]))
reset(); st = strangle()
main._leg_ltps = lambda kite, trade: (None, 10.0, 10.0)
main.guard_check(); main._leg_ltps = lambda kite, trade: (None, 120.0, 120.0); ORDERS.clear(); main.guard_check()
check("a strangle is covered too (section [26] has the details): armed by a big profit, closed once it gives it back", st.peak_unrealised > 20000 and main.monitor.trade is None
      and {r["exit_reason"] for r in journal()[-2:]} == {"PROFIT_LOCK"}, str((ORDERS, st.peak_unrealised)))

print("\n[24] the 15-minute scan still applies the same lock")
import signals.position_manager as PM
_bull, _bear = PM.bullish_score, PM.bearish_score
PM.bullish_score = PM.bearish_score = lambda tl, rsi, opt: (0, [])
t = fresh(); t.peak_unrealised = 4800.0
d = main.evaluate_position(trade=t, tl=None, rsi=None, opt=None, current_ltp=at_profit(t, 3000))
check("scan: armed peak, 35% given back -> full exit with the lock's reason", d.action == main.EXIT_FULL and d.reason.startswith("Trailing profit lock"), str((d.action, d.reason)))
PM.bullish_score, PM.bearish_score = _bull, _bear

print("\n[25] the trailing-lock exit is checked for a fill, without touching a short of your own")
main.HEDGE_COVER_WAIT_SEC = 0              # these fakes never show a fill: do not wait 10 s for it at every exit
CE = "NIFTY26O1922600CE"
CHASED = []
main.place_buy_limit_exact = lambda kite, sym, qty, price, product="NRML", exchange=None: (CHASED.append(("NEW", sym, qty)) or NS(success=True, error=None, order_id=f"C{len(CHASED)}"))
main.modify_order_price = lambda kite, order, price: (CHASED.append(("MODIFY", order["order_id"], order.get("pending_quantity"))) or NS(success=True, error=None))
main._is_market_open = lambda: True
main._leg_ltps = lambda kite, trade: (PRICE[0], None, None)        # section [23] left the strangle prices in


class Book:
    def __init__(self): self.short, self.book = 0, []
    def positions(self): return {"net": [{"tradingsymbol": CE, "quantity": -self.short}]}
    def orders(self): return self.book
    def ltp(self, keys): return {k: {"last_price": 130.0} for k in keys}


def order(oid, status, filled, pending=0):
    return {"order_id": oid, "tradingsymbol": CE, "transaction_type": "BUY", "status": status, "filled_quantity": filled,
            "pending_quantity": pending, "quantity": filled + pending, "price": 132.0}


def locked_exit(accepted=True):
    """A guard-driven trailing exit of 3 lots whose buy-back is order B1; returns the fake broker used by the fill check."""
    t = fresh(); main._get_kite = lambda: object(); guard(at_profit(t, 4800))
    main.place_buy_order = lambda kite, sym, qty, product="NRML", price=None, exchange=None: (ORDERS.append(("BUY", sym, qty)) or NS(success=accepted, error=None if accepted else "rejected", order_id="B1" if accepted else None))
    main._exit_verify.clear(); guard(at_profit(t, 2800))
    broker = Book(); CHASED.clear(); POSTS.clear(); ERRS.clear()
    main._get_kite = lambda: broker
    return broker


later = lambda s=60: main.verify_exit_fills(datetime.now() + timedelta(seconds=s))
b = locked_exit()
check("the profit-lock exit is queued for a fill check, following its own order", len(main._exit_verify) == 1 and main._exit_verify[0]["kind"] == "Trailing-lock exit"
      and main._exit_verify[0]["order_ids"] == ["B1"] and main._exit_verify[0]["qty"] == 195, str(main._exit_verify))
b.short, b.book = 0, [order("B1", "COMPLETE", 195)]; later()
check("filled: one confirmation, no orders", not CHASED and not main._exit_verify and any("Trailing-lock exit verified" in p and md_ok(p) for p in POSTS), str((CHASED, POSTS)))
b = locked_exit(); b.short, b.book = 130, [order("B1", "COMPLETE", 195)]; later()
check("filled, but you hold your own short in the same option: it is NOT bought back", not CHASED and not main._exit_verify and not ERRS and any("left alone" in p and md_ok(p) for p in POSTS), str((CHASED, POSTS, ERRS)))
b = locked_exit(); b.short, b.book = 195, [order("B1", "OPEN", 0, 195)]; later()
check("still resting: the same order is re-priced and you are alerted", CHASED == [("MODIFY", "B1", 195)] and len(main._exit_verify) == 1 and ERRS and "NOT filled" in ERRS[0], str((CHASED, ERRS)))
b = locked_exit(); b.short, b.book = 260, [order("B1", "OPEN", 65, 130)]; later()
check("part filled, plus your own short: only the bot's remaining 2 lots are chased", CHASED == [("MODIFY", "B1", 130)], str(CHASED))
b = locked_exit(); b.short, b.book = 195, [order("B1", "REJECTED", 0)]; later()
check("rejected by the exchange: a new buy-back for the bot's quantity", CHASED == [("NEW", CE, 195)] and main._exit_verify[0]["order_ids"] == ["B1", "C1"], str((CHASED, main._exit_verify)))
b.short, b.book = 130, [order("B1", "REJECTED", 0), order("C1", "COMPLETE", 195)]; CHASED.clear(); later(120)
check("...once that fills the check ends, and your own short is left alone", not CHASED and not main._exit_verify, str((CHASED, main._exit_verify)))
b = locked_exit(accepted=False); b.short = 195; later()
check("buy-back refused outright: the check places it", CHASED == [("NEW", CE, 195)], str(CHASED))

print("\n[26] strangle profit lock: arms at Rs 2,000 on both legs together, gives back 35%")
CE_S, PE_S = "NIFTY26O1922600CE", "NIFTY26O1922300PE"
SP = [100.0, 90.0]
main._leg_ltps = lambda kite, trade: (None, SP[0], SP[1])
main._get_kite = lambda: object()


def sprices(rs):
    d = rs / (2 * 130)
    return 100.0 - d, 90.0 - d


def sguard(rs):
    SP[0], SP[1] = sprices(rs)
    main.guard_check()


def sfresh():
    st = strangle()
    main.place_buy_order, main.place_sell_order = REAL_BUY, REAL_SELL
    main._fetch_oc_for_trade = lambda kite, expiry, oc_nearest=None: oc(call={22600: SP[0], 23200: 4.0}, put={22300: SP[1], 21700: 4.5})
    main._exit_verify.clear()
    return st


check("owner's arm level is Rs 2,000 (the 3-lot baseline is Rs 1,000)", PM.STRANGLE_LOCK_ARM_PNL == 2000 and __import__("config").STRANGLE_LOCK_ARM_PNL == 2000)
st = sfresh(); sguard(1900); sguard(200)
check("below Rs 2,000 the lock is not armed: no exit however much is given back", not ORDERS and main.monitor.trade is st and abs(st.peak_unrealised - 1900) < 1, str((ORDERS, st.peak_unrealised)))
st = sfresh(); sguard(2400)
check("armed: the peak is taken between scans and saved", abs(st.peak_unrealised - 2400) < 1 and not ORDERS and abs(__import__("json").loads(main._STATE_FILE.read_text())["trade"]["peak_unrealised"] - 2400) < 1)
sguard(1700)
check("a dip smaller than 35% holds (floor Rs 1,560)", not ORDERS and main.monitor.trade is st)
sguard(1500)
check("35% given back: both legs and both hedges are closed", sorted(o[1] for o in ORDERS if o[0] == "BUY") == sorted([CE_S, PE_S]) and sells() == both and main.monitor.trade is None, str(ORDERS))
check("the journal says profit lock, and the fill check is queued for both legs", {r["exit_reason"] for r in journal()[-2:]} == {"PROFIT_LOCK"} and len(main._exit_verify) == 2, str((journal()[-2:], main._exit_verify)))

st = sfresh(); main._day_realised_pnl = -9800.0; sguard(-400)
check("the daily loss limit still comes first", {r["exit_reason"] for r in journal()[-2:]} == {"DAILY_LOSS_BREAKER"}, str(journal()[-2:]))
main._day_realised_pnl = 0.0

print("  one leg closes on its own, the other keeps running")
st = sfresh(); sguard(1200)
main._handle_management_decision(main.ManagementDecision(action=main.EXIT_CE_LEG, reason="Bullish", reasons=["r"], score=2), st, 22450.0, None, None, None, oc(call={22600: SP[0], 23200: 4.0}, put={22300: SP[1], 21700: 4.5}), None)
booked = (100.0 - SP[0]) * 130
check("the closed leg's profit is remembered and saved", abs(st.closed_leg_pnl - booked) < 1 and main.strangle_legs.remaining_leg == "PE"
      and abs(__import__("json").loads(main._STATE_FILE.read_text())["trade"]["closed_leg_pnl"] - booked) < 1, str((st.closed_leg_pnl, booked)))
ORDERS.clear(); SP[1] = 90.0 - 1500 / 130                       # PE alone now shows Rs 1,500: strangle total = booked + 1,500
main.guard_check()
check("the lock counts it: total %d is above Rs 2,000, so it is armed (peak %d)" % (booked + 1500, st.peak_unrealised), abs(st.peak_unrealised - (booked + 1500)) < 1 and not ORDERS, str((st.peak_unrealised, ORDERS)))
SP[1] = 90.0 - (0.64 * (booked + 1500) - booked) / 130
main.guard_check()
check("it closes the remaining leg when the WHOLE strangle gives back 35%", [o for o in ORDERS if o[0] == "BUY"] == [("BUY", PE_S, 130)] and main.monitor.trade is None, str(ORDERS))
check("the hedge of the running leg is sold", ("SELL", "NIFTY26O1921700PE", H) in ORDERS, str(ORDERS))

print("  adding lots to a strangle does not trip it, the 15-minute scan applies it too")
st = sfresh(); st.peak_unrealised = 5200.0
main._paused_now = lambda: False
main._handle_management_decision(main.ManagementDecision(action=main.PYRAMID_ADD, lots=2, reason="cushioned", score=3), st, 22450.0, None, None, None, oc(call={22600: 70.0, 23200: 4.0}, put={22300: 60.0, 21700: 4.5}), None)
check("the peak is re-measured from the blended entries (5,200 - 30 x 130)", abs(main.monitor.trade.peak_unrealised - 1300.0) < 1, str(main.monitor.trade.peak_unrealised))
st = sfresh(); st.peak_unrealised = 3000.0
PM.bullish_score = PM.bearish_score = lambda tl, rsi, opt: (0, [])
d = main.evaluate_position(trade=st, tl=None, rsi=None, opt=None, strangle_legs=main.strangle_legs, strangle_ce_ltp=sprices(1500)[0], strangle_pe_ltp=sprices(1500)[1])
check("scan: armed peak, 35% given back -> full exit with the lock's reason", d.action == main.EXIT_FULL and d.reason.startswith("Trailing profit lock: strangle"), str((d.action, d.reason)))
d = main.evaluate_position(trade=st, tl=None, rsi=None, opt=None, strangle_legs=main.strangle_legs, strangle_ce_ltp=None, strangle_pe_ltp=sprices(1500)[1])
check("a missing price never triggers it", d.action != main.EXIT_FULL, str(d.action))
PM.bullish_score, PM.bearish_score = _bull, _bear

print("\n[27] the end-of-day check follows the bot's own buy-back, not the account's net position")
main._leg_ltps = lambda kite, trade: (PRICE[0], None, None)
main._fetch_oc_for_trade = lambda kite, expiry, oc_nearest=None: oc(call={22600: PRICE[0], 23200: 4.0})


def eod(accepted=True, with_id=True, lots=195):
    t = fresh(lots); main._get_kite = lambda: object(); PRICE[0] = 120.0
    main.place_buy_order = lambda kite, sym, qty, product="NRML", price=None, exchange=None: (ORDERS.append(("BUY", sym, qty)) or NS(success=accepted, error=None if accepted else "rejected", order_id=("B1" if with_id and accepted else None)))
    main.place_sell_order = lambda kite, sym, qty, product="NRML", price=None, exchange=None: (ORDERS.append(("SELL", sym, qty)) or NS(success=True, error=None, order_id="S1"))
    main._eod_verify.clear(); main.eod_flatten()
    kb = Book(); CHASED.clear(); POSTS.clear(); ERRS.clear(); main._get_kite = lambda: kb
    return kb


b = eod()
check("the flatten registers a check that follows its own order", len(main._eod_verify) == 1 and main._eod_verify[0]["order_ids"] == ["B1"] and main._eod_verify[0]["qty"] == 195, str(main._eod_verify))
b.short, b.book = 0, [order("B1", "COMPLETE", 195)]; main.verify_eod_flatten()
check("filled and flat: verified, nothing placed", not CHASED and not main._eod_verify and any("verified" in p and "left alone" not in p and md_ok(p) for p in POSTS), str((CHASED, POSTS)))
b = eod(); b.short, b.book = 130, [order("B1", "COMPLETE", 195)]; main.verify_eod_flatten()
check("7 Dec: filled, but you hold your own short in the same option -> NOT bought back, and you are told", not CHASED and not ERRS and not main._eod_verify
      and any("left alone" in p and "short 130" in p and md_ok(p) for p in POSTS), str((CHASED, POSTS, ERRS)))
b = eod(); b.short, b.book = 195, [order("B1", "OPEN", 0, 195)]; main.verify_eod_flatten(final=False)
check("still resting: the same order is re-priced and the check stays queued", CHASED == [("MODIFY", "B1", 195)] and len(main._eod_verify) == 1 and ERRS, str((CHASED, ERRS)))
b = eod(); b.short, b.book = 260, [order("B1", "OPEN", 65, 130)]; main.verify_eod_flatten()
check("part filled plus your own short: only the bot's remaining 2 lots are chased", CHASED == [("MODIFY", "B1", 130)], str(CHASED))
b = eod(); b.short, b.book = 195, [order("B1", "REJECTED", 0)]; main.verify_eod_flatten()
check("rejected: a new buy-back for the bot's quantity, remembered", CHASED == [("NEW", CE, 195)] and main._eod_verify[0]["order_ids"] == ["B1", "C1"], str((CHASED, main._eod_verify)))
b.short, b.book = 130, [order("B1", "REJECTED", 0), order("C1", "COMPLETE", 195)]; CHASED.clear(); POSTS.clear(); main.verify_eod_flatten(final=True)
check("...once that fills, your own short is left alone", not CHASED and not main._eod_verify, str((CHASED, main._eod_verify)))
b = eod(with_id=False); b.short, b.book = 195, []; main.verify_eod_flatten()
check("no order id known (older path): the account's net position decides, as before", CHASED == [("NEW", CE, 195)], str(CHASED))

print("\n[28] the owner's bot sells premiums of at most Rs 125")
import strategy.option_signal as OS
check("owner setting: Rs 125, Bank Nifty / Sensex profiles keep their own band", OS.SELL_PREMIUM_MAX == 125.0 and __import__("config").SELL_PREMIUM_MAX == 125.0)
mk = lambda prices: {k: NS(strike=k, ltp=v) for k, v in prices.items()}
chain = NS(spot_price=26000.0, call_data=mk({26100: 210.0, 26150: 200.5, 26200: 170.0, 26250: 145.0, 26300: 126.0, 26350: 111.65, 26400: 95.0, 26700: 25.0}),
           put_data=mk({25900: 190.0, 25800: 140.0, 25700: 124.0, 25650: 101.0, 25400: 28.0}))
check("8 Dec 10:45: resistance at 26150 (Rs 200.50) -> sells 26350 CE at Rs 111.65", OS._select_call_strike(chain, 26150.0) == (26350, 111.65), str(OS._select_call_strike(chain, 26150.0)))
check("puts too: support 25900 -> 25700 PE at Rs 124", OS._select_put_strike(chain, 25900.0) == (25700, 124.0), str(OS._select_put_strike(chain, 25900.0)))
check("never closer to spot than the level, even if the level is already cheap", OS._select_call_strike(chain, 26400.0) == (26400, 95.0) and OS._select_put_strike(chain, 25650.0) == (25650, 101.0))
thin = NS(spot_price=26000.0, call_data=mk({26100: 200.0, 26150: 150.0, 26200: 25.0}), put_data={})
check("if the first strike under Rs 125 is below Rs 30, no trade on that side", OS._select_call_strike(thin, 26100.0) == (None, None), str(OS._select_call_strike(thin, 26100.0)))

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
