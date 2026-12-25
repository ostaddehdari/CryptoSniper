"""Authenticated quote refresh regression tests; provider reads are fixture-only."""

from datetime import timedelta
from decimal import Decimal

import pytest
from apps.exchanges.adapters import Balance
from apps.exchanges.models import BalanceSnapshot, LiveSpotOrder
from apps.exchanges.preview_balance import refresh_account_quote_balances
from apps.exchanges.tasks import refresh_connected_quotes
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from test_live_market_w07 import _live_account
from test_tradeplans_stage05 import payload

D = Decimal


def stale_quote(account, market):
    BalanceSnapshot.objects.filter(exchange_account=account, asset=market.quote_asset).update(
        captured_at=timezone.now() - timedelta(minutes=16)
    )
    cache.delete(f"preview-balance:{account.pk}:{market.quote_asset_id}")


@pytest.mark.django_db
def test_stale_quote_refresh_and_idempotent_replay(client, django_user_model, monkeypatch):
    user = django_user_model.objects.create_user(username="preview-refresh")
    account, market = _live_account(user)
    stale_quote(account, market)
    calls = []

    def read(self):
        calls.append(True)
        return [Balance("USDT", D("500"), D("1"))]

    monkeypatch.setattr("apps.exchanges.nobitex.NobitexAdapter.fetch_balance", read)
    client.force_login(user)
    data = payload(account, market)
    url = reverse("api-manual-create")
    response = client.post(url, data, content_type="application/json")
    assert response.status_code == 201, response.content
    assert response.json()["plan"]["snapshot"]["quote_free_balance"] == "500"
    assert calls == [True]
    assert client.post(url, data, content_type="application/json").status_code == 200
    assert calls == [True]
    assert not LiveSpotOrder.objects.filter(account=account).exists()


@pytest.mark.django_db
def test_unreported_quote_stays_stale(client, django_user_model, monkeypatch):
    user = django_user_model.objects.create_user(username="preview-absent")
    account, market = _live_account(user)
    stale_quote(account, market)
    monkeypatch.setattr(
        "apps.exchanges.nobitex.NobitexAdapter.fetch_balance",
        lambda self: [Balance("BTC", D("1"), D("0"))],
    )
    client.force_login(user)
    response = client.post(
        reverse("api-manual-create"), payload(account, market), content_type="application/json"
    )
    assert response.status_code == 422, response.content
    assert response.json()["code"] == "balance_quote_unreported"
    row = BalanceSnapshot.objects.get(exchange_account=account, asset=market.quote_asset)
    assert row.captured_at < timezone.now() - timedelta(minutes=15)
    assert not LiveSpotOrder.objects.filter(account=account).exists()


@pytest.mark.django_db
def test_idle_readable_quote_background_refresh(django_user_model, monkeypatch):
    user = django_user_model.objects.create_user(username="idle-quote-refresh")
    account, market = _live_account(user)
    account.status = "restricted"
    account.trading_enabled = False
    account.save()
    stale_quote(account, market)
    monkeypatch.setattr(
        "apps.exchanges.nobitex.NobitexAdapter.fetch_balance",
        lambda self: [Balance("USDT", D("25.5"), D("1")), Balance("BTC", D("2"), D("0"))],
    )
    assert refresh_account_quote_balances(account.pk) == "refreshed"
    row = BalanceSnapshot.objects.filter(
        exchange_account=account, asset=market.quote_asset
    ).latest("captured_at")
    assert row.free_balance == D("25.5")
    assert row.captured_at > timezone.now() - timedelta(minutes=1)
    account.refresh_from_db()
    assert account.status == "restricted" and not account.trading_enabled
    assert not LiveSpotOrder.objects.filter(account=account).exists()
    queued = []
    cache.delete("exchanges:quote-refresh:cursor")
    monkeypatch.setattr(
        "apps.exchanges.tasks.refresh_connected_quote_account.apply_async",
        lambda **kwargs: queued.append(kwargs["args"][0]),
    )
    assert refresh_connected_quotes()["scheduled"] == 1
    assert queued == [account.pk]


@pytest.mark.django_db
def test_owner_force_refresh_and_exact_insufficient_cash(client, django_user_model, monkeypatch):
    user = django_user_model.objects.create_user(username="owner-quote-refresh")
    other = django_user_model.objects.create_user(username="other-quote-refresh")
    account, market = _live_account(user)
    stale_quote(account, market)
    calls = []

    def read(self):
        calls.append(True)
        return [Balance("USDT", D("1.25"), D("0"))]

    monkeypatch.setattr("apps.exchanges.nobitex.NobitexAdapter.fetch_balance", read)
    request = {"account": account.pk, "market": market.pk, "force": True}
    url = reverse("manual-balance")
    client.force_login(other)
    assert client.post(url, request, content_type="application/json").status_code == 404
    assert not calls
    client.force_login(user)
    result = client.post(url, request, content_type="application/json")
    assert result.status_code == 200, result.content
    assert D(result.json()["balance"]["free"]) == D("1.25")
    response = client.post(
        reverse("api-manual-create"), payload(account, market), content_type="application/json"
    )
    assert response.status_code == 422
    assert response.json()["code"] == "balance_insufficient"
    assert "1.25" in response.json()["error"] and "USDT" in response.json()["error"]
    assert calls == [True]
    assert not LiveSpotOrder.objects.filter(account=account).exists()
