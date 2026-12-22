"""
Size by available margin (Rahul 22 Dec 2026).

config.py holds one tier: 3/2/1 lots and the rupee limits that go with them. The owner's bot multiplies all of
config.TIER_SCALED by the number of whole ₹5 lakh blocks of margin it has (at least 1), so stop-loss, profit lock,
profit booking and pyramiding stay the same per lot at every size.
"""
import config

_BASE = {name: getattr(config, name) for name in config.TIER_SCALED}     # one tier, as written in config.py


def enabled(settings) -> bool:
    return bool(config.MARGIN_TIER_SIZING) and settings is None          # a profile instance sizes from its profile


def multiplier(available: float) -> int:
    return max(1, min(config.MARGIN_TIER_MAX, int(available // config.MARGIN_PER_TIER)))


def available_margin(kite) -> float:
    """Rupees Zerodha says are free for F&O: cash + pledged collateral - margin already used."""
    return float(kite.margins("equity")["net"])


def apply(mult: int, modules: list) -> None:
    """Set config and every module in `modules` that imported a scaled name to mult x the one-tier value."""
    for module in [config, *modules]:
        for name, value in _BASE.items():
            if hasattr(module, name):
                setattr(module, name, value * mult)
