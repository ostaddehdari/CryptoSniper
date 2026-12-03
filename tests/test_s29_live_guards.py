"""Stage29 contract and two-boundary Live Spot safety regressions."""

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from apps.exchanges.adapters import (
    SPOT_PROVIDER_CONTRACTS,
    InvalidProviderResponse,
    PermissionReport,
    get_adapter,
)
from apps.exchanges.live_orders import execute_live_spot_order, queue_live_spot_order
from apps.exchanges.models import ExchangeMarket, LiveSpotOrder, UserExchangeAccount
from apps.operations.acceptance import spot_provider_acceptance
from apps.trading.boundary import require_approved_live_spot_provider
from django.core.exceptions import ValidationError
from django.test import override_settings
from test_exchange_sync import create_simulator_account


def test_five_provider_contracts_are_explicit_and_unapproved():
    assert set(SPOT_PROVIDER_CONTRACTS) == {"bitunix", "lbank", "nobitex", "weex", "ourbit"}
    for code, contract in SPOT_PROVIDER_CONTRACTS.items():
        adapter = get_adapter(code)
        assert adapter.spot_contract == contract
        for method in (
            "validate_credentials",
            "fetch_markets",
            "fetch_balance",
            "place_order",
            "cancel_order",
            "fetch_order",
            "fetch_open_orders",
        ):
            assert callable(getattr(adapter, method))
        assert spot_provider_acceptance(code)["status"] == "blocked"
    assert SPOT_PROVIDER_CONTRACTS["weex"].recoverable_after_unknown_submit
    assert not SPOT_PROVIDER_CONTRACTS["bitunix"].recoverable_after_unknown_submit


@override_settings(LIVE_TRADING_ENABLED=True)
def test_server_flag_alone_cannot_approve_any_provider():
    for code in SPOT_PROVIDER_CONTRACTS:
        account = SimpleNamespace(exchange=SimpleNamespace(adapter_code=code))
        with pytest.raises(ValidationError, match="شواهد"):
            require_approved_live_spot_provider(account)


def _pending_live_order(owner):
    from apps.exchanges.services import sync_exchange_account

    account = create_simulator_account(owner)
    sync_exchange_account(account)
    account.environment = "live"
    account.status = "connected"
    account.trading_enabled = True
    account.permissions = {"can_read": True, "can_trade_spot": True, "can_withdraw": False}
    account.save()
    market = ExchangeMarket.objects.get(
        exchange=account.exchange, symbol="BTC/USDT", market_type="spot"
    )
    order = LiveSpotOrder.objects.create(
        owner=owner,
        account=account,
        market=market,
        request_key=uuid.uuid4(),
        client_order_id="s29-unique-intent",
        side="buy",
        order_type="limit",
        amount=Decimal("0.001"),
        price=Decimal("65000"),
    )
    return account, order


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_live_order_client_id_fits_nobitex_documented_limit(django_user_model, monkeypatch):
    owner = django_user_model.objects.create_user(username="s31-client-id")
    account, original = _pending_live_order(owner)
    monkeypatch.setattr(
        "apps.exchanges.live_orders.require_approved_live_spot_provider", lambda account: None
    )
    created, new = queue_live_spot_order(
        owner,
        account,
        {
            "request_key": uuid.uuid4(),
            "market": original.market,
            "side": "buy",
            "amount": Decimal("0.001"),
            "price": Decimal("65000"),
        },
    )
    assert new is True
    assert created.client_order_id.startswith("cs-")
    assert len(created.client_order_id) <= 32


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_disable_during_provider_check_prevents_submit(django_user_model, monkeypatch):
    owner = django_user_model.objects.create_user(username="s29-race")
    account, order = _pending_live_order(owner)
    placed = []

    class Adapter:
        def validate_credentials(self):
            UserExchangeAccount.objects.filter(pk=account.pk).update(status="disabled")
            return PermissionReport(True, True, False, False, True)

        def place_order(self, **intent):
            placed.append(intent)

    monkeypatch.setattr(
        "apps.exchanges.live_orders.require_approved_live_spot_provider", lambda account: None
    )
    monkeypatch.setattr("apps.exchanges.live_orders.get_adapter", lambda *a, **kw: Adapter())
    assert execute_live_spot_order(order.pk)["status"] == "failed"
    order.refresh_from_db()
    assert order.state == LiveSpotOrder.State.FAILED and placed == []


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_timeout_after_submit_is_uncertain_and_never_retried(django_user_model, monkeypatch):
    owner = django_user_model.objects.create_user(username="s29-timeout")
    _, order = _pending_live_order(owner)
    attempts = []

    class Adapter:
        def validate_credentials(self):
            return PermissionReport(True, True, False, False, True)

        def place_order(self, **intent):
            attempts.append(intent)
            raise InvalidProviderResponse("provider_connection_failed")

    monkeypatch.setattr(
        "apps.exchanges.live_orders.require_approved_live_spot_provider", lambda account: None
    )
    monkeypatch.setattr("apps.exchanges.live_orders.get_adapter", lambda *a, **kw: Adapter())
    assert execute_live_spot_order(order.pk)["status"] == "uncertain"
    assert execute_live_spot_order(order.pk)["status"] == "uncertain"
    order.refresh_from_db()
    assert order.error_code == "unknown_outcome" and len(attempts) == 1
