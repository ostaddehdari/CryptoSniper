import base64
import io
from decimal import Decimal
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest
from apps.exchanges.adapters import (
    AuthenticationError,
    NobitexPermissionDenied,
    NobitexUserInactive,
    UnsupportedOperationError,
    get_adapter,
)
from apps.exchanges.bitunix import BitunixAdapter
from apps.exchanges.lbank import LbankAdapter
from apps.exchanges.nobitex import NobitexAdapter, NobitexKeyPairInvalid, NobitexPrivateKeyRequired
from apps.exchanges.spot_base import JsonHttpTransport
from apps.exchanges.spot_v3 import OurbitAdapter, WeexAdapter
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


class FakeTransport:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def request(self, method, url, headers=None, body=None, timeout=10):
        self.calls.append((method, url, headers or {}, body, timeout))
        return self.responses[urlsplit(url).path]


def test_all_requested_adapters_are_registered():
    assert [
        get_adapter(code).code for code in ("nobitex", "lbank", "weex", "ourbit", "bitunix")
    ] == [
        "nobitex",
        "lbank",
        "weex",
        "ourbit",
        "bitunix",
    ]


def test_weex_permission_signature_and_limit_order_normalization():
    transport = FakeTransport(
        {
            "/api/v3/account": {
                "canTrade": True,
                "canWithdraw": False,
                "permissions": ["SPOT_TRADING"],
                "balances": [],
                "uid": 7,
            },
            "/api/v3/order": {
                "symbol": "BTCUSDT",
                "orderId": 42,
                "clientOrderId": "client-1",
                "transactTime": 1700000000000,
            },
        }
    )
    adapter = WeexAdapter(
        {"api_key": "key", "api_secret": "secret", "passphrase": "phrase"},
        transport=transport,
        clock=lambda: 1700000000000,
    )
    assert adapter.validate_credentials().safe_for_trading
    order = adapter.place_order(
        symbol="BTC/USDT",
        side="buy",
        order_type="limit",
        amount="0.01",
        price="60000",
        client_order_id="client-1",
    )
    assert order.order_id == "42" and order.amount == Decimal("0.01")
    assert transport.calls[0][2]["ACCESS-PASSPHRASE"] == "phrase"
    assert "secret" not in transport.calls[0][1]


def test_ourbit_signs_query_and_rejects_no_fields_from_secret():
    transport = FakeTransport(
        {
            "/api/v3/account": {
                "canTrade": True,
                "canWithdraw": False,
                "permissions": ["SPOT"],
                "balances": [],
            }
        }
    )
    adapter = OurbitAdapter(
        {"api_key": "our-key", "api_secret": "our-secret"},
        transport=transport,
        clock=lambda: 1700000000000,
    )
    assert adapter.validate_credentials().safe_for_trading
    _, url, headers, _, _ = transport.calls[0]
    assert headers["X-OURBIT-APIKEY"] == "our-key"
    assert len(parse_qs(urlsplit(url).query)["signature"][0]) == 64
    assert "our-secret" not in url


def test_nobitex_reads_wallets_and_uses_token_without_secret():
    transport = FakeTransport(
        {
            "/users/wallets/list": {
                "status": "ok",
                "wallets": [
                    {
                        "currency": "usdt",
                        "balance": "20",
                        "blockedBalance": "1",
                        "activeBalance": "19",
                    }
                ],
            }
        }
    )
    adapter = NobitexAdapter(
        {"api_key": "token", "no_withdrawal_confirmed": "true"}, transport=transport
    )
    report = adapter.validate_credentials()
    assert report.can_read and not report.safe_for_trading and report.can_withdraw is None
    assert adapter.fetch_balance()[0].total == Decimal("20")
    assert transport.calls[0][2]["Authorization"] == "Token token"


def test_nobitex_orderbook_keeps_underscore_in_market_symbol():
    transport = FakeTransport(
        {
            "/v3/orderbook/100K_FLOKIIRT": {
                "lastTradePrice": "12345",
                "lastUpdate": 1700000000000,
                "bids": [["12344", "2"]],
                "asks": [["12346", "3"]],
            }
        }
    )
    adapter = NobitexAdapter({}, transport=transport)
    assert adapter.fetch_ticker("100K_FLOKI/IRT").price == Decimal("12345")
    assert adapter.fetch_orderbook("100K_FLOKI/IRT")["bids"][0][0] == Decimal("12344")
    assert all("100K_FLOKIIRT" in call[1] for call in transport.calls)


