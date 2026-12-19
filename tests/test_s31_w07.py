"""Regression of manual TP4, owner-scoped Spot USDT, and chart delta."""

import uuid
from decimal import Decimal

import pytest
from apps.exchanges.models import Asset, BalanceSnapshot
from apps.tradeplans.forms import ManualTradeForm
from apps.tradeplans.service import approve_plan, create_draft
from apps.trading.execution import dispatch_paper
from apps.trading.intent import queue_paper_trade
from django.urls import reverse
from django.utils import timezone
from test_tradeplans_stage05 import payload, setup_paper


@pytest.mark.django_db
def test_tp4_snapshot_and_paper_exit_plan(django_user_model):
    owner = django_user_model.objects.create_user(username="w07-tp4")
    account, market = setup_paper(owner)
    data = payload(
        account,
        market,
        tp2="72000",
        tp3="74000",
        tp4="76000",
        percentage_trailing=True,
        trailing_trigger="tp4",
        capital="500",
    )
    form = ManualTradeForm(owner, data)
    assert form.is_valid(), form.errors
    plan, _ = create_draft(owner, form.cleaned_data)
    plan = approve_plan(owner, plan.pk, plan.revision)
    assert plan.tp4 == Decimal("76000")
    assert [t["share_percent"] for t in plan.approved_snapshot["targets"]] == [
        "10",
        "10",
        "10",
        "70",
    ]
    trade, _ = queue_paper_trade(owner, plan.pk, request_key=uuid.uuid4())
    assert dispatch_paper(trade.orders.get().outbox.pk)["status"] == "filled"
    assert list(trade.targets.values_list("position", flat=True)) == [1, 2, 3, 4]
    assert trade.protection.trigger_target == 4
    assert sum(trade.targets.values_list("allocated_quantity", flat=True)) == trade.quantity
    invalid = ManualTradeForm(owner, {**data, "tp3": ""})
    assert not invalid.is_valid() and "tp4" in invalid.errors


@pytest.mark.django_db
def test_account_spot_usdt_not_margin_or_other_user(client, django_user_model):
    owner = django_user_model.objects.create_user(username="w07-balance")
    stranger = django_user_model.objects.create_user(username="w07-other")
    account, _ = setup_paper(owner)
    asset = Asset.objects.get(symbol="USDT")
    BalanceSnapshot.objects.create(
        exchange_account=account,
        asset=asset,
        wallet_scope="spot",
        free_balance=Decimal("12"),
        locked_balance=Decimal("3"),
        total_balance=Decimal("15"),
        captured_at=timezone.now(),
    )
    client.force_login(owner)
    url = reverse("api-exchange-account", args=[account.pk])
    reply = client.get(url)
    assert reply.status_code == 200
    balance = reply.json()["spot_usdt"]
    assert Decimal(balance["free"]) == 12 and Decimal(balance["locked"]) == 3
    assert Decimal(balance["total"]) == 15
    assert not balance["stale"]
    assert not reply.json()["live"]["market_supported"]
    client.force_login(stranger)
    assert client.get(url).status_code == 404


def test_nobitex_read_market_receipt_without_inventing_limit_price():
    from apps.exchanges.adapters import OrderStatus, UnsupportedOperationError
    from apps.exchanges.nobitex import NobitexAdapter

    receipt = NobitexAdapter._nobitex_order(
        {
            "id": 1234,
            "market": "BTC-USDT",
            "type": "buy",
            "execution": "Market",
            "price": "market",
            "amount": "0.01",
            "matchedAmount": "0.01",
            "averagePrice": "65000",
            "status": "Done",
            "created_at": "2026-12-19T12:30:00+00:00",
            "clientOrderId": "fixture-1",
        }
    )
    assert receipt.symbol == "BTC/USDT" and receipt.status == OrderStatus.FILLED
    assert receipt.order_type == "market" and receipt.price is None
    assert receipt.average_price == Decimal("65000")
    assert receipt.filled_amount == Decimal("0.01")
    assert receipt.created_at.isoformat() == "2026-12-19T12:30:00+00:00"
    # A parsed historical market receipt does NOT grant authorization for writes.
    with pytest.raises(UnsupportedOperationError):
        NobitexAdapter(environment="sandbox").place_order(
            symbol="BTC/USDT",
            order_type="market",
            side="buy",
            amount=Decimal("0.01"),
        )
