"""Nobitex Spot adapter with token or Ed25519 API-key authentication."""

import base64
import binascii
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .adapters import (
    AuthenticationError,
    Balance,
    InvalidProviderResponse,
    Market,
    Order,
    OrderStatus,
    PermissionReport,
    Ticker,
    UnsupportedOperationError,
    register_adapter,
)
from .spot_base import SpotAdapterBase, canonical_symbol, decimal, observed_at

# The official Spot pricing table distinguishes IRR (Toman) and USDT and
# Maker/Taker, in percent. These tuples are contract checks, NOT fallback
# rates. We only normalize the four actual authenticated profile values
# when their complete tuple matches a published standard tier.
# https://nobitex.company/pricing/ (reviewed 2026-12-24)
_STANDARD_FEE_PERCENT_TUPLES = frozenset(
    tuple(Decimal(value) for value in row)
    for row in (
        ("0.25", "0.25", "0.10", "0.13"),
        ("0.17", "0.20", "0.095", "0.12"),
        ("0.15", "0.19", "0.09", "0.11"),
        ("0.125", "0.175", "0.08", "0.10"),
        ("0.10", "0.155", "0.07", "0.10"),
        ("0.09", "0.145", "0.065", "0.095"),
        ("0.08", "0.135", "0.06", "0.09"),
    )
)


def profile_spot_fee(payload, quote_asset):
    """Validate the authenticated profile's role/unit contract against the fee table."""
    if quote_asset not in {"IRT", "RLS", "IRR", "USDT"}:
        raise InvalidProviderResponse("nobitex_fee_quote_unsupported")
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        raise InvalidProviderResponse("nobitex_fee_profile_invalid")
    profile = payload.get("profile")
    options = profile.get("options") if isinstance(profile, dict) else None
    # Personalized rates cannot be independently mapped from ambiguous generic fields.
    if not isinstance(options, dict) or options.get("isManualFee") is not False:
        raise InvalidProviderResponse("nobitex_fee_manual_or_ambiguous")
    fields = ("makerFee", "fee", "makerFeeUsdt", "feeUsdt")
    actual = tuple(decimal(options.get(field), allow_zero=True) for field in fields)
    if actual not in _STANDARD_FEE_PERCENT_TUPLES:
        raise InvalidProviderResponse("nobitex_fee_contract_unmatched")
    maker, taker = actual[2:] if quote_asset == "USDT" else actual[:2]
    return maker / Decimal("100"), taker / Decimal("100")


class NobitexPrivateKeyRequired(AuthenticationError):
    code = "nobitex_private_key_required"


class NobitexKeyPairInvalid(AuthenticationError):
    code = "nobitex_key_pair_invalid"


