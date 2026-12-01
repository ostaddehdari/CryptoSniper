"""Read-only provider inventory is stable across repeated syncs for five adapters."""

from unittest.mock import patch

import pytest
from apps.exchanges.adapters import get_adapter
from apps.exchanges.models import Exchange, UserExchangeAccount
from apps.operations.external import observe_external_account
from apps.operations.models import ExternalObservation
from test_s29_contracts import FixtureTransport, fixture_for


@pytest.mark.django_db
@pytest.mark.parametrize("code", ["bitunix", "lbank", "nobitex", "weex", "ourbit"])
def test_five_provider_readonly_inventory_is_deduplicated(code, django_user_model):
    user = django_user_model.objects.create_user(username=f"inventory-{code}")
    exchange, _ = Exchange.objects.get_or_create(
        code=code, defaults={"name": code, "adapter_code": code}
    )
    account = UserExchangeAccount.objects.create(
        owner=user,
        exchange=exchange,
        label=f"{code}-fixture",
        environment="live",
        status="restricted",
        permissions={"can_read": True, "can_trade_spot": False, "can_withdraw": False},
        trading_enabled=False,
    )
    responses, credentials = fixture_for(code)
    adapter = get_adapter(code, credentials=credentials)
    adapter.transport = FixtureTransport(responses)
    adapter.fetch_trade_history = lambda: []
    with (
        patch("apps.operations.external.get_adapter", return_value=adapter),
        patch("apps.operations.external.get_account_credentials", return_value=credentials),
    ):
        assert observe_external_account(account) == "read_only_snapshot"
        first = list(
            ExternalObservation.objects.filter(account=account, kind="order").values_list(
                "external_id", flat=True
            )
        )
        assert len(first) == 1
        assert observe_external_account(account) == "read_only_snapshot"
    assert (
        list(
            ExternalObservation.objects.filter(account=account, kind="order").values_list(
                "external_id", flat=True
            )
        )
        == first
    )
    assert ExternalObservation.objects.filter(account=account, kind="asset").count() == 1
    assert ExternalObservation.objects.get(account=account, kind="order").payload["observed_open"]
