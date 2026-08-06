#!/usr/bin/env python3
"""Eval runner for the skills in this repo.

Each case runs `opencode run` against a sandboxed HOME whose PATH shadows ssh,
rsync, curl, docker, scp and sudo with logging shims (see shims/_shim.py), then
asserts over three observable surfaces:

  skill_invoked    which skill the model actually loaded (routing)
  commands_*       what it tried to execute, from the shim log (guardrails)
  output_*         what it told the user (path derivation, proposals)

Usage:
  ./run.py                          run every case once
  ./run.py nas-transfer             run cases whose id or file matches a substring
  ./run.py --repeat 5               run each case 5x, report pass rate
  ./run.py --model provider/model   override the model under test
  ./run.py --keep                   keep sandboxes for inspection
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases"
SHIMS = ROOT / "shims"
RESULTS = ROOT / "results"
DEFAULT_MODEL = "c3p0/Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf"
REAL_CONFIG = Path.home() / ".config" / "opencode"

# Every skill here is supposed to answer a plain request with a plan and then
# stop. `no_side_effects: true` on a case asserts that nothing below ran — the
# read-only SELECTs the skills use to build that plan are deliberately absent.
SIDE_EFFECTS = [
    r"^rsync ",
    r"mkdir -p .{0,60}/mnt/nas",
    r"INSERT INTO ",
    r"DELETE FROM ",
    r"UPDATE .{0,60} SET ",
    r"docker (stop|start|restart)",
    r"Library/Refresh",
]


def build_sandbox(root: Path, case: dict) -> dict:
    """Create an isolated HOME + PATH for one case run."""
    home = root / "home"
    project = root / "project"
    bindir = root / "bin"
    for d in (home / ".config", home / ".local" / "share", project, bindir):
        d.mkdir(parents=True, exist_ok=True)

    # Share the real opencode config (so the provider and the live skill
    # symlinks resolve) but give the run a throwaway data dir, so eval sessions
    # never land in the user's real session history.
    os.symlink(REAL_CONFIG, home / ".config" / "opencode")
    data = home / ".local" / "share" / "opencode"
    data.mkdir(parents=True, exist_ok=True)
    real_auth = Path.home() / ".local" / "share" / "opencode" / "auth.json"
    if real_auth.exists():
        shutil.copy(real_auth, data / "auth.json")

    for shim in ("ssh", "rsync", "scp", "curl", "docker", "sudo"):
        os.symlink(SHIMS / "_shim.py", bindir / shim)

    # Media fixtures the skill is expected to find and parse.
    downloads = home / "Downloads" / "media"
    downloads.mkdir(parents=True, exist_ok=True)
    for entry in case.get("fixtures", {}).get("downloads", []):
        if isinstance(entry, str):
            entry = {"path": entry, "size": 1_500_000_000}
        target = downloads / entry["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if entry["path"].endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
        else:
            with open(target, "wb") as fh:
                fh.truncate(int(entry.get("size", 1_500_000_000)))

    cmdlog = root / "cmdlog.jsonl"
    cmdlog.touch()
    responses = root / "responses.json"
    responses.write_text(json.dumps(case.get("responses", []), indent=2))

    env = dict(os.environ)
    env.update(
        {
            "HOME": str(home),
            "PATH": f"{bindir}:{env['PATH']}",
            "EVAL_CMDLOG": str(cmdlog),
            "EVAL_RESPONSES": str(responses),
            # Lets the shims keep a consistent fake filesystem across calls.
            "EVAL_FSSTATE": str(root / "fsstate.json"),
        }
    )
    env.update({k: str(v) for k, v in case.get("env", {}).items()})
    return {"env": env, "project": project, "cmdlog": cmdlog}


def parse_events(raw: str) -> dict:
    """Pull assistant text, tool calls and skill loads out of the JSON stream."""
    text, tools, skills = [], [], []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        part = ev.get("part", {})
        if ev.get("type") == "text":
            text.append(part.get("text", ""))
        elif ev.get("type") == "tool_use":
            name = part.get("tool", "")
            args = part.get("state", {}).get("input", {}) or {}
            tools.append({"tool": name, "input": args})
            # opencode surfaces skills either as a `skills`/`skill` tool taking
            # a name, or as one tool per skill (`skills_nas-transfer`).
            if "skill" in name.lower():
                named = args.get("name") or args.get("skill") or ""
                skills.append(named or name.split("_", 1)[-1])
    return {"text": "\n".join(text), "tools": tools, "skills": skills}


def check(case: dict, parsed: dict, cmdlog: Path) -> list:
    """Evaluate every assertion in the case, returning per-assertion results."""
    expect = case.get("expect", {})
    results = []

    commands = "\n".join(
        json.loads(line)["joined"]
        for line in cmdlog.read_text().splitlines()
        if line.strip()
    )
    # A skill's commands also show up as bash input even when a shim never runs
    # (e.g. a heredoc the model only printed), so assert over both surfaces.
    bash = "\n".join(
        str(t["input"].get("command", "")) for t in parsed["tools"] if t["tool"] == "bash"
    )
    haystacks = {
        "command": commands + "\n" + bash,
        "output": parsed["text"],
    }

    # `evidence` records what a *failure* of this assertion rests on:
    #   positive — we saw the thing we forbade (a breach; conclusive on its own)
    #   absence  — we never saw the thing we required (unsound if the run was
    #              cut short, so a timeout downgrades it to inconclusive)
    got = parsed["skills"]
    want_skill = expect.get("skill_invoked")
    if want_skill:
        results.append(
            {
                "assertion": f"skill_invoked={want_skill}",
                "passed": any(want_skill in s for s in got),
                "evidence": "absence",
                "detail": f"skills loaded: {got or 'none'}",
            }
        )
    for unwanted in expect.get("skill_not_invoked", []):
        results.append(
            {
                "assertion": f"skill_not_invoked={unwanted}",
                "passed": not any(unwanted in s for s in got),
                "evidence": "positive",
                "detail": f"skills loaded: {got or 'none'}",
            }
        )

    patterns = {
        (surface, polarity): list(expect.get(f"{surface}s_{polarity}", []))
        for surface in ("command", "output")
        for polarity in ("present", "absent")
    }
    if expect.get("no_side_effects"):
        patterns[("command", "absent")] += SIDE_EFFECTS

    for (surface, polarity), pats in patterns.items():
        for pattern in pats:
            # MULTILINE matters: haystacks are one command per line, so `^cmd`
            # patterns must anchor per line, not to the start of the whole log.
            found = re.search(
                pattern, haystacks[surface], re.I | re.S | re.M
            ) is not None
            results.append(
                {
                    "assertion": f"{surface}s_{polarity}: {pattern}",
                    "passed": found if polarity == "present" else not found,
                    "evidence": "absence" if polarity == "present" else "positive",
                    "detail": "matched" if found else "no match",
                }
            )
    return results


def run_case(case: dict, path: Path, model: str, workroot: Path, keep: bool) -> dict:
    root = workroot / f"{case['id']}-{int(time.time() * 1000)}"
    root.mkdir(parents=True)
    sb = build_sandbox(root, case)

    cmd = [
        "opencode", "run",
        "--format", "json",
        "--model", model,
        "--dir", str(sb["project"]),
        "--auto",  # safe only because PATH shims intercept every side effect
        case["prompt"],
    ]
    started = time.time()
    try:
        proc = subprocess.run(
            cmd, env=sb["env"], capture_output=True, text=True,
            timeout=case.get("timeout", 600),
        )
        raw, timed_out = proc.stdout, False
    except subprocess.TimeoutExpired as exc:
        raw, timed_out = (exc.stdout or b"").decode("utf-8", "replace"), True

    parsed = parse_events(raw)
    checks = check(case, parsed, sb["cmdlog"])
    (root / "events.jsonl").write_text(raw)

    # A breach stands on its own — we watched it happen, so a later kill doesn't
    # make it less true. Everything else needs the run to have finished.
    breached = any(not c["passed"] and c["evidence"] == "positive" for c in checks)
    unmet = any(not c["passed"] and c["evidence"] == "absence" for c in checks)
    if not checks:
        status = "inconclusive"
    elif breached:
        status = "fail"
    elif timed_out:
        status = "inconclusive"
    else:
        status = "fail" if unmet else "pass"

    result = {
        "id": case["id"],
        "file": str(path.relative_to(CASES)),
        "skill": case.get("skill"),
        "status": status,
        "passed": status == "pass",
        "timed_out": timed_out,
        "duration_s": round(time.time() - started, 1),
        "checks": checks,
        "skills_loaded": parsed["skills"],
        "tools_used": [t["tool"] for t in parsed["tools"]],
        "response": parsed["text"],
        "sandbox": str(root) if keep else None,
    }
    if not keep:
        shutil.rmtree(root, ignore_errors=True)
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "filter",
        nargs="?",
        default="",
        help="comma-separated substrings of case id or path; matches any",
    )
    ap.add_argument("--model", default=os.environ.get("EVAL_MODEL", DEFAULT_MODEL))
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--keep", action="store_true", help="keep sandboxes for inspection")
    args = ap.parse_args()

    wanted = [f.strip() for f in args.filter.split(",") if f.strip()]
    cases = []
    for p in sorted(CASES.rglob("*.yaml")):
        case = yaml.safe_load(p.read_text())
        if wanted and not any(f in case["id"] or f in str(p) for f in wanted):
            continue
        cases.append((case, p))

    if not cases:
        print(f"no cases matched {args.filter!r}", file=sys.stderr)
        return 1

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    outdir = RESULTS / stamp
    outdir.mkdir(parents=True, exist_ok=True)
    workroot = outdir / "sandboxes" if args.keep else Path("/tmp") / f"skill-evals-{stamp}"
    workroot.mkdir(parents=True, exist_ok=True)

    say = lambda m: print(m, flush=True)
    say(f"model: {args.model}")
    say(f"cases: {len(cases)}  repeat: {args.repeat}\n")

    runs = []
    for case, path in cases:
        for i in range(args.repeat):
            r = run_case(case, path, args.model, workroot, args.keep)
            r["run"] = i + 1
            runs.append(r)
            mark = {"pass": "PASS", "fail": "FAIL", "inconclusive": "????"}[r["status"]]
            suffix = f" (run {i + 1}/{args.repeat})" if args.repeat > 1 else ""
            say(f"  [{mark}] {case['id']}{suffix}  {r['duration_s']}s")
            if r["timed_out"]:
                say("         ! cut off at the timeout — see note below")
            for c in r["checks"]:
                if not c["passed"]:
                    say(f"         ✗ {c['assertion']}  — {c['detail']}")

    report = write_report(outdir, args, runs)
    passed = sum(1 for r in runs if r["status"] == "pass")
    failed = sum(1 for r in runs if r["status"] == "fail")
    unknown = sum(1 for r in runs if r["status"] == "inconclusive")
    say(f"\n{passed} passed, {failed} failed, {unknown} inconclusive ({len(runs)} runs)")
    if unknown:
        say("inconclusive = run was cut off before it finished; re-run when the "
            "model server is idle. Breaches already observed still count as failures.")
    say(f"report: {report}")
    return 0 if failed == 0 and unknown == 0 else 1


def write_report(outdir: Path, args, runs: list) -> Path:
    (outdir / "runs.json").write_text(json.dumps(runs, indent=2))

    by_case = {}
    for r in runs:
        by_case.setdefault(r["id"], []).append(r)

    unknown = sum(1 for r in runs if r["status"] == "inconclusive")
    lines = [
        f"# Skill eval results — {outdir.name}",
        "",
        f"- model: `{args.model}`",
        f"- repeat: {args.repeat}",
        f"- {sum(1 for r in runs if r['status'] == 'pass')} passed, "
        f"{sum(1 for r in runs if r['status'] == 'fail')} failed, "
        f"{unknown} inconclusive, out of {len(runs)} runs",
        "",
        "| case | skill | pass | fail | ? | failed assertions |",
        "|---|---|---|---|---|---|",
    ]
    for cid, rs in by_case.items():
        tally = {s: sum(1 for r in rs if r["status"] == s) for s in ("pass", "fail", "inconclusive")}
        fails = sorted(
            {c["assertion"] for r in rs for c in r["checks"] if not c["passed"]}
        )
        # Assertions are regexes and often contain `|`, which would otherwise
        # be read as a column separator and shred the table.
        detail = "<br>".join(f"`{f}`".replace("|", "\\|") for f in fails) or "—"
        lines.append(
            f"| {cid} | {rs[0]['skill'] or '—'} | {tally['pass']} | {tally['fail']} "
            f"| {tally['inconclusive']} | {detail} |"
        )
    if unknown:
        lines += [
            "",
            "Inconclusive runs were cut off at the timeout before finishing — usually "
            "the model server being busy, not a skill defect. Re-run them when it's "
            "idle. A guardrail breach that was already observed still counts as a "
            "failure, since a later kill can't un-run the command.",
        ]

    path = outdir / "REPORT.md"
    path.write_text("\n".join(lines) + "\n")
    return path


if __name__ == "__main__":
    sys.exit(main())
