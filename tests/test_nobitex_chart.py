"""Nobitex's own pair candles drive its chart and retain provider provenance."""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from apps.exchanges.models import Asset, Exchange, ExchangeMarket, UserExchangeAccount
from apps.marketdata.history import fetch_nobitex_history
from apps.marketdata.models import HistoricalCandle
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone


class NobitexTransport:
    def __init__(self, payload):
        self.payload = payload
        self.url = None

    def request(self, method, url, timeout=15):
        assert method == "GET" and timeout == 15
        self.url = url
        return self.payload


@pytest.mark.django_db
def test_nobitex_history_validates_ohlc_and_pair_source():
    now = timezone.now().replace(microsecond=0)
    moment = int((now - timedelta(minutes=5)).timestamp())
    transport = NobitexTransport(
        {
            "s": "ok",
            "t": [moment],
            "o": [65000],
            "h": [65500],
            "l": [64800],
            "c": [65100],
            "v": ["1.5"],
        }
    )
    assert (
        fetch_nobitex_history(
            "BTC/USDT",
            now - timedelta(hours=1),
            now,
            interval="5m",
            limit=30,
            transport=transport,
        )
        == 1
    )
    query = parse_qs(urlsplit(transport.url).query)
    assert query["symbol"] == ["BTCUSDT"]
    assert query["resolution"] == ["5"]
    candle = HistoricalCandle.objects.get(provider="nobitex_public", symbol="BTC/USDT")
    assert str(candle.close_price) == "65100.0000000000000000"
    transport.payload["h"] = [64000]
    with pytest.raises(ValidationError, match="محدوده قیمت"):
        fetch_nobitex_history(
            "BTC/USDT", now - timedelta(hours=1), now, interval="5m", transport=transport
        )


@pytest.mark.django_db
@override_settings(MARKETDATA_REMOTE_HISTORY_ENABLED=True)
def test_nobitex_chart_never_substitutes_binance_history(client, django_user_model, monkeypatch):
    owner = django_user_model.objects.create_user(username="nobitex-chart-owner")
    exchange, _ = Exchange.objects.get_or_create(
        code="nobitex", defaults={"name": "Nobitex", "adapter_code": "nobitex"}
    )
    btc, _ = Asset.objects.get_or_create(symbol="BTC")
    usdt, _ = Asset.objects.get_or_create(symbol="USDT")
    market = ExchangeMarket.objects.create(
        exchange=exchange,
        symbol="BTC/USDT",
        base_asset=btc,
        quote_asset=usdt,
        market_type="spot",
    )
    UserExchangeAccount.objects.create(
        owner=owner,
        exchange=exchange,
        label="readable",
        environment="live",
        status="connected",
        permissions={"can_read": True},
    )
    now = timezone.now()
    for provider, close in (("nobitex_public", "65100"), ("binance_public", "99999")):
        HistoricalCandle.objects.create(
            provider=provider,
            symbol="BTC/USDT",
            interval="5m",
            open_time=now - timedelta(minutes=5),
            close_time=now,
            open_price="65000",
            high_price="100000",
            low_price="64000",
            close_price=close,
            volume="1",
        )
    called = []
    monkeypatch.setattr(
        "apps.marketdata.chart.fetch_nobitex_history", lambda *args, **kw: called.append("nobitex")
    )
    monkeypatch.setattr(
        "apps.marketdata.chart.fetch_binance_history", lambda *args, **kw: called.append("binance")
    )
    monkeypatch.setattr("apps.marketdata.chart.get_quote", lambda market: None)
    monkeypatch.setattr("apps.marketdata.chart.refresh_quote", lambda market: None)
    client.force_login(owner)
    payload = client.get(reverse("api-market-chart") + f"?market={market.pk}&bars=30").json()
    assert payload["candle_provider"] == "nobitex_public"
    assert [point["close"] for point in payload["candles"]] == [65100.0]
    assert called == ["nobitex"]
