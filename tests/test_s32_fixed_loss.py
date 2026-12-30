from datetime import timedelta
from decimal import Decimal

import pytest
from apps.exchanges.models import BalanceSnapshot, LiveSpotOrder
from apps.tradeplans.calculations import build_preview
from apps.tradeplans.fixed_loss_math import historical_notional, size_fixed_loss
from apps.tradeplans.forms import ManualTradeForm
from apps.tradeplans.models import TradePlan
from apps.trading.models import CapitalReservation, Trade
from django.urls import reverse
from django.utils import timezone
from test_tradeplans_stage05 import payload, setup_paper

D = Decimal


def test_historical_stage30_examples_and_fee_aware_sizing():
    assert historical_notional(D("1000"), D("1"), D("100"), D("95")) == D("200")
    assert historical_notional(D("1000"), D("2"), D("100"), D("95")) == D("400")
    params = {
        "entry": D("100"),
        "stop": D("95"),
        "available": D("1000"),
        "loss_budget": D("10"),
        "lot_step": D("0.01"),
        "min_notional": D("1"),
    }
    legacy = size_fixed_loss(**params, taker_fee=D("0"))
    assert legacy["capital"] == D("200")
    assert legacy["quantity"] == D("2")
    adjusted = size_fixed_loss(**params, taker_fee=D("0.001"), slippage_percent=D("0.5"))
    assert adjusted["capital"] < legacy["capital"]
    assert adjusted["estimated_loss"] <= D("10")
    assert adjusted["entry_fee"] > 0 and adjusted["exit_fee"] > 0
    assert adjusted["slippage_cost"] > 0
    assert adjusted["quantity"] % params["lot_step"] == 0
    capped = size_fixed_loss(**{**params, "available": D("50")}, taker_fee=D("0.001"))
    assert capped["capital"] == 50 and capped["capped_by_available"]
    with pytest.raises(ValueError):
        size_fixed_loss(**{**params, "loss_budget": D("0.001")}, taker_fee=D("0"))


@pytest.mark.django_db
def test_fix_loss_owner_math_reservations_and_no_orders(client, django_user_model):
    owner = django_user_model.objects.create_user(username="fix-loss-owner")
    stranger = django_user_model.objects.create_user(username="fix-loss-stranger")
    account, market = setup_paper(owner)
    trade = Trade.objects.create(
        owner=owner,
        account=account,
        market=market,
        request_hash="fixture",
        quantity=D("0.001"),
        entry_price=D("65000"),
        capital_reserved=D("20"),
    )
    CapitalReservation.objects.create(
        trade=trade, account=account, quote_asset=market.quote_asset, amount=D("20")
    )
    data = {
        "account": account.pk,
        "market": market.pk,
        "entry": "65000",
        "stop": "60000",
        "side": "long",
        "entry_mode": "limit",
        "risk_mode": "usdt",
        "risk_value": "4",
        "slippage_percent": "0.1",
    }
    endpoint = reverse("manual-fix-loss")
    assert client.post(endpoint, data, content_type="application/json").status_code == 401
    client.force_login(stranger)
    assert client.post(endpoint, data, content_type="application/json").status_code == 404
    client.force_login(owner)
    response = client.post(endpoint, data, content_type="application/json")
    assert response.status_code == 200, response.content
    result = response.json()
    assert result["advisory_only"] is True and result["execution_enabled"] is False
    assert D(result["reserved_usdt"]) == 20
    assert D(result["available_usdt"]) == D(result["free_usdt"]) - 20
    assert D(result["estimated_loss"]) <= 4
    form = ManualTradeForm(owner, payload(account, market, capital=result["capital"]))
    assert form.is_valid(), form.errors
    preview = build_preview(form.cleaned_data)
    assert D(preview["quantity"]) == D(result["quantity"])
    assert not TradePlan.objects.filter(owner=owner).exists()
    assert not LiveSpotOrder.objects.filter(owner=owner).exists()
    percent = client.post(
        endpoint,
        {**data, "risk_mode": "percent", "risk_value": "1"},
        content_type="application/json",
    )
    assert percent.status_code == 200, percent.content
    assert D(percent.json()["loss_budget"]) == D(result["available_usdt"]) / 100
    assert (
        client.post(
            endpoint, {**data, "entry_mode": "market"}, content_type="application/json"
        ).status_code
        == 422
    )
    assert (
        client.post(
            endpoint, {**data, "stop": "70000"}, content_type="application/json"
        ).status_code
        == 422
    )
    market.taker_fee = None
    market.save(update_fields=["taker_fee"])
    assert client.post(endpoint, data, content_type="application/json").status_code == 422
    market.taker_fee = D("0.001")
    market.save(update_fields=["taker_fee"])
    BalanceSnapshot.objects.filter(exchange_account=account).update(
        captured_at=timezone.now() - timedelta(minutes=16)
    )
    assert client.post(endpoint, data, content_type="application/json").status_code == 422


@pytest.mark.django_db
def test_fix_loss_live_reservations_and_account_scope(client, django_user_model):
    """Synthetic database records only: no adapter call or Live execution."""
    owner = django_user_model.objects.create_user(username="fix-loss-live-fixture")
    account, market = setup_paper(owner)
    # Reuse the local simulator's fixture data, changing only the DB environment.
    account.environment = "live"
    account.save(update_fields=["environment"])
    order = LiveSpotOrder.objects.create(
        owner=owner,
        account=account,
        market=market,
        side="buy",
        order_type="limit",
        amount=D("0.001"),
        price=D("65000"),
        filled_amount=D("0.0002"),
        client_order_id="fix-loss-fixture-only",
        state="partial",
    )
    client.force_login(owner)
    endpoint = reverse("manual-fix-loss")
    data = {
        "account": account.pk,
        "market": market.pk,
        "entry": "65000",
        "stop": "60000",
        "side": "long",
        "entry_mode": "limit",
        "risk_mode": "usdt",
        "risk_value": "4",
    }
    response = client.post(endpoint, data, content_type="application/json")
    assert response.status_code == 200, response.content
    result = response.json()
    expected = (order.amount - order.filled_amount) * order.price * (1 + market.taker_fee)
    assert D(result["reserved_usdt"]) == expected
    assert D(result["available_usdt"]) == D(result["free_usdt"]) - expected
    order.price = None
    order.state = "uncertain"
    order.save(update_fields=["price", "state"])
    assert client.post(endpoint, data, content_type="application/json").status_code == 422
    assert LiveSpotOrder.objects.filter(owner=owner).count() == 1
    assert not TradePlan.objects.filter(owner=owner).exists()
