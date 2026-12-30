"""Read-only account readiness keeps scope evidence separate from Live launch gates."""

import pytest
from apps.exchanges.models import Exchange, UserExchangeAccount
from apps.exchanges.security import set_account_credentials
from django.test import override_settings
from django.urls import reverse


@pytest.mark.django_db
@pytest.mark.parametrize("provider", ["nobitex", "bitunix"])
@override_settings(LIVE_TRADING_ENABLED=False)
def test_read_only_account_does_not_imply_trade_scope(client, django_user_model, provider):
    owner = django_user_model.objects.create_user(username=f"readiness-{provider}")
    account = UserExchangeAccount(
        owner=owner,
        exchange=Exchange.objects.get(adapter_code=provider),
        label="readiness-test",
        environment="live",
        status="connected",
        trading_enabled=False,
        permissions={"can_read": True, "can_trade_spot": None, "can_withdraw": None},
    )
    set_account_credentials(account, {"api_key": "fixture", "api_secret": "fixture"})
    account.save()
    client.force_login(owner)
    path = reverse("api-exchange-account", args=[account.pk])
    response = client.get(path)
    assert response.status_code == 200
    live = response.json()["live"]
    assert live["read_authenticated"] is True
    assert live["spot_scope_verified"] is False
    assert live["limit_ready"] is False and live["market_ready"] is False
    assert "spot_scope_unverified" in {item["code"] for item in live["blockers"]}
    assert "server_disabled" in {item["code"] for item in live["blockers"]}
    assert "provider_recovery_unverified" in {item["code"] for item in live["blockers"]}
    market_codes = {item["code"] for item in live["market_specific_blockers"]}
    assert "market_unaccepted" in market_codes
    assert ("market_not_implemented" in market_codes) == (provider == "bitunix")
    if provider == "nobitex":
        assert "nobitex_key_management_token_only" in {item["code"] for item in live["blockers"]}
        detail = client.get(reverse("exchange-account-detail", args=[account.pk]))
        assert detail.status_code == 200
        assert b"https://apidocs.nobitex.ir/api_key/api-key-guide" in detail.content

    account.permissions = {"can_read": True, "can_trade_spot": True, "can_withdraw": False}
    account.save(update_fields=["permissions"])
    live = client.get(path).json()["live"]
    assert live["read_authenticated"] is True
    assert live["spot_scope_verified"] is True
    assert live["account_trading_enabled"] is False
    assert live["provider_accepted"] is False
    assert live["limit_ready"] is False and live["market_ready"] is False

    account.status = "disabled"
    account.save(update_fields=["status"])
    live = client.get(path).json()["live"]
    assert live["read_authenticated"] is False
    assert live["spot_scope_verified"] is False
    assert live["limit_ready"] is False and live["market_ready"] is False


def test_missing_evidence_rejects_blank_and_non_string_items():
    from apps.operations.acceptance import _complete, _missing

    required = {"permission_scope", "operator_review"}
    evidence = {"permission_scope": " ", "operator_review": 42}
    assert _missing(evidence, required) == ["operator_review", "permission_scope"]
    assert not _complete(evidence, required)
    assert _complete({"permission_scope": "ref-a", "operator_review": "ref-b"}, required)
