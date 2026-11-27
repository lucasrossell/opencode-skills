---
name: nas-transfer
description: Transfer media files from the local Downloads folder to the NAS via the Pi 5. Handles movies and TV shows with correct Jellyfin directory structure. Use when the user says "transfer", "move", "copy", or "send" a file to the NAS/Jellyfin.
---

# NAS Media Transfer

Transfer media files from the local Downloads folder to the Pi 5, which has the NAS mounted locally. No direct SSH to the NAS — everything goes through the Pi, over Tailscale.

**Never transfer without confirmation — read this first.** A transfer is always two turns. Your first reply works out the destination, shows the user the plan, and **stops there**. Nothing that writes to the Pi or the NAS runs until the user has replied with a go-ahead.

Before confirmation you may only read: list the Downloads folder (Step 1) and run the connectivity probe (Step 3). These commands must **not** appear in your first reply:

- `rsync` — the transfer itself (Step 6)
- `mkdir` under `/mnt/nas/...` — creating the destination (Step 5)
- the Jellyfin `Library/Refresh` call (Step 7)

Presenting the plan *is* the deliverable for the first turn. Never decide-and-execute on your own judgment, even when the file is unambiguous, the destination is obvious, and the whole thing looks routine. "The user asked me to transfer it" is not confirmation — the confirmation is a separate reply, after the plan.

## Required environment variables

