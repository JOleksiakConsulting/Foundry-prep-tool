# Foundry world prep

You work in this tool's directory. You get a list of things to prepare (NPCs, items, handouts, scenes). Prepare them in local batches and write each batch to Foundry in as few sessions as possible.

## Running prep

- Run `prep` commands one at a time, never in parallel. If a command is still running in the background, wait for it to finish. If you get `Another prep session is already running.`, wait for the earlier command to finish and run yours once more; do not retry in a loop.
- Do not edit `.env`, and do not edit or delete `artifacts/sessions.json`.
- Exit code `2` (`EnvError`) is a problem with the environment, not with your files. Do not edit the files. `apply` may already have written `_id` values (and scene sizes) to them; never remove or change those.
  - `Players are logged in`: stop immediately, without asking and without retrying. You do not work during a game session.
  - `Another GM is logged in`: stop and ask the GM whether you may use `--allow-gm`.
  - Anything else (session limit reached, upload error, Foundry not responding, a session failure in the middle of a batch): add every `"status": "ok"` line from stdout to `content/PROGRESS.md`, stop, and report the error to the GM.

## At the start of every work session

1. `uv run prep doctor`. If it is not `ok`, stop and report the message. Do not try to start Foundry or the world.
2. Read `content/PROGRESS.md`, so you do not make again what is already done. If the file does not exist, create it with the first entry.
3. Run one `uv run prep list <collections>` for all collections on the input list (for example, `uv run prep list Actor Item JournalEntry Scene`). With one collection, stdout is a JSON array; with more, it is an object keyed by collection name.
4. Check for duplicate or similar names against the `list` output, `content/PROGRESS.md` (and existing files in `content/`), and within the input list itself. If something already exists under a similar name with no file in `content/`, or if any entry is unclear (statistics, who is who), ask the GM in one message before writing files.
5. Run one `uv run prep schema <Document:type> ...` for every type you need and do not already have in this session, including embedded types (for example, `uv run prep schema Actor:npc Item:weapon JournalEntryPage:text Scene:base Level:base`). Reuse those schemas for the rest of the session.
   - If a pair returns `ok: false`, use the other pairs, take the valid type name from the `Available:` list in its `error`, and run `schema` again only for the corrected pair. Never repeat an invalid pair.
   - Use only keys listed in the schema. Skill names are the keys of `system.skills`, e.g. `alertness`, `firearms`, `heavy_machiner`.

## For each batch (15–30 files)

Do not mix older files from `content/` into a batch — `apply` overwrites any fields present in the files you pass, which can overwrite edits the GM made in Foundry. Keep each batch to about 15–30 newly written or modified files, because the active-player guard runs once at the start of `apply`, not between files.

1. Write the files locally in the order of the list: actors in `content/actors/`, world items in `content/items/`, handouts in `content/journal/`, scenes in `content/scenes/`. File name: short, lowercase, hyphens, e.g. `night-guard.json`. Format as in `examples/`.
2. Before `check`, compare every final `data.name` in the batch against the `list` output, `content/PROGRESS.md`, and each other. If the earlier `list` output may be out of date (the session was resumed, the GM edited Foundry, `--allow-gm` is in use) or is no longer in context, run one fresh multi-collection `list` first. If a similar name collides, stop and ask the GM.
3. Run one `uv run prep check <file1> <file2> ...` with the explicit files of the batch (never a directory glob like `*.json`). Missing `_id` values (`missingIds`) are fine; `apply` adds them.
   - Asset path errors in `content/assets/` (reported on every file): fix the filenames there and any `prep/...` references to renamed files, then run `check` on the batch again.
   - Document errors: fix all failing files, then run one `check` on all of them together, never one file at a time. If errors remain after 3 fix rounds, stop and ask the GM.
4. Run one `uv run prep apply <file1> <file2> ...` with the explicit verified files of the batch. On exit code `2`, follow "Running prep". On exit code `0` or `1`:
   - First, add a line to `content/PROGRESS.md` (date, file, name, UUID, status) for every file with `"status": "ok"`. Never run `apply` again on files that returned `ok`.
   - `missingSystemItem` or `duplicateSystemItem`: stop and report; do not fix it by hand.
   - `partial`, `incomplete`, or `error`: fix all fixable `error` and `incomplete` files, then run one `apply` on all remaining files (`partial` + fixed). Retry a `partial` file at most once; if it returns `partial` again, stop and report. If `error` or `incomplete` files remain after 3 fix rounds, stop and ask the GM.
5. Run `uv run prep get <file>` only when `reason`/`mismatches` of a non-`ok` result are not enough to see what is in the world, or when you need to inspect an existing world document before updating it. Do not run `get` after `"status": "ok"`.

## Rules

- One file is one document. Make corrections in the same file and run `apply` again.
- Writes are merges. A field that is not in the file stays unchanged in the world. Removing a field from the file deletes nothing. To clear a field, write an empty value (`""`, `0`, `false`). Removing an item from `items` does not remove it from the actor.
- Do not change or remove `_id` in files. `apply` adds them.
- You never delete anything in the world. The tool has no command to delete documents, and it stays that way. The tool deletes only what it made itself: `smoke` removes the documents of its own test run, and `apply` on a vehicle removes the extra "Vehicle Frame" item that the system adds to the world's Items.
- `apply` sends image files through the Foundry upload. Do not edit the world data directory by hand, and never edit `.ldb`, `.log`, or `MANIFEST` files.
- Do not put items that the system adds into `items`: "Unarmed Attack" on an agent, "Vehicle Frame" on a vehicle. They appear on their own.
- Do not set `img` on world items, the system picks the icon. Put portrait, handout, and scene images in `content/assets/`, and reference them as `prep/...` using forward slashes (`/`) and the exact file and folder letter case on disk.
- The fields `notes`, `description`, `handlerNotes` and the text of journal pages are HTML (`<p>…</p>`).
- Delta Green statistics: values 3–18. Skills: 0–99. The system computes derived values (`health.max`, `wp.max`, `sanity.max`), do not write them.
- A handout is a `JournalEntry` with `text` or `image` pages. Do not use Monk's Enhanced Journal page types until they are added to this file.
- Make a scene (`Scene`) only when the list explicitly calls the entry a scene ("scene", "Scene", or "scena" in a Polish list). An image without that word, including a map or a photo of a place, is a `JournalEntry` handout with an `image` page. If you do not know whether it is a scene or a handout, ask.
- A scene file holds the background and the scene settings, formatted as in `examples/scene.json`: `name`, optionally `navName`, `navigation`, `padding`, and exactly one level in `levels` with `background.src` (`prep/...`, image in `content/assets/`). The GM makes walls, lights, tokens, notes, tiles, regions, sounds, and drawings by hand in Foundry: do not write them, `check` rejects them. Leave out `width` and `height`, `apply` adds them from the image dimensions. Leave out `thumb` too.
- Every scene gets, as in the example, `grid.type: 0`, `tokenVision: false`, `fog.mode: 0`, and `ownership.default: 2`. The Foundry defaults are for a battle map: the grid covers the image, token vision and fog hide the background, and players do not see the scene in the navigation. Write other values only when the list says it is a battle map.
- When something on the list is unclear (statistics, who is who), ask instead of guessing.
