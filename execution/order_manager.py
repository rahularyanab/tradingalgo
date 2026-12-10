"""
Order placement via Zerodha KiteConnect.
All option selling trades use NRML product (supports overnight holding).

NFO market orders are blocked via API — all orders use ORDER_TYPE_LIMIT.
  SELL entry/exit : pass current LTP — function subtracts ₹2 internally to cross bid
  BUY  entry/exit : pass current LTP — function adds ₹2 internally to cross ask
"""

import math
import logging
from dataclasses import dataclass
from typing import Optional

from config import NFO_EXCHANGE      # "NFO" (Nifty, Bank Nifty) or "BFO" (Sensex)

logger = logging.getLogger(__name__)


def _tick(price: float, up: bool = False) -> float:
    """Round to nearest ₹0.05 tick. up=True for buys (round up), False for sells (round down)."""
    ticked = (math.ceil if up else math.floor)(price / 0.05) * 0.05
    return max(ticked, 0.05)


@dataclass
class OrderResult:
    success:    bool
    order_id:   Optional[str]
    error:      Optional[str]
    symbol:     str
    action:     str     # "BUY" | "SELL"
    quantity:   int
    order_type: str


_PLACED: list = []      # (order_id, symbol, "BUY"|"SELL") of every order the broker accepted, oldest first (this process only)


def _note(order_id, symbol: str, side: str) -> None:
    _PLACED.append((str(order_id), symbol, side))


def mark() -> int:
    """A point in the order log; placed() lists what came after it."""
    return len(_PLACED)


def placed(since: int, symbol: str, side: str) -> list:
    """Ids of the orders accepted since mark() for this symbol and side."""
    return [oid for oid, sym, s in _PLACED[since:] if sym == symbol and s == side]


def place_sell_order(
    kite,
    symbol:   str,
    quantity: int,
    product:  str   = "NRML",
    price:    Optional[float] = None,
    exchange: Optional[str]   = None,
) -> OrderResult:
    """
    Place a SELL limit order for an NFO option.
    price: current LTP (required — NFO market orders blocked via API).
    """
    if price is None:
        logger.warning(f"place_sell_order called without price for {symbol} — order will likely fail")
    order_kwargs = dict(
        variety          = kite.VARIETY_REGULAR,
        exchange         = exchange or NFO_EXCHANGE,
        tradingsymbol    = symbol,
        transaction_type = kite.TRANSACTION_TYPE_SELL,
        quantity         = quantity,
        product          = product,
        order_type       = kite.ORDER_TYPE_LIMIT if price is not None else kite.ORDER_TYPE_MARKET,
    )
    if price is not None:
        # Subtract ₹2 to cross current bid — avoids the order sitting pending when LTP > bid
        order_kwargs["price"] = _tick(price - 2, up=False)
    try:
        order_id = kite.place_order(**order_kwargs)
        _note(order_id, symbol, "SELL")
        logger.info(f"SELL order placed: {symbol}  qty={quantity}  price={order_kwargs.get('price', 'MARKET')}  order_id={order_id}")
        return OrderResult(True, str(order_id), None, symbol, "SELL", quantity, product)
    except Exception as e:
        logger.error(f"SELL order failed: {symbol}  error={e}")
        return OrderResult(False, None, str(e), symbol, "SELL", quantity, product)


def place_buy_order(
    kite,
    symbol:   str,
    quantity: int,
    product:  str   = "NRML",
    price:    Optional[float] = None,
    exchange: Optional[str]   = None,
) -> OrderResult:
    """
    Place a BUY limit order (covering a sold option).
    price: current LTP + buffer (required — NFO market orders blocked via API).
    """
    if price is None:
        logger.warning(f"place_buy_order called without price for {symbol} — order will likely fail")
    order_kwargs = dict(
        variety          = kite.VARIETY_REGULAR,
        exchange         = exchange or NFO_EXCHANGE,
        tradingsymbol    = symbol,
        transaction_type = kite.TRANSACTION_TYPE_BUY,
        quantity         = quantity,
        product          = product,
        order_type       = kite.ORDER_TYPE_LIMIT if price is not None else kite.ORDER_TYPE_MARKET,
    )
    if price is not None:
        # Add ₹2 to cross current ask — ensures immediate fill
        order_kwargs["price"] = _tick(price + 2, up=True)
    try:
        order_id = kite.place_order(**order_kwargs)
        _note(order_id, symbol, "BUY")
        logger.info(f"BUY order placed: {symbol}  qty={quantity}  price={order_kwargs.get('price', 'MARKET')}  order_id={order_id}")
        return OrderResult(True, str(order_id), None, symbol, "BUY", quantity, product)
    except Exception as e:
        logger.error(f"BUY order failed: {symbol}  error={e}")
        return OrderResult(False, None, str(e), symbol, "BUY", quantity, product)


def place_buy_limit_exact(
    kite,
    symbol:   str,
    quantity: int,
    price:    float,
    product:  str = "NRML",
    exchange: Optional[str] = None,
) -> OrderResult:
    """
    BUY LIMIT at EXACTLY `price` (rounded up to the tick) — unlike
    place_buy_order there is no internal +₹2 buffer. Used when chasing an
    exit that did not fill, where the caller has chosen the price on purpose.
    """
    px = _tick(price, up=True)
    try:
        order_id = kite.place_order(
            variety          = kite.VARIETY_REGULAR,
            exchange         = exchange or NFO_EXCHANGE,
            tradingsymbol    = symbol,
            transaction_type = kite.TRANSACTION_TYPE_BUY,
            quantity         = quantity,
            product          = product,
            order_type       = kite.ORDER_TYPE_LIMIT,
            price            = px,
        )
        _note(order_id, symbol, "BUY")
        logger.info(f"BUY (chase) order placed: {symbol}  qty={quantity}  price={px}  order_id={order_id}")
        return OrderResult(True, str(order_id), None, symbol, "BUY", quantity, product)
    except Exception as e:
        logger.error(f"BUY (chase) order failed: {symbol}  error={e}")
        return OrderResult(False, None, str(e), symbol, "BUY", quantity, product)


