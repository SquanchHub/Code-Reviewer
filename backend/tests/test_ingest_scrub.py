"""B-4 scrub: detect-secrets per file plus file-name rules. Every fake secret here is built at
test time from fragments and SHA-256 output, so no secret-shaped literal is committed (F10)."""

import ast
import hashlib
import json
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
     ("keys/id_rsa.pub", "ssh key file"), ("tls/private.key", "key file"),
     (".ENV", "env file"), ("PROD.KEY", "key file"), ("certs/Server.PEM", "pem file"),
     ("ID_RSA", "ssh key file")],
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


# ---------------------------------------------------------------- review of !11 (regressions)


def test_repeated_secret_is_redacted_on_every_line():
    # detect-secrets reports a repeated secret once per file; every copy must still go.
    text = f'A = "{AWS_ID}"\nB = "{AWS_ID}"\n# copy: {AWS_ID}\n'
    r = scrub_file("cfg.py", text)
    assert AWS_ID not in r.content
    assert r.content.count("[REDACTED:AWS Access Key]") == 3
    assert r.redaction_count == 3
    assert [line for line, _ in r.findings] == [1, 2, 3]


def test_every_private_key_block_is_redacted():
    block = [PEM_BEGIN, *PEM_BODY, PEM_END]
    r = scrub_file("keys.txt", "\n".join([*block, "between", *block, ""]))
    assert not any(v in r.content for v in PEM_BODY)
    assert "BEGIN" not in r.content and "between" in r.content
    assert r.redaction_count == 2


def test_short_password_repeated_only_where_it_is_a_value():
    short = fake("short-pw", ALNUM, 7)
    text = f'password = "{short}"\nbackup = "{short}"\n# {short} in prose stays\n'
    r = scrub_file("cfg.py", text)
    lines = split_lines(r.content)
    assert lines[0] == 'password = "[REDACTED:Secret Keyword]"'
    assert lines[1] == 'backup = "[REDACTED:Secret Keyword]"'
    assert lines[2] == f"# {short} in prose stays"


@pytest.mark.parametrize(
    ("path", "line"),
    [("package-lock.json", f'{{"resolved": "{AWS_ID}"}}'),  # lock file
     ("static/logo.svg", f'<svg data-k="{AWS_ID}"/>'),  # "non-text" extension
     ("api/swagger.yaml", f"key: {AWS_ID}"),  # swagger file
     ("app/cfg.py", f'K = "{AWS_ID}"  # pragma: allowlist secret')],  # uploader opt-out
)  # fmt: skip
def test_filters_that_skip_files_or_lines_are_off(path, line):
    r = scrub_file(path, line + "\n")
    assert AWS_ID not in r.content and r.redaction_count == 1


PARSE_CASES = {
    "short password": f'def f():\n    password = "{fake("p", ALNUM, 7)}"\n    return password\n',
    "lone key header": f'HEADER = "{PEM_BEGIN}"\n\ndef ok():\n    return 1\n',
    "key in triple quotes": KEY_PY,
    "key as concatenated literals": "KEY = (\n" + "".join(
        f'    "{part}\\n"\n' for part in [PEM_BEGIN, *PEM_BODY, PEM_END]) + ")\nx = 1\n",
    "settings": SETTINGS_PY,
    "token in comment": CLIENT_PY,
}  # fmt: skip


@pytest.mark.parametrize("name", list(PARSE_CASES))
def test_scrubbed_python_still_parses(name):
    source = PARSE_CASES[name]
    ast.parse(source)
    r = scrub_file("m.py", source)
    ast.parse(r.content)  # a SyntaxError here would break the Feature Graph for this file
    assert r.redaction_count >= 1
    assert not any(v in r.content for v in PLANTED)
    assert len(split_lines(r.content)) == len(split_lines(source))


def test_lone_key_header_does_not_swallow_following_code():
    r = scrub_file("m.py", PARSE_CASES["lone key header"])
    assert split_lines(r.content)[2:] == ["def ok():", "    return 1"]


# ------------------------------------------------------- second review of !11 (regressions)