@register_adapter
class NobitexAdapter(SpotAdapterBase):
    code = "nobitex"
    base_url = "https://apiv2.nobitex.ir"
    sandbox_url = "https://testnetapiv2.nobitex.ir"

    def _auth_mode(self):
        return self.credentials.get("auth_method") or (
            "api_key" if self.credentials.get("api_secret") else "token"
        )

    def _auth_headers(self, method, full_path, body):
        key = self.credentials.get("api_key", "")
        secret = self.credentials.get("api_secret", "")
        mode = self._auth_mode()
        if not key or mode not in {"token", "api_key"}:
            raise AuthenticationError("اطلاعات احراز هویت نوبیتکس کامل نیست.")
        if mode == "token":
            # Older records may have saved an Ed25519 public key as a token.
            if not self.credentials.get("auth_method"):
                try:
                    self._decode_key(key)
                except NobitexKeyPairInvalid:
                    pass
                else:
                    raise NobitexPrivateKeyRequired("کلید خصوصی API Key نوبیتکس لازم است.")
            return {"Authorization": "Token " + key}
        if not secret:
            raise NobitexPrivateKeyRequired("کلید خصوصی API Key نوبیتکس لازم است.")
        private_key = self.validate_key_pair(key, secret)
        raw_clock = int(self.clock())
        timestamp = str(raw_clock // 1000 if raw_clock > 10_000_000_000 else raw_clock)
        message = (timestamp + method.upper() + full_path + (body or "")).encode()
        signature = base64.urlsafe_b64encode(private_key.sign(message)).decode("ascii")
        return {
            "Nobitex-Key": key,
            "Nobitex-Timestamp": timestamp,
            "Nobitex-Signature": signature,
        }

    @classmethod
    def validate_key_pair(cls, key, secret):
        """Check the Ed25519 pair offline; no network request or permission claim."""
        private_key = Ed25519PrivateKey.from_private_bytes(cls._decode_key(secret))
        public = cls._decode_key(key)
        if private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw) != public:
            raise NobitexKeyPairInvalid("کلید عمومی و خصوصی نوبیتکس با هم سازگار نیستند.")
        return private_key

    @staticmethod
    def _decode_key(value):
        try:
            raw = base64.b64decode(
                value.encode("ascii") + b"=" * (-len(value) % 4), altchars=b"-_", validate=True
            )
        except (UnicodeEncodeError, binascii.Error, ValueError) as error:
            raise NobitexKeyPairInvalid("فرمت جفت کلید API نوبیتکس معتبر نیست.") from error
        if len(raw) != 32:
            raise NobitexKeyPairInvalid("فرمت جفت کلید API نوبیتکس معتبر نیست.")
        return raw

    def _request(self, method, path, params=None, signed=False):
        # Key management is TokenAuth-only, not a signed READ/TRADE endpoint.
        # Never use a trading key for this probe or fall back to legacy login.
        if signed and path.startswith("/apikeys/") and self._auth_mode() == "api_key":
            raise UnsupportedOperationError("nobitex_key_management_token_only")
        headers = {"Accept": "application/json", "User-Agent": "TraderBot/CryptoSniper-0.21"}
        body = None
        query = ""
        if method in {"GET", "DELETE"}:
            query = self._query(params)
        elif params is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(params, separators=(",", ":"))
        full_path = path + (("?" + query) if query else "")
        if signed:
            headers.update(self._auth_headers(method, full_path, body))
        if self.environment not in {"sandbox", "paper", "live"}:
            raise UnsupportedOperationError("محیط نوبیتکس نامعتبر است؛ درخواست خارجی ارسال نشد.")
        base = self.sandbox_url if self.environment == "sandbox" else self.base_url
        payload = self.transport.request(
            method,
            base + full_path,
            headers=headers,
            body=body,
            timeout=10,
        )
        if not isinstance(payload, dict) or payload.get("status") == "failed":
            raise InvalidProviderResponse("nobitex_rejected_request")
        return payload

    def validate_credentials(self):
        payload = self._request("GET", "/users/wallets/list", signed=True)
        if not isinstance(payload.get("wallets"), list):
            raise InvalidProviderResponse("nobitex_invalid_wallets")
        return PermissionReport(
            can_read=True,
            # Wallet access proves READ only; the API does not expose a trusted
            # withdrawal/Spot permission report for this connection.
            can_trade_spot=False,
            can_trade_margin=False,
            can_withdraw=None,
            ip_restricted=None,
            account_reference=str(payload.get("profile", "nobitex")),
            notes=(
                "nobitex_permissions_unverified",
                "nobitex_key_management_token_only",
                "nobitex_read_does_not_prove_trade",
            ),
        )

    def fetch_account_fee(self, quote_asset):
        """Read only; do not use the live pricing contract for Testnet."""
        if self.environment == "sandbox":
            raise InvalidProviderResponse("nobitex_fee_sandbox_contract_unavailable")
        payload = self._request("GET", "/users/profile", signed=True)
        return profile_spot_fee(payload, quote_asset)

    def fetch_balance(self):
        payload = self._request("GET", "/users/wallets/list", signed=True)
        rows = payload.get("wallets")
        if not isinstance(rows, list):
            raise InvalidProviderResponse("nobitex_invalid_wallets")
        result, seen = [], set()
        for item in rows:
            if not isinstance(item, dict):
                raise InvalidProviderResponse("nobitex_wallet_invalid")
            asset = str(item.get("currency") or "").upper()
            if not asset or not asset.isascii() or not asset.replace("_", "").isalnum():
                raise InvalidProviderResponse("nobitex_wallet_currency_invalid")
            if asset in seen:
                raise InvalidProviderResponse("nobitex_wallet_duplicate")
            seen.add(asset)
            total = decimal(item.get("balance"), allow_zero=True)
            blocked = decimal(item.get("blockedBalance"), allow_zero=True)
            free = decimal(item.get("activeBalance", total - blocked), allow_zero=True)
            if free + blocked != total:
                raise InvalidProviderResponse("nobitex_wallet_total_mismatch")
            # A reported zero is evidence, not an absent wallet.
            result.append(Balance(asset, free, blocked))
        return result

    def fetch_spot_profile_summary(self):
        """Allowlisted account metrics only: never return personal profile data."""
        payload = self._request("GET", "/users/profile", signed=True)
        if payload.get("status") != "ok":
            raise InvalidProviderResponse("nobitex_profile_invalid")
        stats = payload.get("tradeStats")
        result = {}
        if isinstance(stats, dict):
            for field in ("monthTradesTotal", "monthTradesCount"):
                if stats.get(field) is not None:
                    result[field] = decimal(stats[field], allow_zero=True)
        for asset in ("USDT", "RLS"):
            try:
                maker, taker = profile_spot_fee(payload, asset)
            except InvalidProviderResponse:
                continue
            result[asset] = {"maker": maker * 100, "taker": taker * 100}
        return result

    def fetch_markets(self):
        payload = self._request("GET", "/v3/orderbook/all")
        options = self._request("GET", "/v2/options").get("nobitex")
        if not isinstance(options, dict) or not all(
            isinstance(options.get(key), dict)
            for key in ("amountPrecisions", "pricePrecisions", "minOrders")
        ):
            raise InvalidProviderResponse("nobitex_invalid_market_options")
        markets = []
        for raw_symbol, item in payload.items():
            if raw_symbol == "status" or not isinstance(item, dict):
                continue
            try:
                symbol = canonical_symbol(raw_symbol)
            except InvalidProviderResponse:
                continue
            base, quote = symbol.split("/", 1)
            amount_step = options["amountPrecisions"].get(raw_symbol.upper())
            price_step = options["pricePrecisions"].get(raw_symbol.upper())
            min_notional = options["minOrders"].get(
                "rls" if quote in {"IRT", "RLS"} else quote.lower()
            )
            markets.append(
                Market(
                    symbol=symbol,
                    base_asset=base,
                    quote_asset=quote,
                    market_type="spot",
                    amount_step=decimal(amount_step) if amount_step is not None else None,
                    price_step=decimal(price_step) if price_step is not None else None,
                    min_notional=decimal(min_notional) if min_notional is not None else None,
                    max_leverage=Decimal("1"),
                    active=True,
                    metadata={
                        "provider_symbol": raw_symbol,
                        "precision_status": "options_verified"
                        if amount_step is not None and price_step is not None
                        else "not_reported_by_options",
                    },
                )
            )
        return markets

    def fetch_ticker(self, symbol):
        payload = self._request("GET", "/v3/orderbook/" + self._market_symbol(symbol))
        return Ticker(
            symbol.upper(),
            decimal(payload["lastTradePrice"]),
            observed_at(payload.get("lastUpdate")),
            provider_timestamp_verified=payload.get("lastUpdate") not in (None, ""),
        )

    def fetch_orderbook(self, symbol):
        payload = self._request("GET", "/v3/orderbook/" + self._market_symbol(symbol))
        try:
            return {
                "symbol": symbol.upper(),
                "bids": [(decimal(p), decimal(q)) for p, q in payload["bids"][:5]],
                "asks": [(decimal(p), decimal(q)) for p, q in payload["asks"][:5]],
                "observed_at": observed_at(payload.get("lastUpdate")),
                "provider_timestamp_verified": payload.get("lastUpdate") not in (None, ""),
            }
        except (KeyError, TypeError, ValueError) as error:
            raise InvalidProviderResponse("nobitex_invalid_orderbook") from error

    @staticmethod
    def _market_symbol(symbol):
        # Nobitex base assets such as 100K_FLOKI retain the underscore.
        return symbol.upper().replace("/", "")

    @staticmethod
    def _nobitex_order(item, fallback=None):
        fallback = fallback or {}
        # Current receipts identify the pair in market (e.g. BTC-USDT).
        # Currency display names are not machine-readable asset codes.
        raw_market = str(item.get("market") or "").upper()
        if "-" in raw_market or "/" in raw_market:
            base, quote = raw_market.replace("-", "/").split("/", 1)
            if quote == "RLS":
                quote = "IRT"
            symbol = canonical_symbol("", base, quote)
            if fallback.get("symbol") and symbol != fallback["symbol"].upper():
                raise InvalidProviderResponse("nobitex_order_symbol_mismatch")
        elif fallback.get("symbol"):
            symbol = fallback["symbol"]
        else:
            symbol = canonical_symbol(
                str(item.get("srcCurrency", "")) + str(item.get("dstCurrency", ""))
            )
        status = str(item.get("status", "Active")).lower()
        if status not in {
            "active",
            "open",
            "new",
            "inactive",
            "done",
            "filled",
            "canceled",
            "cancelled",
        }:
            raise InvalidProviderResponse("nobitex_unknown_order_status")
        mapped = (
            OrderStatus.FILLED
            if status in {"done", "filled"}
            else OrderStatus.CANCELLED
            if status in {"canceled", "cancelled"}
            else OrderStatus.PARTIAL
            if decimal(item.get("matchedAmount", 0), allow_zero=True) > 0
            else OrderStatus.OPEN
        )
        amount = decimal(item.get("amount", fallback.get("amount")))
        filled = decimal(item.get("matchedAmount", 0), allow_zero=True)
        if filled > amount:
            raise InvalidProviderResponse("nobitex_order_fill_invalid")
        execution = str(item.get("execution", fallback.get("order_type", "limit"))).lower()
        raw_price = item.get("price", fallback.get("price"))
        if str(raw_price).lower() == "market" and execution in {
            "market",
            "stopmarket",
            "stop_market",
        }:
            price = None  # Not a Limit price, not zero, and not a fabricated fill.
        else:
            price = decimal(raw_price)
        timestamp = item.get("created_at")
        parsed = (
            parse_datetime(timestamp) if isinstance(timestamp, str) and "T" in timestamp else None
        )
        if parsed is not None and timezone.is_naive(parsed):
            raise InvalidProviderResponse("nobitex_order_timestamp_naive")
        return Order(
            order_id=str(item.get("id", item.get("order", ""))),
            client_order_id=str(item.get("clientOrderId") or fallback.get("client_order_id") or ""),
            symbol=symbol.upper(),
            side=str(item.get("type", fallback.get("side", "buy"))).lower(),
            order_type=execution,
            amount=amount,
            price=price,
            filled_amount=filled,
            average_price=decimal(item.get("averagePrice", 0), allow_zero=True) or None,
            status=mapped,
            created_at=parsed if parsed is not None else observed_at(timestamp),
            fee_amount=decimal(item["fee"], allow_zero=True)
            if item.get("fee") is not None
            else None,
            # Do not infer fee currency from side or display name.
            fee_asset=str(item["feeCurrency"]).upper() if item.get("feeCurrency") else None,
            filled_quote=None,  # totalPrice is not necessarily an executed quote amount.
        )

    def place_order(self, **intent):
        base, quote = intent["symbol"].split("/", 1)
        if str(intent["order_type"]).lower() != "limit":
            raise UnsupportedOperationError("Nobitex در این اتصال فقط Limit ایمن می‌پذیرد.")
        payload = self._request(
            "POST",
            "/market/orders/add",
            {
                "type": str(intent["side"]).lower(),
                "srcCurrency": base.lower(),
                "dstCurrency": quote.lower(),
                "amount": str(intent["amount"]),
                "price": str(intent["price"]),
                "execution": "limit",
                "clientOrderId": str(intent["client_order_id"]),
            },
            signed=True,
        )
        return self._nobitex_order(payload.get("order", payload), intent)

    def submit_live_market(self, intent):
        """Mainnet Market POST. Durable worker performs acceptance/balance checks first."""
        from django.conf import settings

        from apps.operations.acceptance import market_provider_acceptance

        from .market_wire import market_wire

        if (
            self.environment != "live"
            or not settings.LIVE_TRADING_ENABLED
            or not market_provider_acceptance(self.code)["accepted"]
        ):
            raise UnsupportedOperationError("nobitex_live_market_gate_closed")
        if self.credentials.get("auth_method") != "api_key":
            raise AuthenticationError("nobitex_live_market_scoped_key_required")
        payload = self._request(
            "POST", "/market/orders/add", market_wire(self.code, intent), signed=True
        )
        row = payload.get("order", {})
        if not isinstance(row, dict) or not row.get("id"):
            raise InvalidProviderResponse("nobitex_missing_market_order_id")
        return str(row["id"])

    def fetch_order_by_client_id(self, client_order_id):
        # Official contract only finds active orders; not-found is never proof of rejection.
        payload = self._request(
            "POST", "/market/orders/status", {"clientOrderId": client_order_id}, signed=True
        )
        receipt = self._nobitex_order(payload.get("order", payload))
        if receipt.client_order_id != client_order_id:
            raise InvalidProviderResponse("nobitex_client_id_mismatch")
        return receipt

    def recover_market_order(self, *, client_order_id, symbol, created_at, external_order_id=""):
        """Find terminal or open Market receipt with independent identity checks."""
        receipt = self.fetch_historical_order_by_client_id(
            client_order_id,
            symbol,
            created_at,
            external_order_id=external_order_id,
            include_linked_trades=True,
        )
        if receipt.order_type != "market" or (
            external_order_id and receipt.order_id != external_order_id
        ):
            raise InvalidProviderResponse("nobitex_recovery_identity_mismatch")
        if receipt.filled_quote is not None:
            return receipt
        return self.enrich_market_trade_receipt(receipt)

    def fetch_historical_order_by_client_id(
        self,
        client_order_id,
        symbol,
        created_at,
        *,
        external_order_id="",
        include_linked_trades=False,
    ):
        """Find an exact client ID or a previously acknowledged external ID after close.

        Bounded, read-only search. A miss or ambiguous match is never rejection.
        Require explicit provider identity and a real timestamp, not defaults.
        """
        if not client_order_id or timezone.is_naive(created_at):
            raise InvalidProviderResponse("nobitex_invalid_recovery_identity")
        base, quote = symbol.split("/", 1)
        params = {
            "status": "all",
            "tradeType": "spot",
            "details": 2,
            "srcCurrency": base.lower(),
            "dstCurrency": "rls" if quote == "IRT" else quote.lower(),
            "order": "-created_at",
            "pageSize": 50 if include_linked_trades else 100,
        }
        if include_linked_trades:
            # Official orders/list supports all trades embedded in each order
            # only with pageSize <= 50 and details=2. This is a read, not a write.
            params["includeTrades"] = "true"
        matches = []
        max_pages = 4 if include_linked_trades else 2
        for page in range(1, max_pages + 1):
            payload = self._request(
                "GET", "/market/orders/list", dict(params, page=page), signed=True
            )
            rows = payload.get("orders")
            if not isinstance(rows, list) or len(rows) > params["pageSize"]:
                raise InvalidProviderResponse("nobitex_invalid_recovery_history")
            for row in rows:
                if not isinstance(row, dict):
                    raise InvalidProviderResponse("nobitex_invalid_recovery_history")
                if external_order_id:
                    if str(row.get("id")) != external_order_id:
                        continue
                    if row.get("clientOrderId") and row["clientOrderId"] != client_order_id:
                        raise InvalidProviderResponse("nobitex_recovery_client_id_mismatch")
                elif row.get("clientOrderId") != client_order_id:
                    continue
                if (
                    not all(
                        row.get(k) is not None
                        for k in (
                            "id",
                            "type",
                            "execution",
                            "status",
                            "amount",
                            "matchedAmount",
                            "created_at",
                        )
                    )
                    or row.get("isMyOrder") is False
                ):
                    raise InvalidProviderResponse("nobitex_incomplete_recovery_receipt")
                raw_time = row["created_at"]
                stamp = parse_datetime(raw_time) if isinstance(raw_time, str) else None
                if stamp is None or timezone.is_naive(stamp):
                    raise InvalidProviderResponse("nobitex_invalid_recovery_timestamp")
                if (
                    not created_at - timedelta(seconds=5)
                    <= stamp
                    <= min(
                        timezone.now() + timedelta(seconds=5), created_at + timedelta(seconds=125)
                    )
                ):
                    raise InvalidProviderResponse("nobitex_recovery_timestamp_mismatch")
                # List results can report display names instead of ticker codes.
                # Only trust exact codes or documented aliases; never infer blindly.
                if not row.get("market"):
                    aliases = {
                        "BITCOIN": "BTC",
                        "ETHEREUM": "ETH",
                        "TETHER": "USDT",
                        "LITECOIN": "LTC",
                        "ریال": "IRT",
                        "﷼": "IRT",
                        "RLS": "IRT",
                    }
                    codes = [str(row.get(k, "")).upper() for k in ("srcCurrency", "dstCurrency")]
                    pair = "/".join(aliases.get(code, code) for code in codes)
                    if pair != symbol:
                        raise InvalidProviderResponse("nobitex_recovery_symbol_mismatch")
                    row = dict(row, market=pair)
                receipt = self._nobitex_order(row)
                if receipt.symbol != symbol:
                    raise InvalidProviderResponse("nobitex_recovery_symbol_mismatch")
                matches.append((receipt, row.get("trades")))
            if len(rows) < params["pageSize"]:
                break
        if len(matches) != 1:
            raise InvalidProviderResponse("nobitex_history_recovery_not_unique")
        receipt, trades = matches[0]
        if include_linked_trades and trades is not None:
            return self._enrich_linked_market_trade_receipt(receipt, trades)
        return receipt

    @staticmethod
    def _enrich_linked_market_trade_receipt(receipt, trades):
        """Use authenticated fills nested under an independently matched order.

        The parent order establishes identity; optional redundant identifiers
        must agree. Missing or incomplete fill data is never fabricated.
        """
        if receipt.order_type != "market" or not receipt.filled_amount:
            return receipt
        if not isinstance(trades, list):
            raise InvalidProviderResponse("nobitex_invalid_linked_trades")
        seen = set()
        filled = Decimal("0")
        total = Decimal("0")
        units = set()
        for trade in trades:
            if not isinstance(trade, dict):
                raise InvalidProviderResponse("nobitex_invalid_linked_trade")
            tid = str(trade.get("id") or "")
            if not tid or tid in seen:
                raise InvalidProviderResponse("nobitex_invalid_linked_trade_identity")
            if trade.get("orderId") is not None and str(trade["orderId"]) != receipt.order_id:
                raise InvalidProviderResponse("nobitex_linked_trade_order_mismatch")
            if trade.get("type") is not None and str(trade["type"]).lower() != receipt.side:
                raise InvalidProviderResponse("nobitex_linked_trade_side_mismatch")
            if trade.get("market") is not None:
                market = str(trade["market"]).replace("-", "/").upper()
                if market.endswith("/RLS"):
                    market = market[:-3] + "IRT"
                if market != receipt.symbol:
                    raise InvalidProviderResponse("nobitex_linked_trade_symbol_mismatch")
            seen.add(tid)
            filled += decimal(trade.get("amount"))
            total += decimal(trade.get("total"))
            units.add(str(trade.get("feeCurrency") or "").upper())
        if filled > receipt.filled_amount:
            raise InvalidProviderResponse("nobitex_linked_trade_fill_exceeds_order")
        if filled != receipt.filled_amount:
            return receipt
        # Without explicit, uniform fee units, retain the order's fee fields.
        if len(units) != 1 or not next(iter(units)):
            return replace(receipt, filled_quote=total)
        unit = next(iter(units))
        fee = sum((decimal(t.get("fee"), allow_zero=True) for t in trades), Decimal("0"))
        if receipt.fee_amount is not None and receipt.fee_amount != fee:
            raise InvalidProviderResponse("nobitex_trade_fee_mismatch")
        if receipt.fee_asset and receipt.fee_asset != unit:
            raise InvalidProviderResponse("nobitex_trade_fee_asset_mismatch")
        return replace(receipt, filled_quote=total, fee_amount=fee, fee_asset=unit)

    def enrich_market_trade_receipt(self, receipt):
        """Verify executed quote and optional fee unit from actual order-linked trades.

        The trades list covers only recent trades. Incomplete pages never establish
        totals, and an absent fee currency is retained as unknown.
        """
        if receipt.order_type != "market" or not receipt.filled_amount:
            return receipt
        base, quote = receipt.symbol.split("/", 1)
        params = {"srcCurrency": base.lower(), "dstCurrency": quote.lower(), "pageSize": 100}
        matched, seen = [], set()
        for page in range(1, 3):
            payload = self._request(
                "GET", "/market/trades/list", dict(params, page=page), signed=True
            )
            rows = payload.get("trades")
            if not isinstance(rows, list) or len(rows) > 100:
                raise InvalidProviderResponse("nobitex_invalid_trade_history")
            for row in rows:
                if not isinstance(row, dict):
                    raise InvalidProviderResponse("nobitex_invalid_trade_history")
                if str(row.get("orderId")) != receipt.order_id:
                    continue
                tid = str(row.get("id") or "")
                if not tid or tid in seen or str(row.get("type", "")).lower() != receipt.side:
                    raise InvalidProviderResponse("nobitex_invalid_trade_identity")
                if str(row.get("market", "")).replace("-", "/").upper() != receipt.symbol:
                    raise InvalidProviderResponse("nobitex_trade_symbol_mismatch")
                seen.add(tid)
                matched.append(row)
            if payload.get("hasNext") is not True:
                break
        filled = sum((decimal(row.get("amount")) for row in matched), Decimal("0"))
        if filled > receipt.filled_amount:
            raise InvalidProviderResponse("nobitex_trade_fill_exceeds_order")
        if filled != receipt.filled_amount:
            return receipt  # Partial/expired history: preserve existing unknown fields.
        total = sum((decimal(row.get("total")) for row in matched), Decimal("0"))
        units = {str(row.get("feeCurrency") or "").upper() for row in matched}
        # Do not sum fees in different assets or infer a unit.
        if len(units) != 1:
            return replace(receipt, filled_quote=total)
        unit = next(iter(units)) or None
        fee = sum((decimal(row.get("fee"), allow_zero=True) for row in matched), Decimal("0"))
        if receipt.fee_amount is not None and receipt.fee_amount != fee:
            raise InvalidProviderResponse("nobitex_trade_fee_mismatch")
        if unit and receipt.fee_asset and unit != receipt.fee_asset:
            raise InvalidProviderResponse("nobitex_trade_fee_asset_mismatch")
        return replace(
            receipt, filled_quote=total, fee_amount=fee, fee_asset=unit or receipt.fee_asset
        )

    def submit_sandbox_market(self, intent):
        from .market_wire import sandbox_market_intent

        if self.environment != "sandbox":
            raise UnsupportedOperationError("nobitex_market_probe_requires_sandbox")
        body = sandbox_market_intent(self.code, intent)
        payload = self._request("POST", "/market/orders/add", body, signed=True)
        row = payload.get("order", {})
        if not isinstance(row, dict) or not row.get("id"):
            raise InvalidProviderResponse("nobitex_missing_market_order_id")
        return str(row["id"])

    def read_sandbox_market(self, intent, order_id):
        from .market_wire import sandbox_market_intent

        if self.environment != "sandbox":
            raise UnsupportedOperationError("nobitex_market_probe_requires_sandbox")
        sandbox_market_intent(self.code, intent)
        # Explicit provider id readback; no re-submit after unknown result.
        receipt = self.fetch_order(order_id)
        if (
            receipt.order_id != str(order_id)
            or receipt.symbol != intent.symbol
            or receipt.side != intent.side
            or receipt.order_type != "market"
            or receipt.amount != intent.amount
            or (receipt.client_order_id and receipt.client_order_id != intent.client_order_id)
        ):
            raise InvalidProviderResponse("nobitex_market_receipt_mismatch")
        return {
            "status": str(receipt.status),
            "filled_base": str(receipt.filled_amount),
            "filled_quote": None,
            "average_price": str(receipt.average_price) if receipt.average_price else None,
        }

    def cancel_order(self, order_id):
        payload = self._request(
            "POST",
            "/market/orders/update-status",
            {"order": order_id, "status": "canceled"},
            signed=True,
        )
        return self._nobitex_order(payload.get("order", payload))

    def fetch_order(self, order_id):
        payload = self._request("POST", "/market/orders/status", {"id": order_id}, signed=True)
        return self._nobitex_order(payload.get("order", payload))

    def fetch_open_orders(self):
        orders = []
        for page in range(1, 3):
            payload = self._request(
                "GET",
                "/market/orders/list",
                {
                    "status": "open",
                    "tradeType": "spot",
                    "details": 2,
                    "page": page,
                    "pageSize": 100,
                },
                signed=True,
            )
            rows = payload.get("orders")
            if not isinstance(rows, list) or len(rows) > 100:
                raise InvalidProviderResponse("nobitex_open_orders_invalid")
            orders.extend(self._nobitex_order(item) for item in rows)
            if len(rows) < 100:
                break
        return orders

    def fetch_trade_history(self):
        payload = self._request("GET", "/market/trades/list", signed=True)
        return payload.get("trades", [])
