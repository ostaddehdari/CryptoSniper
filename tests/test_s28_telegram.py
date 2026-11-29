"""Historical messages stay in Inbox; repeated revisions do not execute."""

from unittest.mock import patch

import pytest
from apps.signals.models import SignalSource, TelegramAccount, TelegramChannel
from apps.signals.telegram_ingestion import ingest_telegram_message


@pytest.mark.django_db
def test_archive_and_duplicate_edited_message_never_auto_execute(django_user_model):
    owner = django_user_model.objects.create_user(username="s28-telegram")
    account = TelegramAccount.objects.create(owner=owner)
    source = SignalSource.objects.create(owner=owner, method="telegram", name="S28")
    channel = TelegramChannel.objects.create(
        owner=owner,
        account=account,
        source=source,
        peer_id=-100281,
        title="Archive",
        automation=TelegramChannel.Automation.FULL_AUTO,
    )
    text = "BTC/USDT ENTRY 65000 TARGET 70000 STOP LOSS 60000 LONG"
    with patch("apps.signals.telegram_ingestion._try_full_auto_paper") as execute:
        first = ingest_telegram_message(channel.pk, 12, text, ingestion_kind="archive")
        duplicate = ingest_telegram_message(channel.pk, 12, text, edited=True)
    assert first["created"] and duplicate["created"] is False
    assert duplicate["revised"] is False
    execute.assert_not_called()
    channel.refresh_from_db()
    assert channel.live_message_id == 12
