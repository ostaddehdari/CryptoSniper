"""Advisory Spot Limit sizing, Decimal only; never submits an order."""

from decimal import ROUND_DOWN, Decimal, localcontext

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")
MAX_CAPITAL = Decimal("9999999999999999")


def historical_notional(free, risk_percent, entry, stop):
    """Stage30 reference: percentage-based, excludes fees and slippage."""
    with localcontext() as ctx:
        ctx.prec = 60
        return free * risk_percent / HUNDRED / (abs(entry - stop) / entry)


def quantity_for_capital(capital, entry, fee_rate, leverage, amount_step, reserve_factor=ONE):
    """Same arithmetic as build_preview, including downward lot rounding."""
    effective_notional = capital / (ONE / leverage + fee_rate)
    raw_quantity = effective_notional / (entry * reserve_factor)
    return (raw_quantity / amount_step).to_integral_value(rounding=ROUND_DOWN) * amount_step


def size_fixed_loss(
    *,
    entry,
    stop,
    available,
    loss_budget,
    taker_fee,
    lot_step,
    min_notional,
    min_amount=None,
    max_amount=None,
    slippage_percent=ZERO,
):
    if not (
        ZERO < stop < entry
        and available > ZERO
        and loss_budget > ZERO
        and ZERO <= taker_fee < ONE
        and lot_step > ZERO
        and min_notional > ZERO
        and ZERO <= slippage_percent < HUNDRED
    ):
        raise ValueError("ورود، SL، موجودی، حد زیان یا قواعد بازار معتبر نیست.")
    with localcontext() as ctx:
        ctx.prec = 60
        exit_price = stop * (ONE - slippage_percent / HUNDRED)
        cost_per_unit = entry * (ONE + taker_fee)
        risk_per_unit = entry - exit_price + (entry + exit_price) * taker_fee
        risk_capital = loss_budget / risk_per_unit * cost_per_unit
        caps = [risk_capital, available, MAX_CAPITAL]
        if max_amount is not None:
            if max_amount <= ZERO:
                raise ValueError("سقف حجم بازار معتبر نیست.")
            caps.append(max_amount * cost_per_unit)
        capital = min(caps).to_integral_value(rounding=ROUND_DOWN)
    if capital < ONE:
        raise ValueError("حد زیان یا موجودی برای حداقل سرمایه یک USDT کافی نیست.")
    # Use precisely the same operation order and context as tradeplan preview.
    quantity = quantity_for_capital(capital, entry, taker_fee, ONE, lot_step)
    with localcontext() as ctx:
        ctx.prec = 60
        notional = quantity * entry
        entry_fee = notional * taker_fee
        exit_fee = quantity * exit_price * taker_fee
        slippage_cost = quantity * (stop - exit_price)
        estimated_loss = quantity * (entry - stop) + slippage_cost + entry_fee + exit_fee
        required_cash = notional + entry_fee
        if (
            quantity <= ZERO
            or (min_amount is not None and quantity < min_amount)
            or (max_amount is not None and quantity > max_amount)
            or notional < min_notional
            or estimated_loss > loss_budget
            or required_cash > capital
            or capital > available
        ):
            raise ValueError("حد زیان یا موجودی با حداقل سفارش و دقت بازار سازگار نیست.")
        return {
            "capital": capital,
            "quantity": quantity,
            "notional": notional,
            "entry_fee": entry_fee,
            "exit_fee": exit_fee,
            "slippage_cost": slippage_cost,
            "estimated_loss": estimated_loss,
            "estimated_exit_price": exit_price,
            "loss_budget": loss_budget,
            "required_cash": required_cash,
            "stop_distance_percent": (entry - stop) / entry * HUNDRED,
            "capped_by_available": available < risk_capital,
        }
