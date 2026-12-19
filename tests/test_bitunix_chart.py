"""The trade chart must use the exchange's own public candles when available."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from apps.exchanges.models import Asset, Exchange, ExchangeMarket, UserExchangeAccount
from apps.marketdata.history import fetch_bitunix_history
from apps.marketdata.models import HistoricalCandle
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone


class BitunixCandleTransport:
    def __init__(self, rows):
        self.rows = rows
        self.url = None

    def request(self, method, url, timeout=15):
        assert method == "GET" and timeout == 15
        self.url = url
        return {"code": 0, "success": True, "data": self.rows}


@pytest.mark.django_db
def test_bitunix_history_keeps_pair_provenance_and_rejects_wrong_symbol():
    now = timezone.now().replace(microsecond=0)
    row = {
        "symbol": "BTCUSDT",
        "ts": (now - timedelta(minutes=5)).isoformat(),
        "open": "65000",
        "high": "65500",
        "low": "64800",
        "close": "65100",
    }
    transport = BitunixCandleTransport([row])
    assert (
        fetch_bitunix_history(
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
    assert query["interval"] == ["5"]
    candle = HistoricalCandle.objects.get(provider="bitunix_public", symbol="BTC/USDT")
    assert candle.close_price == Decimal("65100")
    transport.rows = [{**row, "symbol": "ETHUSDT"}]
    with pytest.raises(ValidationError, match="نماد کندل"):
        fetch_bitunix_history(
            "BTC/USDT", now - timedelta(hours=1), now, interval="5m", transport=transport
        )


@pytest.mark.django_db
def test_bitunix_discards_bad_ohlc_without_losing_valid_history():
    now = timezone.now().replace(microsecond=0)
    valid = {
        "symbol": "BTCUSDT",
        "ts": (now - timedelta(minutes=5)).isoformat(),
        "open": "10",
        "high": "12",
        "low": "9",
        "close": "11",
        "volume": "3",
    }
    invalid = {**valid, "ts": now.isoformat(), "open": "13"}
    transport = BitunixCandleTransport([valid, invalid])
    count = fetch_bitunix_history(
        "BTC/USDT", now - timedelta(hours=1), now, interval="5m", transport=transport
    )
    assert count == 1 and count.invalid_rows == 1
    assert HistoricalCandle.objects.filter(provider="bitunix_public").count() == 1
    transport.rows = [invalid]
    with pytest.raises(ValidationError) as exc:
        fetch_bitunix_history(
            "BTC/USDT", now - timedelta(hours=1), now, interval="5m", transport=transport
        )
    assert exc.value.history_code == "invalid_ohlc"


@pytest.mark.django_db
@override_settings(MARKETDATA_REMOTE_HISTORY_ENABLED=True)
def test_bitunix_trade_chart_does_not_substitute_binance_history(client, django_user_model):
    owner = django_user_model.objects.create_user(username="bitunix-chart-owner")
    exchange, _ = Exchange.objects.get_or_create(
        code="bitunix", defaults={"name": "Bitunix", "adapter_code": "bitunix"}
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
        status="connected",
        environment="live",
        permissions={"can_read": True},
    )
    now = timezone.now()
    for provider, close in (("bitunix_public", "65100"), ("binance_public", "99999")):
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
    client.force_login(owner)
    with (
        patch("apps.marketdata.chart.fetch_bitunix_history", return_value=0) as native,
        patch("apps.marketdata.chart.fetch_binance_history") as reference,
        patch("apps.marketdata.chart.get_quote", return_value=None),
        patch("apps.marketdata.chart.refresh_quote", return_value={"status": "unavailable"}),
    ):
        response = client.get(reverse("api-market-chart") + f"?market={market.pk}&bars=30")
    assert response.status_code == 200
    payload = response.json()
    assert payload["candle_provider"] == "bitunix_public"
    assert [point["close"] for point in payload["candles"]] == [65100.0]
    native.assert_called_once()
    reference.assert_not_called()
