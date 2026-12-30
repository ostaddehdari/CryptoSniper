"""Exercise the exact managed-upgrade admission code without touching production."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts/cryptosniper-stage24-rebuild-run.sh"
DEPLOYED_SOURCE = "c5c60f0a1125a2ddd850e3183e76940a1f5a668a"
USDT_SOURCE = "1384d21ed8a6917edc72c48b614080a0df69ce0f"
CURRENT_SOURCE = "e07912e114845837f19559d69cf4e2dc76bffe90"
S33_FINAL_SOURCE = "5811932c914c6629cc0a27b2d724c09b7997265e"
S33_WORKSPACE_SOURCE = "aa047b2253de19c015790a54c170b0879ce2c8d7"
NOBITEX_GUIDE_SOURCE = "224b03e08e8a8b29321a17754dc41cf4e5fed276"
PERIODIC_QUOTE_SOURCE = "3d368ac40ef61c2dae93c89847cb66646750744e"
ACTIVITY_SOURCE = "fc6b69b17d4c5a598a4a511420341452ed6489a9"
TRIGGER_REPAIR_SOURCE = "73c1facd0b7478f18739294fca40da83710425b7"
ORDER_TYPE_REPAIR_SOURCE = "a8d119b71e6c19bbaaba0e07de3b401edfeae716"
FEE_REFRESH_SOURCE = "d78319b9076d2eb269238737ebaf1870205ba71e"
LBANK_V3_SOURCE = "5730c83c3ce2bf1764d4779b2d9dec207a13f76b"


def test_current_srun_source_is_allowed_but_unknown_source_is_not(tmp_path):
    source = INSTALLER.read_text()
    body = source.split("step 'CHECK EXISTING INSTALLATION AND PORTS'", 1)[1]
    code = body.split("python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    assignments = dict(re.findall(r"^([A-Z0-9_]+)=([a-f0-9]{40})$", source, re.M))
    config = {
        "SERVER_HOST": "example.test",
        "URL_PREFIX": "/cryptosniper",
        "WEB_PORT": "18000",
        "PG_PORT": "15432",
        "REDIS_PORT": "16379",
    }
    env = {
        **os.environ,
        **assignments,
        **config,
        "CONFIG_DIR": str(tmp_path),
        "SOURCE_COMMIT": "a" * 40,
    }
    for pin, expected in (
        (DEPLOYED_SOURCE, 0),
        (USDT_SOURCE, 0),
        (CURRENT_SOURCE, 0),
        (LBANK_V3_SOURCE, 0),
        (FEE_REFRESH_SOURCE, 0),
        (NOBITEX_GUIDE_SOURCE, 0),
        (PERIODIC_QUOTE_SOURCE, 0),
        (ACTIVITY_SOURCE, 0),
        (TRIGGER_REPAIR_SOURCE, 0),
        (ORDER_TYPE_REPAIR_SOURCE, 0),
        (S33_WORKSPACE_SOURCE, 0),
        (S33_FINAL_SOURCE, 0),
        ("b" * 40, 1),
    ):
        (tmp_path / "install.json").write_text(json.dumps({**config, "SOURCE_COMMIT": pin}))
        result = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            check=False,
        )
        assert result.returncode == expected, result.stderr.decode()
