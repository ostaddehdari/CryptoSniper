"""Deterministic Decimal-only manual trade preview; never sends exchange orders."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.exchanges.fees import require_fee
from apps.exchanges.preview_balance import require_spot_balance

from .fixed_loss_math import quantity_for_capital

ZERO = Decimal("0")
HUNDRED = Decimal("100")


def text(value):
    # Form input and DecimalField reload must produce the same snapshot text.
    number = format(Decimal(str(value)), "f")
    return number.rstrip("0").rstrip(".") if "." in number else number


def _market_multiple(price, step):
    if not step or step <= ZERO:
        raise ValidationError("Precision قیمت بازار مشخص نیست؛ ابتدا همگام‌سازی کنید.")
    if (price / step) != (price / step).to_integral_value():
        raise ValidationError("قیمت با Tick Size صرافی سازگار نیست.")


def _targets(data):
    values = [data["tp1"]]
    for key in ("tp2", "tp3", "tp4"):
        if data.get(key) is not None:
            values.append(data[key])
    if any(data.get(f"tp{i}") is None and data.get(f"tp{i + 1}") is not None for i in (2, 3)):
        raise ValidationError("هدف‌ها باید بدون فاصله تعریف شوند.")
    if not (1 <= len(values) <= 4):
        raise ValidationError("بین یک تا چهار هدف سود لازم است.")
    return values


def build_preview(data, now=None):
    """Data are Django-form-cleaned Decimals + owner-scoped account and market objects."""
    now = now or timezone.now()
    market, account = data["market"], data["account"]
    if data.get("entry_range") is not None:
        raise ValidationError("بازه ورود مبهم است؛ قیمت Entry یکتا را پس از بازبینی تعیین کنید.")
    if market.exchange_id != account.exchange_id:
        raise ValidationError("حساب صرافی و بازار هم‌خوان نیستند.")
    if not market.active or account.status not in {"connected", "restricted"}:
        raise ValidationError("بازار یا اتصال صرافی فعال نیست.")
    if not market.synced_at or not (
        now - timedelta(minutes=15) <= market.synced_at <= now + timedelta(seconds=5)
    ):
        raise ValidationError("اطلاعات بازار تازه نیست؛ پیش از تأیید دوباره همگام‌سازی کنید.")
    if account.permissions.get("can_read") is not True:
        raise ValidationError("دسترسی خواندن موجودی تأیید نشده است.")
    side = data["side"]
    entry_mode = data.get("entry_mode") or "limit"
    if entry_mode not in {"market", "limit"}:
        raise ValidationError("روش ورود نامعتبر است.")
    if side not in {"long", "short"}:
        raise ValidationError("جهت معامله نامعتبر است.")
    spot_sell = market.market_type == "spot" and side == "short"
    if spot_sell and account.environment != "live":
        raise ValidationError("فروش دارایی Spot فقط در حساب واقعی مجاز است.")
    if market.market_type == "margin" and not account.permissions.get("can_trade_margin"):
        raise ValidationError("مجوز Margin تأیید نشده است.")
    entry, sl = data["entry_price"], data["stop_loss"]
    if entry_mode == "market":
        from apps.marketdata.feeds import get_quote

        quote = get_quote(market)
        if not quote or quote.get("stale"):
            raise ValidationError("قیمت تازه برای پیش‌نمایش Market در دسترس نیست.")
        quoted_price = Decimal(str(quote["price"]))
        if quoted_price <= ZERO or abs(entry - quoted_price) / quoted_price > Decimal("0.01"):
            raise ValidationError(
                "قیمت ورود Market با قیمت تازه بازار هم‌خوان نیست؛ دوباره تازه‌سازی کنید."
            )
    targets = _targets(data)
    leverage = data["leverage"]
    capital = Decimal(str(data["capital"]))
    if leverage < Decimal("1") or capital <= ZERO or entry <= ZERO or sl <= ZERO:
        raise ValidationError("سرمایه، ورود، حد ضرر و اهرم باید مثبت باشند.")
    if market.market_type == "spot" and leverage != Decimal("1"):
        raise ValidationError("اهرم Spot باید ۱ باشد.")
    if not market.max_leverage or leverage > market.max_leverage:
        raise ValidationError("اهرم از سقف گزارش‌شده صرافی بالاتر است.")
    if side == "long":
        if not (sl < entry and all(tp > entry for tp in targets)):
            raise ValidationError("برای Long باید SL پایین‌تر و TPها بالاتر از ورود باشند.")
        if targets != sorted(set(targets)):
            raise ValidationError("TPهای Long باید صعودی و غیرتکراری باشند.")
    else:
        if not (sl > entry and all(tp < entry for tp in targets)):
            raise ValidationError("برای Short باید SL بالاتر و TPها پایین‌تر از ورود باشند.")
        if targets != sorted(set(targets), reverse=True):
            raise ValidationError("TPهای Short باید نزولی و غیرتکراری باشند.")
    for price in [entry, sl, *targets]:
        _market_multiple(price, market.price_step)
    if not market.amount_step or market.amount_step <= ZERO:
        raise ValidationError("Lot Step بازار نامعلوم است.")
    fee = require_fee(account, market, now=now)
    fee_rate = fee.taker_fee
    # capital is collateral/cash to allocate including estimated entry fee.
    # Spot: notional+fee <=capital. Margin: notional/leverage+fee <=capital.
    # Mainnet Market quantity is calculated against the adverse reference band,
    # not against the display-only last price. Paper and Limit semantics unchanged.
    live_market = entry_mode == "market" and account.environment == "live"
    reserve_factor = Decimal("1.01") if live_market else Decimal("1")
    quantity = quantity_for_capital(
        capital,
        entry,
        ZERO if spot_sell else fee_rate,
        leverage,
        market.amount_step,
        Decimal("1") if spot_sell else reserve_factor,
    )
    if quantity <= ZERO or (market.min_amount and quantity < market.min_amount):
        raise ValidationError("سرمایه با حداقل حجم سفارش یا Lot Step سازگار نیست.")
    if market.max_amount and quantity > market.max_amount:
        raise ValidationError("مقدار محاسبه‌شده از سقف بازار بیشتر است.")
    notional = quantity * entry
    if not market.min_notional or notional < market.min_notional:
        raise ValidationError("ارزش سفارش کمتر از Min Notional صرافی است یا این حد نامعلوم است.")
    entry_fee = notional * fee_rate
    exit_fee = notional * fee_rate  # indicative: actual exit price/fee will differ
    output_fee = (
        live_market
        and not spot_sell
        and market.market_type == "spot"
        and account.exchange.adapter_code == "nobitex"
    )
    required_cash = (notional / leverage + (ZERO if output_fee else entry_fee)) * reserve_factor
    estimated_base_fee = quantity * fee_rate if output_fee else None
    provider_amount = provider_amount_asset = None
    if entry_mode == "market" and market.market_type == "spot":
        if account.exchange.adapter_code == "bitunix" and not spot_sell:
            provider_amount, provider_amount_asset = text(notional), market.quote_asset.symbol
        elif account.exchange.adapter_code == "nobitex":
            provider_amount, provider_amount_asset = text(quantity), market.base_asset.symbol
    if not spot_sell and required_cash > capital:
        raise ValidationError("سرمایه اختصاص‌یافته برای کارمزد و حجم کافی نیست.")
    latest = require_spot_balance(account, market, now, side="sell" if spot_sell else "buy")
    required = quantity if spot_sell else required_cash
    unit = market.base_asset.symbol if spot_sell else market.quote_asset.symbol
    if latest.free_balance < required:
        raise ValidationError(
            f"موجودی آزاد {unit}: {text(latest.free_balance)}؛ مبلغ لازم (با حاشیه): "
            f"{text(required)} {unit}. موجودی کافی نیست.",
            code="balance_insufficient",
        )
    # Preserve existing allocations; optional fourth target gets the final 70%.
    percentage = [Decimal("10")] * (len(targets) - 1) + [
        HUNDRED - Decimal("10") * (len(targets) - 1)
    ]
    trailing_distance = Decimal(str(data.get("trailing_distance") or "1"))
    trigger = data.get("trailing_trigger") or "tp1"
    if not data.get("percentage_trailing"):
        trigger = "tp1"
    trigger_position = {"tp1": 1, "tp2": 2, "tp3": 3, "tp4": 4}.get(trigger)
    if trigger_position is None or trigger_position > len(targets):
        raise ValidationError("شروع Trailing باید یکی از TPهای تعریف‌شده باشد.")
    if data.get("percentage_trailing") and not (ZERO < trailing_distance < HUNDRED):
        raise ValidationError("فاصله Trailing باید بین صفر و صد باشد.")
    tp_info = [
        {
            "price": text(tp),
            "share_percent": text(percentage[i]),
            "distance_percent": text(abs((tp - entry) / entry) * HUNDRED),
        }
        for i, tp in enumerate(targets)
    ]
    if sum(percentage, ZERO) != HUNDRED:
        raise ValidationError("سهم هدف‌ها باید دقیقاً ۱۰۰٪ باشد.")
    risk_fraction = abs((sl - entry) / entry) * HUNDRED
    return {
        "schema": "cryptosniper.tradeplan.preview.v1",
        "execution_enabled": False,
        "market_id": market.pk,
        "market_symbol": market.symbol,
        "market_type": market.market_type,
        "exchange": market.exchange.code,
        "account_id": account.pk,
        "direction": side,
        "order_side": "sell" if side == "short" else "buy",
        "base_asset": market.base_asset.symbol,
        "balance_asset": unit,
        "balance_free": text(latest.free_balance),
        "balance_required": text(required),
        "balance_remaining": text(latest.free_balance - required),
        "slippage_band_percent": "1" if live_market else "0",
        "source": "manual",
        "entry_price": text(entry),
        "entry_mode": entry_mode,
        "stop_loss": text(sl),
        "stop_distance_percent": text(risk_fraction),
        "targets": tp_info,
        "capital": text(capital),
        "quantity": text(quantity),
        "notional": text(notional),
        "leverage": text(leverage),
        "estimated_entry_fee": text(entry_fee),
        "estimated_entry_fee_asset": (
            market.base_asset.symbol if output_fee else market.quote_asset.symbol
        ),
        "estimated_entry_fee_amount": text(estimated_base_fee if output_fee else entry_fee),
        "estimated_received_base": text(quantity - estimated_base_fee) if output_fee else None,
        "provider_market_amount": provider_amount,
        "provider_market_amount_asset": provider_amount_asset,
        "quote_reserve_factor": text(reserve_factor),
        "conservative_execution_reserve": (
            None if spot_sell else text((notional / leverage + entry_fee) * reserve_factor)
        ),
        "quote_locked_balance": None if spot_sell else text(latest.locked_balance),
        "quote_total_balance": None if spot_sell else text(latest.total_balance),
        "indicative_exit_fee_at_entry": text(exit_fee),
        "estimated_collateral_and_entry_fee": None if spot_sell else text(required_cash),
        "quote_free_balance": None if spot_sell else text(latest.free_balance),
        "quote_asset": market.quote_asset.symbol,
        "fees_are_estimates": True,
        **fee.payload(),
        "trailing_sl": bool(data.get("trailing_sl")),
        "percentage_trailing": bool(data.get("percentage_trailing")),
        "trailing_trigger": trigger,
        "trailing_distance_percent": text(trailing_distance),
        "exit_policy": (
            f"percentage_trailing_only_after_{trigger}"
            if data.get("percentage_trailing")
            else "scheduled_targets"
        ),
        "calculated_at": now.isoformat(),
        "market_metadata_synced_at": market.synced_at.isoformat() if market.synced_at else None,
        "balance_captured_at": latest.captured_at.isoformat(),
    }
