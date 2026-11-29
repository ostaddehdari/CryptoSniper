"""Stage 28: auth boundaries and credential output are hostile-input safe."""


import pytest
from apps.exchanges.adapters import PermissionReport
from apps.exchanges.security import CredentialVault
from apps.exchanges.services import permission_payload
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.urls import reverse


@pytest.mark.django_db
def test_step_up_is_limited_and_logout_invalidates_session(client, django_user_model):
    cache.clear()
    user = django_user_model.objects.create_user(username="s28-auth", password="good-password")
    client.force_login(user)
    session_key = client.session.session_key
    for _ in range(5):
        assert client.post(reverse("security-step-up"), {"password": "wrong"}).status_code == 200
    assert (
        client.post(reverse("security-step-up"), {"password": "good-password"}).status_code == 429
    )
    assert client.post(reverse("logout")).status_code == 302
    assert client.session.session_key != session_key


def test_permission_report_never_echoes_provider_secret_or_account_reference():
    report = PermissionReport(
        True,
        True,
        False,
        False,
        True,
        "private-account-reference",
        ("read_only", "api_key=CANARY-SECRET", "CANARY-SECRET"),
    )
    payload = permission_payload(report)
    assert payload["notes"] == ["read_only"]
    assert "CANARY-SECRET" not in str(payload)
    assert "private-account-reference" not in str(payload)


def test_malformed_vault_ciphertext_is_validation_failure(settings):
    from types import SimpleNamespace

    settings.EXCHANGE_CREDENTIAL_KEYS = ["1:MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="]
    account = SimpleNamespace(
        owner_id=1,
        exchange=SimpleNamespace(code="bitunix"),
        credential_key_version=1,
        credentials_encrypted="!!!not-base64!!!",
    )
    with pytest.raises(ValidationError):
        CredentialVault().decrypt(account)
