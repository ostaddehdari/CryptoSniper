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
def test_provider_evidence_required_and_preserves_previous_rate(django_user_model, monkeypatch):
    from apps.exchanges.adapters import InvalidProviderResponse

    def unmatched(*args, **kwargs):
        raise InvalidProviderResponse("nobitex_fee_contract_unmatched")

    monkeypatch.setattr("apps.exchanges.nobitex.NobitexAdapter.fetch_account_fee", unmatched)
    account, market = _live_account(django_user_model.objects.create_user(username="fee-contract"))
    previous = require_fee(account, market, for_execution=True)
    with pytest.raises(FeeUnavailable) as error:
        refresh_provider_fee(account, market)
    assert error.value.code == "fee_contract_unmatched"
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


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        ("USDT", (D("0.00095"), D("0.0012"))),
        ("IRT", (D("0.0017"), D("0.002"))),
        ("RLS", (D("0.0017"), D("0.002"))),
    ],
)
def test_nobitex_actual_profile_units_and_quote(quote, expected):
    from apps.exchanges.nobitex import profile_spot_fee

    data = {
        "status": "ok",
        "profile": {
            "options": {
                "isManualFee": False,
                "makerFee": "0.17",
                "fee": "0.20",
                "makerFeeUsdt": "0.095",
                "feeUsdt": "0.12",
            }
        },
    }
    assert profile_spot_fee(data, quote) == expected


@pytest.mark.parametrize(
    ("change", "quote"),
    [
        ({"isManualFee": True}, "USDT"),
        ({"feeUsdt": "0.0012"}, "USDT"),
        ({"feeUsdt": "0"}, "USDT"),
        ({"makerFee": None}, "USDT"),
        ({"feeUsdt": "0.095", "makerFeeUsdt": "0.12"}, "USDT"),
        ({"feeUsdt": "NaN"}, "USDT"),
        ({}, "BTC"),
        ({"fee": "0.19"}, "USDT"),
    ],
)
def test_nobitex_profile_contract_rejects_ambiguous_or_unmatched(change, quote):
    from apps.exchanges.adapters import InvalidProviderResponse
    from apps.exchanges.nobitex import profile_spot_fee

    options = {
        "isManualFee": False,
        "makerFee": "0.17",
        "fee": "0.20",
        "makerFeeUsdt": "0.095",
        "feeUsdt": "0.12",
    }
    with pytest.raises(InvalidProviderResponse):
        profile_spot_fee({"status": "ok", "profile": {"options": {**options, **change}}}, quote)


