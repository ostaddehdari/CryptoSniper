"""Provider-specific MARKET intent encoding. Never sends an HTTP request.

A quote budget is not a base-asset quantity. The durable Live order engine
still requires independent provider acceptance and reconciliation.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

from .adapters import UnsupportedOperationError
from .spot_base import decimal


@dataclass(frozen=True)
class MarketIntent:
    symbol: str
    side: str
    amount: Decimal
    amount_unit: str
    client_order_id: str
    reference_price: Decimal | None = None

    def __post_init__(self):
        if not re.fullmatch(r"[A-Z0-9_]{2,20}/[A-Z0-9]{2,20}", self.symbol):
            raise ValueError("invalid_market_symbol")
        if self.side not in {"buy", "sell"} or self.amount_unit not in {"base", "quote"}:
            raise ValueError("invalid_market_side_or_unit")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", self.client_order_id):
            raise ValueError("invalid_market_client_id")
        for field in ("amount", "reference_price"):
            value = getattr(self, field)
            if value is None and field == "reference_price":
                continue
            value = decimal(value)
            if value.adjusted() >= 16 or value.as_tuple().exponent < -16:
                raise ValueError("market_decimal_precision_out_of_range")
            object.__setattr__(self, field, value)


MARKET_TEST_MODES = {
    "nobitex": "sandbox_matching",
    "binance": "sandbox_matching",
    "lbank": "validation_only",
    "ourbit": "validation_only",
    "weex": "fixture_only",
    "bitunix": "fixture_only",
}


def bitunix_quote_market_wire(intent):
    """Explicit quote-value protocol documented for both Bitunix Market sides.

    A sell quote target is NOT a maximum base quantity. Keep this separate from
    the app's base-quantity sell engine; do not convert the user's intent.
    """
    if intent.amount_unit != "quote":
        raise UnsupportedOperationError("bitunix_market_quote_amount_required")
    return {
        "symbol": intent.symbol.replace("/", ""),
        "side": 2 if intent.side == "buy" else 1,
        "type": 2,
        "volume": format(intent.amount, "f"),
    }


def market_wire(provider, intent):
    """Build strict provider-specific parameters. Never infer a currency unit."""
    base, quote = intent.symbol.split("/")
    symbol = base + quote
    amount = format(intent.amount, "f")
    if provider == "nobitex":
        if intent.amount_unit != "base" or intent.reference_price is None:
            raise ValueError("nobitex_base_amount_and_reference_required")
        return {
            "type": intent.side,
            "srcCurrency": base.lower(),
            "dstCurrency": ("rls" if quote == "IRT" else quote.lower()),
            "amount": amount,
            "price": format(intent.reference_price, "f"),
            "execution": "market",
            "clientOrderId": intent.client_order_id,
        }
    if provider in {"binance", "ourbit", "weex", "lbank"}:
        required_unit = "quote" if intent.side == "buy" else "base"
        if intent.amount_unit != required_unit:
            raise ValueError("market_buy_requires_quote_sell_requires_base")
        if provider == "lbank":
            return {
                "symbol": f"{base}_{quote}".lower(),
                "type": f"{intent.side}_market",
                "price" if intent.side == "buy" else "amount": amount,
                "custom_id": intent.client_order_id,
            }
        return {
            "symbol": symbol,
            "side": intent.side.upper(),
            "type": "MARKET",
            "quoteOrderQty" if intent.side == "buy" else "quantity": amount,
            "newClientOrderId": intent.client_order_id,
        }
    if provider == "bitunix":
        # Official Spot docs specify quote volume on Market (including sells);
        # no safe base-quantity sell conversion or client order ID is documented.
        if intent.side != "buy" or intent.amount_unit != "quote":
            raise UnsupportedOperationError("bitunix_market_sell_unit_unverified")
        return bitunix_quote_market_wire(intent)
    raise UnsupportedOperationError("unsupported_market_provider")


def sandbox_market_intent(provider, intent):
    """Only BTC/USDT, small virtual funds, explicit reference, no Live writes."""
    if MARKET_TEST_MODES.get(provider) != "sandbox_matching":
        raise UnsupportedOperationError("provider_sandbox_matching_unavailable")
    if intent.symbol != "BTC/USDT" or intent.reference_price is None:
        raise ValueError("sandbox_probe_requires_btc_usdt_reference")
    notional = (
        intent.amount if intent.amount_unit == "quote" else intent.amount * intent.reference_price
    )
    if not Decimal("0") < notional <= Decimal("25"):
        raise ValueError("sandbox_probe_max_25_test_usdt")
    return market_wire(provider, intent)
