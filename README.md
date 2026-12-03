# Foundry prep tool

There are many bad use-cases for AI in RPGs. This, I hope, is an example of a good usage. After you've done all the hard preparation, let AI do the legwork and upload it to your Foundry.

The tool writes actors, items, handouts, and scenes to a running Foundry VTT world. One JSON file is one document. The tool opens Foundry in Chromium with no window - an "invisible" browser. The tool uses the game API and system hooks.

The tool is tested with Foundry 14 and the Delta Green system 2.0.1. Foundry 13 and the Delta Green system version 1.6.6 or 1.7.0 might work for actors (Agents, NPCs, monsters, vehicles) and handouts, but it will not work for Scenes.

The world must be on. In Foundry, do Launch World. Do not edit the database files (`*.ldb`, `*.log`, `MANIFEST`).
It should also work with Forge. The Forge Terms of Service prohibits scripts that simulate activity to keep a server from idling. I believe this project does not do that - it doesn't keep the server alive all the time and it runs only when told to. Every CLI command (including `generate`) opens its own browser session, so the assistant procedure in `AGENTS.md` builds an explicit list of paths and batches `list`, `schema`, `check`, and `apply`. As a safety guard against runaway loops, `prep` allows at most 30 browser sessions per 30 minutes per `FOUNDRY_URL` by default (tracked in `artifacts/sessions.json`); override this in `.env` with `FOUNDRY_MAX_SESSIONS` (`0` disables the limit) and `FOUNDRY_SESSION_WINDOW_MINUTES`. However, use it at your own risk. I take no responsibility if The Forge cancels your subscription.

## Download

Get this folder onto your computer (e.g. by cloning this repo), then open it in your assistant. The assistant can clone the repository for you if you don't know how. Paste the address of this project page and tell it to clone the repository and follow this file.

To download it yourself, click the green **Code** button at the top of the project page and choose **Download ZIP**. Unpack the archive and open the folder it contains. In Cursor, open the folder. In Claude Desktop, attach it. In Codex, make it the local project.

<details>
<summary><strong>Install tools before you start</strong></summary>

