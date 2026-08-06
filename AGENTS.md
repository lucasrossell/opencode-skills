# Global coding rules

- **Minimal change.** Do only what the task needs — don't add stores, hooks, utilities, or config it didn't ask for.
- **No dead code.** Only import/declare what you use; re-read your diff before finishing and delete anything unreferenced.
- **DRY.** If several call sites funnel into one handler, put the check once in the handler, not at each call site.
- **Match the file.** Follow surrounding naming, import order, and comment density; don't add comments that narrate self-explanatory code.
- **Lean context.** Prefer precise `grep`/`glob` and read specific line ranges, not whole files. Use `search_codebase` only for conceptual searches you can't grep (n_results 3–4) — to orient before reading.
- **Before finishing.** Run typecheck/lint if available and fix what you added.

## Fedora distrobox

The host OS is Fedora Silverblue (immutable). Development CLI tools (`npx`, `gh`, `git`, etc.) run inside the `fedora` distrobox. Prefix commands with:

```
distrobox enter fedora -- <command>
```

Example: `distrobox enter fedora -- npx supabase gen types typescript --local > database.types.ts`

## Git conventions

**Commit messages:** `type(scope): description` (feat/fix/chore/test/refactor/ci/revert/docs). Non-trivial changes get a body explaining rationale.

**PR titles:** always start with a conventional-commit prefix (`fix:`, `feat(chore):`). No exceptions, regardless of how small the change is.

**PR body structure:** `## Summary` describing what/why, then `## Test plan` or `## Verification` as a checkbox list citing concrete checks (e.g. `./run.py --repeat 5`, `git diff`).

**One PR per coherent piece of work.** Don't split one fix into a stack of small PRs — keep related changes in one branch with a single PR.

**Never include** session/conversation links in PR bodies, commit messages, or issue comments.
