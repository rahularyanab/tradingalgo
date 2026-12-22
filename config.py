import os
import paths

# This instance's secrets. In a multi-user setup ONLY that person's own .env is read: inherited
# secrets are cleared first, so a key missing from their file can never fall back to the owner's.
paths.load_instance_env()

# ── Zerodha credentials ───────────────────────────────────────────
KITE_API_KEY    = os.getenv("KITE_API_KEY", "")
KITE_API_SECRET = os.getenv("KITE_API_SECRET", "")

# ── Telegram credentials ──────────────────────────────────────────
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID", "")

# ── Instrument ────────────────────────────────────────────────────
NIFTY_SYMBOL       = "NIFTY 50"
NIFTY_EXCHANGE     = "NSE"
NIFTY_INSTRUMENT_TOKEN = 256265   # Zerodha token for NIFTY 50 index
NFO_EXCHANGE       = "NFO"
UNDERLYING         = "NIFTY"
# Which index this instance trades. A profile's [market] index = "BANKNIFTY" | "SENSEX" replaces every
# index-dependent value in this file (see indices.py); with no profile everything below is Nifty, as always.
INDEX              = "NIFTY"
INDEX_LABEL        = "NIFTY"          # shown in Telegram messages
INDEX_QUOTE_KEY    = "NSE:NIFTY 50"   # kite.ltp()/quote() key of the index itself
EXPIRY_WEEKDAY     = 1                # Tuesday — Nifty weekly expiry (no new strangles that day)
USE_NSE_OPTION_CHAIN = True           # try NSE's public option-chain API first, then the broker-built chain
CHAIN_HALF_WIDTH_PTS = 1250           # the broker-built option chain covers spot +/- this many points

# ── Candle settings ───────────────────────────────────────────────
TIMEFRAME          = "15minute"
CANDLE_COUNT       = 100          # candles to fetch for analysis

# ── Strategy parameters ───────────────────────────────────────────
RSI_PERIOD         = 14
PIVOT_LOOKBACK      = 2     # bars each side to confirm a pivot (30 min on 15-min chart)
CLUSTER_BAND        = 75    # price points — pivots within this range form one S/R cluster
CLUSTER_MIN_TOUCHES = 2     # minimum pivot touches to count as a valid S/R level
SR_PROXIMITY_PCT    = 0.005 # within 0.5% of cluster center = "at the level" (~120 pts)
PROXIMITY_PCT       = 0.003 # kept for RSI divergence rolling-window check

# ── RSI divergence (rolling window — no pivot lag) ────────────────
DIVERGENCE_LOOKBACK     = 8    # bars to look back (~2 hrs on 15-min chart)
DIVERGENCE_RSI_MIN_DIFF = 1.0  # RSI must be this many points weaker/stronger to count

# ── COI-based call/put writing signal ────────────────────────────
COI_NEARBY_STRIKES  = 3    # ATM + this many strikes above spot for call-write check
COI_NEARBY_FRACTION = 0.15 # fresh COI at nearby strikes / total COI ≥ this → signal

# ── Option settings ───────────────────────────────────────────────
NIFTY_LOT_SIZE     = 65
STRIKE_STEP        = 50           # Nifty strikes in multiples of 50
OTM_STRIKES        = 1            # how many strikes OTM to go when selling
MAX_OTM_STRIKES    = 6            # never sell more than 6 strikes (300 pts) from spot

# ── Hedge leg (far OTM buy for margin reduction) ──────────────────
HEDGE_PRICE_MIN    = 3.0          # minimum LTP for hedge option
HEDGE_PRICE_MAX    = 8.0          # maximum LTP for hedge option
HEDGE_PRICE_TARGET = 5.5          # ideal LTP ~₹5-6
TRADEABLE_LTP_MIN  = 30.0         # preferred minimum premium when picking the strike to sell
MIN_SELL_LTP       = 10.0         # never sell an option cheaper than this
# Premium band for the option to SELL (0 = off: sell the first strike beyond the S/R level). When set, the bot still
# starts at that level-based strike but walks further out of the money, ignoring MAX_OTM_STRIKES, to the first strike
# whose premium is at or below SELL_PREMIUM_MAX (and not below TRADEABLE_LTP_MIN; if the walk reaches that first, no
# trade on that side). It never sells closer to spot than the level-based strike. Directional trades and strangle legs.
# Owner's Nifty bot: at most Rs 125 (Rahul 2026-12-08: ~Rs 200 premiums moved too fast for the daily loss limit).
# The Bank Nifty / Sensex paper profiles set their own band (Rs 400-500).
SELL_PREMIUM_MIN   = 0.0
SELL_PREMIUM_MAX   = 125.0

