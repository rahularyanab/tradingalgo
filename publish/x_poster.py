"""
X (Twitter) poster: reads the bot's signal outbox and posts to X on a fixed daily plan.

Runs as its OWN process (systemd: signal-publisher.service), never inside the trading bot:
    venv/bin/python -m publish.x_poster

Daily plan (market days only — weekdays not listed in publish/nse_holidays.txt). Since 2026-11-30
(Rahul: every trade on X; cap raised to 12 on 2026-12-15), at most DAILY_CAP text posts + the day card:
    09:05        one trading-wisdom line, rotating through publish/quotes.py
    (trade and close posts go out DELAY_MIN = 5 minutes after the event — live is for subscribers)
    ~10:00 on    a post when a position OPENS, for every ADD and partial booking, and when it fully
                 CLOSES (with its result) — adds/partials only while the cap keeps room for exits
    15:35        day closed — ONLY on a day with no trade posted; on a trade day the 15:47 day card
                 (publish/day_card.py, its own post outside the cap) is the summary, with month so far
Typical trade day: quote + open + booking + close + card = 5; at most 12 + card = 13.
Quote chains (Rahul, 2026-12-12): a trade's CLOSE post quotes its OPEN post; separately, each day
card (publish/day_card.py) quotes the PREVIOUS day card, so the daily P&L posts form one track-record
chain. If X refuses a quote, the post goes out as a reply to that post instead, then on its own.
An add or booking that leaves the model size unchanged (whole-lot rounding) gets no post.
Switched off (flags below, kept for later): the 09:00 greeting, the 09:15 scan, hourly P&L lines,
and the text close on trade days.

The cap always keeps room for (a) the day-close post and (b) the exit of every position it
announced, so followers never see an entry without its exit or a day without its close. An
entry that would not leave that room is not announced (and its exit is then not posted either).

Safe by default:
  * DRY RUN unless X_LIVE=1. Dry run writes the exact text to logs/x_poster_dryrun.log and
    counts toward the cap exactly like a real post.
  * First start (no cursor) begins at the END of the outbox — it never replays old trades.
  * Events from an earlier day are never posted (only tallied).
  * Hourly lines older than SNAPSHOT_MAX_AGE are skipped; late trade posts say "(delayed)".
  * No links in posts (X charges far more for a post with a URL).
  * MODEL SIZE, not the owner's fills: every trade is shown at a fixed size by signal grade
    (STRONG 3, MODERATE 2, STRANGLE 1 per leg), so margin step-downs, the 14:00 half-size rule
    and profit-lock cuts never change what followers see. Its ₹ come from publish/follow.py — the
    same whole-lot ledger the Telegram channel uses — i.e. what a follower really makes following
    the posts in whole lots. Every ₹ figure is rounded to whole rupees before it is added up, so a
    day = the sum of its trade posts and a month = the sum of its days.

MANUAL MODE (X_MODE=manual in x.env, since 2026-12-17): nothing is sent to the X API. Each post the plan
would make goes to the owner's Telegram draft bot instead, as plain text with a "Post on X" button that opens
X with the text filled in; Rahul reads it and presses Post himself (the day card arrives as a photo he attaches).
The draft bot's token and chat come from X_DRAFT_ENV (default /opt/market-news/tg.env). No daily cap in this
mode — he chooses what to post.

Credentials come from X_ENV_FILE (default /opt/trading-algo/x.env, chmod 600), never from the
trading bot's .env:
    X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET, X_LIVE=0|1
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import urllib.parse
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import requests

import paths as _paths
from publish import follow as F

logger = logging.getLogger("x_poster")

IST = ZoneInfo("Asia/Kolkata")
POST_URL = "https://api.x.com/2/tweets"
OUTBOX: Path = _paths.SIGNAL_OUTBOX
CURSOR: Path = _paths.LOGS_DIR / "x_poster_cursor.json"
DRYRUN_LOG: Path = _paths.LOGS_DIR / "x_poster_dryrun.log"
HOLIDAYS_FILE: Path = Path(__file__).with_name("nse_holidays.txt")
ENV_FILE = Path(os.environ.get("X_ENV_FILE", str(_paths.ROOT / "x.env")))
HANDLE = os.environ.get("X_HANDLE", "@ThetaDeskIN")

# LEAN PLAN (2026-12-17): X marked the account as spam / platform manipulation (ten templated posts a day, the same
# four hashtags on all of them). Fewer, plainer posts now; Telegram still carries every entry, add and exit.
# The earlier plan (cap 12, an entry post + an exit post per trade, hashtags, a daily quote) is kept behind the flags.
DAILY_CAP = 4              # text posts; + the day card = 5 a day at most
POST_ENTRIES = False       # False: no post when a trade opens; ONE post when it closes (entry, exit and result in it)
POST_QUOTE = False         # the 09:05 trading-wisdom line (same time, same shape every day)
USE_HASHTAGS = False       # the shared hashtag line on every post
POST_ADDS = True           # a post for every pyramid add (when the model size changes)
POST_PARTIALS = True       # a post for every partial booking / strangle leg closed (when the model size changes)
POST_GREETING = False      # 09:00 "follow us" post
POST_SCAN = False          # 09:15 first-scan post
POST_HOURLY = False        # hourly P&L lines
CLOSE_ALWAYS = False       # False: the 15:35 text close only on a day with no trade posted (the card covers the rest)
DELAY_MIN = 5              # trade events go out this many minutes after they happen (live alerts are for subscribers).
                           # Overridden by X_DELAY_MIN in x.env; 0 = real time. Greeting and quote are never delayed.
MODEL_LOTS = F.STANDARD                                    # STRONG 3 · MODERATE 2 · STRANGLE 1/leg (Rahul, 2026-11-26)
POLL_SEC = 15
GREETING_FROM, GREETING_UNTIL = dtime(9, 0), dtime(9, 15)
QUOTE_FROM, QUOTE_UNTIL = dtime(9, 5), dtime(9, 15)       # daily trading-wisdom line (publish/quotes.py)
SCAN_FROM, SCAN_UNTIL = dtime(9, 15), dtime(9, 45)
QUIET_AFTER_TRADE = 30 * 60         # no hourly line within this long after a trade post
SNAPSHOT_MAX_AGE = 20 * 60          # skip an hourly P&L line older than this
LATE_AFTER = 10 * 60                # trade posts older than this get "(delayed)"
MAX_LEN = 280
MANUAL = False                 # set by load_env() from X_MODE=manual
MANUAL_CAP = 50                # drafts a day in manual mode (a safety stop only; he picks what to post)
DRAFT_ENV = Path(os.environ.get("X_DRAFT_ENV", "/opt/market-news/tg.env"))
INTENT_MAX = 1900              # Telegram URL buttons must stay under 2,048 characters
HASHTAGS = "#Nifty #OptionSelling #AlgoTrading"


def _tags() -> list:
    return [HASHTAGS] if USE_HASHTAGS else []

_REASONS = {
    "SL_HIT": "Stop-loss hit", "PROFIT_BOOK": "Profit booked", "SIGNAL_EXIT": "Signal reversed",
    "STRANGLE_LEG_EXIT": "Leg closed on signal", "EOD": "End-of-day exit", "EOD_FLATTEN": "End-of-day exit",
    "TARGET": "Target hit", "MANUAL_EXIT": "Closed manually", "DAY_FLOOR": "Daily loss limit",
    "PROFIT_LOCK": "Trailing profit lock",
}
_BIAS = {
    "CALL_SELL": "Bearish — favours selling calls",
    "PUT_SELL": "Bullish — favours selling puts",
    "STRANGLE": "Range-bound — favours selling both sides",
    "NO_SIGNAL": "No clear edge yet",
}


# ── small helpers ────────────────────────────────────────────────────────────

def now_ist() -> datetime:
    return datetime.now(IST)


def _ts(ev: dict) -> datetime:
    return datetime.fromisoformat(ev["ts"]).astimezone(IST)


def _rs(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}₹{abs(x):,.0f}"


def _pts(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}{abs(x):.1f} pts"


def _px(x) -> str:
    return "~market" if x is None else f"₹{x:,.2f}"


def _num(x) -> str:
    return "—" if x is None else f"{x:,.0f}"


def _day_label(d: date) -> str:
    return d.strftime("%a %-d %b")


def _reason(tag: str) -> str:
    return _REASONS.get(tag, tag.replace("_", " ").capitalize())


def _weight(s: str) -> int:
    return sum(2 if ord(c) > 0x2000 else 1 for c in s)


def _fit(text: str) -> str:
    """X counts most emoji as 2; stay under the limit by dropping the hashtag line first."""
    if _weight(text) <= MAX_LEN:
        return text
    text = "\n".join(l for l in text.split("\n") if not l.startswith("#"))
    if _weight(text) <= MAX_LEN:
        return text                                   # dropping the hashtags was enough: no "…"
    while _weight(text) > MAX_LEN - 1:
        text = text[:-1]
    return text.rstrip() + "…"


def load_holidays() -> set:
    try:
        return {l.split("#")[0].strip() for l in HOLIDAYS_FILE.read_text().splitlines() if l.split("#")[0].strip()}
    except FileNotFoundError:
        return set()


def is_market_day(d: date, holidays: Optional[set] = None) -> bool:
    holidays = load_holidays() if holidays is None else holidays
    return d.weekday() < 5 and d.isoformat() not in holidays


# ── post texts ───────────────────────────────────────────────────────────────

def _when(ev: dict) -> str:
    """The trade's own time; says so when X is running behind."""
    return f"{_ts(ev):%H:%M} IST" + (f" · posted {DELAY_MIN} min late" if DELAY_MIN else "")


