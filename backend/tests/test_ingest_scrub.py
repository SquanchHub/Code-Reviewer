"""B-4 scrub: detect-secrets per file plus file-name rules. Every fake secret here is built at
test time from fragments and SHA-256 output, so no secret-shaped literal is committed (F10)."""

import hashlib
import string

import pytest

from app.graph.citations import split_lines
from app.ingest.scrub import filename_rule, scrub_file, scrub_files

ALNUM = string.ascii_letters + string.digits
UPPER = string.ascii_uppercase + "234567"


def fake(label: str, alphabet: str, n: int) -> str:
    out, i = "", 0
    while len(out) < n:
        out += "".join(alphabet[b % len(alphabet)]
                       for b in hashlib.sha256(f"{label}:{i}".encode()).digest())  # fmt: skip
        i += 1
    return out[:n]


AWS_ID = "AK" + "IA" + fake("aws-id", UPPER, 16)
AWS_SECRET = fake("aws-secret", ALNUM + "+/", 40)
GH_TOKEN = "gh" + "p_" + fake("gh", ALNUM, 36)
PASSWORD = fake("pw", ALNUM, 18)
PEM_BEGIN = "-----BEGIN " + "RSA PRIVATE" + " KEY-----"
PEM_END = "-----END " + "RSA PRIVATE" + " KEY-----"
PEM_BODY = [fake(f"pem-{i}", ALNUM + "+/", 64) for i in range(4)]
PLANTED = [AWS_ID, AWS_SECRET, GH_TOKEN, PASSWORD, *PEM_BODY]

SETTINGS_PY = f'''"""Backup settings."""

AWS_ACCESS_KEY_ID = "{AWS_ID}"
AWS_SECRET_ACCESS_KEY = "{AWS_SECRET}"
BUCKET = "notes-backup"  # nothing secret here
'''

CLIENT_PY = f'''def push(payload):
    # temporary token for testing: {GH_TOKEN}
    return payload
'''

DB_PY = f'''def connect():
    password = "{PASSWORD}"
    return password
'''

KEY_PY = "\n".join(["DEPLOY_KEY = '''", PEM_BEGIN, *PEM_BODY, PEM_END, "'''", "x = 1", ""])

CLEAN_PY = '''def plan_week(user):
    """Return the plan. Nothing here is a secret: lorem ipsum dolor sit amet."""
    return {"user": user, "week": [1, 2, 3]}
'''


@pytest.fixture(scope="module")
def scrubbed():
    return scrub_files({
        "app/settings.py": SETTINGS_PY,
        "app/client.py": CLIENT_PY,
        "app/db.py": DB_PY,
        "app/keys.py": KEY_PY,
        "app/plan.py": CLEAN_PY,
    })  # fmt: skip


def test_no_planted_value_survives(scrubbed):
    everything = "\n".join(r.content for r in scrubbed.values())
    for value in PLANTED:
        assert value not in everything
    assert GH_TOKEN[4:] not in everything  # the token body, not just its "ghp" prefix


def test_values_replaced_in_place_with_their_type(scrubbed):
    s = scrubbed["app/settings.py"]
    assert 'AWS_ACCESS_KEY_ID = "[REDACTED:AWS Access Key]"' in s.content
    assert "AWS_SECRET_ACCESS_KEY = \"[REDACTED:" in s.content
    assert 'BUCKET = "notes-backup"  # nothing secret here' in s.content
    assert s.redaction_count == 2
    assert {t for _, t in s.findings} >= {"AWS Access Key"}
    client = scrubbed["app/client.py"].content
    assert "    # temporary token for testing: [REDACTED:GitHub Token]" in client
    assert '    password = "[REDACTED:Secret Keyword]"' in scrubbed["app/db.py"].content


def test_findings_never_contain_values(scrubbed):
    report = repr([r.findings for r in scrubbed.values()])
    assert not any(v in report for v in PLANTED)


def test_private_key_block_redacted_line_by_line(scrubbed):
    r = scrubbed["app/keys.py"]
    lines = split_lines(r.content)
    assert lines[0] == "DEPLOY_KEY = '''"
    assert lines[1:7] == ["[REDACTED:Private Key]"] * 6  # BEGIN, 4 body lines, END
    assert lines[7:] == ["'''", "x = 1"]
    assert r.redaction_count == 1


@pytest.mark.parametrize("path", ["app/settings.py", "app/client.py", "app/db.py", "app/keys.py"])
def test_line_numbers_do_not_change(scrubbed, path):
    original = {"app/settings.py": SETTINGS_PY, "app/client.py": CLIENT_PY,
                "app/db.py": DB_PY, "app/keys.py": KEY_PY}[path]  # fmt: skip
    assert len(split_lines(scrubbed[path].content)) == len(split_lines(original))


def test_clean_file_is_unchanged(scrubbed):
    r = scrubbed["app/plan.py"]
    assert (r.content, r.redaction_count, r.findings) == (CLEAN_PY, 0, [])


@pytest.mark.parametrize(
    ("path", "rule"),
    [(".env", "env file"), ("backend/.env.local", "env file"), (".env.example", "env file"),
     ("certs/server.pem", "pem file"), ("id_rsa", "ssh key file"),
     ("keys/id_rsa.pub", "ssh key file"), ("tls/private.key", "key file")],
)  # fmt: skip
def test_filename_rules_redact_the_whole_file(path, rule):
    text = f"DB_PASS{'WORD'}={PASSWORD}\nAPI_TOKEN={fake('tok', ALNUM, 30)}\n"
    r = scrub_file(path, text)
    assert (r.content, r.redaction_count) == (f"[REDACTED:{rule}]\n", 1)
    assert filename_rule(path) == rule


@pytest.mark.parametrize("path", ["environment.py", "app/keys.py", "monkey.py", "README.md"])
def test_filename_rules_do_not_match_ordinary_files(path):
    assert filename_rule(path) is None


def test_crlf_input_keeps_line_count():
    text = f'a = 1\r\npassword = "{PASSWORD}"\r\nb = 2\r\n'
    r = scrub_file("cfg.py", text)
    assert r.content == 'a = 1\npassword = "[REDACTED:Secret Keyword]"\nb = 2\n'
