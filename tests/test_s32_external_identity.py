"""Read-only identity and observation tests; no exchange requests."""

import uuid
from decimal import Decimal

import pytest
from apps.exchanges.models import LiveSpotOrder
from apps.operations.external import _save_generic
from apps.operations.models import ExternalObservation
from apps.portfolio.api_stage24 import _rows
from django.core.exceptions import ValidationError
from test_tradeplans_stage05 import setup_paper


@pytest.mark.django_db
def test_provider_id_survives_missing_client_id_without_duplicate(django_user_model):
    owner = django_user_model.objects.create_user(username="external-id-owner")
    account, market = setup_paper(owner)
    payload = {
        "symbol": market.symbol,
        "order_id": "provider-fixture",
        "client_order_id": "client-fixture",
        "status": "open",
        "side": "buy",
        "amount": "0.001",
        "price": "65000",
    }
    old = ExternalObservation.objects.create(
        account=account,
        kind="order",
        external_id=f"{market.symbol}:client-fixture",
        payload=payload,
    )
    observed = _save_generic(account, "order", dict(payload, client_order_id=""))
    assert observed.pk == old.pk
    assert ExternalObservation.objects.filter(account=account, kind="order").count() == 1
    with pytest.raises(ValidationError):
        _save_generic(account, "order", dict(payload, order_id=""))

    order = LiveSpotOrder.objects.create(
        owner=owner,
        account=account,
        market=market,
        request_key=uuid.uuid4(),
        client_order_id="site-fixture",
        external_order_id="provider-fixture",
        side="buy",
        order_type="limit",
        amount=Decimal("0.001"),
        price=Decimal("65000"),
        state="open",
    )
    rows = _rows(owner, "all")
    assert any(row["key"] == f"live:{order.pk}" and row["receipt_verified"] for row in rows)
    assert all(row["key"] != f"external:{old.pk}" for row in rows)

    other = django_user_model.objects.create_user(username="external-id-other")
    other_account, _ = setup_paper(other)
    independent = _save_generic(other_account, "order", payload)
    assert independent.pk != old.pk
    assert all(row["key"] != f"external:{independent.pk}" for row in _rows(owner, "all"))