def quote_text(idx: int, d: date) -> str:
    from publish.quotes import QUOTES, tags_for
    q = QUOTES[idx % len(QUOTES)]
    return _fit(f"{q}\n\n— Theta Desk · {_day_label(d)}\n{tags_for(idx)}")      # the date keeps repeats unique


def greeting_text(d: date) -> str:
    return _fit(
        f"☀️ Good morning — {_day_label(d)}\n"
        f"Nifty option-selling algo, live from 10:00. Follow {HANDLE} for every entry & exit.\n"
        f"Size: 3 lots strong · 2 moderate · 1/leg strangle\n"
        f"Real-time + 1-lot alerts: ThetaDeskIN on Telegram\n"   # plain text: no link fee, no @-tag
        f"First scan 9:15\n{HASHTAGS}")


def scan_text(ev: dict) -> str:
    t = _ts(ev)
    bias = _BIAS.get(ev.get("action"), ev.get("action", "").replace("_", " ").title())
    score = f" ({ev['score']}/3)" if ev.get("action") in ("CALL_SELL", "PUT_SELL") and ev.get("score") is not None else ""
    lines = [f"📊 First scan {t:%H:%M} — {_day_label(t.date())}",
             f"Nifty spot {_num(ev.get('spot'))}",
             f"Bias: {bias}{score}"]
    if ev.get("resistance") or ev.get("support"):
        lines.append(f"Resistance {_num(ev.get('resistance'))} · Support {_num(ev.get('support'))}")
    if ev.get("pcr"):
        lines.append(f"PCR {ev['pcr']:.2f}")
    lines += ["Signals are re-checked at 10:00 — trading starts 10:00 sharp ⏰", *_tags()]
    return _fit("\n".join(lines))


MIN_SIZE_NOTE = "Minimum size: the day wasn't green by 2 PM"


def model_lots(ev: dict) -> int:
    return F.lots_for(F.STANDARD, ev.get("strength"), ev.get("structure"), bool(ev.get("min_size")))


def _lots_word(n: int) -> str:
    return f"{n} lot{'s' if n != 1 else ''}"


