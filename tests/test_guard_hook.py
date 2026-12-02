import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / ".claude" / "hooks" / "guard_private.py"


def run(tool, **tool_input):
    p = subprocess.run([sys.executable, str(HOOK)], capture_output=True, text=True,
                       input=json.dumps({"tool_name": tool, "tool_input": tool_input}))
    return p.returncode, p.stderr


def bash(cmd):
    return run("Bash", command=cmd)


def test_block_cat_incoming():
    code, err = bash("cat data/incoming/x.pdf")
    assert code == 2 and err
    assert bash("ls data/incoming")[0] == 2
    assert run("Glob", pattern="data/incoming/*")[0] == 2


def test_block_web_upload_temp_dir():
    up = "/var/folders/ab/T/scrub-uploads-501"
    assert bash(f"ls {up}")[0] == 2
    assert bash(f"cat {up}/tmpx1/a.txt")[0] == 2
    assert run("Read", file_path=f"{up}/tmpx1/notes")[0] == 2
    assert run("Glob", pattern="**/*", path=f"/tmp/Scrub-Uploads-501")[0] == 2
    assert run("Grep", pattern="x", path=f"{up}/tmpx1")[0] == 2


def test_web_upload_dir_name_matches_hook():
    import pytest
    web = pytest.importorskip("scrub.web")
    assert bash(f"ls {web.default_upload_root()}")[0] == 2


def test_block_read_identity():
    assert run("Read", file_path="identity.yaml")[0] == 2
    assert run("Read", file_path="/abs/repo/identity.yaml")[0] == 2


def test_block_read_pdf_outside_scrubbed():
    assert run("Read", file_path="~/Downloads/labs.pdf")[0] == 2
    assert run("Read", file_path="/tmp/LABS.PDF")[0] == 2
    assert run("Read", file_path="data/other/x.pdf")[0] == 2


def test_block_pdftotext():
    assert bash("pdftotext ~/Downloads/labs.pdf")[0] == 2


def test_block_scrubbed_path_tricks():
    assert run("Read", file_path="data/scrubbed/../incoming/x.pdf")[0] == 2
    assert run("Read", file_path="data/scrubbed/../../x.pdf")[0] == 2
    assert run("Read", file_path=f"{ROOT}/data/scrubbed-evil/x.pdf")[0] == 2
    # Bash can't use the scrubbed allowance; use the Read tool.
    assert bash("cat data/scrubbed/x.pdf")[0] == 2


def test_allow_read_scrubbed_pdf():
    assert run("Read", file_path="data/scrubbed/report.pdf")[0] == 0
    assert run("Read", file_path=f"{ROOT}/data/scrubbed/sub/report.pdf")[0] == 0
    assert run("Glob", pattern="data/scrubbed/*.pdf")[0] == 0
    assert bash("ls data/scrubbed")[0] == 0


def test_block_scrub_chained():
    assert bash("scrub x.pdf; cat identity.yaml")[0] == 2
    assert bash("scrub x.pdf && cat y.pdf")[0] == 2
    assert bash("scrub $(cat identity.yaml)")[0] == 2


def test_allow_scrub():
    assert bash("scrub ~/Downloads/labs.pdf")[0] == 0
    assert bash(".venv/bin/scrub ~/Downloads/labs.pdf")[0] == 0
    assert bash(".venv/bin/scrub")[0] == 0


def test_allow_example_identity():
    assert run("Read", file_path="identity.example.yaml")[0] == 0


def test_allow_dev_commands():
    assert bash(".venv/bin/pytest -q tests/test_redact.py")[0] == 0
    assert bash("git status")[0] == 0


def test_allow_code_authoring_mentioning_private_names():
    src = "open('identity.yaml'); Path('x.pdf')"
    assert run("Write", file_path="src/scrub/identity.py", content=src)[0] == 0
    assert run("Edit", file_path="src/a.py", old_string="identity.yaml",
               new_string="x.pdf")[0] == 0


def test_fail_closed_on_bad_input():
    p = subprocess.run([sys.executable, str(HOOK)], input="not json",
                       capture_output=True, text=True)
    assert p.returncode == 2


def test_block_pack_identity_but_not_its_template():
    assert run("Read", file_path="identity-lease-on.yaml")[0] == 2
    assert run("Read", file_path="/abs/repo/identity-lease.yaml")[0] == 2
    assert run("Read", file_path="identity-lease-on.example.yaml")[0] == 0
    assert bash("scrub x.pdf --identity fake-person.yaml")[0] == 0
