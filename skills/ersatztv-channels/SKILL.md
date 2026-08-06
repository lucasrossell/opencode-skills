---
name: ersatztv-channels
description: Assign newly-added Jellyfin library movies/shows to the right ErsatzTV channel, and rebuild that channel's playout so the change takes effect. Use when the user adds a new title to the library and needs sorting into a channel, or asks to "audit"/"check" what's unassigned.
---

# ErsatzTV Channel Content Assignment

The user runs 8 always-on "TV channels" in ErsatzTV (a fake-TV-guide app) built from their Jellyfin movie/show library. New movies/shows land in Jellyfin from time to time and need to be sorted into the right channel. This skill covers the routine, mechanical part of that: identifying unassigned titles, picking a channel by genre fit, writing the DB, and forcing a schedule rebuild.

**Scope boundary — read this first:** this skill is for adding existing/known-genre titles to an *existing* channel's collection. It is NOT for creating new channels, renaming channels, re-theming a channel's identity, deleting anything, or touching playback/streaming settings.

**The user always wants to approve the specific channel assignment before it's written — for every title, not just ambiguous ones.** Propose which channel each new title should go to and wait for their confirmation before running any write. Never decide-and-execute on your own judgment, even for a title that seems like an obvious fit.

## Architecture

- ErsatzTV Legacy runs in Docker on `c3po` (Tailscale MagicDNS name), config DB at `/var/lib/docker/volumes/ersatztv_ersatztv-config/_data/ersatztv.sqlite3`.
- Read access: SSH + `python3 -c` with the `sqlite3` module (no `sqlite3` CLI on the box). Always read with `mode=ro` so you can't accidentally write outside a controlled block:
  ```bash
   ssh c3po "sudo python3 -c \"
  import sqlite3
  con = sqlite3.connect('file:/var/lib/docker/volumes/ersatztv_ersatztv-config/_data/ersatztv.sqlite3?mode=ro', uri=True)
  cur = con.cursor()
  # queries here
  \""
  ```
