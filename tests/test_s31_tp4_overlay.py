"""Four target levels remain visible for an explicitly managed external trade."""

from decimal import Decimal

import pytest
from apps.exchanges.models import (
    Asset,
    BalanceSnapshot,
    Exchange,
    ExchangeMarket,
    UserExchangeAccount,
)
from apps.marketdata.chart import _external_overlay
from apps.operations.models import ExternalObservation, ExternalTradePolicy
from apps.portfolio.api_stage24 import _external_row
from apps.portfolio.forms import ExternalTradePolicyForm
from django.utils import timezone


@pytest.mark.django_db
def test_external_policy_four_targets_are_validated_and_shown(django_user_model):
    owner = django_user_model.objects.create_user(username="s31-four-targets")
    exchange, _ = Exchange.objects.get_or_create(
        code="bitunix", defaults={"name": "Bitunix", "adapter_code": "bitunix"}
    )
    base, _ = Asset.objects.get_or_create(symbol="BTC")
    quote, _ = Asset.objects.get_or_create(symbol="USDT")
    market = ExchangeMarket.objects.create(
        exchange=exchange,
        symbol="BTC/USDT",
        base_asset=base,
        quote_asset=quote,
        market_type="spot",
        active=True,
        amount_step=Decimal("0.0001"),
    )
    account = UserExchangeAccount.objects.create(
        owner=owner,
        exchange=exchange,
        label="spot",
        environment="live",
        status="connected",
        trading_enabled=True,
        permissions={"can_read": True, "can_trade_spot": True, "can_withdraw": False},
    )
    BalanceSnapshot.objects.create(
        exchange_account=account,
        asset=base,
        free_balance="1",
        locked_balance="0",
        total_balance="1",
        captured_at=timezone.now(),
    )
    item = ExternalObservation.objects.create(
        account=account,
        kind="fill",
        external_id="BTCUSDT:filled-1",
        payload={
            "symbol": "BTCUSDT",
            "side": "buy",
            "status": "filled",
            "price": "65000",
            "filled_amount": "0.1",
        },
    )
    data = {
        "entry_price": "65000",
        "remaining_amount": "0.1",
        "stop_loss": "62000",
        "tp1": "67000",
        "tp2": "69000",
        "tp3": "71000",
        "tp4": "73000",
        "trailing_enabled": "on",
        "trailing_trigger": "4",
        "trailing_distance_percent": "1",
        "confirmed": "on",
    }
    form = ExternalTradePolicyForm(data, item=item)
    assert form.is_valid(), form.errors
    invalid = ExternalTradePolicyForm({**data, "tp3": ""}, item=item)
    assert not invalid.is_valid()
    assert "tp4" in invalid.errors
    policy = ExternalTradePolicy.objects.create(
        observation=item,
        market=market,
        entry_price="65000",
        remaining_amount="0.1",
        stop_loss="62000",
        effective_stop="62000",
        tp1="67000",
        tp2="69000",
        tp3="71000",
        tp4="73000",
        trailing_trigger=4,
    )
    assert policy.trailing_trigger == 4
    assert [level["kind"] for level in _external_overlay(owner, item.pk)["levels"]] == [
        "entry",
        "tp1",
        "tp2",
        "tp3",
        "tp4",
        "sl",
    ]
    assert _external_row(item)["tp"] == [
        "67000.0000000000000000",
        "69000.0000000000000000",
        "71000.0000000000000000",
        "73000.0000000000000000",
    ]
