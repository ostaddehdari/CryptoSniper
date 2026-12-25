"""Regression coverage for zero wallets, explicit quote cost and paid fee evidence."""

from datetime import timedelta
from decimal import Decimal

import pytest
from apps.exchanges.account_activity import historical_rates, read_bitunix_activity
from apps.exchanges.adapters import InvalidProviderResponse, Market
from apps.exchanges.bitunix import BitunixAdapter
from apps.exchanges.fees import FeeUnavailable, require_fee
from apps.exchanges.models import AccountMarketFee, BalanceSnapshot, Exchange, LiveSpotOrder
from apps.exchanges.nobitex import NobitexAdapter
from apps.exchanges.preview_balance import refresh_account_quote_balances
from apps.exchanges.security import set_account_credentials
from apps.exchanges.services import _persist_markets
from apps.tradeplans.calculations import build_preview
from apps.tradeplans.forms import ManualTradeForm
from django.urls import reverse
from django.utils import timezone
from test_live_market_w07 import _live_account
from test_tradeplans_stage05 import payload

D = Decimal


def test_explicit_zero_balances_and_missing_fields(monkeypatch):
    nobitex = NobitexAdapter()
    wallet = {"currency": "usdt", "balance": "0", "activeBalance": "0", "blockedBalance": "0"}
    monkeypatch.setattr(nobitex, "_request", lambda *a, **k: {"status": "ok", "wallets": [wallet]})
    assert nobitex.fetch_balance()[0].free == 0
    wallet.pop("balance")
    with pytest.raises(InvalidProviderResponse):
        nobitex.fetch_balance()
    bitunix = BitunixAdapter()
    row = {"coin": "USDT", "balance": "0", "balanceLocked": "2"}
    monkeypatch.setattr(bitunix, "_request", lambda *a, **k: [row])
    assert bitunix.fetch_balance()[0].free == 0
    assert bitunix.fetch_balance()[0].total == 2
    row["balanceLocked"] = "0"
    assert bitunix.fetch_balance()[0].total == 0
    row.pop("balance")
    with pytest.raises(InvalidProviderResponse):
        bitunix.fetch_balance()


@pytest.mark.django_db
def test_reported_zero_replaces_previous_positive(django_user_model, monkeypatch):
    account, market = _live_account(django_user_model.objects.create_user(username="zero-wallet"))
    monkeypatch.setattr(
        NobitexAdapter,
        "_request",
        lambda *a, **k: {
            "wallets": [
                {
                    "currency": "usdt",
                    "balance": "0",
                    "activeBalance": "0",
                    "blockedBalance": "0",
                }
            ]
        },
    )
    assert refresh_account_quote_balances(account.pk) == "refreshed"
    last = BalanceSnapshot.objects.filter(
        exchange_account=account, asset=market.quote_asset
    ).latest("captured_at")
    assert last.free_balance == 0
    assert last.total_balance == 0


def _bitunix_account(owner):
    account, _ = _live_account(owner)
    AccountMarketFee.objects.filter(account=account).delete()
    account.exchange = Exchange.objects.get(adapter_code="bitunix")
    account.label = "bitunix-fixture"
    set_account_credentials(account, {"api_key": "fixture-key", "api_secret": "fixture-secret"})
    account.save()
    _persist_markets(
        account.exchange,
        [
            Market(
                "BTC/USDT",
                "BTC",
                "USDT",
                "spot",
                amount_step=D("0.0001"),
                price_step=D("0.01"),
                min_notional=D("1"),
            ),
        ],
        timezone.now(),
    )
    return account, account.exchange.markets.get(symbol="BTC/USDT", market_type="spot")


