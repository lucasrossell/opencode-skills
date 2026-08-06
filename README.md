# opencode-skills

Personal [opencode](https://opencode.ai) skills, backed up and versioned.

## Layout

```
skills/
  nas-transfer/        transfer Downloads → Pi 5 → NAS (Jellyfin layout)
  ersatztv-channels/   sort new Jellyfin titles into ErsatzTV channels
  handoff/               compact a conversation into a handoff doc
evals/                 regression tests for the above (see evals/README.md)
```

Each machine symlinks these into `~/.config/opencode/skills/` (opencode's skill directory) so edits here are picked up immediately, and edits made live get git-tracked:

```bash
for s in nas-transfer ersatztv-channels handoff; do
  ln -s ~/Documents/code/opencode-skills/skills/$s ~/.config/opencode/skills/$s
done
```

Every skill must be a symlink — a real directory drifts from the repo silently, since edits made live aren't tracked and edits made here have no effect.

## Setup

Hostnames (`pi5`, `c3po`) are Tailscale MagicDNS names, and the media source folder (`~/Downloads/media`) is kept at the same path on every machine — `$HOME` resolves correctly on both Linux and macOS, so these are hardcoded directly in the skill files rather than templated.

The one real secret — a Jellyfin API token — is pulled from an environment variable instead. Export it somewhere your shell profile sources (e.g. `~/.bashrc`, or a separate untracked file you `source` from it — never commit the real value):

```bash
export JELLYFIN_TOKEN="..."   # nas-transfer: Jellyfin API token (Dashboard → API Keys)
```

Skills that reference an env var say so explicitly under "Required environment variables" — if one is unset, the agent should stop and ask rather than guess.

Note that opencode keys skills by the `name:` in their frontmatter, not by directory name. A stale copy sitting beside a live one (`nas-transfer.bak/` next to `nas-transfer/`) registers under the same name and can shadow it — keep backups outside `~/.config/opencode/skills/`.

## Evals

`evals/` runs each skill against a local model through `opencode run`, with
`ssh`/`rsync`/`docker` shimmed out, and asserts on skill routing, the
stop-and-ask guardrails, and Jellyfin path derivation:

```bash
cd evals && ./run.py --repeat 5
```

See [evals/README.md](evals/README.md).
