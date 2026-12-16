"""Owner-confirmed full Spot sell linked to one verified filled buy."""

import uuid
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal

from django.core import signing
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.trading.boundary import require_approved_live_spot_provider

from .adapters import get_adapter
from .live_orders import validate_live_spot_intent
from .models import LiveSpotOrder
from .security import get_account_credentials

SALT = "cryptosniper.manual-spot-close.v1"


def close_intent(buy):
    account, market = buy.account, buy.market
    previous = list(LiveSpotOrder.objects.filter(close_source=buy).order_by("pk"))
    if (
        buy.side != "buy"
        or buy.state != LiveSpotOrder.State.FILLED
        or buy.filled_amount <= 0
        or not buy.external_order_id
        or market.market_type != "spot"
        or any(row.state != LiveSpotOrder.State.FAILED or row.filled_amount for row in previous)
    ):
        raise ValidationError("این خرید برای بستن دستیِ یکتا آماده نیست.")
    if not market.synced_at or market.synced_at < timezone.now() - timedelta(minutes=15):
        raise ValidationError("قواعد بازار قدیمی است؛ ابتدا همگام‌سازی کنید.")
    require_approved_live_spot_provider(account)
    adapter = get_adapter(
        account.exchange.adapter_code,
        credentials=get_account_credentials(account),
        environment=account.environment,
    )
    ticker = adapter.fetch_ticker(market.symbol)
    now = timezone.now()
    if (
        ticker.symbol.upper() != market.symbol.upper()
        or ticker.price is None
        or not ticker.price.is_finite()
        or ticker.price <= 0
        or not ticker.observed_at
        or ticker.observed_at < now - timedelta(seconds=25)
        or ticker.observed_at > now + timedelta(seconds=5)
    ):
        raise ValidationError("قیمت تازهٔ همان بازار در دسترس نیست.")
    if not market.price_step or market.price_step <= 0:
        raise ValidationError("گام قیمت بازار مشخص نیست.")
    price = (ticker.price / market.price_step).to_integral_value(rounding=ROUND_DOWN)
    price *= market.price_step
    amount = buy.filled_amount
    validate_live_spot_intent(account, market, side="sell", amount=amount, price=price)
    return {
        "request_key": uuid.uuid5(
            uuid.NAMESPACE_URL, f"cryptosniper:close:{buy.pk}:{len(previous)}"
        ),
        "close_source": buy,
        "market": market,
        "side": "sell",
        "amount": amount,
        "price": price,
        "quote_price": ticker.price,
        "observed_at": ticker.observed_at,
    }


def signed_close(buy, intent):
    return signing.dumps(
        {
            "owner": buy.owner_id,
            "buy": buy.pk,
            "account": buy.account_id,
            "market": buy.market_id,
            "amount": str(intent["amount"]),
            "price": str(intent["price"]),
            "key": str(intent["request_key"]),
        },
        salt=SALT,
    )


def verify_close(buy, token, fresh):
    try:
        payload = signing.loads(token, salt=SALT, max_age=120)
    except (signing.BadSignature, signing.SignatureExpired) as error:
        raise ValidationError("پیش‌نمایش بستن منقضی شد؛ قیمت را دوباره بررسی کنید.") from error
    if (
        payload.get("owner") != buy.owner_id
        or payload.get("buy") != buy.pk
        or payload.get("account") != buy.account_id
        or payload.get("market") != buy.market_id
        or payload.get("amount") != str(fresh["amount"])
        or payload.get("key") != str(fresh["request_key"])
    ):
        raise ValidationError("حساب، خرید یا حجم از زمان پیش‌نمایش تغییر کرده است.")
    try:
        proposed = Decimal(payload["price"])
    except (KeyError, ValueError, ArithmeticError) as error:
        raise ValidationError("قیمت پیش‌نمایش معتبر نیست.") from error
    if (
        not proposed.is_finite()
        or proposed <= 0
        or proposed % buy.market.price_step
        or abs(proposed - fresh["quote_price"]) / fresh["quote_price"] > Decimal("0.01")
    ):
        raise ValidationError("قیمت بیش از حد تغییر کرده است؛ پیش‌نمایش جدید بگیرید.")
    validate_live_spot_intent(
        buy.account, buy.market, side="sell", amount=fresh["amount"], price=proposed
    )
    return {**fresh, "price": proposed}
