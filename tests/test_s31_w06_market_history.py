from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from apps.accounts.models import AuditLog
from apps.exchanges.models import Asset, Exchange, ExchangeMarket, UserExchangeAccount
from apps.marketdata.chart import merge_live_candle
from apps.marketdata.history import (
    HistoryError,
    fetch_lbank_history,
    fetch_ourbit_history,
    fetch_weex_history,
)
from apps.marketdata.models import HistoricalCandle
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone


class Fixture:
    def __init__(self, code):
        self.code = code
        self.queries = []

    def request(self, method, url, timeout):
        assert method == "GET"
        query = parse_qs(urlsplit(url).query)
        self.queries.append(query)
        if self.code == "lbank":
            assert urlsplit(url).hostname == "api.lbkex.com"
            start = int(query["time"][0])
            return {
                "result": "true",
                "error_code": 0,
                "data": [[start, "10", "12", "9", "11", "1"]],
            }
        start = int(query["startTime"][0])
        end = int(query["endTime"][0])
        step = 300_000
        lo = ((start + step - 1) // step) * step
        return [[t, "10", "12", "9", "11", "1", t + step] for t in range(lo, end + 1, step)][
            : int(query["limit"][0])
        ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("code", "fetch"),
    [
        ("lbank", fetch_lbank_history),
        ("weex", fetch_weex_history),
        ("ourbit", fetch_ourbit_history),
    ],
)
def test_native_sources_store_valid_rows_and_deduplicate(code, fetch):
    end = datetime(2026, 11, 1, tzinfo=UTC)
    start = end - timedelta(minutes=1500)
    fixture = Fixture(code)
    count = fetch("BTC/USDT", start, end, interval="5m", limit=300, transport=fixture)
    assert count > 0
    assert fetch("BTC/USDT", start, end, interval="5m", limit=300, transport=fixture) == count
    qs = HistoricalCandle.objects.filter(provider=code + "_public")
    assert qs.count() == count
    assert qs.first().close_price == Decimal("11")
    assert qs.first().fetched_at is not None
    if code == "weex":
        assert count == 300
        assert all("startTime" in q and "endTime" in q for q in fixture.queries)
    if code == "lbank":
        assert fixture.queries[0]["symbol"] == ["btc_usdt"]
    if code == "ourbit":
        assert fixture.queries[0]["interval"] == ["5m"]


def test_tick_updates_last_bucket_without_erasing_ohlcv_and_starts_next():
    now = datetime(2026, 12, 19, 10, 2, tzinfo=UTC)
    bucket = int(now.timestamp()) // 300 * 300
    old = [{"time": bucket, "open": 10.0, "high": 12.0, "low": 9.0, "close": 11.0, "volume": 3.0}]
    quote = {"price": "13", "observed_at": now.isoformat(), "stale": False}
    rows = merge_live_candle(old, quote, "5m", now)
    assert rows == [
        {
            "time": bucket,
            "open": 10.0,
            "high": 13.0,
            "low": 9.0,
            "close": 13.0,
            "volume": 3.0,
            "live": True,
        }
    ]
    new = now + timedelta(minutes=3)
    quote.update(price="8", observed_at=new.isoformat())
    rows = merge_live_candle(rows, quote, "5m", new)
    assert len(rows) == 2 and rows[1]["time"] == bucket + 300
    assert rows[1]["volume"] is None
    assert merge_live_candle(rows, {**quote, "stale": True}, "5m", new) == rows


@pytest.mark.django_db
@override_settings(MARKETDATA_REMOTE_HISTORY_ENABLED=True)
def test_300_bars_and_cached_provider_isolation_when_remote_fails(client, django_user_model):
    cache.clear()
    owner = django_user_model.objects.create_user(username="w06")
    exchange, _ = Exchange.objects.get_or_create(
        code="weex", defaults={"adapter_code": "weex", "name": "WEEX"}
    )
    btc, _ = Asset.objects.get_or_create(symbol="BTC")
    usdt, _ = Asset.objects.get_or_create(symbol="USDT")
    market = ExchangeMarket.objects.create(
        exchange=exchange, symbol="BTC/USDT", base_asset=btc, quote_asset=usdt, market_type="spot"
    )
    UserExchangeAccount.objects.create(
        owner=owner,
        exchange=exchange,
        label="read",
        status="connected",
        environment="live",
        permissions={"can_read": True},
    )
    end = timezone.now().replace(second=0, microsecond=0)
    rows = []
    for i in range(601):
        moment = end - timedelta(minutes=5 * (i + 1))
        rows.append(
            HistoricalCandle(
                provider="weex_public",
                symbol="BTC/USDT",
                interval="5m",
                open_time=moment,
                close_time=moment + timedelta(minutes=5),
                open_price=10,
                high_price=12,
                low_price=9,
                close_price=11,
                volume=1,
            )
        )
    HistoricalCandle.objects.bulk_create(rows)
    HistoricalCandle.objects.create(
        provider="binance_public",
        symbol="BTC/USDT",
        interval="5m",
        open_time=end,
        close_time=end + timedelta(minutes=5),
        open_price=99,
        high_price=99,
        low_price=99,
        close_price=99,
        volume=1,
    )
    client.force_login(owner)
    url = reverse("api-market-chart")
    with (
        patch(
            "apps.marketdata.chart.fetch_weex_history", side_effect=HistoryError("http_429")
        ) as fetch,
        patch("apps.marketdata.chart.get_quote", return_value=None),
        patch("apps.marketdata.chart.refresh_quote"),
    ):
        result = client.get(url, {"market": market.pk}).json()
        assert len(result["candles"]) == 300
        assert {row["close"] for row in result["candles"]} == {11.0}
        assert result["history"]["error"] == "http_429"
        client.get(url, {"market": market.pk})
        assert fetch.call_count == 1
        older = client.get(url, {"market": market.pk, "before": result["next_before"]}).json()
        assert len(older["candles"]) == 300
        assert older["candles"][-1]["time"] < result["candles"][0]["time"]
    assert AuditLog.objects.filter(owner=owner, event_type="marketdata.history_failed").exists()


@pytest.mark.django_db
def test_lbank_bad_ohlc_row_does_not_discard_valid_candles():
    end = datetime(2026, 11, 1, tzinfo=UTC)
    start = end - timedelta(minutes=15)
    t = int(start.timestamp())
    transport = Fixture("lbank")
    with patch.object(
        transport,
        "request",
        return_value={
            "result": "true",
            "error_code": 0,
            "data": [[t, "10", "12", "9", "11", "1"], [t + 300, "15", "12", "9", "11", "1"]],
        },
    ):
        count = fetch_lbank_history("BTC/USDT", start, end, interval="5m", transport=transport)
    assert count == 1 and count.invalid_rows == 1
    assert HistoricalCandle.objects.filter(provider="lbank_public").count() == 1