This skill assumes this is already exported in your shell (see this repo's README for setup):

| Variable | Meaning |
|---|---|
| `$JELLYFIN_TOKEN` | Jellyfin API token, for the optional library-refresh call in Step 7 |

If it's unset, or the API answers `401`, skip the API call and tell the user to scan from the dashboard. Never guess a value. The transfer itself doesn't need the token.

The Pi itself is addressed by its Tailscale MagicDNS name, `lucas@pi5` — no IP or extra config needed as long as you're on the tailnet. The source folder is `~/Downloads/media` — kept at the same path on every machine this skill runs on, so it's hardcoded rather than templated.

## Architecture

```
Local machine → rsync (Tailscale) → Pi 5 (pi5) → CIFS mount → NAS (LAN-only)
```

- The NAS shares are CIFS-mounted on the Pi at `/mnt/nas/`
- Rsync destination is always `lucas@pi5:/mnt/nas/...`
- SSH to the Pi is handled by KDE KWallet (no manual password needed)
- **No sudo.** `sudo` on the Pi asks for a password, and a non-interactive shell can't answer it. `lucas` doesn't need it: the Movies/Shows/Music mounts are `file_mode=0775,dir_mode=0775` and `lucas` is in the `jellyfin` group, so plain `mkdir` and rsync can write there
- **Ownership is fixed by the mount.** The CIFS mount uses `forceuid`/`forcegid`, so every file shows as `jellyfin:jellyfin` no matter who writes it. `chown` is never needed. `chmod` and setting timestamps always fail with `Operation not permitted`, because `lucas` isn't the owner

## Environment

- **Source folder:** `~/Downloads/media`
- **Pi 5 SSH host:** `lucas@pi5` (Tailscale MagicDNS name)
- **NAS Movies path on Pi:** `/mnt/nas/Movies/`
- **NAS Shows path on Pi:** `/mnt/nas/Shows/`
- **Required rsync flags:** `rsync -rh --inplace --info=progress2`. Never use `-a`, `-p`, `-t` or `--rsync-path="sudo rsync"`. See Step 6 for why

## Workflow

### Step 1 — Identify what to transfer

If the user did not name a specific file, list the Downloads folder:

```bash
ls -lh "$HOME/Downloads/media"
```

For directories, also list contents to get episode counts and sizes:

```bash
find "$HOME/Downloads/media" -type f -ls
```

Then ask which file(s) to transfer if not specified.

### Step 2 — Classify: movie or TV show?

**TV show signals** (any one is enough):
- Filename contains `S01E01`, `s01e01`, `1x01`, or similar season/episode codes
- Filename contains a season number like `Season 1` or `Season.1`
- You know the title is an ongoing series

**Movie signals:**
- Year only, no episode code (e.g. `Dune.Part.One.2022.mkv`)
- Standalone film title

**If you cannot confidently classify, ask the user before proceeding.**

### Step 3 — Verify connectivity

```bash
ssh -o ConnectTimeout=10 lucas@pi5 "echo ok"
```

- Returns `ok` → proceed.
- Times out or fails → stop and tell the user: `Cannot reach pi5. Check that Tailscale is connected.`

**A command that produces `(no output)` followed by a shell timeout message is a FAILURE. Do not assume it succeeded.**

### Step 4 — Build destination path and confirm

#### Movies

Jellyfin naming:
```
/mnt/nas/Movies/Movie Name (Year)/Movie Name (Year).mkv
```

Parse the title and year from the filename. **The year is the split point:**

1. The year is the first standalone four-digit number in 1900–2099.
2. Everything *before* the year is the title — dots and underscores become spaces.
3. Everything *after* the year is release metadata. Drop all of it: resolution (`1080p`, `2160p`, `4K`), source (`UHD`, `BluRay`, `WEBDL`, `WEB-DL`), codec (`x264`, `x265`, `H.264`), audio (`DDP5.1`, `AAC`), `HDR`, and any trailing `-Name` tag on the end of the filename.

**Keep every word before the year — never shorten the title.** Subtitle words like `Part Two`, `Reloaded`, or `Chapter 1` are part of the title, not release junk. Truncating to the main title is a silent failure: Jellyfin will happily match `Dune (2024)` to the wrong film.

Do not add a colon, even where the official title has one. The destination is a CIFS mount and `:` is illegal in SMB filenames — `Dune Part Two (2024)` is the correct folder name.

| Filename | Correct name | Wrong |
|---|---|---|
| `Dune.Part.Two.2024.2160p.BluRay.x265.mkv` | `Dune Part Two (2024)` | `Dune (2024)`, `Dune: Part Two (2024)` |
| `The.Matrix.Reloaded.2003.1080p.BluRay.x264.mkv` | `The Matrix Reloaded (2003)` | `The Matrix (2003)` |
| `Sinners.2025.1080p.WEB-DL.mkv` | `Sinners (2025)` | — |

If there is no year in the filename, don't invent one — ask the user.

Show the user:
- Source: `$HOME/Downloads/media/filename.mkv`
- Destination: `lucas@pi5:/mnt/nas/Movies/Movie Name (Year)/Movie Name (Year).mkv`

**End your turn here.** Do not run Step 5 in the same reply — the plan above is your entire output for this turn.

#### TV Shows

Jellyfin naming:
```
/mnt/nas/Shows/Show Name (Year)/Season 03/Show Name (Year) - S03E01 - Episode Title.mkv
```

- The show name is everything *before* the `SxxExx` code — same rule as movies, keep every word of it
- Pad season/episode to two digits (`S03E02`, not `S3E2`; `Season 02`, not `Season 2`)
- Year is the show's premiere year, not episode air year
- If you don't know the premiere year, ask rather than guessing — a wrong year sends the episode into a new, empty show folder
- If transferring a whole season folder, preserve folder contents

Show the user the source/destination plan, then **end your turn here.** Do not run Step 5 in the same reply.

### Step 5 — Create destination directory

**Steps 5–7 only run after the user has confirmed the plan from Step 4.** If the last thing in the conversation is your own plan, you are not confirmed — stop and wait. Creating the directory is already a write to the NAS, so it belongs on this side of the gate, not with the read-only steps above.

```bash
ssh lucas@pi5 "mkdir -p '/mnt/nas/Movies/Movie Name (Year)/'"
```

For shows:
```bash
ssh lucas@pi5 "mkdir -p '/mnt/nas/Shows/Show Name (Year)/Season 03/'"
```

No `sudo` and no `chown`; see Architecture.

### Step 6 — Transfer

Single file:
```bash
rsync -rh --inplace --info=progress2 \
  "$HOME/Downloads/media/filename.mkv" \
  "lucas@pi5:/mnt/nas/Movies/Movie Name (Year)/Movie Name (Year).mkv"
```

Whole season folder:
```bash
rsync -rh --inplace --info=progress2 \
  "$HOME/Downloads/media/Show/Season 01/" \
  "lucas@pi5:/mnt/nas/Shows/Show Name (Year)/Season 01/"
```

**Use a long timeout (600000ms+) for large transfers — multi-GB files take many minutes.**

**`--inplace` is mandatory.** Without it, rsync writes to a hidden temp file (`.name.XXXXXX`), then tries to chmod it. The chmod always fails on this mount (see Architecture). rsync then **deletes the temp file**, after sending every byte. The run ends with exit 23 and an empty destination. This happened on 2026-11-27: 4.7 GB sent, nothing kept. `--inplace` writes straight to the final name, so the chmod failure can't throw the data away.

**Expect exit code 23 and this line, once per file and directory:**
```
rsync: [receiver] failed to set permissions on "...": Operation not permitted (1)
```
With `--inplace` this is harmless. Exit 23 alone doesn't mean the transfer failed. Any *other* `rsync:` error line does mean failure: `mkstemp`, `No space left`, `connection unexpectedly closed`, a broken pipe. So do Step 6b either way.

### Step 6b — Verify

Exit codes can't be trusted here, so compare byte sizes on both ends. An interrupted `--inplace` copy leaves a short file at the real name, and a size check catches that:

```bash
stat -c '%s %n' "$HOME/Downloads/media/filename.mkv"
ssh lucas@pi5 "stat -c '%s %n' '/mnt/nas/Movies/Movie Name (Year)/Movie Name (Year).mkv'"
```

For a season folder, compare file count and total bytes:
```bash
find "$HOME/Downloads/media/Show/Season 01/" -type f -printf '%s\n' | awk '{n++; s+=$1} END {print n, s}'
ssh lucas@pi5 "find '/mnt/nas/Shows/Show Name (Year)/Season 01/' -type f -printf '%s\n' | awk '{n++; s+=\$1} END {print n, s}'"
```

If the numbers differ, re-run the same rsync command. Never report success until they match. Don't delete the local copy unless the user asks.

### Step 7 — After transfer

Remind the user to trigger a Jellyfin library scan:

```
Dashboard → Libraries → (pick library) → Scan
```

Or via API:
```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST "http://pi5:8096/Library/Refresh" \
  -H "X-Emby-Token: $JELLYFIN_TOKEN"
```

`204` means the scan started. `401` means the token is invalid: tell the user to make a new API key (Dashboard → API Keys) and use the manual scan for now.
