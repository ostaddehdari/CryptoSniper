"""Create an exact-source, hash-pinned Stage31 deployment candidate without changing Live gates."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist"
MAPPING_SOURCE = ".github/workflows/release-stage24-rebuild.yml"
SOURCE_INSTALLER = "scripts/cryptosniper-stage24-rebuild-run.sh"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def main():
    pin = git("rev-parse", "HEAD")
    if pin != os.environ["GITHUB_SHA"]:
        raise SystemExit("Checkout does not match workflow SHA")
    OUT.mkdir(exist_ok=True)
    archive = OUT / f"CryptoSniper-Stage31-{pin[:12]}.zip"
    installer = OUT / "cryptosniper-stage31-run.sh"
    subprocess.run(
        ["git", "archive", "--format=zip", "--prefix=CryptoSniper/", "-o", str(archive), pin],
        cwd=ROOT,
        check=True,
    )
    mapping = git("show", f"{pin}:{MAPPING_SOURCE}")
    blob_paths = dict(re.findall(r"'(__BLOB_[A-Z0-9_]+__)': blob\('([^']+)'\)", mapping))
    if len(blob_paths) < 40:
        raise SystemExit("Incomplete trusted-blob mapping")
    substitutions = {
        "__SOURCE_COMMIT__": pin,
        "__STAGE24_ARCHIVE_SHA256__": hashlib.sha256(archive.read_bytes()).hexdigest(),
        **{key: git("rev-parse", f"{pin}:{path}") for key, path in blob_paths.items()},
    }
    contents = git("show", f"{pin}:{SOURCE_INSTALLER}")
    for token, replacement in substitutions.items():
        if token not in contents:
            raise SystemExit(f"Missing installer token: {token}")
        contents = contents.replace(token, replacement)
    if re.search(r"__[A-Z0-9_]+__", contents):
        raise SystemExit("Unresolved installer token")
    installer.write_text(contents + "\n")
    installer.chmod(0o700)
    hashes = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (archive, installer)
    }
    (OUT / "SHA256SUMS.txt").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in hashes.items())
    )
    (OUT / "build-report.json").write_text(
        json.dumps(
            {"source_commit": pin, "sha256": hashes, "live_trading_approved": False},
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n"
    )
    print(f"Stage31 deployment candidate from {pin}: {archive.name}")


if __name__ == "__main__":
    main()