def entry_text(ev: dict, late: bool) -> str:
    legs = ev["legs"]
    n = model_lots(ev)
    d = " (delayed)" if late else ""
    grade = {"STRONG": "strong signal", "MODERATE": "moderate signal"}.get(ev.get("strength") or "", "")
    if ev["structure"] == "STRANGLE":
        head = f"🔴 NEW TRADE{d} — Nifty strangle"
        what = f"{_lots_word(n)} each: " + " + ".join(f"{l['strike']} {l['leg']} @ {_px(l['price'])}" for l in legs)
        stop = f"spot above {_num(ev['sl_spot'])} / below {_num(ev.get('sl_spot_put'))}"
    else:
        l = legs[0]
        head = f"🔴 NEW TRADE{d} — Nifty" + (f", {grade}" if grade else "")
        what = f"{_lots_word(n)} {l['strike']} {l['leg']} @ {_px(l['price'])}"
        stop = f"spot {'above' if l['leg'] == 'CE' else 'below'} {_num(ev['sl_spot'])}"
    lines = [head, f"Sold {what}", f"Spot {_num(ev['spot'])} · Stop: {stop}"]
    if ev.get("hedge"):
        h = ev["hedge"]
        lines.append(f"Hedge: bought {_lots_word(n)} {h['strike']} {legs[0]['leg']} @ {_px(h['price'])}")
    if ev.get("min_size"):
        lines.append(MIN_SIZE_NOTE)
    lines += [_when(ev), *_tags()]
    return _fit("\n".join(lines))


def exit_text(ev: dict, result_rs: Optional[int], lots: int, late: bool) -> str:
    if ev.get("structure") == "STRANGLE":
        what = "Nifty strangle" if ev["leg"] == "BOTH" else f"Nifty strangle, last leg {ev['strike']} {ev['leg']}"
    else:
        what = f"Nifty {ev['strike']} {ev['leg']}"
    icon = "✅" if (result_rs if result_rs is not None else ev.get("pnl") or 0) >= 0 else "❌"
    lines = [f"{icon} TRADE CLOSED{' (delayed)' if late else ''} — {what} @ {_px(ev.get('exit_price'))}",
             _reason(ev["reason"]) + (f" · {_pts(ev['points'])}" if ev.get("points") is not None else "")]
    if result_rs is not None:
        lines.append(f"Trade result: {_rs(result_rs)} ({_lots_word(lots)}{' each leg' if ev.get('structure') == 'STRANGLE' else ''})")
    lines += [_when(ev), *_tags()]
    return _fit("\n".join(lines))


def closed_variants(ev: dict, pos: dict, result_rs: int, lots: int, late: bool) -> list:
    """Lean plan: the post for a trade, when it closes — what was sold, how it ended, the result at model
    size. Three wordings of the SAME facts (strike, entry, exit, points, ₹, the 3/2/1 plan label, times):
    in manual mode Rahul picks one (and edits it); the API mode posts the first. The wording follows how the
    trade ended (target, profit lock, stop-loss, ...), so a post differs because the trade did."""
    strangle = pos.get("structure") == "STRANGLE"
    legs = pos["legs"]
    if strangle:
        n = " + ".join(f"{l['strike']} {leg}" for leg, l in legs.items())
        ins = "Sold " + " and ".join(f"{leg} @ {_px(l['price'])}" for leg, l in legs.items())
        sold = ins
    else:
        leg, l = next(iter(legs.items()))
        n = f"{l['strike']} {leg}"
        sold = _px(l["price"])
        ins = f"Sold @ {sold}"
    o = _px(ev.get("exit_price"))
    out = f"last part out @ {o}" if pos.get("parts") else f"out @ {o}"
    span = f"{pos['opened'][11:16]}–{_ts(ev):%H:%M}" if pos.get("opened") else f"{_ts(ev):%H:%M}"
    pts_b = f" ({_pts(ev['points'])})" if ev.get("points") is not None else ""
    pts_c = f", {_pts(ev['points'])}" if ev.get("points") is not None else ""
    rs = _rs(result_rs)
    lt = f"{_lots_word(lots)}{' each leg' if strangle else ''}"
    res = f"{rs} on {lt}, 3/2/1 plan"
    sl = _num(pos.get("sl_spot_put") if ev.get("leg") == "PE" and strangle else pos.get("sl_spot"))
    reason = ev.get("reason")
    why = _reason(reason)
    if strangle:
        v = [f"Strangle {n} is closed ({span}): {why.lower()}.\n{ins}; {out}{pts_b}.\nResult {res}.",
             f"Strangle {n} closed — {why.lower()}. {ins}; {out}{pts_b}, {span}. {rs} on {lt} (3/2/1 plan).",
             f"{n} strangle done ({span}): {why}. {ins}, {out}{pts_c}. Net {rs}, {lt} on the 3/2/1 plan."]
    elif reason == "TARGET":
        v = [f"Target reached on the Nifty {n} short ({span}).\n{ins}; {out}{pts_b}.\nResult {res}.",
             f"Nifty {n} short hit its target. In at {sold}, out at {o}{pts_b}, {span}. {rs} on {lt} (3/2/1 plan).",
             f"Target done on the {n} short: {sold} → {o}{pts_c}. {rs} on {lt} of the 3/2/1 plan. Open {span}."]
    elif reason == "PROFIT_LOCK":
        v = [f"The profit lock closed the Nifty {n} short ({span}).\n{ins}; {out}{pts_b}.\nResult {res}.",
             f"Profit-lock exit on the Nifty {n} short. In {sold}, out {o}{pts_b}, {span}. {rs} on {lt} (3/2/1 plan).",
             f"Nifty {n} short taken off by the profit lock: {sold} → {o}{pts_c}. {rs} on {lt} of the 3/2/1 plan ({span})."]
    elif reason == "PROFIT_BOOK":
        v = [f"Profit booked on the Nifty {n} short ({span}).\n{ins}; {out}{pts_b}.\nResult {res}.",
             f"Profit-book exit on the Nifty {n} short — in {sold}, out {o}{pts_b}, {span}. {rs} on {lt} (3/2/1 plan).",
             f"Nifty {n} short, profit-book exit: {sold} → {o}{pts_c}. {rs} on {lt} of the 3/2/1 plan ({span})."]
    elif reason == "SL_HIT":
        v = [f"Stop-loss hit on the Nifty {n} short ({span}): spot went through {sl}.\n{ins}; {out}{pts_b}.\nResult {res}.",
             f"Stopped out of the Nifty {n} short ({span}) — spot crossed {sl}. In {sold}, out {o}{pts_b}. {rs} on {lt} (3/2/1 plan).",
             f"Stop-loss on the {n} short: {sold} in, {o} out{pts_c}. Nifty went through {sl}. {rs} on {lt} of the 3/2/1 plan ({span})."]
    elif reason == "SIGNAL_EXIT":
        v = [f"The signal turned, so the Nifty {n} short came off ({span}).\n{ins}; {out}{pts_b}.\nResult {res}.",
             f"Signal flipped; the Nifty {n} short was closed ({span}). In {sold}, out {o}{pts_b}. {rs} on {lt} (3/2/1 plan).",
             f"Nifty {n} short closed when the signal turned: {sold} → {o}{pts_c}. {rs} on {lt} of the 3/2/1 plan ({span})."]
    elif reason in ("EOD", "EOD_FLATTEN"):
        v = [f"Flat before the close: the Nifty {n} short went out at the end-of-day exit ({span}).\n{ins}; {out}{pts_b}.\nResult {res}.",
             f"End-of-day exit on the Nifty {n} short ({span}): in {sold}, out {o}{pts_b}. {rs} on {lt} (3/2/1 plan).",
             f"Flat at the close: Nifty {n} short out at {o} after going in at {sold}{pts_c}. {rs} on {lt} of the 3/2/1 plan ({span})."]
    else:
        v = [f"Nifty {n} short closed ({span}) — {why.lower()}.\n{ins}; {out}{pts_b}.\nResult {res}.",
             f"Nifty {n} short closed — {why.lower()}. In {sold}, out {o}{pts_b}, {span}. {rs} on {lt} (3/2/1 plan).",
             f"{why}: the Nifty {n} short is closed, {sold} → {o}{pts_c}. {rs} on {lt} of the 3/2/1 plan ({span})."]
    head = "(delayed) " if late else ""
    return [_fit(head + x) for x in v]