# ── Risk / SL settings ───────────────────────────────────────────
SL_BUFFER_POINTS   = 50           # spot points beyond trendline = SL
TARGET_DECAY_PCT   = 0.65         # target = 65% premium decay

# ── Signal thresholds ─────────────────────────────────────────────
PCR_BULLISH        = 1.2          # PCR above this → bullish sentiment
PCR_BEARISH        = 0.8          # PCR below this → bearish sentiment
PCR_NEUTRAL_LOW    = 0.8          # PCR range for non-directional / strangle
PCR_NEUTRAL_HIGH   = 1.2
RSI_NEUTRAL_LOW    = 40           # RSI range for non-directional / strangle
RSI_NEUTRAL_HIGH   = 60
MIN_SIGNAL_SCORE   = 2            # minimum out of 3 to send alert

# ── Intraday settings ─────────────────────────────────────────────
INTRADAY_MODE      = True
ENTRY_START_HOUR   = 10
ENTRY_START_MIN    = 0            # first entry only after 10:00 (avoids opening noise)
FORCE_EXIT_HOUR    = 14
FORCE_EXIT_MIN     = 55           # entry window closes at 14:55 — no new trades this late (unchanged)
EOD_FLATTEN_HOUR   = 15           # 3:25 PM — single full flatten of whatever's open, every day, no
EOD_FLATTEN_MIN    = 25           # exceptions (directionals AND strangles — purely intraday). 3:15 until 2026-10-14,
                                   # 3:25 to 2026-12-01, 3:15 to 2026-12-08, back to 3:25 at Rahul's request.
                                   # The market closes 15:30, so don't go past ~15:27.
EOD_FLATTEN_RETRY_AFTER_MIN = 2   # second, identical flatten attempt this many minutes later (3:27). It is a
                                   # no-op when nothing is open; it exists for a failed first attempt (chain fetch).
EOD_VERIFY_AFTER_MIN = 1          # first "did the flatten actually fill?" check this many minutes after it (3:26);
                                   # a final one a minute before the close (3:29)
# Auto re-pricing of a stuck exit (an SL / day-floor / EOD exit the broker has not filled). Each failed
# fill check re-prices the resting order — or re-places it if it was rejected — more aggressively,
# never for more than the leg's own size. Set EXIT_CHASE_ENABLED = False to go back to alert-only.
EXIT_CHASE_ENABLED      = True
EXIT_CHASE_BUFFER_PCT   = (0.03, 0.06, 0.10)   # attempt 1/2/3: limit = market * (1 + pct)
EXIT_CHASE_MIN_BUFFER   = 3.0                  # ...and never less than market + this many rupees
EXIT_VERIFY_DELAY_SEC     = 45    # stop-type exits (SL / day floor): first fill check this long after the exit
EXIT_VERIFY_REALERT_MIN   = 2     # re-alert at this interval while the position is still open
EXIT_VERIFY_GIVE_UP_MIN   = 6     # stop checking (with a last "check manually") this long after the exit
STRANGLE_CUTOFF_HOUR   = 14       # strangles allowed until 14:45 — narrower than the 14:55 directional
STRANGLE_CUTOFF_MIN    = 45       # cutoff; originally sized for overnight hold, now vestigial since
                                   # strangles flatten same-day too (kept as-is, not requested to change)
FRIDAY_STRANGLE_CUTOFF = 12       # no new strangles on Friday after 12:00 PM — originally weekend gap-risk
                                   # (holding into Sat/Sun); moot now that strangles flatten same-day, kept as-is
STRANGLE_SL_BUFFER     = 50       # same as directional (80 pts made losses bigger)

