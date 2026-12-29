"""Manual buy/sell confirmation: local DB intents only; broker and providers are mocked."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from apps.accounts.security import STEP_UP_SESSION_KEY
from apps.exchanges.adapters import InvalidProviderResponse, Order, OrderStatus
from apps.exchanges.live_orders import _validate_receipt
from apps.exchanges.models import BalanceSnapshot, LiveSpotOrder
from apps.tradeplans.forms import ManualTradeForm
from apps.tradeplans.live_entry import entry_intent, signed_intent, verify_intent
from apps.tradeplans.models import TradePlan
from apps.tradeplans.service import create_draft
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from test_live_market_w07 import _live_account
from test_tradeplans_stage05 import payload

D = Decimal


def _data(account, market, side, kind="limit"):
    return payload(
        account,
        market,
        side=side,
        entry_mode=kind,
        capital="100",
        tp1="60000" if side == "short" else "70000",
        stop_loss="70000" if side == "short" else "60000",
    )


@pytest.mark.django_db
def test_sale_uses_base_balance_and_never_creates_order(django_user_model):
    owner = django_user_model.objects.create_user(username="sale-preview")
    account, market = _live_account(owner)
    BalanceSnapshot.objects.filter(exchange_account=account, asset=market.quote_asset).update(
        free_balance=0, total_balance=0
    )
    form = ManualTradeForm(owner, _data(account, market, "short"))
    assert form.is_valid(), form.errors
    plan, _ = create_draft(owner, form.cleaned_data)
    terms = plan.preview
    assert terms["order_side"] == "sell"
    assert terms["balance_asset"] == "BTC"
    assert D(terms["balance_required"]) == D(terms["quantity"]) == D("0.0015")
    assert D(terms["balance_remaining"]) == D("0.9985")
    assert not LiveSpotOrder.objects.exists()
    BalanceSnapshot.objects.filter(exchange_account=account, asset=market.base_asset).update(
        free_balance=D("0.0001"), total_balance=D("0.0001")
    )
    next_form = ManualTradeForm(owner, _data(account, market, "short"))
    assert next_form.is_valid(), next_form.errors
    with pytest.raises(ValidationError, match="BTC"):
        create_draft(owner, next_form.cleaned_data)
    assert not LiveSpotOrder.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize("kind", ["limit", "market"])
@override_settings(LIVE_TRADING_ENABLED=True)
def test_single_confirmation_binds_direction_and_queues_once(
    client, django_user_model, monkeypatch, side, kind
):
    owner = django_user_model.objects.create_user(username="confirm-" + side + kind)
    account, market = _live_account(owner)
    # Permit the isolated DB fixture only. Never touch actual provider acceptance.
    for name in (
        "apps.tradeplans.live_entry.require_approved_live_spot_provider",
        "apps.exchanges.live_orders.require_approved_live_spot_provider",
        "apps.exchanges.live_orders.require_approved_live_market_provider",
    ):
        monkeypatch.setattr(name, lambda account: None)
    monkeypatch.setattr(
        "apps.marketdata.feeds.get_quote",
        lambda market: {"price": "65000", "stale": False, "age_seconds": 1},
    )
    dispatched = []
    monkeypatch.setattr(
        "apps.tradeplans.views.live_spot_order.apply_async",
        lambda **kwargs: dispatched.append(kwargs["args"][0]),
    )
    # No actual network path is needed by this test; forbid adapter instantiation.
    monkeypatch.setattr(
        "apps.exchanges.live_orders.get_adapter",
        lambda *args, **kwargs: pytest.fail("unexpected live adapter"),
    )
    form = ManualTradeForm(owner, _data(account, market, side, kind))
    assert form.is_valid(), form.errors
    plan, _ = create_draft(owner, form.cleaned_data)
    client.force_login(owner)
    review_url = reverse("manual-live-preview", args=[plan.pk])
    submit_url = reverse("manual-live-submit", args=[plan.pk])
    response = client.get(review_url)
    assert response.status_code == 200
    token = response.context["token"]
    assert token
    intent = response.context["intent"]
    assert intent["side"] == ("sell" if side == "short" else "buy")
    assert not LiveSpotOrder.objects.exists()
    assert client.post(submit_url, {"preview_token": token}).status_code == 403
    assert not dispatched
    session = client.session
    session[STEP_UP_SESSION_KEY] = timezone.now().isoformat()
    session.save()
    assert client.post(submit_url, {"preview_token": token + "invalid"}).status_code == 302
    assert not LiveSpotOrder.objects.exists()
    assert client.post(submit_url, {"preview_token": token}).status_code == 302
    order = LiveSpotOrder.objects.get(account=account)
    assert order.side == intent["side"] and order.order_type == kind
    assert order.amount == intent["amount"]
    assert order.state == LiveSpotOrder.State.PENDING
    assert dispatched == [order.pk]
    plan.refresh_from_db()
    assert plan.status == TradePlan.Status.READY
    assert client.post(submit_url, {"preview_token": token}).status_code == 302
    assert LiveSpotOrder.objects.filter(account=account).count() == 1
    assert dispatched == [order.pk]


@pytest.mark.django_db
def test_sale_signature_rejects_changed_balance_and_expired_market(django_user_model, monkeypatch):
    owner = django_user_model.objects.create_user(username="sale-stale")
    account, market = _live_account(owner)
    monkeypatch.setattr(
        "apps.tradeplans.live_entry.require_approved_live_spot_provider", lambda account: None
    )
    form = ManualTradeForm(owner, _data(account, market, "short"))
    assert form.is_valid(), form.errors
    plan, _ = create_draft(owner, form.cleaned_data)
    intent = entry_intent(plan, allow_draft=True)
    token = signed_intent(plan, intent)
    with pytest.raises(ValidationError):
        verify_intent(plan, token, {**intent, "side": "buy"})
    BalanceSnapshot.objects.filter(exchange_account=account, asset=market.base_asset).update(
        free_balance=D("0.8"), total_balance=D("0.8")
    )
    with pytest.raises(ValidationError):
        verify_intent(plan, token, entry_intent(plan, allow_draft=True))
    market.synced_at = timezone.now() - timedelta(minutes=16)
    market.save(update_fields=["synced_at"])
    plan.refresh_from_db()
    with pytest.raises(ValidationError):
        entry_intent(plan, allow_draft=True)
    assert not LiveSpotOrder.objects.exists()


@pytest.mark.django_db
def test_limit_receipt_validation_and_owner_receipt_display(client, django_user_model):
    owner = django_user_model.objects.create_user(username="receipt-owner")
    other = django_user_model.objects.create_user(username="receipt-other")
    account, market = _live_account(owner)
    order = LiveSpotOrder.objects.create(
        owner=owner,
        account=account,
        market=market,
        client_order_id="fixture-client",
        external_order_id="fixture-receipt-123",
        side="sell",
        order_type="limit",
        amount=D("0.002"),
        price=D("65000"),
        filled_amount=D("0.001"),
        average_price=D("65000"),
        provider_fee_amount=D("0.065"),
        provider_fee_asset="USDT",
        state=LiveSpotOrder.State.PARTIAL,
    )
    receipt = Order(
        order_id=order.external_order_id,
        client_order_id=order.client_order_id,
        symbol=market.symbol,
        side="sell",
        order_type="limit",
        amount=order.amount,
        price=order.price,
        filled_amount=order.filled_amount,
        average_price=order.average_price,
        status=OrderStatus.PARTIAL,
        created_at=timezone.now(),
        fee_amount=order.provider_fee_amount,
        fee_asset=order.provider_fee_asset,
    )
    _validate_receipt(order, receipt)
    with pytest.raises(InvalidProviderResponse):
        _validate_receipt(order, replace(receipt, fee_amount=D("-1")))
    with pytest.raises(InvalidProviderResponse):
        _validate_receipt(order, replace(receipt, order_id="different-order"))
    assert order.remaining_amount == D("0.001")
    url = reverse("exchange-account-detail", args=[account.pk])
    client.force_login(other)
    assert client.get(url).status_code == 404
    client.force_login(owner)
    response = client.get(url)
    assert response.status_code == 200
    assert b"fixture-receipt-123" in response.content
    assert "آخرین رسید تأییدشده صرافی".encode() in response.content
    order.state = LiveSpotOrder.State.UNCERTAIN
    order.save(update_fields=["state"])
    assert "نتیجه نهایی هنوز تأیید نشده".encode() in client.get(url).content