def closed_text(ev: dict, pos: dict, result_rs: int, lots: int, late: bool) -> str:
    return closed_variants(ev, pos, result_rs, lots, late)[0]


def _hedge_bit(pos: dict) -> str:
    return " (+ hedge)" if pos.get("hedge") and pos.get("structure") != "STRANGLE" else ""


def add_text(ev: dict, pos: dict, deltas: dict, late: bool) -> str:
    """A pyramid add at model size: what was sold and what is open now."""
    prices = {l["leg"]: l.get("price") for l in ev.get("legs", [])}
    lines = [f"➕ ADDED{' (delayed)' if late else ''} — Nifty"]
    for leg, d in deltas.items():
        px = prices.get(leg)
        lines.append(f"Sold {d} more lot{'s' if d != 1 else ''} {pos['legs'][leg]['strike']} {leg}"
                     + (f" @ {_px(px)}" if px is not None else "") + _hedge_bit(pos))
    now_open = F.size_state(pos, "standard")["open"]
    lines.append("Now short " + " + ".join(f"{_lots_word(n)} {pos['legs'][leg]['strike']} {leg}"
                                           for leg, n in now_open.items() if n)
                 + (f" · avg {_px(ev['blended_entry'])}" if ev.get("blended_entry") else ""))
    lines += [_when(ev), *_tags()]
    return _fit("\n".join(lines))


def partial_text(ev: dict, pos: dict, deltas: dict, slice_rs: Optional[int], late: bool) -> str:
    """A partial booking or one strangle leg closed, at model size; the trade stays open."""
    legs = [leg for leg, d in deltas.items() if d < 0]
    px = ev.get("exit_price") if len(legs) == 1 else None
    lines = [f"💰 {_reason(ev['reason']).upper()}{' (delayed)' if late else ''} — Nifty"]
    for leg in legs:
        lines.append(f"Bought back {_lots_word(-deltas[leg])} {pos['legs'][leg]['strike']} {leg}"
                     + (f" @ {_px(px)}" if px is not None else "") + _hedge_bit(pos))
    if slice_rs is not None:
        lines.append(f"Booked {_rs(slice_rs)}" + (f" · {_pts(ev['points'])}" if ev.get("points") is not None else ""))
    left = {leg: n for leg, n in F.size_state(pos, "standard")["open"].items() if n}
    if left:
        lines.append("Still open: " + " + ".join(f"{_lots_word(n)} {pos['legs'][leg]['strike']} {leg}" for leg, n in left.items()))
    lines += [_when(ev), *_tags()]
    return _fit("\n".join(lines))


def stop_text(ev: dict, late: bool) -> str:
    """The plan's own daily stop fired (PLAN_STOP): exit what is open and take nothing more today."""
    limit = f"₹{ev['limit']:,.0f}"
    lines = [f"🛑 DAILY STOP{' (delayed)' if late else ''} — Nifty"]
    if ev.get("legs"):
        hedge = " (+ hedge)" if ev.get("structure") != "STRANGLE" else ""
        lines.append(f"Day loss reached the {limit} limit. Exit now:")
        for l in ev["legs"]:
            at = f" @ ~{_px(l['price'])}" if l.get("price") is not None else " at market"
            lines.append(f"Buy back {_lots_word(l['lots'])} {l['strike']} {l['leg']}{at}{hedge}")
    else:
        lines.append(f"Day loss reached the {limit} limit.")
    lines += [f"Day P&L: ≈{_rs(round(ev['day_pnl']))} · no more trades today", _when(ev), *_tags()]
    return _fit("\n".join(lines))