# ── Size by available margin (Rahul 22 Dec 2026) ──────────────────
# The lot counts and rupee limits in this file are for ONE tier (3/2/1 lots, ₹5,000 daily loss). Once a day, while flat,
# the owner's bot reads its available margin and multiplies all of TIER_SCALED by margin // MARGIN_PER_TIER, never below 1:
# under ₹10 lakh = 1x (3/2/1), ₹10-15 lakh = 2x (6/4/2), ₹15-20 lakh = 3x (9/6/3) ... up to MARGIN_TIER_MAX
# (4x = 24 pyramided lots; more would pass the exchange's per-order quantity limit). The size then holds for the day.
# The public plans (publish/) stay 3/2/1. Profile instances size from their profile instead (margin_tier.py).
MARGIN_TIER_SIZING = True
MARGIN_PER_TIER    = 500_000
MARGIN_TIER_MAX    = 4
TIER_SCALED = (
    "LOTS_STRONG", "LOTS_MODERATE", "LOTS_STRANGLE", "MAX_LOTS_DIRECTIONAL", "MAX_LOTS_STRANGLE_LEG", "PYRAMID_STEP_LOTS",
    "PROTECTED_MAX_LOTS", "PROTECTED_MIN_LOTS", "MARGIN_STEP_LOTS", "MARGIN_FLOOR_LOTS", "HEDGE_ADD_STEP_LOTS",
    "LATE_ENTRY_LOTS", "LATE_RED_DAY_LOTS", "DAILY_MAX_LOSS", "PROFIT_LOCK_ARM_PNL", "STRANGLE_LOCK_ARM_PNL",
    "PROFIT_BOOK_STEP1_PNL", "PROFIT_BOOK_STEP2_PNL", "PROFIT_BOOK_STEP_LOTS", "DAY_PROFIT_ARM_PNL",
)

# ── Lot sizing ────────────────────────────────────────────────────
# These are STARTING sizes only. Positions can pyramid up to MAX_LOTS_*
# below while in profit — see the Pyramiding section.
LOTS_STRONG        = 3            # directional STRONG signal (3/3), per margin tier
LOTS_MODERATE      = 2            # directional MODERATE signal (2/3), per margin tier
LOTS_STRANGLE      = 1            # each leg of a strangle (non-directional), per margin tier

# A new entry the broker refuses for margin is retried at once with fewer lots: LOTS_STRONG 3 -> 2 -> 1 (step 1 per tier, never below the floor).
# Per-user profile instances override both to 1 (userprofile.py), i.e. one lot at a time down to 1, as before.
MARGIN_STEP_LOTS   = 1            # lots removed per retry
MARGIN_FLOOR_LOTS  = 1            # the smallest size it will still try; refused at this size = no trade
# More hedge before less size (Rahul 2026-12-08): a hedged SELL refused for margin first buys HEDGE_ADD_STEP_LOTS more hedge
# lots and tries the SAME size again, up to HEDGE_MAX_MULTIPLE x the lots being sold (6 sold: hedge 6 -> 8 -> 10 -> 12).
# Only then is the size stepped down (6 -> 4 -> 2), and once something sells, hedge above HEDGE_MAX_MULTIPLE x the sold
# lots is sold back (4 sold: keep 8). 0 = the old rule (hedge bought once, only the sell steps down).
HEDGE_ADD_STEP_LOTS = 1
HEDGE_MAX_MULTIPLE  = 2

# ── A hedge that registers late (1 and 3 Dec 2026) ─────────────────
# The SELL went ~0.1 s after the hedge BUY and Zerodha still asked the unhedged margin. The bot now waits for the hedge
# to FILL (up to HEDGE_COVER_WAIT_SEC) before selling, which solved it. Same-size retries of a margin refusal are OFF:
# from 3 to 10 Dec they ran on 6 entries and never succeeded (identical margin asked each time), costing ~4 s before
# the hedge was added. A strangle still pauses ENTRY_MARGIN_RETRY_SEC once before its first sell.
ENTRY_MARGIN_RETRIES   = 0      # same-size retries before adding hedge / stepping down (was 2)
ENTRY_MARGIN_RETRY_SEC = 2      # their spacing, and the strangle's one pause

# ── Public plans' own daily stop (Rahul 13 Dec 2026) ───────────────
# What followers copy (publish/follow.py) is a fixed size, not what the bot filled: on 11 Dec the 3/2/1 plan held
# 3 lots while the bot held 1, and lost ₹15,478. When a plan's day P&L (booked + open) reaches its stop, the feed tells
# that plan to exit at the current price and take no more trades that day. The bot's own position, limits and journal
# are untouched (so the per-lot track-record page, built from the journal, is NOT affected).
PLAN_DAILY_STOP = {"standard": 5000, "small": 5000}      # ₹ per plan; {} switches it off

# ── A day already in loss (3 Dec 2026) ─────────────────────────────
# A trade opened with ₹386 left under -DAILY_MAX_LOSS was force-closed 10 minutes later. Once the day has booked a loss, a
# new trade is cut until its estimated loss at the stop (stop distance x PROTECTED_DELTA_EST x lot size) fits the room left,
# and skipped if not even 1 lot fits. The day's first trade and trades on a flat or green day are not affected.
LOSS_ROOM_SIZING       = True

