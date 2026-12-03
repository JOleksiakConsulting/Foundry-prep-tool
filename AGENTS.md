# Foundry world prep

You work in this tool's directory. You get a list of things to prepare (NPCs, items, handouts, scenes). Make them one at a time, in the order of the list.

## At the start of every work session

1. `uv run prep doctor`. If it is not `ok`, stop and report the message. Do not try to start Foundry or the world.
2. Read `content/PROGRESS.md`, so you do not make again what is already done. If the file does not exist, create it with the first entry.

## For each entry on the list

1. `uv run prep list <Actor|Item|JournalEntry|Scene>` and check that the thing does not already exist under a similar name. If it exists and has no file in `content/`, ask instead of making a second one.
2. If you do not know the fields of a type: `uv run prep schema Actor npc` (or `Item weapon`, `JournalEntryPage text`, `Scene base`). Use only the keys listed there. Skill names are the keys of `system.skills`, e.g. `alertness`, `firearms`, `heavy_machiner`.
3. Write the file: actors in `content/actors/`, world items in `content/items/`, handouts in `content/journal/`, scenes in `content/scenes/`. File name: short, lowercase, hyphens, e.g. `night-guard.json`. Format as in `examples/`.
4. `uv run prep check <file>`. Fix the errors until it is `ok`. `check` does not change the file. Missing `_id` values (`missingIds`) are fine, `apply` adds them.
5. `uv run prep apply <file>`. If the command exits with code `2`, do not edit the file: stop and report the message (for logged-in players or another GM, follow the rules below). Otherwise look at `status`:
   - `ok`: continue.
   - `partial`: run `apply` on the same file again. If it is `partial` again, stop and report.
   - `incomplete`: read `reason` and `mismatches`. Fix a typo in a field name in the file and run `apply` again. `missingSystemItem` or `duplicateSystemItem`: stop and report, do not fix it by hand.
   - `error`: fix the file according to the message.
6. `uv run prep get <file>` and check that the world has what it should.
7. Add a line to `content/PROGRESS.md`: date, file, name, UUID, status.

## Rules

- One file is one document. Make corrections in the same file and run `apply` again.
- Writes are merges. A field that is not in the file stays unchanged in the world. Removing a field from the file deletes nothing. To clear a field, write an empty value (`""`, `0`, `false`). Removing an item from `items` does not remove it from the actor.
- Do not change or remove `_id` in files. `apply` adds them.
- You never delete anything in the world. The tool has no command to delete documents, and it stays that way. The tool deletes only what it made itself: `smoke` removes the documents of its own test run, and `apply` on a vehicle removes the extra "Vehicle Frame" item that the system adds to the world's Items.
- `apply` sends image files through the Foundry upload. Do not edit the world data directory by hand, and never edit `.ldb`, `.log`, or `MANIFEST` files.
- If `apply` reports logged-in players, stop. You do not work during a game session. If it reports another logged-in GM, ask whether you may use `--allow-gm`.
- Do not put items that the system adds into `items`: "Unarmed Attack" on an agent, "Vehicle Frame" on a vehicle. They appear on their own.
- Do not set `img` on world items, the system picks the icon. Put portrait, handout, and scene images in `content/assets/`, and reference them as `prep/...` using forward slashes (`/`) and the exact file and folder letter case on disk.
- The fields `notes`, `description`, `handlerNotes` and the text of journal pages are HTML (`<p>…</p>`).
- Delta Green statistics: values 3–18. Skills: 0–99. The system computes derived values (`health.max`, `wp.max`, `sanity.max`), do not write them.
- A handout is a `JournalEntry` with `text` or `image` pages. Do not use Monk's Enhanced Journal page types until they are added to this file.
- Make a scene (`Scene`) only when the list explicitly calls the entry a scene ("scene", "Scene", or "scena" in a Polish list). An image without that word, including a map or a photo of a place, is a `JournalEntry` handout with an `image` page. If you do not know whether it is a scene or a handout, ask.
- A scene file holds the background and the scene settings, formatted as in `examples/scene.json`: `name`, optionally `navName`, `navigation`, `padding`, and exactly one level in `levels` with `background.src` (`prep/...`, image in `content/assets/`). The GM makes walls, lights, tokens, notes, tiles, regions, sounds, and drawings by hand in Foundry: do not write them, `check` rejects them. Leave out `width` and `height`, `apply` adds them from the image dimensions. Leave out `thumb` too.
- Every scene gets, as in the example, `grid.type: 0`, `tokenVision: false`, `fog.mode: 0`, and `ownership.default: 2`. The Foundry defaults are for a battle map: the grid covers the image, token vision and fog hide the background, and players do not see the scene in the navigation. Write other values only when the list says it is a battle map.
- When something on the list is unclear (statistics, who is who), ask instead of guessing.
