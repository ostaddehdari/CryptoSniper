"""Stage 28 report/export and backup integrity regressions."""

import hashlib
import json

import pytest
from apps.operations.backups import _verify_manifest, encrypt_file, prune_backups
from apps.reports.exports import safe_csv_cell


@pytest.mark.parametrize("payload", ["\ufeff=1+1", "\u200b+SUM(1,2)", "\t@cmd"])
def test_invisible_prefix_cannot_hide_spreadsheet_formula(payload):
    assert safe_csv_cell(payload).startswith("'")


def test_restore_requires_matching_encrypted_and_plaintext_checksums(settings, tmp_path):
    source = tmp_path / "dump"
    source.write_bytes(b"synthetic PGDMP - no credentials")
    archive = tmp_path / "cryptosniper-daily-20261129T000000Z.csbk"
    plaintext_sha = encrypt_file(source, archive, "correct horse battery staple")
    manifest = {
        "archive": archive.name,
        "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "plaintext_sha256": plaintext_sha,
    }
    archive.with_suffix(".csbk.json").write_text(json.dumps(manifest))
    assert _verify_manifest(archive, plaintext_sha) == manifest
    with pytest.raises(ValueError, match="checksum"):
        _verify_manifest(archive, "0" * 64)
    manifest["archive_sha256"] = "0" * 64
    archive.with_suffix(".csbk.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="checksum"):
        _verify_manifest(archive, plaintext_sha)


def test_retention_cannot_remove_every_backup(tmp_path):
    with pytest.raises(ValueError, match="at least one"):
        prune_backups(tmp_path, keep_daily=0)