# ── Pyramiding (scale into strength, never into weakness) ─────────
# Never applied on entry — only added on top of an already-profitable
# position, so the risk on fresh capital never changes from today's sizing.
MAX_LOTS_DIRECTIONAL    = 6      # pyramid ceiling for CALL_SELL/PUT_SELL — same cap for STRONG and MODERATE starts, per margin tier
MAX_LOTS_STRANGLE_LEG   = 4       # pyramid ceiling per leg for STRANGLE, per margin tier
PYRAMID_CONFIRM_CANDLES = 2       # consecutive in-profit + same-direction MODERATE+ candles before adding lots
PYRAMID_STEP_LOTS       = 2       # lots added per pyramid step (last step trimmed to not overshoot the cap)

# ── Scheduler ─────────────────────────────────────────────────────
MARKET_OPEN_HOUR   = 9
MARKET_OPEN_MIN    = 15
MARKET_CLOSE_HOUR  = 15
MARKET_CLOSE_MIN   = 30

# ── Strike rolling ────────────────────────────────────────────────
ROLL_THRESHOLD_PTS       = 100   # OI put/call wall shift (points) to trigger roll
ROLL_CUTOFF_HOUR         = 13
ROLL_CUTOFF_MIN          = 30    # no rolls after 13:30
MAX_ROLLS_PER_DAY        = 2
BREAKOUT_CONFIRM_CANDLES = 2     # consecutive scans above resistance to confirm breakout
REVERSAL_CONFIRM_CANDLES = 2     # consecutive reversal candles before adding hedge
CLEAN_CONFIRM_CANDLES    = 2     # consecutive clean candles before removing hedge
DAILY_MAX_LOSS           = 5000 # ₹ daily hard stop (realised + unrealised) — force-closes the open
                                  # position the instant it's breached, in addition to blocking new entries
PROFIT_LOCK_ARM_PNL      = 1500  # ₹ unrealised (at entry lot size) to arm the trailing lock
PROFIT_LOCK_GIVEBACK_PCT = 0.35  # exit if unrealised retraces this fraction from its peak once armed
STRANGLE_LOCK_ARM_PNL    = 1000  # ₹ strangle profit (both legs, incl. a leg already closed, at entry size) that arms the same lock — 7 Dec 2026

# ── Day-profit protection ──────────────────────────────────────────
# Once the algo has BANKED this much realised profit today, the rest of the
# day runs "protected": smaller size, no pyramiding, and the day's P&L
# (realised + unrealised) is not allowed to fall below DAY_PROFIT_FLOOR —
# i.e. the stop-loss on everything after that is simply the profit already
# banked. Below the arm level nothing changes (normal sizing, normal
# DAILY_MAX_LOSS). Latches for the rest of the day once armed.
DAY_PROFIT_ARM_PNL  = 2500       # ₹ realised today that arms protected mode
DAY_PROFIT_FLOOR    = 0          # ₹ protected mode: day P&L may not fall below this (0 = stay green)
PROTECTED_MAX_LOTS  = 2          # protected mode: cap on lots for any NEW trade (reduced down to 1 until it fits
                                  # under the floor — see _protected_lots in main.py)
PROTECTED_MIN_LOTS  = 1            # ...but never below this (sizes are 1/2/3 per margin tier)
PROTECTED_DELTA_EST = 0.6        # rough option delta used to estimate the loss per lot at the SL

# ── Telegram dashboard wording (display only — never affects entries or exits) ──
DASH_OI_DOMINANCE_RATIO = 1.5    # one side's fresh writing must be this many times the other's to "win" the OI row
DASH_SL_WARN_PTS        = 30     # within this many spot points of the SL → "AT RISK"
DASH_SL_PROGRESS_WARN   = 0.5    # fraction of the entry→SL distance already travelled → "watch closely"
DASH_SL_PROGRESS_RISK   = 0.7    # … → "AT RISK"

# ── Late-day size cut ──────────────────────────────────────────────
# History (99 live entries): trades opened from 14:00 had a median loss and a
# profit factor under 0.5, while the day's money is made in the morning. New
# entries at/after this time are sized down (3 lots -> 1, 2 lots -> 1; a
# strangle's per-leg 2 -> 1). Signals and exits are unchanged.
LATE_ENTRY_HOUR        = 14
LATE_ENTRY_MIN         = 0
LATE_ENTRY_LOTS        = 1       # owner bot (2026-11-30): every new entry after the cut-off is this many lots (never more than the
                                 # signal's). 0 = use the factor below instead — per-user profile instances do (userprofile.py).