- **Writes ONLY while the container is stopped**, then start it back up in the same command chain:
  ```bash
  ssh c3po "sudo docker stop ersatztv && sudo python3 -c \"
  import sqlite3
  DB = '/var/lib/docker/volumes/ersatztv_ersatztv-config/_data/ersatztv.sqlite3'
  con = sqlite3.connect(DB)
  cur = con.cursor()
  # writes here
  con.commit()
  con.close()
  print('done')
  \" && sudo docker start ersatztv"
  ```
  Never write to the DB while the container is running. If a write script raises an exception before `commit()`, nothing is persisted (sqlite3's implicit transaction rolls back) — safe to just fix the bug and rerun.

## Hard constraints — do not touch

- Never change `Channel.StreamingMode`, `Channel.FFmpegProfileId`, or any tuner/guide URL. These are tuned for that machine (no hardware encoder) and are unrelated to content sorting.
- Never write to Jellyfin's own database (`/var/lib/jellyfin/data/jellyfin.db`). Reads are fine if needed, but this skill shouldn't need it — everything here lives in ErsatzTV's DB.
- Don't create new channels, rename channels, or restructure an existing channel's theme. That's a judgment call the user should make explicitly — flag it to them instead.
- Don't silently resolve duplicate library entries (the same movie appearing twice with different IDs). Flag it, don't guess which copy to use.
- Ask before anything destructive. Adding a row to a collection is low-risk and fine to just do; deleting anything is not.
- If in doubt, the web UI at `http://c3po:8409` is the safe fallback — tell the user to handle it there rather than guessing.

## Current channel roster (verify before trusting — Ids drift as content is added)

| Channel | Movies/Shows | Theme | Example content |
|---|---|---|---|
| **HBO** | Both | Prestige drama — scripted originals and epics, nothing schlocky | *Shows:* The Sopranos, Game of Thrones, House of the Dragon, A Knight of the Seven Kingdoms. *Movies:* The Godfather I/II, Gladiator, Oppenheimer, Schindler's List, Dune, Interstellar, LOTR: Fellowship of the Ring |
| **Disnick** | Both | Family/kids animation — Disney/DreamWorks/Pixar-style, all-ages | Shrek 1/2, Madagascar, Kung Fu Panda, Monsters Inc., A Bug's Life, Despicable Me, How to Train Your Dragon, The Incredibles, The Jungle Book, The Emperor's New Groove, SpongeBob SquarePants (show + movie) |
| **Toonami** | Shows only | Legacy grab-bag: adult-animated comedy + one real anime. The user explicitly kept this mix as-is rather than "fixing" it — don't retheme it | Bob's Burgers, Futurama, One-Punch Man |
| **AMC** | Movies only | Action/crime — the "gritty, R-rated, guys-watching-cable" bucket | Bourne Identity/Supremacy, Django Unchained, Fast & Furious ×2, Inglourious Basterds, John Wick, Mad Max: Fury Road, The Matrix, National Treasure, No Country for Old Men, Pirates of the Caribbean, Pulp Fiction, American History X, Gran Torino, Memento, The Good the Bad and the Ugly, Rocky, Scarface |
| **Hyperspace** | Both | Sci-fi — space opera, hard sci-fi, near-future | Avatar ×2, District 9, Dune, Empire Strikes Back, I Robot, Interstellar, Jurassic Park, The Martian, The Matrix, full Star Wars saga, Men in Black trilogy, Project Hail Mary. *Shows:* Andor, Foundation |
| **Comedy** | Both | Straight comedy — no horror/dark edge | Ace Ventura, Coming to America, Dumb and Dumber, Marty Supreme, My Cousin Vinny, Office Space, Slap Shot, Talladega Nights, The Big Lebowski, Dr. Strangelove, The Grand Budapest Hotel |
| **IFC** | Both | Horror/thriller/spooky — this is the channel's actual distinct identity (it used to be a vague "prestige film" grab-bag; the user had it re-themed to horror specifically) | Sinners, The Mist, Parasite, Hocus Pocus, The Haunting of Hill House (show) |
| **PBS** | Movies only (new, thin on purpose) | Documentaries + important historical pieces — nonfiction, prestige, educational | Dinosaurs: The Final Day with David Attenborough, Ocean with David Attenborough, The Battle of Algiers |

**Deliberately unassigned — leave alone unless the user says otherwise:**
- Holiday/Christmas movies (Elf, Home Alone, National Lampoon's Christmas Vacation) — the user wants to handle these separately, possibly via ErsatzTV's Deco/seasonal-rotation feature, which has never actually been configured. Don't dump them into a channel to "solve" the unassigned list.
- Anything that doesn't fit any theme above (e.g. reality TV/competition shows) — no channel for this yet. Flag it, don't force it in.
- Known duplicate library entries — flag, don't dedupe.

## Workflow

### Step 1 — Find unassigned content

```bash
ssh c3po "sudo python3 -c \"
import sqlite3
con = sqlite3.connect('file:/var/lib/docker/volumes/ersatztv_ersatztv-config/_data/ersatztv.sqlite3?mode=ro', uri=True)
cur = con.cursor()
print('--- Unassigned movies ---')
for row in cur.execute('''
    SELECT m.Id, mm.Title, mm.Year FROM Movie m
    JOIN MovieMetadata mm ON mm.MovieId = m.Id
    LEFT JOIN CollectionItem ci ON ci.MediaItemId = m.Id
    WHERE ci.MediaItemId IS NULL ORDER BY mm.Title
'''):
    print(row)
print('--- Unassigned shows ---')
for row in cur.execute('''
    SELECT s.Id, sm.Title, sm.Year FROM Show s
    JOIN ShowMetadata sm ON sm.ShowId = s.Id
    LEFT JOIN CollectionItem ci ON ci.MediaItemId = s.Id
    WHERE ci.MediaItemId IS NULL ORDER BY sm.Title
'''):
    print(row)
\""
```

### Step 2 — Propose a channel per title, then STOP and ask the user before writing anything

Match each unassigned title against the theme table above and draft a proposed assignment (e.g. "The Conjuring → IFC, Ratatouille → Disnick"). **Always present this proposal and wait for confirmation before touching the database — even when a title seems like an obvious, clear-cut fit.** This applies to all titles: the user should have final say on every content-to-channel decision, no exceptions. Do not run Step 4 until they've confirmed the specific list.

If a title is ambiguous, holiday-themed, or fits nothing, say so plainly in the same proposal rather than silently omitting it or guessing.

### Step 3 — Get current Collection Id for the target channel

Ids can drift, so re-verify rather than trusting a hardcoded table:

```bash
ssh c3po "sudo python3 -c \"
import sqlite3
con = sqlite3.connect('file:/var/lib/docker/volumes/ersatztv_ersatztv-config/_data/ersatztv.sqlite3?mode=ro', uri=True)
cur = con.cursor()
for row in cur.execute('''
    SELECT ch.Id as ChannelId, ch.Name, p.Id as PlayoutId, psi.CollectionId, c.Name as CollectionName
    FROM Channel ch
    JOIN Playout p ON p.ChannelId = ch.Id
    JOIN ProgramSchedule ps ON ps.Id = p.ProgramScheduleId
    JOIN ProgramScheduleItem psi ON psi.ProgramScheduleId = ps.Id
    JOIN Collection c ON c.Id = psi.CollectionId
    ORDER BY ch.Id
'''):
    print(row)
\""
```

This also gives you the **PlayoutId** you'll need in Step 5 — in this setup ChannelId, PlayoutId, and ProgramScheduleId all happen to be numerically equal to each other for a given channel, but confirm it with this query rather than assuming.

### Step 4 — Write the assignment (container stopped)

```bash
ssh c3po "sudo docker stop ersatztv && sudo python3 -c \"
import sqlite3
DB = '/var/lib/docker/volumes/ersatztv_ersatztv-config/_data/ersatztv.sqlite3'
con = sqlite3.connect(DB)
cur = con.cursor()

cur.execute('INSERT INTO CollectionItem (CollectionId, MediaItemId) VALUES (?, ?)', (COLLECTION_ID, MEDIA_ITEM_ID))
# repeat for each title being added this round

# Rebuild ONLY the playout(s) for channels you just touched
for pid in (PLAYOUT_ID,):  # add more Ids if multiple channels changed
    cur.execute('DELETE FROM PlayoutItem WHERE PlayoutId=?', (pid,))
    cur.execute('DELETE FROM PlayoutAnchor WHERE PlayoutId=?', (pid,))
    cur.execute('DELETE FROM PlayoutProgramScheduleAnchor WHERE PlayoutId=?', (pid,))
    cur.execute('DELETE FROM PlayoutHistory WHERE PlayoutId=?', (pid,))
    cur.execute('DELETE FROM ScheduleItemsEnumeratorState WHERE PlayoutAnchorPlayoutId=?', (pid,))

con.commit()
con.close()
print('done')
\" && sudo docker start ersatztv"
```

**All five tables must be cleared together for every touched PlayoutId.** Missing `ScheduleItemsEnumeratorState` throws `UNIQUE constraint failed` on next start and leaves a broken/overlapping schedule behind. Don't rebuild playouts you didn't touch — leave other channels alone.

### Step 5 — Verify clean restart

```bash
sleep 8 && ssh c3po "sudo docker logs --since 20s ersatztv 2>&1 | grep -E 'Unable to build|overlapping|ERR|WRN'"
```

No output = clean. Any output means something's wrong — read it, don't just retry blindly.

### Step 6 — Confirm the title actually landed in the rotation (optional but good practice)

```bash
ssh c3po "sudo python3 -c \"
import sqlite3
con = sqlite3.connect('file:/var/lib/docker/volumes/ersatztv_ersatztv-config/_data/ersatztv.sqlite3?mode=ro', uri=True)
cur = con.cursor()
q = '''
SELECT pi.PlayoutId, mm.Title, pi.Start
FROM PlayoutItem pi
JOIN Movie m ON m.Id = pi.MediaItemId
JOIN MovieMetadata mm ON mm.MovieId = m.Id
WHERE pi.MediaItemId = ?
ORDER BY pi.Start LIMIT 5
'''
for row in cur.execute(q, (MEDIA_ITEM_ID,)):
    print(row)
\""
```

## Notes on the intermission filler

Most channels have a 1-minute "Weather Break" filler (Collection Id 10, FillerPreset Id 1) set as a post-roll on every schedule item except HBO (HBO is deliberately uninterrupted). You don't need to touch this for a normal content-assignment task — it's attached at the schedule-item level, not per-title, so adding a movie/show to an existing collection automatically inherits it. Only worry about this if you're doing something this skill doesn't cover (new schedule items, new channels) — in which case, stop and ask the user rather than guessing at filler wiring.

## When to just ask the user instead of proceeding

- Title doesn't fit any channel's theme.
- Title is holiday/seasonal content.
- You find a duplicate library entry.
- Anything about playback quality, streaming errors, or Jellyfin's guide/EPG looking wrong — that's a much deeper rabbit hole (stream URL construction, HLS segmenter timing, Jellyfin-side caching quirks) that's out of scope for this skill and has a lot of prior debugging history. Don't attempt to diagnose playback issues here.