def test_nobitex_api_key_signs_exact_get_query_and_post_body():
    private = Ed25519PrivateKey.from_private_bytes(b"a" * 32)
    public = base64.urlsafe_b64encode(
        private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode()
    secret = base64.urlsafe_b64encode(b"a" * 32).decode()
    transport = FakeTransport(
        {
            "/users/wallets/list": {"status": "ok", "wallets": []},
            "/market/orders/status": {"status": "ok"},
        }
    )
    adapter = NobitexAdapter(
        {"auth_method": "api_key", "api_key": public, "api_secret": secret},
        transport=transport,
        clock=lambda: 1700000000000,
    )
    report = adapter.validate_credentials()
    assert report.can_read and not report.safe_for_trading and report.can_withdraw is None
    assert "nobitex_key_management_token_only" in report.notes
    with pytest.raises(UnsupportedOperationError, match="nobitex_key_management_token_only"):
        adapter._request("GET", "/apikeys/list", signed=True)
    assert len(transport.calls) == 1
    adapter._request("POST", "/market/orders/status", {"id": 123}, signed=True)
    adapter._request("GET", "/users/wallets/list", {"page": "1 2"}, signed=True)
    for method, url, headers, body, _ in transport.calls:
        assert headers["User-Agent"] == "TraderBot/CryptoSniper-0.21"
        assert headers["Nobitex-Key"] == public
        assert headers["Nobitex-Timestamp"] == "1700000000"
        assert "Authorization" not in headers and secret not in str((url, headers, body))
        signed = (
            headers["Nobitex-Timestamp"]
            + method
            + urlsplit(url).path
            + ("?" + urlsplit(url).query if urlsplit(url).query else "")
            + (body or "")
        )
        private.public_key().verify(
            base64.urlsafe_b64decode(headers["Nobitex-Signature"]), signed.encode()
        )


def test_nobitex_incomplete_or_mismatched_key_is_rejected_before_network():
    private = Ed25519PrivateKey.from_private_bytes(b"a" * 32)
    public = base64.urlsafe_b64encode(
        private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode()
    other_private = base64.urlsafe_b64encode(b"b" * 32).decode()
    transport = FakeTransport({"/users/wallets/list": {"status": "ok", "wallets": []}})
    with pytest.raises(NobitexPrivateKeyRequired):
        NobitexAdapter({"api_key": public}, transport=transport).validate_credentials()
    with pytest.raises(NobitexKeyPairInvalid):
        NobitexAdapter(
            {"auth_method": "api_key", "api_key": public, "api_secret": other_private},
            transport=transport,
        ).validate_credentials()
    assert transport.calls == []


def test_lbank_hmac_headers_and_account_permissions():
    transport = FakeTransport(
        {
            "/v2/supplement/api_Restrictions.do": {
                "result": True,
                "data": {
                    "enableReading": True,
                    "enableSpotTrading": True,
                    "enableWithdrawals": False,
                    "ipRestrict": True,
                },
            }
        }
    )
    adapter = LbankAdapter(
        {"api_key": "lb-key", "api_secret": "lb-secret"},
        transport=transport,
        clock=lambda: 1700000000000,
    )
    assert adapter.validate_credentials().safe_for_trading
    _, url, headers, body, _ = transport.calls[0]
    assert urlsplit(url).query == ""
    assert headers["signature_method"] == "HmacSHA256"
    fields = parse_qs(body)
    assert {"api_key", "timestamp", "signature_method", "echostr", "sign"} <= fields.keys()
    assert "lb-secret" not in body


def test_bitunix_double_sha_signature_and_unverified_manual_confirmation():
    transport = FakeTransport({"/api/spot/v1/user/account": {"code": 0, "data": []}})
    adapter = BitunixAdapter(
        {
            "api_key": "bx-key",
            "api_secret": "bx-secret",
            "no_withdrawal_confirmed": "true",
        },
        transport=transport,
        clock=lambda: 1700000000000,
    )
    report = adapter.validate_credentials()
    assert report.can_read and not report.safe_for_trading
    assert report.can_withdraw is None
    _, url, headers, _, _ = transport.calls[0]
    assert len(headers["sign"]) == 64
    assert "bx-secret" not in url and "bx-secret" not in headers["sign"]


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b'{"detail":"Permission denied."}', NobitexPermissionDenied),
        (b'{"detail":"User inactive or deleted."}', NobitexUserInactive),
        (b'{"detail":"unrecognized sensitive provider diagnostic"}', AuthenticationError),
        (b"not-json", AuthenticationError),
    ],
)
def test_nobitex_401_documented_errors_are_classified_without_raw_detail(
    monkeypatch, payload, expected
):
    class DeniedOpener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(payload))

    monkeypatch.setattr("apps.exchanges.spot_base.build_opener", lambda *_: DeniedOpener())
    with pytest.raises(expected) as caught:
        JsonHttpTransport().request(
            "GET", "https://apiv2.nobitex.ir/users/wallets/list", headers={"Nobitex-Key": "fixture"}
        )
    assert type(caught.value) is expected
    assert "sensitive provider diagnostic" not in str(caught.value)
