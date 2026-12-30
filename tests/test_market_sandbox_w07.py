import uuid
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest
from apps.exchanges.adapters import Market, PermissionReport, UnsupportedOperationError, get_adapter
from apps.exchanges.market_wire import MarketIntent, market_wire, sandbox_market_intent
from apps.exchanges.models import Exchange, ExchangeMarket, SandboxMarketProbe, UserExchangeAccount
from apps.exchanges.sandbox_market import submit_sandbox_probe
from apps.exchanges.services import _persist_sync
from django.core.exceptions import ValidationError
from django.test import override_settings
from test_s29_contracts import FixtureTransport, fixture_for


def intent(side="buy", unit="quote", amount="20"):
    return MarketIntent("BTC/USDT", side, Decimal(amount), unit, "cs-fixture", Decimal("65000"))


@pytest.mark.parametrize("provider", ["bitunix", "lbank", "weex", "ourbit"])
def test_unsupported_sandbox_never_touches_production(provider):
    adapter = get_adapter(provider, environment="sandbox")
    transport = FixtureTransport({})
    adapter.transport = transport
    with pytest.raises(UnsupportedOperationError):
        adapter.fetch_ticker("BTC/USDT")
    assert transport.calls == []


@pytest.mark.parametrize("provider", ["binance", "nobitex"])
def test_sandbox_probe_never_submits_on_live_or_paper(provider):
    for env in ("live", "paper"):
        adapter = get_adapter(provider, environment=env)
        adapter.transport = FixtureTransport({})
        with pytest.raises(UnsupportedOperationError):
            adapter.submit_sandbox_market(intent())
        assert adapter.transport.calls == []


@pytest.mark.parametrize("provider", ["binance", "ourbit", "weex"])
def test_quote_buy_base_sell_encoding(provider):
    buy = market_wire(provider, intent())
    sell = market_wire(provider, intent("sell", "base", "0.0001"))
    assert buy["quoteOrderQty"] == "20" and "quantity" not in buy
    assert sell["quantity"] == "0.0001" and "quoteOrderQty" not in sell
    with pytest.raises(ValueError):
        market_wire(provider, intent("buy", "base", "1"))


def test_lbank_market_buy_is_not_limit_price():
    buy = market_wire("lbank", intent())
    sell = market_wire("lbank", intent("sell", "base", "0.0001"))
    assert buy["price"] == "20" and "amount" not in buy
    assert sell["amount"] == "0.0001" and "price" not in sell
    assert buy["type"] == "buy_market" and sell["type"] == "sell_market"


def test_bitunix_market_sell_semantics_unverified():
    assert market_wire("bitunix", intent())["volume"] == "20"
    with pytest.raises(UnsupportedOperationError):
        market_wire("bitunix", intent("sell", "base", "0.0001"))
    responses, credentials = fixture_for("bitunix")
    adapter = get_adapter("bitunix", credentials=credentials, environment="live")
    adapter.transport = FixtureTransport(responses)
    report = adapter.validate_credentials()
    assert report.can_read and not report.safe_for_trading and report.can_withdraw is None


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_nobitex_sandbox_market_requests_never_switch_to_live(side):
    from apps.exchanges.nobitex import NobitexAdapter

    class Transport:
        def __init__(self):
            self.calls = []

        def request(self, method, url, headers=None, body=None, timeout=10):
            import json

            self.calls.append((url, json.loads(body)))
            return {
                "status": "ok",
                "order": {
                    "id": "test-1",
                    "market": "BTC-USDT",
                    "type": side,
                    "execution": "market",
                    "amount": "0.0002",
                    "price": "market",
                    "matchedAmount": "0.0002",
                    "averagePrice": "65000",
                    "status": "Done",
                    "clientOrderId": "cs-fixture",
                },
            }

    adapter = NobitexAdapter(environment="sandbox", credentials={"api_key": "fixture-token"})
    adapter.transport = Transport()
    request = intent(side, "base", "0.0002")
    assert adapter.submit_sandbox_market(request) == "test-1"
    receipt = adapter.read_sandbox_market(request, "test-1")
    assert receipt["status"] == "filled" and receipt["filled_base"] == "0.0002"
    assert all(
        urlsplit(url).netloc == "testnetapiv2.nobitex.ir" for url, _ in adapter.transport.calls
    )
    assert adapter.transport.calls[0][1]["execution"] == "market"


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_binance_sandbox_market_validates_and_reads_actual_receipt(side):
    from apps.exchanges.binance import BinanceAdapter
    from test_binance_adapter import FakeTransport

    adapter = BinanceAdapter(
        environment="sandbox",
        credentials={"api_key": "fixture", "api_secret": "fixture"},
        transport=FakeTransport(
            {
                "/api/v3/order/test": {},
                "/api/v3/order": {
                    "orderId": 123,
                    "symbol": "BTCUSDT",
                    "side": side.upper(),
                    "type": "MARKET",
                    "clientOrderId": "cs-fixture",
                    "status": "FILLED",
                    "executedQty": "0.0002",
                    "cummulativeQuoteQty": "13",
                },
            }
        ),
    )
    request = intent(
        side, "quote" if side == "buy" else "base", "13" if side == "buy" else "0.0002"
    )
    assert adapter.validate_market_order(request)["matched"] is False
    order_id = adapter.submit_sandbox_market(request)
    result = adapter.read_sandbox_market(request, order_id)
    assert result["average_price"] == "6.5E+4"
    assert all(
        urlsplit(url).netloc == "testnet.binance.vision" for _, url, _, _ in adapter.transport.calls
    )
    params = parse_qs(urlsplit(adapter.transport.calls[1][1]).query)
    assert params["type"] == ["MARKET"]
    assert ("quoteOrderQty" in params) == (side == "buy")


