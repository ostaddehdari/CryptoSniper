"""Authenticated quote refresh regression tests; provider reads are fixture-only."""

from datetime import timedelta
from decimal import Decimal

import pytest
from apps.exchanges.adapters import Balance
from apps.exchanges.models import BalanceSnapshot, LiveSpotOrder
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
