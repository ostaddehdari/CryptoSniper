"""Five Spot contracts exercised against synthetic provider-shaped responses only."""

import json
from decimal import Decimal
from urllib.parse import urlsplit

import pytest
from apps.exchanges.adapters import get_adapter


class FixtureTransport:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.bodies = []

    def request(self, method, url, headers=None, body=None, timeout=10):
        path = urlsplit(url).path
        self.calls.append((method, path))
        self.bodies.append((path, body))
        return self.responses[(method, path)]


ORDER = {
    "symbol": "BTCUSDT",
    "orderId": "s29-1",
    "clientOrderId": "s29-client",
    "side": "BUY",
    "type": "LIMIT",
    "origQty": "0.01",
    "executedQty": "0",
    "price": "65000",
    "status": "NEW",
}


def fixture_for(code):
    if code in {"weex", "ourbit"}:
        responses = {
            ("GET", "/api/v3/account"): {
                "canTrade": True,
                "canWithdraw": False,
                "permissions": ["SPOT_TRADING"],
                "balances": [{"asset": "USDT", "free": "1000", "locked": "0"}],
            },
            ("GET", "/api/v3/exchangeInfo"): {
                "symbols": [
                    {
                        "symbol": "BTCUSDT",
                        "baseAsset": "BTC",
                        "quoteAsset": "USDT",
                        "filters": [{"filterType": "LOT_SIZE", "stepSize": "0.000001"}],
                    }
                ]
            },
            ("POST", "/api/v3/order"): {
                "symbol": "BTCUSDT",
                "orderId": "s29-1",
                "clientOrderId": "s29-client",
            },
            ("DELETE", "/api/v3/order"): {**ORDER, "status": "CANCELED"},
            ("GET", "/api/v3/order"): ORDER,
            ("GET", "/api/v3/openOrders"): [ORDER],
        }
        credentials = {"api_key": "fixture-key", "api_secret": "fixture-secret"}
        if code == "weex":
            credentials["passphrase"] = "fixture-passphrase"
        return responses, credentials
    if code == "bitunix":
        data = {
            "orderId": "s29-1",
            "symbol": "BTCUSDT",
            "side": "2",
            "volume": "0.01",
            "price": "65000",
            "status": "1",
            "type": "1",
            "placeStatus": "1",
            "dealVolume": "0",
            "leftVolume": "0.01",
            "ctime": "2026-12-23T10:00:00Z",
        }
        return {
            ("GET", "/api/spot/v1/user/account"): {
                "code": 0,
                "data": [{"asset": "USDT", "free": "1000", "locked": "0"}],
            },
            ("GET", "/api/spot/v1/common/coin_pair/list"): {
                "code": 0,
                "data": [
                    {
                        "symbol": "BTCUSDT",
                        "base": "BTC",
                        "quote": "USDT",
                        "basePrecision": 6,
                        "quotePrecision": 2,
                    }
                ],
            },
            ("POST", "/api/spot/v1/order/place_order"): {"code": 0, "data": data},
            ("POST", "/api/spot/v1/order/cancel"): {"code": 0, "data": {}},
            ("GET", "/api/spot/v1/order/detail"): {"code": 0, "data": data},
            ("POST", "/api/spot/v1/order/pending/list"): {"code": 0, "data": [data]},
        }, {
            "api_key": "fixture-key",
            "api_secret": "fixture-secret",
            "no_withdrawal_confirmed": "true",
        }
    if code == "lbank":
        data = {
            "order_id": "s29-1",
            "custom_id": "s29-client",
            "symbol": "btc_usdt",
            "type": "buy",
            "amount": "0.01",
            "price": "65000",
            "status": "0",
        }
        return {
            ("POST", "/v2/supplement/api_Restrictions.do"): {
                "result": True,
                "data": {
                    "enableReading": True,
                    "enableSpotTrading": True,
                    "enableWithdrawals": False,
                },
            },
            ("POST", "/v2/supplement/user_info_account.do"): {
                "result": True,
                "data": {"balances": [{"asset": "USDT", "free": "1000", "locked": "0"}]},
            },
            ("GET", "/v2/accuracy.do"): [
                {"symbol": "btc_usdt", "quantityAccuracy": 6, "priceAccuracy": 2}
            ],
            ("POST", "/v2/supplement/create_order.do"): {"result": True, "data": data},
            ("POST", "/v2/cancel_order.do"): {"result": True, "data": data},
            ("POST", "/v2/orders_info.do"): {"result": True, "data": {"orders": [data]}},
            ("POST", "/v2/orders_info_no_deal.do"): {"result": True, "data": {"orders": [data]}},
        }, {"api_key": "fixture-key", "api_secret": "fixture-secret"}
    wallet = {"currency": "usdt", "balance": "1000", "blockedBalance": "0"}
    data = {
        "id": "s29-1",
        "clientOrderId": "s29-client",
        "srcCurrency": "btc",
        "dstCurrency": "usdt",
        "type": "buy",
        "execution": "limit",
        "amount": "0.01",
        "price": "65000",
        "matchedAmount": "0",
        "status": "Active",
    }
    return {
        ("GET", "/users/wallets/list"): {"status": "ok", "wallets": [wallet]},
        ("GET", "/v3/orderbook/all"): {"status": "ok", "BTCUSDT": {}},
        ("GET", "/v2/options"): {
            "status": "ok",
            "nobitex": {
                "amountPrecisions": {"BTCUSDT": "0.000001"},
                "pricePrecisions": {"BTCUSDT": "0.01"},
                "minOrders": {"usdt": "11"},
            },
        },
        ("POST", "/market/orders/add"): {"status": "ok", "order": data},
        ("POST", "/market/orders/update-status"): {"status": "ok", "order": data},
        ("POST", "/market/orders/status"): {"status": "ok", "order": data},
        ("GET", "/market/orders/list"): {"status": "ok", "orders": [data]},
    }, {"api_key": "fixture-token", "no_withdrawal_confirmed": "true"}