def test_nonmatching_endpoint_contracts():
    for provider, path, response in (
        (
            "lbank",
            "/v2/supplement/create_order_test.do",
            {"result": True, "data": {"order_id": "test"}},
        ),
        ("ourbit", "/api/v3/order/test", {}),
    ):
        adapter = get_adapter(
            provider, environment="live", credentials={"api_key": "a", "api_secret": "b"}
        )
        adapter.transport = FixtureTransport({("POST", path): response})
        assert adapter.validate_market_order(intent()) == {
            "status": "validated_only",
            "matched": False,
        }
        assert adapter.transport.calls == [("POST", path)]


def test_sandbox_notional_cap():
    with pytest.raises(ValueError):
        sandbox_market_intent("binance", intent(amount="26"))
    with pytest.raises(UnsupportedOperationError):
        sandbox_market_intent("weex", intent())


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=False)
def test_sandbox_probe_durable_idempotency_and_unknown_block(django_user_model, monkeypatch):
    from apps.exchanges.adapters import Balance, InvalidProviderResponse, Ticker
    from django.utils import timezone

    owner = django_user_model.objects.create_user(username="sandbox-probe")
    ex = Exchange.objects.get(code="binance")
    account = UserExchangeAccount.objects.create(
        owner=owner,
        exchange=ex,
        label="virtual",
        environment="sandbox",
        status="connected",
        credentials_encrypted="fixture",
    )
    placed = []

    class Adapter:
        def fetch_ticker(self, symbol):
            return Ticker(symbol, Decimal("65000"), timezone.now())

        def fetch_markets(self):
            return [
                Market(
                    "BTC/USDT",
                    "BTC",
                    "USDT",
                    "spot",
                    amount_step=Decimal("0.00001"),
                    min_notional=Decimal("10"),
                )
            ]

        def fetch_balance(self):
            return [Balance("USDT", Decimal("100"), Decimal("0"))]

        def validate_market_order(self, request):
            return {"status": "validated_only"}

        def submit_sandbox_market(self, request):
            placed.append(request)
            raise InvalidProviderResponse("unknown")

    monkeypatch.setattr("apps.exchanges.sandbox_market._sandbox_adapter", lambda account: Adapter())
    req = uuid.uuid4()
    result = submit_sandbox_probe(account.pk, req, "BTC/USDT", "buy", Decimal("13"), "quote")
    assert result.state == "uncertain" and len(placed) == 1
    assert (
        submit_sandbox_probe(account.pk, req, "BTC/USDT", "buy", Decimal("13"), "quote").pk
        == result.pk
    )
    with pytest.raises(ValidationError, match="unresolved"):
        submit_sandbox_probe(account.pk, uuid.uuid4(), "BTC/USDT", "buy", Decimal("13"), "quote")
    assert len(placed) == 1 and SandboxMarketProbe.objects.count() == 1


@pytest.mark.django_db
def test_sandbox_sync_does_not_overwrite_live_market_catalog(django_user_model):
    owner = django_user_model.objects.create_user(username="sandbox-catalog")
    ex = Exchange.objects.get(code="binance")
    account = UserExchangeAccount.objects.create(
        owner=owner, exchange=ex, label="virtual", environment="sandbox"
    )
    _persist_sync(
        account.pk,
        (account.credential_key_version, account.credentials_encrypted),
        PermissionReport(True, True, False, None, None),
        [],
        [],
    )
    assert not ExchangeMarket.objects.filter(exchange=ex).exists()
    account.refresh_from_db()
    assert not account.trading_enabled
