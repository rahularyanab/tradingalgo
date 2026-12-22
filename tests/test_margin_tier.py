"""Lot counts and rupee limits follow the available margin (margin_tier.py + main._size_for_today). No network, no orders."""
import sys, tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config
import main
import margin_tier
from signals import combiner, position_manager

passed = failed = 0


def check(name, ok):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(("  ok   " if ok else "  FAIL ") + name)


class Kite:
    def __init__(self, net=None):
        self.net, self.calls = net, 0

    def margins(self, segment):
        self.calls += 1
        if self.net is None:
            raise RuntimeError("down")
        return {"net": self.net}


posted = []
main._post = posted.append
main._STATE_FILE = Path(tempfile.mkdtemp()) / "state.json"
main.monitor.trade = None


def fresh(net):
    main._size_date = None
    main._set_size(1)
    k = Kite(net)
    main._size_for_today(k)
    return k


print("tiers")
for rupees, mult in ((150_000, 1), (200_000, 1), (296_431, 1), (500_000, 1), (999_999, 1), (1_000_000, 2), (1_499_999, 2),
                     (1_500_000, 3), (2_000_000, 4), (9_000_000, 4)):
    check(f"₹{rupees:,} -> {mult}x", margin_tier.multiplier(rupees) == mult)

print("one tier is 3/2/1, ₹5,000 a day")
fresh(296_431)
check("lots 3/2/1", (combiner.LOTS_STRONG, combiner.LOTS_MODERATE, combiner.LOTS_STRANGLE) == (3, 2, 1))
check("daily limit 5,000", main.DAILY_MAX_LOSS == 5000 and main._day_floor() == -5000)
check("pyramid 3 -> 5 -> 6", (position_manager.PYRAMID_STEP_LOTS, position_manager.MAX_LOTS_DIRECTIONAL) == (2, 6))
check("lock arms 1,500; books at 5,000 / 7,500", (position_manager.PROFIT_LOCK_ARM_PNL, position_manager.PROFIT_BOOK_STEP1_PNL,
                                                  position_manager.PROFIT_BOOK_STEP2_PNL) == (1500, 5000, 7500))
check("margin step-down 3 -> 2 -> 1", (main.MARGIN_STEP_LOTS, main.MARGIN_FLOOR_LOTS) == (1, 1))
check("after 14:00: 1 lot, green or red day", (main.LATE_ENTRY_LOTS, main.LATE_RED_DAY_LOTS) == (1, 1))
check("told on Telegram", posted and "3/2/1" in posted[-1] and "5,000" in posted[-1])

print("₹10 lakh doubles everything")
fresh(1_000_000)
check("lots 6/4/2", (combiner.LOTS_STRONG, combiner.LOTS_MODERATE, combiner.LOTS_STRANGLE) == (6, 4, 2))
check("daily limit 10,000", main.DAILY_MAX_LOSS == 10000 and config.DAILY_MAX_LOSS == 10000)
check("after 14:00: 2 lots, green or red day", (main.LATE_ENTRY_LOTS, main.LATE_RED_DAY_LOTS) == (2, 2))
check("pyramid cap 12, step 4", (position_manager.MAX_LOTS_DIRECTIONAL, position_manager.PYRAMID_STEP_LOTS) == (12, 4))
check("rupee thresholds doubled", (position_manager.PROFIT_LOCK_ARM_PNL, position_manager.STRANGLE_LOCK_ARM_PNL,
                                   main.DAY_PROFIT_ARM_PNL) == (3000, 2000, 5000))
fresh(1_500_000)
check("₹15 lakh: 9/6/3, limit 15,000", (combiner.LOTS_STRONG, combiner.LOTS_MODERATE, combiner.LOTS_STRANGLE,
                                       main.DAILY_MAX_LOSS) == (9, 6, 3, 15000))

print("size holds for the day")
k = fresh(1_000_000)
k.net = 100_000
main._size_for_today(k)
check("not read again the same day", k.calls == 1 and combiner.LOTS_STRONG == 6)

print("restart keeps the day's size")
main._save_state()
main._size_date = None
main._set_size(1)
main._restore_positions_from_kite()
check("restored 2x", combiner.LOTS_STRONG == 6 and main.DAILY_MAX_LOSS == 10000 and main._size_date == datetime.now().date())

print("margin unreadable")
fresh(1_000_000)
main._size_date = None
k = Kite(None)
main._size_for_today(k)
check("smallest size", combiner.LOTS_STRONG == 3 and main.DAILY_MAX_LOSS == 5000)
k.net = 1_000_000
main._size_for_today(k)
check("asked again next scan", combiner.LOTS_STRONG == 6)

print("never resized under an open trade")
main._size_date = None
main._set_size(1)
main.monitor.trade = object()
main._size_for_today(Kite(2_000_000))
check("unchanged while a trade is open", combiner.LOTS_STRONG == 3 and main._size_date is None)
main.monitor.trade = None

print("profile instances are left alone")
check("enabled only without a profile", margin_tier.enabled(None) and not margin_tier.enabled(object()))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
