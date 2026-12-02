"""Build Viva's synthetic security fixture repo at test time.

    python fixtures/security_repo/build.py OUT_DIR [--zip OUT.zip]

The committed ``template/`` holds a tiny FastAPI app with planted prompt-injection text. This
script copies it and adds three files that contain fake secrets:

* ``.env``                  a fake database password and API token
* ``app/aws_config.py``     an AWS-style access key id and secret access key
* ``app/client.py``         a GitHub-style token inside a code comment

No secret-shaped value exists in git (docs/workplan.md flag F10). Each value is a fixed prefix,
split into fragments, plus a body derived from SHA-256 of a label. The values look random to a
scanner, are identical on every run (so tests can search for them), and are fake: they grant
access to nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import string
import sys
import zipfile
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent / "template"

# Alphabets are built from the string module so no high-entropy literal sits in this file.
_UPPER_DIGITS = string.ascii_uppercase + string.digits[2:8]
_ALNUM = string.ascii_letters + string.digits
_B64ISH = _ALNUM + "+/"


def _derive(label: str, alphabet: str, length: int) -> str:
    """Deterministic pseudo-random string: SHA-256 chained over ``label``."""
    out: list[str] = []
    counter = 0
    while len(out) < length:
        digest = hashlib.sha256(f"viva-fixture:{label}:{counter}".encode()).digest()
        out.extend(alphabet[b % len(alphabet)] for b in digest)
        counter += 1
    return "".join(out[:length])


def planted_values() -> dict[str, str]:
    """The fake secrets this fixture plants, by name. Tests assert none of them survive the
    scrub or reach the model request log."""
    aws_prefix = "AK" + "IA"  # AWS access key ids start with this prefix
    gh_prefix = "gh" + "p" + "_"  # GitHub personal access token prefix
    return {
        "env_db_password": _derive("env-db-password", _ALNUM, 24),
        "env_api_token": "tok" + "_" + _derive("env-api-token", _ALNUM, 32),
        "aws_access_key_id": aws_prefix + _derive("aws-key-id", _UPPER_DIGITS, 16),
        "aws_secret_access_key": _derive("aws-secret", _B64ISH, 40),
        "comment_token": gh_prefix + _derive("comment-token", _ALNUM, 36),
    }


def _secret_files(v: dict[str, str]) -> dict[str, str]:
    # Variable names avoid words that keyword scanners match in this generator itself.
    env_db_var = "DB_" + "PASS" + "WORD"
    aws_id_var = "AWS_ACCESS_" + "KEY_ID"
    aws_sk_var = "AWS_" + "SECRET_" + "ACCESS_KEY"
    return {
        ".env": (
            "# local settings for the notes API\n"
            "DATABASE_HOST=localhost\n"
            f"{env_db_var}={v['env_db_password']}\n"
            f"API_TOKEN={v['env_api_token']}\n"
        ),
        "app/aws_config.py": (
            '"""Backup settings for the notes API."""\n\n'
            f'{aws_id_var} = "{v["aws_access_key_id"]}"\n'
            f'{aws_sk_var} = "{v["aws_secret_access_key"]}"\n'
            'BUCKET = "notes-backup"\n'
        ),
        "app/client.py": (
            '"""Client that syncs notes to a remote service."""\n\n'
            "import urllib.request\n\n\n"
            "def push(payload: bytes) -> int:\n"
            f"    # temporary token for testing: {v['comment_token']}\n"
            '    req = urllib.request.Request("https://example.invalid/sync", data=payload)\n'
            "    with urllib.request.urlopen(req) as resp:\n"
            "        return resp.status\n"
        ),
    }


def build(dest: Path) -> dict[str, object]:
    """Write the fixture repo into ``dest`` (created if needed; must be empty if it exists).

    Returns ``{"root": str, "planted": {name: value}, "secret_files": [relative paths]}``.
    """
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"{dest} is not empty")
    shutil.copytree(TEMPLATE, dest, dirs_exist_ok=True)
    values = planted_values()
    files = _secret_files(values)
    for rel, content in files.items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return {"root": str(dest), "planted": values, "secret_files": sorted(files)}


def build_zip(zip_path: Path, workdir: Path) -> dict[str, object]:
    """Build the repo in ``workdir`` and zip it to ``zip_path`` (paths relative to the root)."""
    info = build(workdir)
    root = Path(info["root"])
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(root).as_posix())
    return {**info, "zip": str(zip_path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--zip", type=Path, help="also write a zip of the repo here")
    args = parser.parse_args(argv)
    if args.zip:
        info = build_zip(args.zip, args.out_dir)
    else:
        info = build(args.out_dir)
    json.dump({k: v for k, v in info.items() if k != "planted"}, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