PUTTY_HEADER = "PuTTY-User-Key-" + "File-2: ssh-rsa"
PUTTY_PUBLIC = [fake(f"ppk-pub-{i}", ALNUM + "+/", 64) for i in range(2)]
PUTTY_PRIVATE = [fake(f"ppk-priv-{i}", ALNUM + "+/", 64) for i in range(3)]
PUTTY_MAC = fake("ppk-mac", "0123456789abcdef", 40)
PUTTY_LINES = [
    PUTTY_HEADER, "Encryption: none", "Comment: deploy", "Public-Lines: 2", *PUTTY_PUBLIC,
    "Private-Lines: 3", *PUTTY_PRIVATE, f"Private-MAC: {PUTTY_MAC}",
]  # fmt: skip


def test_putty_key_body_and_mac_are_redacted():
    text = "\n".join([*PUTTY_LINES, "after = 1", ""])
    r = scrub_file("deploy.ppk", text)
    assert not any(v in r.content for v in [*PUTTY_PRIVATE, PUTTY_MAC])
    lines = split_lines(r.content)
    assert len(lines) == len(split_lines(text))
    assert lines[7:10] == ["[REDACTED:Private Key]"] * 3
    assert lines[10] == "Private-MAC: [REDACTED:Private Key]"
    assert lines[-1] == "after = 1"  # the block ends at Private-MAC
    assert r.redaction_count == 1


def test_putty_key_in_python_string_still_parses():
    source = "PPK = (\n" + "".join(f'    "{line}\\n"\n' for line in PUTTY_LINES) + ")\nx = 1\n"
    ast.parse(source)
    r = scrub_file("keys.py", source)
    ast.parse(r.content)
    assert not any(v in r.content for v in [*PUTTY_PRIVATE, PUTTY_MAC])
    assert len(split_lines(r.content)) == len(split_lines(source))


NAME_SECRET = "load_" + fake("name-secret", ALNUM, 20)
NAME_PY = f'''from svc import {NAME_SECRET}

def {NAME_SECRET}():
    return 1

password = "{NAME_SECRET}"
x = {NAME_SECRET}()  # was {NAME_SECRET}
'''


def test_secret_equal_to_python_names_keeps_the_code_parseable():
    ast.parse(NAME_PY)
    r = scrub_file("m.py", NAME_PY)
    ast.parse(r.content)
    lines = split_lines(r.content)
    assert lines[0] == f"from svc import {NAME_SECRET}"
    assert lines[2] == f"def {NAME_SECRET}():"
    assert lines[5] == 'password = "[REDACTED:Secret Keyword]"'
    assert lines[6] == f"x = {NAME_SECRET}()  # was [REDACTED:Secret Keyword]"  # comment copy goes


def test_names_are_only_spared_in_python_files():
    text = NAME_PY.replace("password", "secret")
    r = scrub_file("notes.txt", text)
    assert NAME_SECRET not in r.content


# -------------------------------------------------------- third review of !11 (PuTTY, one line)

PUTTY_ONE_LINE = "\\n".join(PUTTY_LINES) + "\\n"  # escaped newlines, as written in source


def test_putty_key_in_single_line_python_string_is_redacted():
    source = f'PPK = "{PUTTY_ONE_LINE}"\nx = 1\n'
    ast.parse(source)
    r = scrub_file("keys.py", source)
    ast.parse(r.content)
    assert not any(v in r.content for v in [*PUTTY_PRIVATE, PUTTY_MAC])
    assert all(v in r.content for v in PUTTY_PUBLIC)  # the public key is not a secret
    assert "Private-MAC: [REDACTED:Private Key]" in r.content
    assert split_lines(r.content)[1] == "x = 1"
    assert r.redaction_count == 1


def test_putty_key_in_single_line_json_value_is_redacted():
    text = json.dumps({"name": "deploy", "key": "\n".join(PUTTY_LINES) + "\n"}) + "\n"
    r = scrub_file("deploy.json", text)
    data = json.loads(r.content)
    assert data["name"] == "deploy"
    assert not any(v in r.content for v in [*PUTTY_PRIVATE, PUTTY_MAC])
    assert len(split_lines(r.content)) == len(split_lines(text))
