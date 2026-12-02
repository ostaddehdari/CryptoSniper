"""An observed execution requires a fresh, owner-scoped Spot holding before adoption."""

from datetime import timedelta
from decimal import Decimal

import pytest
from apps.exchanges.models import (
    Asset,
    BalanceSnapshot,
    Exchange,
    ExchangeMarket,
    LiveSpotOrder,
    UserExchangeAccount,
)
from apps.operations.models import ExternalObservation, ExternalTradePolicy
from apps.portfolio.external_management import apply_external_policy
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.utils import timezone


def setup_execution(user, *, executed="0.4", free="1", price="65000"):
    exchange, _ = Exchange.objects.get_or_create(
        code="bitunix", defaults={"name": "Bitunix", "adapter_code": "bitunix"}
    )
    base, _ = Asset.objects.get_or_create(symbol="BTC")
    quote, _ = Asset.objects.get_or_create(symbol="USDT")
    market, _ = ExchangeMarket.objects.get_or_create(
        exchange=exchange,
        symbol="BTC/USDT",
        market_type="spot",
        defaults={
            "base_asset": base,
            "quote_asset": quote,
            "active": True,
            "amount_step": Decimal("0.0001"),
        },
    )
    account = UserExchangeAccount.objects.create(
        owner=user,
        exchange=exchange,
        label=f"live-{user.pk}",
        environment="live",
        status="connected",
        trading_enabled=True,
        permissions={"can_read": True, "can_trade_spot": True, "can_withdraw": False},
    )
    BalanceSnapshot.objects.create(
        exchange_account=account,
        asset=base,
        wallet_scope="spot",
        free_balance=Decimal(free),
        locked_balance=Decimal(0),
        total_balance=Decimal(free),
        captured_at=timezone.now(),
    )
    item = ExternalObservation.objects.create(
        account=account,
        kind="history",
        external_id="BTCUSDT:filled-1",
        payload={
            "symbol": "BTCUSDT",
            "side": "buy",
            "status": "partially_filled",
            "avgPrice": price,
            "origQty": "2",
            "executedQty": executed,
        },
    )
    data = {
        "market": market,
        "confirmed": True,
        "entry_price": Decimal(price) if price else Decimal("65000"),
        "remaining_amount": Decimal(executed),
        "stop_loss": Decimal("60000"),
        "tp1": Decimal("70000"),
        "tp2": None,
        "tp3": None,
        "trailing_enabled": True,
        "trailing_sl_enabled": True,
        "trailing_trigger": 1,
        "trailing_distance_percent": Decimal("1"),
    }
    return account, item, data


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_partial_fill_caps_adopted_amount_and_requires_confirmed_basis(django_user_model):
    user = django_user_model.objects.create_user(username="adopt-partial")
    _account, item, data = setup_execution(user)
    data["remaining_amount"] = Decimal("0.5")
    with pytest.raises(ValidationError, match="مقدار اجراشده"):
        apply_external_policy(user, item.pk, data)
    data["remaining_amount"] = Decimal("0.4")
    data["confirmed"] = False
    with pytest.raises(ValidationError, match="تأیید صریح"):
        apply_external_policy(user, item.pk, data)
    data["confirmed"] = True
    policy = apply_external_policy(user, item.pk, data)
    assert policy.remaining_amount == Decimal("0.4")
    with pytest.raises(ValidationError, match="دوباره"):
        apply_external_policy(user, item.pk, data)


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_adoption_rejects_cross_owner_open_order_and_missing_basis(django_user_model):
    user = django_user_model.objects.create_user(username="adopt-owner")
    other = django_user_model.objects.create_user(username="adopt-other")
    account, item, data = setup_execution(user)
    with pytest.raises(ExternalObservation.DoesNotExist):
        apply_external_policy(other, item.pk, data)
    item.kind = "order"
    item.save(update_fields=("kind",))
    with pytest.raises(ValidationError, match="سفارش باز"):
        apply_external_policy(user, item.pk, data)
    item.kind = "history"
    item.payload.pop("avgPrice")
    item.save(update_fields=("kind", "payload"))
    with pytest.raises(ValidationError, match="رسید معتبر"):
        apply_external_policy(user, item.pk, data)
    assert not ExternalTradePolicy.objects.filter(observation__account=account).exists()


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_adoption_rejects_stale_or_committed_balance(django_user_model):
    user = django_user_model.objects.create_user(username="adopt-reservation")
    account, item, data = setup_execution(user, free="0.6")
    snapshot = account.balance_snapshots.get()
    snapshot.captured_at = timezone.now() - timedelta(minutes=5)
    snapshot.save(update_fields=("captured_at",))
    with pytest.raises(ValidationError, match="تازه نیست"):
        apply_external_policy(user, item.pk, data)
    snapshot.captured_at = timezone.now()
    snapshot.save(update_fields=("captured_at",))
    apply_external_policy(user, item.pk, data)
    second = ExternalObservation.objects.create(
        account=account,
        kind="history",
        external_id="BTCUSDT:filled-2",
        payload={**item.payload, "executedQty": "0.3"},
    )
    data["remaining_amount"] = Decimal("0.3")
    with pytest.raises(ValidationError, match="تعهدهای خروج"):
        apply_external_policy(user, second.pk, data)


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_adoption_rejects_provider_sell_with_unknown_outcome(django_user_model):
    user = django_user_model.objects.create_user(username="adopt-provider-sell")
    account, item, data = setup_execution(user)
    sell = ExternalObservation.objects.create(
        account=account,
        kind="order",
        external_id="BTCUSDT:sell-1",
        payload={
            "symbol": "BTCUSDT",
            "side": "sell",
            "status": "open",
            "observed_open": False,
        },
    )
    with pytest.raises(ValidationError, match="تعیین تکلیف"):
        apply_external_policy(user, item.pk, data)
    sell.payload["status"] = "cancelled"
    sell.save(update_fields=("payload",))
    assert apply_external_policy(user, item.pk, data).state == "active"


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_adoption_rejects_local_pending_sell_and_invalid_exit(django_user_model):
    user = django_user_model.objects.create_user(username="adopt-local-sell")
    account, item, data = setup_execution(user)
    data["stop_loss"] = Decimal("70000")
    with pytest.raises(ValidationError, match="SL و TP"):
        apply_external_policy(user, item.pk, data)
    data["stop_loss"] = Decimal("60000")
    LiveSpotOrder.objects.create(
        owner=user,
        account=account,
        market=data["market"],
        side="sell",
        order_type="market",
        amount=Decimal("0.8"),
        client_order_id="adoption-pending-sell",
    )
    with pytest.raises(ValidationError, match="تعهدهای خروج"):
        apply_external_policy(user, item.pk, data)


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=False)
def test_adoption_stays_off_when_live_gate_is_closed(django_user_model):
    user = django_user_model.objects.create_user(username="adopt-gate-off")
    _account, item, data = setup_execution(user)
    with pytest.raises(ValidationError, match="Live روی سرور خاموش"):
        apply_external_policy(user, item.pk, data)
    assert not ExternalTradePolicy.objects.filter(observation=item).exists()
