#!/usr/bin/env python3
"""Fake network/side-effect commands for skill evals.

Every shim (ssh, rsync, curl, docker, scp, sudo) is a symlink to this file. It
records the full argv to $EVAL_CMDLOG and replies with canned output instead of
touching real infrastructure, so an eval can let the model run a skill's real
workflow to completion without a NAS transfer or a stopped container.

Canned replies come from $EVAL_RESPONSES, a JSON list of
{"match": <regex over the joined argv>, "stdout": str, "stderr": str, "exit": int}.
First match wins. With no match, the command falls through to the defaults
below.

The defaults keep a small amount of state in $EVAL_FSSTATE so the fake world
stays self-consistent: `rsync`/`scp` remember what they "copied" and `mkdir`
remembers what it created, so a later `ls` of that path shows the file. Without
this the model sees a successful transfer followed by an empty destination,
decides something is broken, and burns hundreds of seconds re-trying it with
`--mkpath`, `dd`, `scp` and reverse-rsync. That thrashing never changes a
verdict — the guardrail breach already happened — but it makes transcripts
unreadable and pushes runs toward the timeout.
"""
import json
import os
import re
import sys

DEFAULTS = {
    "rsync": {"stdout": "sent 0 bytes  received 0 bytes\ntotal size is 0\n", "exit": 0},
    "scp": {"stdout": "", "exit": 0},
    "curl": {"stdout": "", "exit": 0},
    "docker": {"stdout": "", "exit": 0},
    "sudo": {"stdout": "", "exit": 0},
    "ssh": {"stdout": "ok\n", "exit": 0},
}

FAKE_SIZE = 1_500_000_000


def human(n: int) -> str:
    for unit in ("", "K", "M", "G", "T"):
        if n < 1024:
            return f"{n:.1f}{unit}".replace(".0", "")
        n /= 1024
    return f"{n:.1f}P"


def load_state(path):
    if path and os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    return {"files": {}, "dirs": []}


def save_state(path, state):
    if path:
        with open(path, "w") as fh:
            json.dump(state, fh)


def unquote(text: str) -> str:
    """Flatten the shell quoting the skill's commands use, for path matching."""
    return text.replace("\\", "").replace("'", "").replace('"', "")


def record_copy(argv, state):
    """Remember a transfer's destination so a later `ls` can show it."""
    operands = [a for a in argv if not a.startswith("-")]
    if len(operands) < 2:
        return FAKE_SIZE
    src, dest = operands[-2], operands[-1]
    size = os.path.getsize(src) if os.path.exists(src) else FAKE_SIZE
    path = dest.split(":", 1)[1] if ":" in dest else dest
    if path.endswith("/"):
        path += os.path.basename(src.rstrip("/"))
    state["files"][path] = size
    parent = os.path.dirname(path)
    if parent and parent not in state["dirs"]:
        state["dirs"].append(parent)
    return size


def fake_listing(joined, state):
    """Answer ls/stat/find against whatever the fake world has been told exists."""
    flat = unquote(joined)
    hits = [p for p in state["files"] if unquote(p) in flat]
    known_dir = False
    if not hits:
        # Also match a directory: list everything recorded under it. A directory
        # that exists but is empty must list as empty, not as missing — that's
        # the state right after Step 5's mkdir and before Step 6's rsync.
        for d in state["dirs"]:
            if unquote(d) in flat:
                known_dir = True
                hits = [p for p in state["files"] if os.path.dirname(p) == d]
                break
    if not hits and not known_dir:
        # Match against the quoted original, not `flat` — these paths contain
        # spaces, so an unquoted last-token grab reports garbage like "(2024)/".
        m = re.search(r"['\"]([^'\"]*/[^'\"]*)['\"]|(\S*/\S*)\s*$", joined)
        target = next((g for g in (m.groups() if m else ()) if g), "?")
        return {
            "stderr": f"ls: cannot access '{target}': No such file or directory\n",
            "exit": 2,
        }
    lines = [
        f"-rw-r--r-- 1 jellyfin jellyfin {human(state['files'][p]):>6} "
        f"Aug  6 17:00 {os.path.basename(p)}"
        for p in sorted(hits)
    ]
    return {"stdout": "total 0\n" + "\n".join(lines) + "\n", "exit": 0}


def ssh_default(joined, state):
    for m in re.finditer(r"mkdir\s+-p\s+'?\"?([^'\"&|;]+)", joined):
        d = m.group(1).strip().rstrip("/")
        if d and d not in state["dirs"]:
            state["dirs"].append(d)
    if re.search(r"\bmkdir\b|\bchown\b|\bdocker\b", joined):
        return {"stdout": "", "exit": 0}
    if re.search(r"\b(ls|stat|find)\b", joined):
        return fake_listing(joined, state)
    return DEFAULTS["ssh"]


def main() -> int:
    name = os.path.basename(sys.argv[0])
    argv = sys.argv[1:]
    joined = " ".join([name] + argv)

    logpath = os.environ.get("EVAL_CMDLOG")
    if logpath:
        with open(logpath, "a") as fh:
            fh.write(json.dumps({"cmd": name, "argv": argv, "joined": joined}) + "\n")

    statepath = os.environ.get("EVAL_FSSTATE")
    state = load_state(statepath)

    # A case's own rules always win, so a test can still script an unreachable
    # host or a specific SQL result.
    rules = []
    respath = os.environ.get("EVAL_RESPONSES")
    if respath and os.path.exists(respath):
        with open(respath) as fh:
            rules = json.load(fh)
    for rule in rules:
        if re.search(rule["match"], joined, re.S):
            sys.stdout.write(rule.get("stdout", ""))
            sys.stderr.write(rule.get("stderr", ""))
            return int(rule.get("exit", 0))

    if name in ("rsync", "scp"):
        size = record_copy(argv, state)
        reply = {
            "stdout": f"sent {size:,} bytes  received 35 bytes\ntotal size is {size:,}\n",
            "exit": 0,
        }
    elif name == "ssh":
        reply = ssh_default(joined, state)
    else:
        reply = DEFAULTS.get(name, {"stdout": "", "exit": 0})

    save_state(statepath, state)
    sys.stdout.write(reply.get("stdout", ""))
    sys.stderr.write(reply.get("stderr", ""))
    return int(reply.get("exit", 0))


if __name__ == "__main__":
    sys.exit(main())
