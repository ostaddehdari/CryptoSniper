"""Explicit, short-lived preview for a manual plan's Spot Limit or Market entry."""

import uuid
from datetime import timedelta
from decimal import Decimal

from django.core import signing
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.exchanges.fees import SCOPED_PROVIDERS, require_fee
from apps.exchanges.live_orders import validate_live_spot_intent, validate_market_reference
from apps.trading.boundary import require_approved_live_spot_provider

from .models import TradePlan

SALT = "cryptosniper.manual-live-entry.v1"


def entry_intent(plan):
    account, market = plan.exchange_account, plan.market
    if plan.status != TradePlan.Status.READY or plan.side != TradePlan.Side.LONG:
        raise ValidationError("برنامهٔ تأییدشدهٔ خرید لازم است.")
    order_type = plan.approved_snapshot.get("entry_mode")
    if order_type not in {"limit", "market"} or market.market_type != "spot":
        raise ValidationError("ورود واقعی فقط برای خرید Spot است.")
    if (
        plan.approved_snapshot.get("account_id") != account.pk
        or plan.approved_snapshot.get("market_id") != market.pk
    ):
        raise ValidationError("اطلاعات تأییدشدهٔ برنامه با حساب و بازار هم‌خوان نیست.")
    if not market.synced_at or market.synced_at < timezone.now() - timedelta(minutes=15):
        raise ValidationError("قواعد بازار تازه نیست؛ ابتدا حساب را همگام کنید.")
    fee = require_fee(account, market, for_execution=True)
    if account.exchange.adapter_code in SCOPED_PROVIDERS and (
        plan.approved_snapshot.get("fee_source") != fee.source
        or plan.approved_snapshot.get("taker_fee") != str(fee.taker_fee)
    ):
        raise ValidationError("کارمزد تأییدشده تغییر کرده است؛ برنامه تازه بسازید.")
    require_approved_live_spot_provider(account)
    amount = Decimal(plan.approved_snapshot["quantity"])
    price = plan.entry_price
    if Decimal(plan.approved_snapshot["entry_price"]) != price:
        raise ValidationError("قیمت تأییدشده با برنامه هم‌خوان نیست.")
    if order_type == "market":
        validate_market_reference(account, market, side="buy", amount=amount, price=price)
        reserve = amount * price * Decimal("1.01") * (Decimal("1") + fee.taker_fee)
        if reserve > Decimal(plan.approved_snapshot["capital"]):
            raise ValidationError(
                "سرمایه تأییدشده برای حاشیهٔ قیمت Market کافی نیست؛ طرح تازه بسازید."
            )
    else:
        validate_live_spot_intent(account, market, side="buy", amount=amount, price=price)
        reserve = amount * price * (Decimal("1") + fee.taker_fee)
    return {
        "request_key": uuid.uuid5(
            uuid.NAMESPACE_URL, f"cryptosniper:manual:{plan.owner_id}:{plan.pk}:{plan.client_token}"
        ),
        "market": market,
        "side": "buy",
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
            "order_type": intent["order_type"],
            "reserve": str(intent["reserve"]),
            "amount": str(intent["amount"]),
            "price": str(intent["price"]),
            "fee": str(intent["estimated_fee"]),
            "targets": plan.approved_snapshot.get("targets", []),
            "stop_loss": plan.approved_snapshot.get("stop_loss"),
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