def hourly_text(ev: dict, booked: int, open_rs: Optional[int]) -> str:
    """booked / open_rs are model-size rupees, already rounded."""
    lines = [f"⏱ {_ts(ev):%H:%M} IST — Nifty algo"]
    if ev.get("position_open") and open_rs is None:
        lines.append(f"Booked {_rs(booked)} · open P&L updating")
    else:
        lines.append(f"Day P&L: {_rs(booked + (open_rs or 0))}")
        if ev.get("position_open"):
            lines.append(f"Booked {_rs(booked)} · Open {_rs(open_rs)}")
    n = ev.get("trades_closed_today") or 0
    lines.append(f"{n} trade{'s' if n != 1 else ''} closed today" + (" · position open" if ev.get("position_open") else " · flat"))
    lines.extend(_tags())
    return _fit("\n".join(lines))


def close_text(ev: dict, trades: list, day_total: int, month_total: int, month_days: int,
               stopped: bool = False) -> str:
    d = _ts(ev).date()
    lines = [f"🏁 Day closed — {_day_label(d)}"]
    if not trades and not ev.get("trades_closed_today"):
        lines.append("No trade today: the signals never lined up, so the algo stayed out.")
    else:
        lines.append(f"Day P&L: {_rs(day_total)} (1 lot = 65 qty)")
        if trades:
            won = sum(1 for t in trades if t >= 0)
            lines.append(f"Trades: {len(trades)} · ✅ {won} · ❌ {len(trades) - won}")
            if len(trades) > 1:
                lines.append(f"Best {_rs(max(trades))} · Worst {_rs(min(trades))}")
    if ev.get("position_open") and not stopped:
        lines.append("⚠️ A position is still open")
    if stopped:
        lines.append("🛑 Daily stop hit: no trades after it")
    lines.append(f"{d:%b} so far: {_rs(month_total)} ({month_days} day{'s' if month_days != 1 else ''})")
    lines.extend(_tags())
    return _fit("\n".join(lines))


# ── X API (OAuth 1.0a user context, stdlib signing) ──────────────────────────

def _enc(s: str) -> str:
    return urllib.parse.quote(str(s), safe="~-._")


def oauth_header(method: str, url: str, creds: dict, extra_params: Optional[dict] = None,
                 nonce: Optional[str] = None, timestamp: Optional[str] = None) -> str:
    """Authorization header for an X API call. A JSON body is NOT part of the signature;
    extra_params is only for query/form params (and for the known-answer test)."""
    oauth = {
        "oauth_consumer_key": creds["api_key"],
        "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp or str(int(time.time())),
        "oauth_token": creds["access_token"],
        "oauth_version": "1.0",
    }
    params = {**oauth, **(extra_params or {})}
    param_str = "&".join(f"{k}={v}" for k, v in sorted((_enc(k), _enc(v)) for k, v in params.items()))
    base = "&".join([method.upper(), _enc(url), _enc(param_str)])
    key = f"{_enc(creds['api_secret'])}&{_enc(creds['access_secret'])}"
    sig = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    oauth["oauth_signature"] = sig
    return "OAuth " + ", ".join(f'{_enc(k)}="{_enc(v)}"' for k, v in sorted(oauth.items()))


def link_variants(body: dict, quote_id: Optional[str]) -> list:
    """Bodies to try in order: quoting quote_id, then replying to it, then plain (X refused both)."""
    if not quote_id or not str(quote_id).isdigit():
        return [body]
    return [{**body, "quote_tweet_id": str(quote_id)},
            {**body, "reply": {"in_reply_to_tweet_id": str(quote_id)}},
            body]


def send_json(body: dict, creds: dict, quote_id: Optional[str] = None, http=None) -> tuple[bool, bool, str]:
    """POST /2/tweets, linking to quote_id when given. Returns (ok, retryable, detail)."""
    http = http or requests
    variants = link_variants(body, quote_id)
    detail = ""
    for i, b in enumerate(variants):
        try:
            r = http.post(POST_URL, json=b, timeout=20,
                          headers={"Authorization": oauth_header("POST", POST_URL, creds),
                                   "Content-Type": "application/json"})
        except requests.RequestException as e:
            return False, True, f"network: {e}"
        if r.status_code in (200, 201):
            if i:
                logger.warning(f"X refused the {'quote' if i == 1 else 'quote and the reply'} "
                               f"({detail}); posted {'as a reply' if i == 1 else 'on its own'}")
            return True, False, r.json().get("data", {}).get("id", "")
        detail = f"HTTP {r.status_code}: {r.text[:300]}"
        if r.status_code == 429 or r.status_code >= 500:
            return False, True, detail
        if r.status_code not in (400, 403) or i == len(variants) - 1:
            return False, False, detail
    return False, False, detail


def post_to_x(text: str, creds: dict, quote_id: Optional[str] = None) -> tuple[bool, bool, str]:
    """Returns (ok, retryable, detail); detail is the new post id on success."""
    return send_json({"text": text}, creds, quote_id)


def draft_bot() -> tuple:
    """(token, chat id) of the Telegram bot that receives the drafts; ("", "") if not configured."""
    vals = {}
    try:
        for line in DRAFT_ENV.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return vals.get("TELEGRAM_BOT_TOKEN", ""), vals.get("TELEGRAM_CHAT_ID", "")


def intent_url(text: str) -> Optional[str]:
    """x.com link that opens the composer with this text; None if too long for a Telegram button."""
    url = "https://x.com/intent/post?" + urllib.parse.urlencode({"text": text}, quote_via=urllib.parse.quote)
    return url if len(url) <= INTENT_MAX else None