def _history_fixture(monkeypatch):
    stamp = (timezone.now() - timedelta(minutes=1)).isoformat()
    calls = []
    deal = {
        "id": "fill1",
        "volume": "0.1",
        "price": "100",
        "fee": "0.0001",
        "feeCoin": "BTC",
        "role": "2",
        "ctime": stamp,
    }
    row = {
        "orderId": "o1",
        "symbol": "BTCUSDT",
        "type": "2",
        "side": "2",
        "dealVolume": "0.1",
        "fee": "0.0001",
        "feeCoin": "BTC",
        "ctime": stamp,
    }

    def request(self, method, path, params=None, signed=False):
        assert method == "POST" and signed
        calls.append(path)
        if path.endswith("/history/page"):
            return {"data": [row]}
        assert path.endswith("/deal/list") and params["orderId"] == "o1"
        return [deal]

    monkeypatch.setattr(BitunixAdapter, "_request", request)
    return calls, deal


@pytest.mark.django_db
def test_bitunix_historical_taker_preview_never_execution(client, django_user_model, monkeypatch):
    user = django_user_model.objects.create_user(username="history-owner")
    other = django_user_model.objects.create_user(username="history-stranger")
    account, market = _bitunix_account(user)
    calls, deal = _history_fixture(monkeypatch)
    client.force_login(other)
    url = reverse("manual-fee")
    data = {"account": account.pk, "market": market.pk, "action": "refresh"}
    assert client.post(url, data, content_type="application/json").status_code == 404
    assert not calls
    client.force_login(user)
    response = client.post(url, data, content_type="application/json")
    assert response.status_code == 200, response.content
    assert not response.json()["fee"]["fee_verified"]
    assert require_fee(account, market).taker_fee == D("0.001")
    assert require_fee(account, market).maker_fee is None
    with pytest.raises(FeeUnavailable):
        require_fee(account, market, for_execution=True)
    assert not AccountMarketFee.objects.filter(account=account).exists()
    assert len(calls) == 2 and not LiveSpotOrder.objects.filter(account=account).exists()
    assert historical_rates(account, market, timezone.now() + timedelta(minutes=16)) is None
    deal["volume"] = "0.2"
    with pytest.raises(InvalidProviderResponse):
        read_bitunix_activity(account, market)
    set_account_credentials(account, {"api_key": "new-key", "api_secret": "new-secret"})
    account.save()
    assert historical_rates(account, market) is None


@pytest.mark.django_db
def test_owner_profile_summary_excludes_private_fields(client, django_user_model, monkeypatch):
    account, _ = _live_account(django_user_model.objects.create_user(username="profile-owner"))
    monkeypatch.setattr(
        NobitexAdapter,
        "_request",
        lambda *a, **k: {
            "status": "ok",
            "profile": {"email": "private@example.invalid"},
            "tradeStats": {"monthTradesCount": 7, "monthTradesTotal": "1000"},
        },
    )
    client.force_login(account.owner)
    response = client.post(reverse("exchange-account-activity", args=[account.pk]))
    assert response.status_code == 200
    assert b"private@example.invalid" not in response.content
    assert b"1000" in response.content


@pytest.mark.django_db
def test_nobitex_market_preview_marks_output_fee(django_user_model, monkeypatch):
    account, market = _live_account(django_user_model.objects.create_user(username="quote-cost"))
    monkeypatch.setattr(
        "apps.marketdata.feeds.get_quote",
        lambda market: {"price": "65000", "stale": False, "age_seconds": 1},
    )
    form = ManualTradeForm(account.owner, payload(account, market, entry_mode="market"))
    assert form.is_valid(), form.errors
    snapshot = build_preview(form.cleaned_data)
    assert snapshot["estimated_entry_fee_asset"] == "BTC"
    assert D(snapshot["estimated_received_base"]) < D(snapshot["quantity"])
    assert D(snapshot["estimated_collateral_and_entry_fee"]) == D(snapshot["notional"]) * D("1.01")
    assert D(snapshot["conservative_execution_reserve"]) > D(
        snapshot["estimated_collateral_and_entry_fee"]
    )