@pytest.mark.parametrize("code", ["bitunix", "lbank", "nobitex", "weex", "ourbit"])
def test_provider_read_submit_cancel_and_reconcile_contract_fixture(code):
    responses, credentials = fixture_for(code)
    transport = FixtureTransport(responses)
    adapter = get_adapter(code, credentials=credentials)
    adapter.transport = transport
    permissions = adapter.validate_credentials()
    if code in {"nobitex", "bitunix"}:
        # A wallet read does not prove Spot access or the absence of withdrawal rights.
        assert permissions.can_read and not permissions.safe_for_trading
        assert permissions.can_withdraw is None
    else:
        assert permissions.safe_for_trading
    assert adapter.fetch_markets()[0].symbol == "BTC/USDT"
    if code == "nobitex":
        market = adapter.fetch_markets()[0]
        assert (market.amount_step, market.price_step, market.min_notional) == (
            Decimal("0.000001"),
            Decimal("0.01"),
            Decimal("11"),
        )
    assert adapter.fetch_balance()[0].total == Decimal("1000")
    intent = {
        "client_order_id": "s29-client",
        "symbol": "BTC/USDT",
        "side": "buy",
        "order_type": "limit",
        "amount": Decimal("0.01"),
        "price": Decimal("65000"),
    }
    receipt = adapter.place_order(**intent)
    assert receipt.order_id == "s29-1"
    assert adapter.cancel_order(receipt.order_id).order_id == receipt.order_id
    assert adapter.fetch_order(receipt.order_id).order_id == receipt.order_id
    open_orders = (
        adapter.fetch_open_orders("BTC/USDT")
        if code in {"bitunix", "lbank"}
        else adapter.fetch_open_orders()
    )
    assert open_orders[0].order_id == receipt.order_id
    if code == "bitunix":
        assert (
            json.loads(next(body for path, body in transport.bodies if path.endswith("/cancel")))[
                "orderIdList"
            ][0]["symbol"]
            == "BTCUSDT"
        )
        assert (
            json.loads(
                next(body for path, body in transport.bodies if path.endswith("/pending/list"))
            )["symbol"]
            == "BTCUSDT"
        )
    assert len(transport.calls) >= 7


def test_nobitex_sandbox_host_is_explicit_and_invalid_environment_never_uses_live():
    from apps.exchanges.adapters import UnsupportedOperationError
    from apps.exchanges.nobitex import NobitexAdapter

    class RecordingTransport:
        def __init__(self):
            self.urls = []

        def request(self, method, url, headers=None, body=None, timeout=10):
            self.urls.append(url)
            return {"status": "ok", "wallets": []}

    sandbox = NobitexAdapter(environment="sandbox")
    sandbox.transport = RecordingTransport()
    sandbox._request("GET", "/users/wallets/list")
    assert sandbox.transport.urls == ["https://testnetapiv2.nobitex.ir/users/wallets/list"]

    invalid = NobitexAdapter(environment="sandobx")
    invalid.transport = RecordingTransport()
    with pytest.raises(UnsupportedOperationError):
        invalid._request("GET", "/users/wallets/list")
    assert invalid.transport.urls == []


def test_nobitex_open_orders_uses_current_spot_filter():
    from urllib.parse import parse_qs

    from apps.exchanges.nobitex import NobitexAdapter

    class RecordingTransport:
        def __init__(self):
            self.urls = []

        def request(self, method, url, headers=None, body=None, timeout=10):
            self.urls.append(url)
            return {"status": "ok", "orders": []}

    adapter = NobitexAdapter(environment="sandbox", credentials={"api_key": "fixture-token"})
    adapter.transport = RecordingTransport()
    assert adapter.fetch_open_orders() == []
    url = urlsplit(adapter.transport.urls[0])
    assert url.netloc == "testnetapiv2.nobitex.ir"
    assert url.path == "/market/orders/list"
    assert parse_qs(url.query) == {
        "details": ["2"],
        "status": ["open"],
        "tradeType": ["spot"],
        "page": ["1"],
        "pageSize": ["100"],
    }