def _draft_call(method: str, data: dict, files: Optional[dict] = None, http=None) -> tuple[bool, bool, str]:
    """One Telegram Bot API call → (ok, retryable, message_id or error). Never puts the token in a message."""
    http = http or requests
    token, chat = draft_bot()
    if not token or not chat:
        return False, False, "draft bot not configured"
    try:
        r = http.post(f"https://api.telegram.org/bot{token}/{method}", data={"chat_id": chat, **data},
                      files=files, timeout=(5, 30))
    except requests.RequestException as e:
        return False, True, f"network: {type(e).__name__}"      # not str(e): it contains the URL, i.e. the token
    try:
        body = r.json()
    except ValueError:
        body = {}
    if body.get("ok"):
        return True, False, str(body["result"]["message_id"])
    return False, r.status_code == 429 or r.status_code >= 500, f"HTTP {r.status_code}: {str(body.get('description'))[:120]}"


def _draft_data(text: str, key: str) -> dict:
    data = {key: text}
    url = intent_url(text)
    if url:
        data["reply_markup"] = json.dumps({"inline_keyboard": [[{"text": "Post on X", "url": url}]]})
    return data


def send_draft(text: str, creds: dict = None, quote_id: Optional[str] = None, variants: Optional[list] = None,
               http=None) -> tuple[bool, bool, str]:
    """Manual mode's poster: the text, as it would be posted, to the draft bot with a Post-on-X button.
    With variants (several wordings of the same facts): all are shown, one button each; he picks and edits."""
    if variants and len(variants) > 1:
        body = "Pick one — the button opens X with that text; edit there if you like.\n\n" + "\n\n".join(
            f"Version {i}\n{v}" for i, v in enumerate(variants, 1))
        data = {"text": body, "disable_web_page_preview": "true"}
        row = [{"text": f"Post v{i}", "url": u} for i, v in enumerate(variants, 1) if (u := intent_url(v))]
        if row:
            data["reply_markup"] = json.dumps({"inline_keyboard": [row]})
        return _draft_call("sendMessage", data, http=http)
    return _draft_call("sendMessage", {**_draft_data(text, "text"), "disable_web_page_preview": "true"}, http=http)


def send_draft_photo(png: bytes, text: str, http=None) -> str:
    """The day card as a photo; its caption is the post text. Returns the message id; raises on failure."""
    ok, _, detail = _draft_call("sendPhoto", _draft_data(text, "caption"),
                                files={"photo": ("day.png", png, "image/png")}, http=http)
    if not ok:
        raise RuntimeError(f"draft bot sendPhoto {detail}")
    return detail


def load_env() -> tuple[dict, bool]:
    vals = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    get = lambda k: vals.get(k) or os.environ.get(k, "")
    creds = {"api_key": get("X_API_KEY"), "api_secret": get("X_API_SECRET"),
             "access_token": get("X_ACCESS_TOKEN"), "access_secret": get("X_ACCESS_SECRET")}
    live = get("X_LIVE") == "1" and all(creds.values())
    global MANUAL, DELAY_MIN
    MANUAL = get("X_MODE") == "manual"
    if MANUAL:
        live = all(draft_bot())                           # drafts need the draft bot, not X keys
    
    try:
        DELAY_MIN = max(0, int(get("X_DELAY_MIN") or 5))
    except ValueError:
        DELAY_MIN = 5
    if MANUAL:
        DELAY_MIN = 0                                     # he posts when he posts: no planned lag, no "(delayed)"
    return creds, live


# ── state ────────────────────────────────────────────────────────────────────

def _read_cursor() -> Optional[dict]:
    try:
        return json.loads(CURSOR.read_text())
    except FileNotFoundError:
        return None


def _write_cursor(cur: dict) -> None:
    tmp = CURSOR.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur))
    os.replace(tmp, CURSOR)


def _read_events() -> list:
    if not OUTBOX.exists():
        return []
    out = []
    for line in OUTBOX.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            logger.warning(f"skipping unreadable outbox line: {line[:120]}")
    return out


def _fresh_day(d: date) -> dict:
    return {"date": d.isoformat(), "posts": 0, "greeted": False, "quoted": False, "scanned": False, "closed": False,
            "last_trade_post": None, "trades": [], "trade_posts": 0}


def _today(cur: dict, now: datetime) -> dict:
    day = cur.get("day")
    if not day or day.get("date") != now.date().isoformat():
        day = cur["day"] = _fresh_day(now.date())
    return day


def _reserve(cur: dict) -> int:
    """Posts that must stay available: the day close, plus the exit of every announced open position."""
    day = cur["day"]
    open_announced = sum(1 for p in cur.get("book", {}).values() if p.get("announced"))
    return (0 if day["closed"] or not _close_wanted(day) else 1) + open_announced


def _close_wanted(day: dict) -> bool:
    """Is the 15:35 text close still to be posted? Always, or only on a day with no trade posted."""
    return CLOSE_ALWAYS or not day.get("trade_posts")


def _cap() -> int:
    return MANUAL_CAP if MANUAL else DAILY_CAP


def _room(cur: dict, extra_reserved: int = 0) -> bool:
    """Is there room for one more optional post while keeping the reserve (+extra) free?"""
    return cur["day"]["posts"] + 1 + _reserve(cur) + extra_reserved <= _cap()


class _Retry(Exception):
    pass


def _send(text: str, cur: dict, creds: dict, live: bool, poster, tag: str, quote_id: Optional[str] = None,
          variants: Optional[list] = None):
    """Post (or dry-run) one text, quoting quote_id if given. Returns the new post's id (live), a
    "dry-…" id (dry run) — both truthy — or False when permanently skipped.
    Raises _Retry for a temporary failure (nothing is counted or advanced)."""
    if cur["day"]["posts"] >= _cap():
        logger.warning(f"{tag}: daily cap {_cap()} reached — not posted")
        return False
    post_id = f"dry-{tag.replace(' ', '-')}"
    if quote_id and not str(quote_id).isdigit():
        quote_id = None                                  # a dry-run id (mode switched mid-trade): nothing to quote
    if live:
        if variants and MANUAL:                          # manual mode: three wordings to pick from
            ok, retryable, detail = poster(text, creds, quote_id, variants=variants)
        else:
            ok, retryable, detail = poster(text, creds, quote_id) if quote_id else poster(text, creds)
        if not ok and retryable:
            logger.warning(f"{tag}: will retry — {detail}")
            raise _Retry()
        if not ok:
            logger.error(f"{tag}: X refused, skipping — {detail}\n{text}")
            return False
        logger.info(f"{tag}: posted {detail}" + (f" quoting {quote_id}" if quote_id else ""))
        post_id = detail or post_id
    else:
        DRYRUN_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(DRYRUN_LOG, "a") as f:
            f.write(f"--- {tag} {now_ist().isoformat(timespec='seconds')}"
                    f"{f' (quoting {quote_id})' if quote_id else ''}\n{text}\n\n")
        logger.info(f"{tag}: DRY RUN (see {DRYRUN_LOG.name})")
    cur["day"]["posts"] += 1
    return post_id


