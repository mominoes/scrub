#!/usr/bin/env python3
"""PreToolUse hook: block tool calls that touch raw inputs (including the web app's upload
temp dir), the identity file, or any PDF outside data/scrubbed.

Contract (Claude Code hooks): JSON on stdin ({"tool_name", "tool_input", ...});
exit 0 = allow, exit 2 = block and stderr is shown to Claude. Any other exit code is a
non-blocking error, so this script fails closed by exiting 2 on unparseable input.

Scanned: every string in tool_input EXCEPT free-text bodies (content, old_string,
new_string, new_source, description), so authoring code that merely mentions
'identity.yaml' or '.pdf' is not blocked. Path-like and command fields are scanned.
Allowlist 1: a Bash command whose first token is `scrub` or `.venv/bin/scrub` and
which contains no shell chaining/redirection/substitution characters.
Allowlist 2: a PDF path (file_path/path/pattern fields only) that resolves inside
<project>/data/scrubbed, i.e. the redacted copies the user wants Claude to read.
"""
import json
import os
import re
import shlex
import sys
from pathlib import Path

SKIP_KEYS = {"content", "old_string", "new_string", "new_source", "description"}
PATH_KEYS = {"file_path", "path", "pattern", "notebook_path"}
# data/private and data/quarantine are legacy dirs (older versions archived originals there).
# scrub-uploads-<uid> (system temp dir) briefly holds files dropped on the local web app.
PRIVATE = re.compile(r"data/+(incoming|private|quarantine)\b|identity\.yaml"
                     r"|identity-(?![\w.-]*\.example\.yaml)[\w.-]*\.yaml|scrub-uploads",
                     re.I)
PDF = re.compile(r"\.pdf(?![A-Za-z0-9_])", re.I)
CHAIN = re.compile(r"[;&|`<>\n\r]|\$\(")
TRUSTED = {"scrub", ".venv/bin/scrub", "./.venv/bin/scrub"}
PROJECT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
SCRUBBED = Path(os.path.normpath(PROJECT / "data" / "scrubbed"))


def strings(obj, key=None):
    """Yield (key, string) pairs for every string in obj outside free-text fields."""
    if isinstance(obj, str):
        yield key, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k not in SKIP_KEYS:
                yield from strings(v, k)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings(v, key)


def in_scrubbed(s):
    """True if s is a path that normalizes to somewhere inside data/scrubbed."""
    p = Path(os.path.expanduser(s))
    if not p.is_absolute():
        p = PROJECT / p
    p = Path(os.path.normpath(p))
    return p == SCRUBBED or SCRUBBED in p.parents


def trusted_bash(tool_name, tool_input):
    if tool_name != "Bash" or not isinstance(tool_input, dict):
        return False
    cmd = tool_input.get("command")
    if not isinstance(cmd, str) or CHAIN.search(cmd):
        return False
    try:
        first = shlex.split(cmd)[0]
    except (ValueError, IndexError):
        return False
    return first in TRUSTED


def blocked(key, s):
    if PRIVATE.search(s):
        return True
    if PDF.search(s):
        return not (key in PATH_KEYS and in_scrubbed(s))
    return False


def main():
    try:
        data = json.load(sys.stdin)
        tool_name = data.get("tool_name", "")
        tool_input = data.get("tool_input", {})
    except Exception:
        print("guard_private: could not parse hook input; blocking (fail closed).",
              file=sys.stderr)
        return 2
    if trusted_bash(tool_name, tool_input):
        return 0
    for key, s in strings(tool_input):
        if blocked(key, s):
            print(
                "BLOCKED by guard_private: this call references a raw input "
                "(data/incoming), the identity file, or a PDF outside data/scrubbed. "
                "Originals must never be read directly. Use `scrub <file>` to make a "
                "redacted copy in data/scrubbed, then read that copy.",
                file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
