"""Header quotes use independent provider data, cache and explicit local timestamps."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from apps.exchanges.adapters import Ticker
from apps.marketdata.header_markets import (
    _fetch_pair,
    _publish,
    header_snapshot,
    refresh_header_markets,
)
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone


def test_header_provider_quotes_and_rial_conversion_do_not_mix():
    cache.clear()
    now = timezone.now()
    for index, code in enumerate(("nobitex", "bitunix", "lbank")):
        for pair in ("BTC/USDT", "ETH/USDT"):
            _publish(code, pair, Decimal(100 + index), now, "provider")
    with patch("apps.marketdata.header_markets.get_adapter") as adapter:
        adapter.return_value.fetch_ticker.return_value = Ticker(
            "USDT/IRT", Decimal("910000"), now, True
        )
        _fetch_pair("nobitex", "USDT/IRT")
        adapter.assert_called_once_with("nobitex", credentials={}, environment="paper")
    payload = header_snapshot(now)
    assert payload["usdt_toman"] == "91000"
    assert payload["markets"]["nobitex"]["BTC/USDT"]["price"] == "100"
    assert payload["markets"]["bitunix"]["BTC/USDT"]["price"] == "101"
    assert payload["markets"]["lbank"]["ETH/USDT"]["price"] == "102"
    assert not payload["stale"] and not payload["unavailable"]
    assert payload["toman"]["timestamp_source"] == "provider"
    assert header_snapshot(now + timedelta(seconds=26))["stale"]
    assert header_snapshot(now + timedelta(seconds=301))["unavailable"]


def test_header_changes_sign_and_never_replaces_newer_quote():
    cache.clear()
    now = timezone.now()
    _publish("bitunix", "BTC/USDT", "100", now - timedelta(seconds=2), "local_observation")
    _publish("bitunix", "BTC/USDT", "90", now, "local_observation")
    _publish("bitunix", "BTC/USDT", "200", now - timedelta(seconds=1), "provider")
    quote = header_snapshot(now)["markets"]["bitunix"]["BTC/USDT"]
    assert quote["price"] == "90" and Decimal(quote["change_percent"]) == -10
    assert quote["timestamp_source"] == "local_observation"
    assert header_snapshot(now)["markets"]["nobitex"]["BTC/USDT"]["price"] is None
    with pytest.raises(ValueError, match="stale"):
        _publish("nobitex", "BTC/USDT", "1", now - timedelta(minutes=15), "provider")


def test_lbank_v3_public_header_uses_only_exact_requested_pairs(monkeypatch):
    cache.clear()
    now = timezone.now()
    stamp = str(int(now.timestamp() * 1000))

    def get_adapter(code, **kwargs):
        return SimpleNamespace(
            fetch_ticker=lambda symbol: Ticker(symbol, Decimal("100"), now, code == "nobitex")
        )

    monkeypatch.setattr("apps.marketdata.header_markets.get_adapter", get_adapter)
    with patch("apps.marketdata.header_markets.JsonHttpTransport") as transport:
        transport.return_value.request.return_value = {
            "code": 200,
            "data": {
                "list": [
                    {"symbol": "BTCUSDT", "ts": stamp, "lastPrice": "101"},
                    {"symbol": "ETHUSDT", "ts": stamp, "lastPrice": "102"},
                ]
            },
        }
        assert refresh_header_markets() == 6
        request = transport.return_value.request.call_args
        assert request.args[:2] == ("POST", "https://openapi.lbank.com/api/v3/market/tickers")
        assert "api-key" not in str(request.kwargs["headers"]).lower()
    snap = header_snapshot()
    assert snap["markets"]["lbank"]["BTC/USDT"]["price"] == "101"
    assert snap["markets"]["bitunix"]["ETH/USDT"]["timestamp_source"] == "local_observation"


@pytest.mark.django_db
def test_header_view_reads_cache_only(client, django_user_model):
    cache.clear()
    user = django_user_model.objects.create_user(username="s32-header")
    client.force_login(user)
    with patch("apps.marketdata.views._header_ticker_value") as legacy:
        payload = client.get(reverse("api-header-ticker") + "?layout=exchanges").json()
        assert set(payload["markets"]) == {"nobitex", "bitunix", "lbank"}
        assert payload["unavailable"] and payload["display_only"]
        legacy.assert_not_called()


def test_lbank_incomplete_v3_falls_back_per_pair(monkeypatch):
    cache.clear()
    now = timezone.now()
    stamp = str(int(now.timestamp() * 1000))
    seen = []

    def get_adapter(code, **kwargs):
        def ticker(symbol):
            seen.append((code, symbol))
            return Ticker(symbol, Decimal("105"), now, False)

        return SimpleNamespace(fetch_ticker=ticker)

    monkeypatch.setattr("apps.marketdata.header_markets.get_adapter", get_adapter)
    with patch("apps.marketdata.header_markets.JsonHttpTransport") as transport:
        transport.return_value.request.return_value = {
            "code": 200,
            "data": {"list": [{"symbol": "BTCUSDT", "ts": stamp, "lastPrice": "101"}]},
        }
        assert refresh_header_markets() == 6
    snap = header_snapshot()
    assert snap["markets"]["lbank"]["BTC/USDT"]["price"] == "101"
    assert snap["markets"]["lbank"]["ETH/USDT"]["price"] == "105"
    assert ("lbank", "BTC/USDT") not in seen
    assert ("lbank", "ETH/USDT") in seen
    assert not snap["stale"]