def _model_day(ev: dict, cur: dict) -> tuple[int, Optional[int]]:
    """Today's P&L at MODEL size, in whole ₹: (booked, open). booked = closed trades today + the
    already-booked part of the open position; open = its unrealised (None if no fresh mark)."""
    booked = sum(cur["day"]["trades"])
    if not ev.get("position_open"):
        return booked, 0
    pos = cur.get("book", {}).get(ev.get("position_id") or "")
    if not pos or "sizes" not in pos:
        return booked, None
    booked += round(F.realised(pos, "standard"))
    if F.is_stopped(pos, "standard"):
        return booked, 0
    ov = F.open_value(pos, "standard", ev.get("unrealised"))
    return booked, (round(ov) if ov is not None else None)


# ── the decision for one event ───────────────────────────────────────────────

def _handle(ev: dict, cur: dict, now: datetime, holidays: set, creds, live, poster) -> None:
    book = cur.setdefault("book", {})
    day = cur["day"]
    t = ev["type"]
    pid = ev.get("position_id")
    ts = _ts(ev)
    today_event = ts.date() == now.date() and is_market_day(now.date(), holidays)
    age = (now - ts).total_seconds() - DELAY_MIN * 60      # lateness beyond the planned delay
    tag = f"seq {ev['seq']} {t}"

    if t == "ENTRY":
        book[pid or "?"] = {**F.new_position(ev), "announced": False}
        if today_event and "standard" in (ev.get("stopped_plans") or []):
            day["stopped"] = True
        if F.is_stopped(book[pid or "?"], "standard"):
            return                                            # the daily stop fired: the plan sits this one out
        if not POST_ENTRIES:
            return                                            # lean plan: one post when the trade closes
        # room for this entry AND its later exit, on top of the reserve
        if today_event and _room(cur, extra_reserved=1):
            sent = _send(entry_text(ev, age > LATE_AFTER), cur, creds, live, poster, tag)
            if sent:
                book[pid or "?"]["announced"] = True
                book[pid or "?"]["post_id"] = sent             # the close will quote this post
                day["last_trade_post"] = ts.isoformat()
                day["trade_posts"] = day.get("trade_posts", 0) + 1
        elif today_event:
            logger.warning(f"{tag}: not announced — daily cap would not leave room for its exit and the day close")
        return

    if t == "PLAN_STOP":
        if ev.get("plan") != "standard":
            return                                            # X shows the 3/2/1 plan only
        pos = book.get(pid) if pid else None
        if ev.get("legs"):
            if not pos or "sizes" not in pos:
                return                                        # never saw it open: nothing to close
            F.stop_plan(pos, "standard", ev.get("slice_rs") or 0)
        if not today_event:
            return
        day["stopped"] = True
        announced = bool(ev.get("legs") and (pos.get("announced") or not POST_ENTRIES))
        if announced:
            pos["announced"] = False                          # this is its exit: nothing more to post for it
        if announced or (not ev.get("legs") and _room(cur)):
            if _send(stop_text(ev, age > LATE_AFTER), cur, creds, live, poster, tag,
                     quote_id=pos.get("post_id") if announced else None):
                day["last_trade_post"] = ts.isoformat()
                day["trade_posts"] = day.get("trade_posts", 0) + 1
        return

    if t == "ADD":
        pos = book.get(pid) if pid else None
        if pos and "sizes" in pos:
            deltas = F.step(pos, ev)["standard"]["deltas"]   # the ledger follows the add
            if POST_ADDS and today_event and pos.get("announced") and deltas:
                if _room(cur):
                    if _send(add_text(ev, pos, deltas, age > LATE_AFTER), cur, creds, live, poster, tag):
                        day["last_trade_post"] = ts.isoformat()
                else:
                    logger.info(f"{tag}: add not posted — keeping room for exits and the day close")
        return

    if t == "EXIT":
        pos = book.get(pid) if pid else None
        res = F.step(pos, ev)["standard"] if pos and "sizes" in pos else None    # whole-lot ledger, same as Telegram
        if not ev.get("position_closed"):
            if pos and res and res["deltas"]:
                pos["parts"] = pos.get("parts", 0) + 1       # the closing post says "last part"
            # partial booking / one strangle leg: posted when the model size changes and the cap has room
            if (POST_PARTIALS and today_event and res and res["deltas"] and pos.get("announced")):
                if _room(cur):
                    if _send(partial_text(ev, pos, res["deltas"], round(res["slice_rs"]), age > LATE_AFTER),
                             cur, creds, live, poster, tag):
                        day["last_trade_post"] = ts.isoformat()
                else:
                    logger.info(f"{tag}: partial exit not posted — keeping room for exits and the day close")
            return
        if pos and "sizes" in pos:
            result_rs = round(F.realised(pos, "standard"))
            lots = F.size_state(pos, "standard")["n"]
        else:                                                # a position this poster never saw open
            lots = MODEL_LOTS["MODERATE"]
            result_rs = round(ev["points"] * F.LOT_SIZE * lots) if ev.get("points") is not None else None
        if today_event and result_rs is not None and not (pos and "sizes" in pos and F.is_skipped(pos, "standard")):
            day["trades"].append(result_rs)
        announced = bool(pos and pos.get("announced"))
        lean_post = (not POST_ENTRIES and today_event and result_rs is not None and pos is not None and "sizes" in pos
                     and not F.is_skipped(pos, "standard") and not F.is_stopped(pos, "standard"))
        book.pop(pid, None)
        if lean_post:
            variants = closed_variants(ev, pos, result_rs, lots, age > LATE_AFTER)
            if _send(variants[0], cur, creds, live, poster, tag, variants=variants):
                day["last_trade_post"] = ts.isoformat()
                day["trade_posts"] = day.get("trade_posts", 0) + 1
            return
        if today_event and announced:
            # this exit was reserved for: post it even when the cap is tight (only the hard cap stops it)
            sent = _send(exit_text(ev, result_rs, lots, age > LATE_AFTER), cur, creds, live, poster, tag,
                         quote_id=pos.get("post_id"))
            day["last_trade_post"] = ts.isoformat()
        return

    if t == "SCAN":
        if (POST_SCAN and today_event and not day["scanned"] and SCAN_FROM <= ts.time() < SCAN_UNTIL
                and age < 15 * 60 and _room(cur)):
            _send(scan_text(ev), cur, creds, live, poster, tag)
            day["scanned"] = True
        return

    if t == "PNL_SNAPSHOT":
        if not today_event:
            return
        if ev.get("label") == "CLOSE":
            if day["closed"]:
                return
            day["closed"] = True                              # frees its own reserved slot for _send
            booked, open_rs = _model_day(ev, cur)
            day_total = booked + (open_rs or 0)
            hist = cur.setdefault("history", {})
            hist[ts.date().isoformat()] = day_total           # whole ₹, so the month = the sum of posted days
            month = ts.strftime("%Y-%m")
            month_days = [v for k, v in hist.items() if k.startswith(month)]
            if not _close_wanted(day):
                logger.info(f"{tag}: trade day — no text close, the day card is the summary")
                return
            try:
                _send(close_text(ev, day["trades"], day_total, sum(month_days), len(month_days),
                                 bool(day.get("stopped"))),
                      cur, creds, live, poster, tag)
            except _Retry:
                day["closed"] = False                         # retry later, history entry is idempotent
                raise
            return
        # hourly
        if not POST_HOURLY or age > SNAPSHOT_MAX_AGE or day.get("stopped"):
            return
        if not ev.get("position_open") and not ev.get("trades_closed_today"):
            return                                            # nothing traded yet: the 9:15 post said 10:00
        last = day.get("last_trade_post")
        if last and (ts - datetime.fromisoformat(last)).total_seconds() < QUIET_AFTER_TRADE:
            return
        if _room(cur):
            booked, open_rs = _model_day(ev, cur)
            _send(hourly_text(ev, booked, open_rs), cur, creds, live, poster, tag)
        else:
            logger.info(f"{tag}: hourly skipped to keep room under the daily cap")
        return
    # anything unknown: no post