@pytest.mark.django_db
def test_nobitex_signed_profile_refresh_persists_selected_market(
    client, django_user_model, monkeypatch
):
    from apps.exchanges.nobitex import NobitexAdapter

    owner = django_user_model.objects.create_user(username="fee-profile")
    account, market = _live_account(owner)
    AccountMarketFee.objects.filter(account=account).delete()
    calls = []

    def read(self, method, path, params=None, signed=False):
        calls.append((method, path, signed))
        return {
            "status": "ok",
            "profile": {
                "options": {
                    "isManualFee": False,
                    "makerFee": "0.25",
                    "fee": "0.25",
                    "makerFeeUsdt": "0.10",
                    "feeUsdt": "0.13",
                }
            },
        }

    monkeypatch.setattr(NobitexAdapter, "_request", read)
    client.force_login(owner)
    response = client.post(
        reverse("manual-fee"),
        {"account": account.pk, "market": market.pk, "action": "refresh"},
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    assert calls == [("GET", "/users/profile", True)]
    assert response.json()["fee"]["fee_verified"] is True
    assert require_fee(account, market, for_execution=True).taker_fee == D("0.0013")
    assert ManualTradeForm(owner, payload(account, market)).is_valid()
    assert not LiveSpotOrder.objects.filter(account=account).exists()


@pytest.mark.django_db
def test_nobitex_quote_family_reuses_actual_rate_without_extending_freshness(django_user_model):
    from apps.exchanges.adapters import Market
    from apps.exchanges.services import _persist_markets

    account, first = _live_account(django_user_model.objects.create_user(username="fee-family"))
    _persist_markets(
        account.exchange,
        [
            Market(symbol="ETH/USDT", base_asset="ETH", quote_asset="USDT", market_type="spot"),
            Market(symbol="BTC/IRT", base_asset="BTC", quote_asset="IRT", market_type="spot"),
        ],
        timezone.now(),
    )
    sibling = account.exchange.markets.get(symbol="ETH/USDT")
    fiat = account.exchange.markets.get(symbol="BTC/IRT")
    original = require_fee(account, first, for_execution=True)
    assert require_fee(account, sibling, for_execution=True) == original
    with pytest.raises(FeeUnavailable):
        require_fee(account, fiat, for_execution=True)
    second, _ = _live_account(django_user_model.objects.create_user(username="fee-family-other"))
    store_fee(second, first, maker=D("0.002"), taker=D("0.003"), source="nobitex_api")
    assert require_fee(second, sibling, for_execution=True).taker_fee == D("0.003")
    AccountMarketFee.objects.filter(account=account).update(
        observed_at=timezone.now() - timedelta(minutes=16)
    )
    with pytest.raises(FeeUnavailable):
        require_fee(account, sibling, for_execution=True)


@pytest.mark.django_db
def test_api_draft_refreshes_missing_nobitex_rate_and_keeps_idempotency(
    client, django_user_model, monkeypatch
):
    from django.core.cache import cache

    from apps.exchanges.fees import refresh_cache_key

    owner = django_user_model.objects.create_user(username="fee-draft-refresh")
    account, market = _live_account(owner)
    AccountMarketFee.objects.filter(account=account).delete()
    cache.delete(refresh_cache_key(account, market))
    calls = []

    def read(self, quote):
        calls.append(quote)
        return D("0.001"), D("0.0013")

    monkeypatch.setattr("apps.exchanges.nobitex.NobitexAdapter.fetch_account_fee", read)
    client.force_login(owner)
    body = payload(account, market)
    response = client.post(reverse("api-manual-create"), body, content_type="application/json")
    assert response.status_code == 201, response.content
    assert calls == ["USDT"]
    assert require_fee(account, market, for_execution=True).taker_fee == D("0.0013")
    AccountMarketFee.objects.filter(account=account).delete()
    replay = client.post(reverse("api-manual-create"), body, content_type="application/json")
    assert replay.status_code == 200 and calls == ["USDT"]
    assert replay.json()["plan"]["id"] == response.json()["plan"]["id"]
    assert not LiveSpotOrder.objects.filter(account=account).exists()


@pytest.mark.django_db
def test_explicit_lbank_v3_connection_auto_authorizes_read_only_fee(django_user_model, monkeypatch):
    from apps.exchanges.adapters import Market
    from apps.exchanges.forms import ExchangeConnectionForm
    from apps.exchanges.models import Exchange
    from apps.exchanges.security import get_account_credentials
    from apps.exchanges.services import _persist_markets

    owner = django_user_model.objects.create_user(username="fee-lbank-v3-form")
    exchange = Exchange.objects.get(adapter_code="lbank")
    form = ExchangeConnectionForm(
        owner,
        {
            "exchange": exchange.pk,
            "api_key": "fixture",
            "api_secret": "fixture",
            "lbank_api_version": "v3",
        },
    )
    assert form.is_valid(), form.errors
    account = form.save()
    assert get_account_credentials(account)["api_version"] == "v3"
    account.status = "connected"
    account.permissions = {"can_read": True, "notes": ["lbank_v3_read_only"]}
    account.save()
    _persist_markets(
        exchange,
        [Market(symbol="BTC/USDT", base_asset="BTC", quote_asset="USDT", market_type="spot")],
        timezone.now(),
    )
    market = exchange.markets.get(symbol="BTC/USDT")
    assert fee_status(account, market)["refresh_authorized"]
    monkeypatch.setattr(
        "apps.exchanges.lbank_v3.LbankV3Client.fee_rate",
        lambda self, symbol: (D("0.001"), D("0.002")),
    )
    refresh_provider_fee(account, market)
    assert require_fee(account, market, for_execution=True).taker_fee == D("0.002")
    assert not account.trading_enabled
    assert not LiveSpotOrder.objects.filter(account=account).exists()