You need [uv](https://docs.astral.sh/uv/). `uv sync` downloads Python 3.12 or newer. You do not install Python yourself. On Windows you need [Git for Windows (Git Bash)](https://git-scm.com/). On macOS and Linux you need [Git](https://git-scm.com/).

The commands in this file are Bash, so on Windows run them in Git Bash.

### macOS and Linux

Install uv, then open a terminal (e.g. Terminal app on MacOS) in this directory:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync
uv run playwright install chromium
```

On Linux, if Chromium does not start, install its system libraries. That command needs administrator rights:

```bash
uv run playwright install-deps chromium
```

### Windows

1. Install [Git for Windows (Git Bash)](https://git-scm.com/download/win).
2. Install uv. Open PowerShell and run:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

3. Close PowerShell. Open **Git Bash** in this directory, so `uv` is on `PATH`, and run:

```bash
uv sync
uv run playwright install chromium
```

Use Git Bash for every later command in this file, including `cp .env.example .env`. The PowerShell `icacls` command in the next section is the one exception.

</details>

## First-time setup

1. In Foundry, log in as the GM.
2. Open Configuration → Users.
3. Create a user with the name `Prep`.
4. Set the role to Assistant GM.
5. Set a password for `Prep`.
6. Use `Prep` only for the tool. If `Prep` is already logged in, the tool cannot log in.

```bash
cp .env.example .env
```

On a computer with one user account, you can skip the permission command. The tool does not check file permissions.
On macOS or Linux you can limit access to the password file:

```bash
chmod 600 .env
```

On Windows, in PowerShell, you can do the same:

```powershell
icacls .env /inheritance:r /grant:r "${env:USERNAME}:(R,W)"
```

7. In `.env`, set `FOUNDRY_PASSWORD` to the `Prep` password.
8. Set `FOUNDRY_URL` to the world address. Use address of Foundry running locally (e.g. `http://127.0.0.1:30000`). You can also use an `https://` address on the internet if you're not hosting Foundry on your own machine.
9. Do not commit `.env` to Git or share it with others.

```bash
uv run prep doctor
```

Setup is complete when `doctor` prints `"ok": true` and exits with code 0. If it does not, the server is off, Launch World is not done, the password is wrong, or `Prep` is already logged in.

## Using an AI

There are two ways. They do not depend on each other. You can use one, the other, or both.

### An assistant in this folder

`AGENTS.md` is the procedure: `doctor`, one `list` and one `schema` call for the collections and types you need, local batch authoring (15–30 files), one `check` and one `apply` per batch, then lines in `content/PROGRESS.md` (`get` only when a write is not `ok`). Tell the assistant to follow that file.

The assistant must read and write files in this directory and run `uv run prep`. That works in Cursor with this folder open, in Claude Code, in the Claude Desktop app when this folder is attached, and in Codex in the ChatGPT desktop app or the Codex CLI when this folder is the local project.

claude.ai and chatgpt.com in a browser have no access to this directory and cannot run the tool. A regular chat in the ChatGPT desktop app has no folder either. Claude Desktop works once this folder is attached. Codex works once this folder is a local project: that view has the files and a terminal.

### `prep generate`

`generate` calls an OpenAI-compatible chat API. The tool posts to `{LLM_URL}/chat/completions` and sends `LLM_API_KEY` as a Bearer token when the key is set. The URL must already end in `/v1`.

A local server works. Leave the key empty:

```bash
LLM_URL=http://127.0.0.1:6969/v1
LLM_MODEL=gemma4
LLM_API_KEY=
```

Any server that speaks this API is fine: llama.cpp, Ollama (`http://127.0.0.1:11434/v1`), LM Studio, and others. `LLM_MODEL` is the name that server expects. Consider whether your local LLM should have thinking turned off, e.g. in llama.cpp `--reasoning-budget 0`.

A remote server works the same way. For [OpenRouter](https://openrouter.ai/):

```bash
LLM_URL=https://openrouter.ai/api/v1
LLM_MODEL=google/gemma-3-27b-it
LLM_API_KEY=sk-or-...
```

Use the model id from the OpenRouter model list. Do not commit the key.

`generate` still logs into Foundry, because it reads the field list from the running world. It writes the JSON file and stops. It does not run `apply`. Run `check` and `apply` yourself, or let an assistant do that.

```bash
uv run prep generate Actor npc --name "Night Guard" --brief "night guard at the mill" --out content/actors/night-guard.json
```

## Each document

The example files are `examples/npc.json`, `examples/tome.json`, `examples/handout.json`, and `examples/scene.json`.

Put your files in `content/`. Git ignores this directory, apart from dummy files so that you have the structure ready.

- Actors: `content/actors/`
- World items: `content/items/`
- Handouts: `content/journal/`
- Scenes: `content/scenes/`

A scene file holds only the background. Put one level in `levels`. `apply` reads the image and writes `width` and `height`. The example scene sets `grid.type` to 0, `tokenVision` to false, `fog.mode` to 0, and `ownership.default` to 2. The Foundry default values are for a battle map. With those values, players see a black screen. Do not put walls, lights, or tokens in the file. Make those objects in Foundry. `check` rejects them.

Put images in `content/assets/`. `apply` uploads the images to the `prep/` folder in the world data. In JSON, start the path with `prep/`. The file `content/assets/handouts/list.jpg` is `"src": "prep/handouts/list.jpg"`. If that file is already on the server and the local file is not changed, `apply` does not upload it again.

`check` and `apply` validate names throughout `content/assets/` before opening the browser or writing IDs. This includes unused files, hidden files, and empty folders. Names must be compatible with Windows on every operating system: no reserved names such as `CON.png`, forbidden characters such as `?` or `*`, trailing dots or spaces, or components longer than 255 UTF-16 code units. Paths must not collide after Unicode NFC normalization and case folding (for example, `Map/` and `map/`). Polish letters and spaces within names are allowed. A missing assets directory is fine.

Upload repeats this check before sending any files, including entries it normally skips. If validation fails, rename the file or folder and update any JSON references; the tool does not rename or silently skip invalid assets. These checks cover asset names, not other Foundry world data or total path-length limits at the destination.

```bash
uv run prep check content/actors/night-guard.json
uv run prep apply content/actors/night-guard.json
uv run prep get content/actors/night-guard.json
```

`check` does not change the file. `check` does not change the world. If `_id` is missing, `apply` adds `_id` and writes it in the file. Do not change that `_id`. The next `apply` updates the same document.

`apply` prints one JSON line for each file. The exit code is 0 when every line has `"status": "ok"`.

| `status` | What to do |
|---|---|
| `ok` | The document is in the world. |
| `partial` | Run `apply` on the same file again. |
| `incomplete` | The document is in the world. Correct the fields in `mismatches`. For `missingSystemItem` or `duplicateSystemItem`, stop and tell the GM. |
| `error` | Nothing was written. Correct the file. Use the message in the output. |

If a player is logged in to the world, `apply` stops. If another GM is logged in, run:

```bash
uv run prep apply <file> --allow-gm
```

The file sets only the fields that are in the file. Other fields stay as they are. This includes edits made in Foundry. If you delete a key from the file, the tool does not clear that field. To clear a field, set it to `""`, `0`, or `false`. The tool has no command to delete documents. It deletes only what it made itself: `smoke` removes the documents of its own test run, and `apply` on a vehicle removes the extra "Vehicle Frame" item that the system adds to the world's Items directory.

Do not put "Unarmed Attack" or "Vehicle Frame" in `items`. The system adds these items. Do not set `img` on a world item. The system selects the icon. Write `notes`, `description`, `handlerNotes`, and journal page text as HTML (`<p>…</p>`).

## Commands

`list` accepts one or more collections and `--folder` (`--type` works with a single collection). `schema` accepts either `<Document> <type>` or one or more `<Document:type>` pairs in one session. `check` and `apply` accept explicit file paths or shell globs. A shell glob intentionally processes every matching file: in `apply`, it re-applies previously saved files too and can overwrite fields edited by hand in Foundry, so pass explicit paths when applying only a new batch.

```bash
uv run prep doctor
uv run prep list Item
uv run prep list Actor Item JournalEntry Scene
uv run prep list Item --folder "Melee weapons"
uv run prep list Actor --type npc
uv run prep schema Actor npc
uv run prep schema Actor:npc Item:weapon JournalEntryPage:text Scene:base
uv run prep get content/items/melee/knife.json
uv run prep get Item.OsW9m877sce0LdsO
uv run prep check content/items/firearms/*.json
uv run prep apply content/items/firearms/*.json
uv run prep apply content/actors/night-guard.json --allow-gm
uv run prep smoke
uv run prep smoke --keep --allow-gm
uv run prep generate Actor npc --name "Night Guard" --brief "night guard" --out content/actors/night-guard.json
```

| Command | Action |
|---|---|
| `doctor` | Checks that the world is on, that `Prep` can log in, and reports the Foundry version and the system version. |
| `list <Actor\|Item\|JournalEntry\|Scene>...` | Prints `_id`, name, type, and folder. One collection prints a JSON array; multiple collections print an object keyed by collection name in one session. Use `--folder NAME`, or `--type TYPE` with a single collection. |
| `schema <Document> <type>` or `schema <Document:type>...` | Prints the fields you can set (`Actor`, `Item`, `JournalEntryPage`, `Scene`, or `Level`). Single `<Document> <type>` prints the schema object; `<Document:type>...` fetches all pairs in one session and prints `{ "Document:type": { "ok": true, "data": ... } }`. |
| `get <file.json\|UUID>` | Prints the document from the world. A UUID has the form `Item.16CHARACTERCODE`. |
| `check <file>...` | Checks the files. `check` does not write. |
| `apply <file>...` | Writes the files. Use `--allow-gm` when another GM is logged in. |
| `smoke` | Runs the full chain on the live world, then deletes the documents that this run created. `--keep` leaves those documents. `--allow-gm` works as it does for `apply`. |
| `generate <Actor\|Item\|JournalEntry> <type>` | A model writes one file. You must set `--name`, `--brief`, and `--out`. `--overwrite` replaces an existing file. `generate` does not write to the world. See [Using an AI](#using-an-ai). |

`apply --debug-fail-after update` stops the write in the middle. You can also use `createEmbedded` or `updateEmbedded`. Use this flag only to test the `partial` status. Do not use it for normal work.


To run the tests with no live world:

```bash
uv run -m unittest discover -s tests -b
```
