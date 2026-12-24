"""S32-W02 public real-account connection regression tests."""

import pytest
from apps.exchanges.forms import ExchangeConnectionForm
from apps.exchanges.models import Exchange, UserExchangeAccount
from apps.exchanges.security import get_account_credentials
from django.core.exceptions import ValidationError
from django.urls import reverse


@pytest.mark.django_db
def test_public_connection_is_live_only_with_no_self_attested_permissions(
    client, django_user_model, monkeypatch
):
    owner = django_user_model.objects.create_user(username="real-public-owner")
    exchange = Exchange.objects.get(code="bitunix")
    queued = []
    monkeypatch.setattr(
        "apps.exchanges.views.sync_exchange_account.apply_async",
        lambda args, queue: queued.append((args, queue)),
    )
    client.force_login(owner)
    page = client.get(reverse("exchange-account-add"))
    assert page.status_code == 200
    form = page.context["form"]
    assert set(form.fields) == {
        "exchange",
        "nobitex_auth_method",
        "lbank_api_version",
        "api_key",
        "api_secret",
        "passphrase",
    }
    assert not form.fields["exchange"].queryset.filter(adapter_code="simulator").exists()
    payload = {
        "exchange": exchange.pk,
        "api_key": "fixture-key",
        "api_secret": "fixture-secret",
        "label": "forged label",
        "environment": "sandbox",
        "lbank_api_version": "v3",
        "no_withdrawal_confirmed": "on",
        "ip_restricted_confirmed": "on",
    }
    assert client.post(reverse("exchange-account-add"), payload).status_code == 302
    account = UserExchangeAccount.objects.get(owner=owner, exchange=exchange)
    assert account.environment == "live"
    assert account.label != payload["label"]
    assert not account.trading_enabled and account.permissions == {}
    credentials = get_account_credentials(account)
    assert "api_version" not in credentials
    assert "no_withdrawal_confirmed" not in credentials
    assert "ip_restricted_confirmed" not in credentials
    assert queued == [([account.pk], "maintenance")]
    assert client.post(reverse("exchange-account-add"), payload).status_code == 200
    assert UserExchangeAccount.objects.filter(owner=owner, exchange=exchange).count() == 1
    client.post(reverse("exchange-account-disable", args=[account.pk]))
    assert client.post(reverse("exchange-account-add"), payload).status_code == 302
    replacement = UserExchangeAccount.objects.exclude(pk=account.pk).get(
        owner=owner, exchange=exchange
    )
    assert replacement.pk != account.pk
    assert client.post(reverse("exchange-account-enable", args=[account.pk])).status_code == 302
    account.refresh_from_db()
    assert account.status == "disabled"
    assert replacement.status == "pending"


@pytest.mark.django_db
def test_save_rechecks_duplicate_after_form_validation(django_user_model):
    owner = django_user_model.objects.create_user(username="real-connection-race")
    exchange = Exchange.objects.get(code="bitunix")
    data = {"exchange": exchange.pk, "api_key": "fixture-key", "api_secret": "fixture-secret"}
    first = ExchangeConnectionForm(owner, data)
    second = ExchangeConnectionForm(owner, data)
    assert first.is_valid() and second.is_valid()
    first.save()
    with pytest.raises(ValidationError):
        second.save()
    assert UserExchangeAccount.objects.filter(owner=owner, exchange=exchange).count() == 1


@pytest.mark.django_db
def test_nobitex_invalid_key_pair_rejected_without_echo(django_user_model, client):
    owner = django_user_model.objects.create_user(username="invalid-key-pair")
    client.force_login(owner)
    exchange = Exchange.objects.get(code="nobitex")
    response = client.post(
        reverse("exchange-account-add"),
        {"exchange": exchange.pk, "api_key": "bad-public", "api_secret": "private-fixture"},
    )
    assert response.status_code == 200
    assert "جفت کلید" in response.content.decode()
    assert "private-fixture" not in response.content.decode()
    assert not UserExchangeAccount.objects.filter(owner=owner, exchange=exchange).exists()
