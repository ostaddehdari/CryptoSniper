"""Explicit, short-lived preview for a manual plan's Spot Limit or Market entry."""

import uuid
from datetime import timedelta
from decimal import Decimal

from django.core import signing
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.exchanges.fees import SCOPED_PROVIDERS, require_fee
from apps.exchanges.live_orders import validate_live_spot_intent, validate_market_reference
from apps.exchanges.preview_balance import require_spot_balance
from apps.trading.boundary import require_approved_live_spot_provider

from .models import TradePlan

SALT = "cryptosniper.manual-live-entry.v2"


def _terms(plan):
    return plan.approved_snapshot if plan.status == TradePlan.Status.READY else plan.preview


def entry_intent(plan, *, allow_draft=False):
    account, market = plan.exchange_account, plan.market
    if plan.status != TradePlan.Status.READY and not (
        allow_draft and plan.status == TradePlan.Status.DRAFT
    ):
        raise ValidationError("برنامهٔ معتبر لازم است.")
    terms = _terms(plan)
    if plan.side not in {TradePlan.Side.LONG, TradePlan.Side.SHORT}:
        raise ValidationError("جهت سفارش معتبر نیست.")
    side = "buy" if plan.side == TradePlan.Side.LONG else "sell"
    # Historical plans cannot silently change direction. A sale disposes of
    # existing Spot inventory; it never opens a leveraged short position.
    if terms.get("direction") != plan.side or terms.get("order_side", "buy") != side:
        raise ValidationError("جهت برنامه تغییر کرده است؛ برنامه تازه بسازید.")
    order_type = terms.get("entry_mode")
    if (
        order_type not in {"limit", "market"}
        or market.market_type != "spot"
        or plan.leverage != Decimal("1")
    ):
        raise ValidationError("سفارش واقعی فقط برای Spot بدون اهرم است.")
    if terms.get("account_id") != account.pk or terms.get("market_id") != market.pk:
        raise ValidationError("اطلاعات تأییدشدهٔ برنامه با حساب و بازار هم‌خوان نیست.")
    now = timezone.now()
    if not market.synced_at or not (
        now - timedelta(minutes=15) <= market.synced_at <= now + timedelta(seconds=5)
    ):
        raise ValidationError("قواعد بازار تازه نیست؛ ابتدا حساب را همگام کنید.")
    fee = require_fee(account, market, for_execution=True)
    if account.exchange.adapter_code in SCOPED_PROVIDERS and (
        terms.get("fee_source") != fee.source
        or terms.get("taker_fee") != str(fee.taker_fee)
    ):
        raise ValidationError("کارمزد تأییدشده تغییر کرده است؛ برنامه تازه بسازید.")
    require_approved_live_spot_provider(account)
    amount = Decimal(terms["quantity"])
    price = plan.entry_price
    if Decimal(terms["entry_price"]) != price:
        raise ValidationError("قیمت تأییدشده با برنامه هم‌خوان نیست.")
    if order_type == "market":
        validate_market_reference(account, market, side=side, amount=amount, price=price)
    else:
        validate_live_spot_intent(account, market, side=side, amount=amount, price=price)
    factor = Decimal("1.01") if order_type == "market" else Decimal("1")
    reserve = amount if side == "sell" else amount * price * factor * (1 + fee.taker_fee)
    if side == "buy" and reserve > Decimal(terms["capital"]):
        raise ValidationError("سرمایه تأییدشده برای قیمت و کارمزد کافی نیست.")
    latest = require_spot_balance(account, market, side=side)
    if latest.free_balance < reserve:
        raise ValidationError("موجودی آزاد برای مبلغ رزرو سفارش کافی نیست.")
    balance_asset = market.base_asset.symbol if side == "sell" else market.quote_asset.symbol
    return {
        "request_key": uuid.uuid5(
            uuid.NAMESPACE_URL, f"cryptosniper:manual:{plan.owner_id}:{plan.pk}:{plan.client_token}"
        ),
        "market": market,
        "side": side,
        "balance_asset": balance_asset,
        "balance_free": latest.free_balance,
        "balance_remaining": latest.free_balance - reserve,
        "slippage_band_percent": "1" if order_type == "market" else "0",
        "fee_source": fee.source,
        "fee_rate": fee.taker_fee,
        "targets": terms.get("targets", []),
        "stop_loss": terms.get("stop_loss"),
        "order_type": order_type,
        "reserve": reserve,
        "amount": amount,
        "price": price,
        "notional": amount * price,
        "estimated_fee": amount * price * fee.taker_fee,
    }


def signed_intent(plan, intent):
    return signing.dumps(
        {
            "owner": plan.owner_id,
            "plan": plan.pk,
            "revision": plan.revision,
            "account": plan.exchange_account_id,
            "market": plan.market_id,
            "side": intent["side"],
            "order_type": intent["order_type"],
            "balance_asset": intent["balance_asset"],
            "balance_free": str(intent["balance_free"]),
            "fee_source": intent["fee_source"],
            "fee_rate": str(intent["fee_rate"]),
            "reserve": str(intent["reserve"]),
            "amount": str(intent["amount"]),
            "price": str(intent["price"]),
            "fee": str(intent["estimated_fee"]),
            "targets": intent["targets"],
            "stop_loss": intent["stop_loss"],
            "request_key": str(intent["request_key"]),
        },
        salt=SALT,
    )


def verify_intent(plan, token, intent):
    try:
        submitted = signing.loads(token, salt=SALT, max_age=120)
    except (signing.BadSignature, signing.SignatureExpired) as error:
        raise ValidationError("پیش‌نمایش منقضی یا تغییر کرده است؛ دوباره بررسی کنید.") from error
    expected = signing.loads(signed_intent(plan, intent), salt=SALT)
    if submitted != expected:
        raise ValidationError("برنامه، قیمت یا حجم پس از پیش‌نمایش تغییر کرده است.")
