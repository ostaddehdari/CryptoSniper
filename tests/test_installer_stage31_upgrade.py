"""Regression for the exact managed production predecessor, no system changes."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

INSTALLER = Path(__file__).resolve().parents[1] / "scripts/cryptosniper-stage24-rebuild-run.sh"
VERIFIED_PREDECESSOR = "6c129c0d9da4781a47361a32a90943f3483bff0a"


@pytest.mark.parametrize(
    ("source", "mismatched_config", "allowed"),
    [
        (VERIFIED_PREDECESSOR, False, True),
        ("7b1fe7316cfd7b7f4a0838e3f309f5d0eb84c5eb", False, True),
        ("0fe20647af0a133e1384ca1eff4c446146f05bf1", False, True),
        ("0fe20647af0a133e1384ca1eff4c446146f05bf1", True, False),
        ("a9b4838003ca0290a94a8203b0ad488bacc23d41", False, True),
        ("a9b4838003ca0290a94a8203b0ad488bacc23d41", True, False),
        ("dfb49ba4d1c185f37bda50997a595abf3f6a6a5d", False, True),
        ("10fa859a995f6b65727f0c757fb2b993c392922a", False, True),
        ("0" * 40, False, False),
        (VERIFIED_PREDECESSOR, True, False),
    ],
)
def test_existing_managed_source_guard(tmp_path, source, mismatched_config, allowed):
    installer = INSTALLER.read_text()
    # Execute the exact embedded guard against a temporary install.json; no installer runs.
    guard = (
        installer.split("step 'CHECK EXISTING INSTALLATION AND PORTS'\n", 1)[1]
        .split("python3 - <<'PY'\n", 1)[1]
        .split("\nPY\n", 1)[0]
    )
    pins = dict(re.findall(r"^([A-Z0-9_]+)=([0-9a-f]{40})$", installer, re.M))
    config = {
        "SERVER_HOST": "example.invalid",
        "URL_PREFIX": "/cryptosniper",
        "WEB_PORT": "18881",
        "PG_PORT": "15432",
        "REDIS_PORT": "16379",
    }
    (tmp_path / "install.json").write_text(
        json.dumps(
            {
                **config,
                "SOURCE_COMMIT": source,
                "WEB_PORT": "18882" if mismatched_config else config["WEB_PORT"],
            }
        )
    )
    env = {
        **os.environ,
        **pins,
        **config,
        "CONFIG_DIR": str(tmp_path),
        "SOURCE_COMMIT": "f" * 40,
    }
    result = subprocess.run(
        [sys.executable, "-c", guard], env=env, capture_output=True, text=True, check=False
    )
    assert (result.returncode == 0) == allowed, result.stderr
    assert (tmp_path / "install.json").is_file()