def modify_order_price(kite, order: dict, price: float) -> OrderResult:
    """
    Re-price a RESTING order in place (atomic — unlike cancel + re-place there
    is no window in which both, or neither, can fill). `order` is a dict from
    kite.orders(); the price is rounded up to the tick (it is a BUY).
    """
    px = _tick(price, up=True)
    symbol = order.get("tradingsymbol", "?")
    try:
        kite.modify_order(
            variety  = order.get("variety") or kite.VARIETY_REGULAR,
            order_id = order["order_id"],
            price    = px,
        )
        logger.info(f"Order re-priced: {symbol}  order_id={order['order_id']}  {order.get('price')} -> {px}")
        return OrderResult(True, str(order["order_id"]), None, symbol, "BUY", int(order.get("quantity", 0)), "NRML")
    except Exception as e:
        logger.error(f"Order re-price failed: {symbol}  order_id={order.get('order_id')}  error={e}")
        return OrderResult(False, str(order.get("order_id")), str(e), symbol, "BUY", int(order.get("quantity", 0)), "NRML")


def square_off_position(
    kite,
    symbol:   str,
    quantity: int,     # signed, as returned by kite.positions(): negative = short, positive = long
    exchange: str,
    product:  str,
    ltp:      Optional[float] = None,
) -> OrderResult:
    """
    Close an existing position by trading opposite to its current quantity sign.
    exchange/product come from the broker's own position record rather than
    being assumed, since positions being squared off here can be on any segment.
    """
    if quantity < 0:
        return place_buy_order(kite, symbol, abs(quantity), product=product, price=ltp, exchange=exchange)
    elif quantity > 0:
        return place_sell_order(kite, symbol, abs(quantity), product=product, price=ltp, exchange=exchange)
    return OrderResult(True, None, "quantity is zero — nothing to close", symbol, "NONE", 0, product)


def _fresh_ltp(kite, symbol: str) -> Optional[float]:
    try:
        key = f"{NFO_EXCHANGE}:{symbol}"
        return float(kite.quote([key])[key]["last_price"])
    except Exception as e:
        logger.warning(f"Could not fetch fresh LTP for {symbol}: {e}")
        return None


def place_spread_entry(
    kite,
    sell_symbol:  str,
    hedge_symbol: str,
    quantity:     int,
    product:      str            = "NRML",
    sell_price:   Optional[float] = None,
    hedge_price:  Optional[float] = None,
) -> tuple[OrderResult, OrderResult]:
    """
    Enter a spread: BUY hedge first (margin benefit), then SELL main strike.
    If the main SELL fails after the hedge BUY has already filled, immediately
    sell the hedge back — don't leave a naked long leg for the broker's RMS
    to clean up on its own schedule.
    Returns (hedge_buy_result, main_sell_result).
    """
    logger.info(f"Spread entry: BUY {hedge_symbol}@{hedge_price} then SELL {sell_symbol}@{sell_price}  qty={quantity}")
    hedge_result = place_buy_order(kite, hedge_symbol, quantity, product, price=hedge_price)
    if not hedge_result.success:
        logger.error("Hedge buy failed — aborting spread entry")
        return hedge_result, OrderResult(False, None, "Hedge buy failed", sell_symbol, "SELL", quantity, product)

    main_result = place_sell_order(kite, sell_symbol, quantity, product, price=sell_price)
    if not main_result.success:
        logger.error(f"Main sell failed after hedge buy filled — unwinding hedge {hedge_symbol} to avoid naked exposure")
        unwind_price  = _fresh_ltp(kite, hedge_symbol) or hedge_price
        unwind_result = place_sell_order(kite, hedge_symbol, quantity, product, price=unwind_price)
        if unwind_result.success:
            logger.info(f"Hedge unwound: SOLD {hedge_symbol}  qty={quantity}")
            main_result.error = f"{main_result.error} | hedge unwound OK (sold {hedge_symbol} @ {unwind_price})"
        else:
            logger.error(f"HEDGE UNWIND FAILED — naked position remains: {hedge_symbol}  qty={quantity}  error={unwind_result.error}")
            main_result.error = (
                f"{main_result.error} | HEDGE UNWIND FAILED — naked {hedge_symbol} "
                f"qty={quantity} still open, manual action required: {unwind_result.error}"
            )

    return hedge_result, main_result


def place_spread_exit(
    kite,
    sell_symbol:  str,
    hedge_symbol: str,
    quantity:     int,
    product:      str            = "NRML",
    buy_price:    Optional[float] = None,
    hedge_sell_price: Optional[float] = None,
) -> tuple[OrderResult, OrderResult]:
    """
    Exit a spread: BUY back sold option first, then SELL the hedge.
    Returns (main_buy_result, hedge_sell_result).
    """
    logger.info(f"Spread exit: BUY {sell_symbol}@{buy_price} then SELL {hedge_symbol}@{hedge_sell_price}  qty={quantity}")
    main_result  = place_buy_order(kite,  sell_symbol,  quantity, product, price=buy_price)
    hedge_result = place_sell_order(kite, hedge_symbol, quantity, product, price=hedge_sell_price)
    return main_result, hedge_result
