"""Limit intent identity and reservation regressions; no real provider writes."""

import uuid
from dataclasses import replace
from decimal import Decimal

import pytest
from apps.exchanges.adapters import InvalidProviderResponse, Order, OrderStatus
from apps.exchanges.live_orders import _validate_receipt, queue_live_spot_order
from apps.exchanges.models import ExchangeMarket
from apps.exchanges.services import sync_exchange_account
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.utils import timezone
from test_exchange_sync import create_simulator_account


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_limit_intent_replay_and_pending_buy_reservation(django_user_model, monkeypatch):
    monkeypatch.setattr(
        "apps.exchanges.live_orders.require_approved_live_spot_provider", lambda account: None
    )
    owner = django_user_model.objects.create_user(username="limit-intent-integrity")
    account = create_simulator_account(owner)
    sync_exchange_account(account)
    account.refresh_from_db()
    account.environment = "live"
    account.save()
    market = ExchangeMarket.objects.get(
        exchange=account.exchange, symbol="BTC/USDT", market_type="spot"
    )
    account.balance_snapshots.filter(asset=market.quote_asset).update(
        free_balance=Decimal("100"), total_balance=Decimal("100"), locked_balance=Decimal("0")
    )
    data = {
        "request_key": uuid.uuid4(),
        "market": market,
        "side": "buy",
        "amount": Decimal("0.001"),
        "price": Decimal("65000"),
    }
    order, created = queue_live_spot_order(owner, account, data)
    assert created and order.state == "pending"
    replay, created = queue_live_spot_order(owner, account, data)
    assert replay.pk == order.pk and not created
    with pytest.raises(ValidationError, match="شناسه"):
        queue_live_spot_order(owner, account, dict(data, price=Decimal("64000")))
    with pytest.raises(ValidationError, match="رزرو"):
        queue_live_spot_order(owner, account, dict(data, request_key=uuid.uuid4()))

    receipt = Order(
        order_id="receipt-fixture",
        client_order_id=order.client_order_id,
        symbol=market.symbol,
        side="buy",
        order_type="limit",
        amount=order.amount,
        price=order.price,
        filled_amount=Decimal("0"),
        average_price=None,
        status=OrderStatus.OPEN,
        created_at=timezone.now(),
    )
    _validate_receipt(order, receipt)
    with pytest.raises(InvalidProviderResponse, match="limit_price_mismatch"):
        _validate_receipt(order, replace(receipt, price=Decimal("64000")))
    with pytest.raises(InvalidProviderResponse, match="fill_incomplete"):
        _validate_receipt(order, replace(receipt, status=OrderStatus.FILLED))
    order.state = "uncertain"
    order.save(update_fields=["state", "updated_at"])
    with pytest.raises(ValidationError, match="نامعلوم"):
        queue_live_spot_order(owner, account, dict(data, request_key=uuid.uuid4()))