def run_once(creds: dict, live: bool, poster=None, now: Optional[datetime] = None) -> int:
    """One pass: the 9:00 greeting if due, then every new outbox event. Returns posts made."""
    poster = poster or (send_draft if MANUAL else post_to_x)
    now = (now or now_ist()).astimezone(IST)
    holidays = load_holidays()
    events = _read_events()
    cur = _read_cursor()
    if cur is None:                                          # first start: never replay history
        cur = {"seq": max((e.get("seq", 0) for e in events), default=0), "book": {}, "history": {}}
        _today(cur, now)
        _write_cursor(cur)
        logger.info(f"first start: cursor set to seq {cur['seq']} (history not replayed)")
    day = _today(cur, now)
    before = day["posts"]
    try:
        if (POST_GREETING and not day["greeted"] and is_market_day(now.date(), holidays)
                and GREETING_FROM <= now.time() < GREETING_UNTIL):
            _send(greeting_text(now.date()), cur, creds, live, poster, "greeting")
            day["greeted"] = True
            _write_cursor(cur)
        if (POST_QUOTE and not day.get("quoted") and is_market_day(now.date(), holidays)
                and QUOTE_FROM <= now.time() < QUOTE_UNTIL):
            idx = int(cur.get("quote_idx", 0))
            if _send(quote_text(idx, now.date()), cur, creds, live, poster, f"quote {idx}"):
                cur["quote_idx"] = idx + 1                    # rotation only moves on when it really went out
            day["quoted"] = True
            _write_cursor(cur)
        for ev in sorted(events, key=lambda e: e.get("seq", 0)):
            if ev.get("seq", 0) <= cur["seq"]:
                continue
            if _ts(ev) + timedelta(minutes=DELAY_MIN) > now:
                break                                        # not due yet; later events wait behind it (order kept)
            snapshot = json.dumps(cur)                       # undo point if this event must be retried
            try:
                _handle(ev, cur, now, holidays, creds, live, poster)
            except _Retry:
                restored = json.loads(snapshot)
                cur.clear(); cur.update(restored)
                break
            cur["seq"] = ev["seq"]
            _write_cursor(cur)
    except _Retry:
        pass
    _write_cursor(cur)
    return cur["day"]["posts"] - before


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s")
    _paths.ensure_dirs()
    creds, live = load_env()
    logger.info(f"X poster starting — {('MANUAL DRAFTS' if MANUAL else 'LIVE') if live else 'DRY RUN'}; cap {_cap()}/day; outbox {OUTBOX}")
    backoff = POLL_SEC
    while True:
        try:
            new_creds, new_live = load_env()                  # pick up key changes without a restart
            if new_live != live:
                logger.info(f"mode changed: {'LIVE' if new_live else 'DRY RUN'}")
            creds, live = new_creds, new_live
            run_once(creds, live)
            backoff = POLL_SEC
        except Exception as e:                                # noqa: BLE001 — keep the loop alive
            logger.exception(f"loop error: {e}")
            backoff = min(backoff * 2, 300)
        time.sleep(backoff)


if __name__ == "__main__":
    main()
