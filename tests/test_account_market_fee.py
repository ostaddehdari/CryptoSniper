"""Account fee regressions; all provider interactions are fixture-only."""

from datetime import timedelta
from decimal import Decimal

import pytest
from apps.exchanges.fees import (
    OWNER_SOURCE,
    FeeUnavailable,
    fee_status,
    refresh_provider_fee,
    require_fee,
    store_fee,
)
from apps.exchanges.models import AccountMarketFee, LiveSpotOrder, UserExchangeAccount
from apps.exchanges.security import set_account_credentials
from apps.tradeplans.calculations import build_preview
from apps.tradeplans.forms import ManualTradeForm
from django.urls import reverse
from django.utils import timezone
from test_live_market_w07 import _live_account
from test_tradeplans_stage05 import payload

D = Decimal


@pytest.mark.django_db
def test_account_rate_isolated_and_not_overwritten_by_catalog(django_user_model):
    first, market = _live_account(django_user_model.objects.create_user(username="fee-a"))
    other, _ = _live_account(django_user_model.objects.create_user(username="fee-b"))
    store_fee(other, market, maker=D("0.002"), taker=D("0.003"), source="nobitex_api")
    # Updating or nulling shared catalog values cannot change the rate of either account.
    market.taker_fee = None
    market.synced_at = timezone.now()
    market.save(update_fields=("taker_fee", "synced_at"))
    assert require_fee(first, market, for_execution=True).taker_fee == D("0.001")
    assert require_fee(other, market, for_execution=True).taker_fee == D("0.003")
    AccountMarketFee.objects.filter(account=first).update(
        observed_at=timezone.now() - timedelta(minutes=16)
    )
    with pytest.raises(FeeUnavailable) as error:
        require_fee(first, market, for_execution=True)
    assert error.value.code == "fee_stale"
    assert require_fee(other, market, for_execution=True).taker_fee == D("0.003")
    set_account_credentials(
        other, {"api_key": "changed", "api_secret": "new", "auth_method": "api_key"}
    )
    other.save()
    with pytest.raises(FeeUnavailable):
        require_fee(other, market, for_execution=True)


@pytest.mark.django_db
def test_owner_fee_only_preview_never_live(client, django_user_model):
    owner = django_user_model.objects.create_user(username="fee-owner")
    account, market = _live_account(owner)
    AccountMarketFee.objects.filter(account=account).delete()
    stranger = django_user_model.objects.create_user(username="fee-stranger")
    url = reverse("manual-fee")
    data = {
        "account": account.pk,
        "market": market.pk,
        "action": "owner_observed",
        "maker_percent": "0.1",
        "taker_percent": "0.2",
        "confirmed": True,
    }
    client.force_login(stranger)
    assert client.post(url, data, content_type="application/json").status_code == 404
    client.force_login(owner)
    assert (
        client.post(url, {**data, "confirmed": False}, content_type="application/json").status_code
        == 422
    )
    assert (
        client.post(
            url, {**data, "taker_percent": "0"}, content_type="application/json"
        ).status_code
        == 422
    )
    response = client.post(url, data, content_type="application/json")
    assert response.status_code == 200, response.content
    assert response.json()["fee"]["fee_source"] == OWNER_SOURCE
    assert D(response.json()["fee"]["taker_fee"]) == D("0.002")
    assert response.json()["fee"]["fee_verified"] is False
    form = ManualTradeForm(owner, payload(account, market))
    assert form.is_valid(), form.errors
    preview = build_preview(form.cleaned_data)
    assert D(preview["taker_fee"]) == D("0.002")
    assert preview["fee_verified"] is False and preview["fee_source"] == OWNER_SOURCE
    assert D(preview["estimated_entry_fee"]) > 0
    with pytest.raises(FeeUnavailable) as error:
        require_fee(account, market, for_execution=True)
    assert error.value.code == "fee_owner_preview_only"
    assert not LiveSpotOrder.objects.filter(account=account).exists()


@pytest.mark.django_db
def test_provider_evidence_required_and_preserves_previous_rate(django_user_model):
    account, market = _live_account(django_user_model.objects.create_user(username="fee-contract"))
    previous = require_fee(account, market, for_execution=True)
    with pytest.raises(FeeUnavailable) as error:
        refresh_provider_fee(account, market)
    assert error.value.code == "fee_contract_unavailable"
    assert require_fee(account, market, for_execution=True) == previous
    with pytest.raises(FeeUnavailable):
        store_fee(account, market, maker=D("0"), taker=D("0"), source=OWNER_SOURCE)
    assert require_fee(account, market, for_execution=True) == previous


@pytest.mark.django_db
def test_lbank_v3_read_only_rate_identity(django_user_model, monkeypatch):
    from apps.exchanges.adapters import Market
    from apps.exchanges.models import Exchange
    from apps.exchanges.services import _persist_markets

    owner = django_user_model.objects.create_user(username="fee-lbank")
    exchange = Exchange.objects.get(adapter_code="lbank")
    account = UserExchangeAccount(
        owner=owner,
        exchange=exchange,
        label="fixture",
        environment="live",
        status="connected",
        permissions={"can_read": True},
    )
    set_account_credentials(account, {"api_key": "fixture", "api_secret": "fixture"})
    account.save()
    _persist_markets(
        exchange,
        [Market(symbol="BTC/USDT", base_asset="BTC", quote_asset="USDT", market_type="spot")],
        timezone.now(),
    )
    market = exchange.markets.get(symbol="BTC/USDT")
    calls = []

    def fake_fee(self, symbol):
        calls.append(symbol)
        return D("0.001"), D("0.002")

    monkeypatch.setattr("apps.exchanges.lbank_v3.LbankV3Client.fee_rate", fake_fee)
    with pytest.raises(FeeUnavailable):
        refresh_provider_fee(account, market)
    refresh_provider_fee(account, market, confirm_v3=True)
    assert calls == ["BTC/USDT"]
    assert fee_status(account, market)["fee_verified"] is True
    assert require_fee(account, market, for_execution=True).taker_fee == D("0.002")
    assert not LiveSpotOrder.objects.filter(account=account).exists()


@pytest.mark.django_db
def test_worker_rejects_changed_approved_fee(django_user_model, monkeypatch):
    from uuid import uuid4

    from apps.exchanges.live_orders import execute_live_spot_order, queue_live_spot_order
    from django.test import override_settings

    owner = django_user_model.objects.create_user(username="fee-change")
    account, market = _live_account(owner)
    monkeypatch.setattr(
        "apps.exchanges.live_orders.require_approved_live_spot_provider", lambda account: None
    )
    attempts = []
    monkeypatch.setattr(
        "apps.exchanges.live_orders.get_adapter", lambda *args, **kwargs: attempts.append(args)
    )
    with override_settings(LIVE_TRADING_ENABLED=True):
        order, created = queue_live_spot_order(
            owner,
            account,
            {
                "request_key": uuid4(),
                "market": market,
                "side": "buy",
                "amount": D("0.001"),
                "price": D("65000"),
            },
        )
        assert created and order.approved_fee_rate == D("0.001")
        store_fee(account, market, maker=D("0.001"), taker=D("0.002"), source="nobitex_api")
        assert execute_live_spot_order(order.pk)["status"] == "failed"
    order.refresh_from_db()
    assert order.error_code == "safety_gate_closed" and not attempts