LATE_ENTRY_SIZE_FACTOR = 0.5     # fraction of the signal's lots, rounded down, never below 1 (only when LATE_ENTRY_LOTS = 0)
LATE_RED_DAY_LOTS      = 1       # Rahul 2026-11-30: if the day has booked no profit by the cut-off (realised P&L <= 0), every new
                                 # entry after it is this many lots, with no pyramiding — don't chase the day back in the last
                                 # hours. 0 = off. Applies on top of the late cut above, on every instance.

# ── Selling a hedge on the way out ────────────────────────────────
# A hedge is sold only after its short's buy-back has FILLED. (30 Nov: sent 0.09 s after the buy-back, Zerodha still saw
# the short and refused the hedge sale for margin.)
HEDGE_COVER_WAIT_SEC      = 10   # how long an exit waits for the buy-back to fill before selling the hedge
HEDGE_SELL_RETRIES        = 4    # a margin refusal of the hedge sale is retried this many times...
HEDGE_SELL_RETRY_SEC      = 2    # ...this far apart
HEDGE_PENDING_GIVE_UP_MIN = 15   # still unsold: checked every minute for this long, then you are told to sell it by hand

# ── Intra-scan guard ───────────────────────────────────────────────
# Scans run every 15 min; between them the bot used to be blind, so a spot
# move through the SL was only acted on at the next scan (Oct 13: crossed at
# 14:32, exit at 14:45). The guard re-checks the open position this often.
GUARD_INTERVAL_SECONDS = 60

# ── Profit-booking ladder ──────────────────────────────────────────
# Replaces the old single-shot "cut to 1 lot at ₹5000" partial lock with
# staged booking; the trailing lock above still protects whatever's left
# running between/after these steps.
PROFIT_BOOK_STEP1_PNL = 5000    # ₹ unrealised → book PROFIT_BOOK_STEP_LOTS lots
PROFIT_BOOK_STEP2_PNL = 7500    # ₹ unrealised → book another PROFIT_BOOK_STEP_LOTS lots (remainder runs to EOD)
PROFIT_BOOK_STEP_LOTS = 2        # lots booked at each ladder step (always leaves at least 1 running)

# ── Same-direction re-entry after a SIGNAL_EXIT ───────────────────
# A signal exit blocks re-entry in that direction briefly, then allows it back
# ONLY on a fresh STRONG (3/3) signal — treats the exit as a possible shakeout
# rather than a permanent lockout, but caps how often it can happen per day.
REENTRY_COOLDOWN_CANDLES = 2     # candles to wait after a SIGNAL_EXIT before a same-direction re-entry
MAX_SAME_DIR_REENTRIES   = 2     # max STRONG re-entries per direction per day

# ── Low-premium expiry fallback ────────────────────────────────────
# In a low-VIX regime, near-week OTM premium can be too thin to be worth the
# gamma risk. If the chosen strike's premium is below this, try next week's
# expiry first (more time value at the same OTM distance = higher premium,
# LOWER gamma, without moving the strike closer to spot). If next week's own
# option-derived signals don't independently confirm the same trade, fall
# back to this week's cheap signal but with pyramiding disabled for that
# trade — keeps something on screen without letting a thin-premium position
# scale up into an Aug-20-style loss.
LOW_PREMIUM_THRESHOLD = 50       # ₹ — below this, try next week's expiry first


# ── Which broker this instance uses (set from the profile; the owner's own bot stays on Zerodha) ──
BROKER       = "zerodha"         # "zerodha" | "angel"
BROKER_PAPER = False             # Angel only: True = real market data, SIMULATED orders (see broker/angel_paper.py)

# ── Starting-size ceiling for the per-user lot suggestion ─────────────────────
ENTRY_FAIL_LIMIT = 0             # 0 = off. N > 0: after N failed entry attempts in a day the bot stops entering until tomorrow (set per user in [overrides])
MAX_START_LOTS = 3               # starting lots are never suggested above this — the size the strategy has been tested at

# ── Per-user profile (optional) ───────────────────────────────────────────────
# With no profile.toml (the owner's own instance) NOTHING above changes. With one, the
# user's capital / daily limit / lots are turned into the matching settings above — see
# userprofile.py and sizing.py. Must stay the LAST thing in this file.
import userprofile as _userprofile
SETTINGS = _userprofile.apply_profile(globals(), required=paths.USER_DIR is not None)

