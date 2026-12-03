"""CLI and browser session for Foundry world prep."""

from __future__ import annotations

import argparse
import asyncio
import base64
import glob
import json
import os
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import logic

SMOKE_FOLDER = "Prep \u2013 smoke"
TOME_IMG = "systems/deltagreen/assets/icons/book-cover.svg"
WEAPON_IMG = "systems/deltagreen/assets/icons/swap-bag-black-bg.svg"


class UserError(Exception):
    pass


@dataclass
class Settings:
    url: str
    user: str
    password: str
    llm_url: str | None
    llm_model: str | None
    llm_api_key: str | None
    max_sessions: int = logic.DEFAULT_MAX_SESSIONS
    session_window_minutes: int = logic.DEFAULT_SESSION_WINDOW_MINUTES


@dataclass
class ApplyJob:
    file: str
    document: dict


@dataclass
class Prepared:
    file: str
    document: dict | None
    early: dict | None


def project_root() -> Path:
    cwd = Path.cwd()
    if (cwd / "prep.py").exists() and (cwd / "foundry_page.js").exists():
        return cwd
    return Path(__file__).resolve().parent


def resource_path(name: str) -> Path:
    for candidate in (Path.cwd() / name, Path(__file__).resolve().parent / name):
        if candidate.exists():
            return candidate
    raise logic.EnvError(f"Missing file {name}. Run the command from the tool directory.")


async def publish_assets(session, assets_dir: Path, index_path: Path) -> list[str]:
    files = logic.asset_files(assets_dir)
    if not files:
        return []
    listing = await session.evaluate("LIST_REMOTE", {"dirs": sorted({item["target"] for item in files})})
    if listing.get("error") and not listing.get("files"):
        raise logic.EnvError(listing["error"])
    remote = logic.normalize_remote_paths(listing.get("files") or [])
    index = logic.load_upload_index(index_path)
    uploaded = []
    for item in logic.pending_uploads(files, remote, index):
        result = await session.evaluate(
            "UPLOAD_ASSET",
            {
                "target": item["target"],
                "name": item["name"],
                "path": item["path"],
                "base64": base64.b64encode(item["file"].read_bytes()).decode("ascii"),
            },
        )
        if not result or result.get("error"):
            raise logic.EnvError(
                f"Could not upload {item['path']}: {(result or {}).get('error') or 'no response'}"
            )
        index[item["path"]] = {"size": item["size"], "mtime": item["mtime"]}
        logic.save_upload_index(index_path, index)
        uploaded.append(item["path"])
        log(item["path"])
    return uploaded


def display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def configure_stdio(stdout=None, stderr=None) -> None:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    for stream in (out, err):
        if stream is not None and hasattr(stream, "reconfigure"):
            # encoding= alone resets errors to "strict"; keep the current mode
            # (stderr defaults to "backslashreplace"). newline="\n" stops the
            # Windows wrapper from turning those LF writes into CRLF.
            stream.reconfigure(
                encoding="utf-8",
                errors=getattr(stream, "errors", None) or "strict",
                newline="\n",
            )


def expand_file_args(files: list[str]) -> list[Path]:
    paths: list[Path] = []
    for item in files:
        candidate = Path(item)
        if candidate.exists() or not glob.has_magic(item):
            paths.append(candidate)
            continue
        matches = sorted(
            (Path(found) for found in glob.glob(item, recursive=True) if Path(found).is_file()),
            key=lambda p: p.as_posix(),
        )
        if not matches:
            raise UserError(f"No files match the pattern: {item}")
        paths.extend(matches)
    return paths


def log(message: str) -> None:
    print(message, file=sys.stderr)


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def load_settings() -> Settings:
    from dotenv import load_dotenv

    load_dotenv(project_root() / ".env", encoding="utf-8-sig")
    url = os.environ.get("FOUNDRY_URL", "http://127.0.0.1:30000").rstrip("/")
    user = os.environ.get("FOUNDRY_USER", "Prep")
    password = os.environ.get("FOUNDRY_PASSWORD", "")
    try:
        max_sessions = logic.parse_int_setting(
            "FOUNDRY_MAX_SESSIONS",
            os.environ.get("FOUNDRY_MAX_SESSIONS"),
            default=logic.DEFAULT_MAX_SESSIONS,
            minimum=0,
        )
        session_window_minutes = logic.parse_int_setting(
            "FOUNDRY_SESSION_WINDOW_MINUTES",
            os.environ.get("FOUNDRY_SESSION_WINDOW_MINUTES"),
            default=logic.DEFAULT_SESSION_WINDOW_MINUTES,
            minimum=1,
        )
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    return Settings(
        url=url,
        user=user,
        password=password,
        llm_url=os.environ.get("LLM_URL") or None,
        llm_model=os.environ.get("LLM_MODEL") or None,
        llm_api_key=os.environ.get("LLM_API_KEY") or None,
        max_sessions=max_sessions,
        session_window_minutes=session_window_minutes,
    )


def doctor_warnings(foundry: str, system: str, console_errors: int) -> list[str]:
    warnings = []
    if not str(foundry).startswith("14."):
        warnings.append(f"Foundry {foundry} is not a 14.x version")
    if system != "deltagreen 2.0.1":
        warnings.append(f"System {system} is not deltagreen 2.0.1")
    if console_errors > 0:
        warnings.append(
            f"Console: {console_errors} errors (a WebGL error from Dice So Nice is expected in headless mode)"
        )
    return warnings


class FoundrySession:
    def __init__(self, command: str, settings: Settings):
        self.command = command
        self.settings = settings
        self.console: list[str] = []
        self.console_errors = 0
        self.page = None
        self.browser = None
        self.context = None
        self._playwright = None
        self._session_lock: logic.FileLock | None = None
        self.js = logic.load_js(resource_path("foundry_page.js"))
        self.started = time.monotonic()
        self.startup_seconds = None

    async def __aenter__(self):
        lock = logic.active_session_lock(project_root() / "artifacts" / "active.lock")
        lock.acquire()
        self._session_lock = lock
        try:
            logic.claim_session_slot(
                project_root() / "artifacts" / "sessions.json",
                self.settings.url,
                max_sessions=self.settings.max_sessions,
                window_minutes=self.settings.session_window_minutes,
            )
        except BaseException:
            self._release_lock()
            raise
        try:
            await self._start()
            await self._login()
        except Exception as exc:
            await self._capture(exc)
            raise
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, exc_type, exc, _tb):
        if exc is not None:
            await self._capture(exc)
        else:
            await self.close()
        return False

    async def _start(self) -> None:
        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()
        self.browser = await self._launch()
        self.context = await self.browser.new_context(
            viewport={"width": 1920, "height": 1080},
            device_scale_factor=1,
        )
        await self.context.add_init_script("localStorage.setItem('core.noCanvas', 'true');")
        self.page = await self.context.new_page()
        self.page.on("console", self._on_console)
        self.page.on("pageerror", self._on_pageerror)

    async def _capture(self, exc: BaseException) -> None:
        paths: list[Path] = []
        if self.browser is not None:
            try:
                paths = await self.dump_artifacts()
            except Exception as dump_error:
                log(f"Could not save diagnostics: {dump_error}")
        try:
            await self.close()
        except Exception as close_error:
            log(f"Could not close the browser: {close_error}")
        if paths:
            log("Diagnostics saved: " + ", ".join(str(path) for path in paths))

    async def _launch(self):
        errors = []
        attempts = [{}, {"args": ["--no-sandbox", "--disable-dev-shm-usage"]}]
        for kwargs in attempts:
            try:
                return await self._playwright.chromium.launch(headless=True, **kwargs)
            except Exception as exc:
                errors.append(str(exc))
        raise logic.EnvError("Could not start Chromium. " + " | ".join(errors))

    def _on_console(self, msg) -> None:
        if msg.type in {"error", "warning"}:
            self.console.append(f"[{msg.type}] {msg.text}")
        if msg.type == "error":
            self.console_errors += 1

    def _on_pageerror(self, err) -> None:
        self.console.append(f"[pageerror] {err}")
        self.console_errors += 1

    async def evaluate(self, name: str, arg=None):
        source = self.js[name]
        wrapper = "(arg) => { const fn = (\n" + source + "\n); return fn(arg); }"
        return await self.page.evaluate(wrapper, arg)

    async def _login(self) -> None:
        url = self.settings.url
        try:
            await self.page.goto(f"{url}/join", wait_until="domcontentloaded", timeout=30_000)
        except Exception as exc:
            raise logic.EnvError(f"Foundry does not respond at {url}.") from exc
        from urllib.parse import urlparse

        path = urlparse(self.page.url).path.rstrip("/")
        if not path.endswith("/join"):
            raise logic.EnvError(
                f"The world is not running (redirected to {self.page.url}). "
                f"Open {url} and click Launch World."
            )
        try:
            await self.page.wait_for_function("() => window.game?.users?.size > 0", timeout=30_000)
        except Exception as exc:
            raise logic.EnvError(f"Foundry does not respond at {url}.") from exc
        try:
            result = await self.evaluate(
                "LOGIN",
                {"userName": self.settings.user, "password": self.settings.password},
            )
        except Exception as exc:
            raise logic.EnvError(f"Login failed: {exc}") from exc
        if not result or not result.get("ok"):
            raise logic.EnvError((result or {}).get("error") or "Login failed")
        try:
            await self.page.goto(
                logic.game_url(url, result.get("redirect")),
                wait_until="domcontentloaded",
                timeout=120_000,
            )
            await self.page.wait_for_function("() => window.game?.ready === true", timeout=120_000)
        except Exception as exc:
            raise logic.EnvError("The world did not reach game.ready.") from exc
        self.startup_seconds = round(time.monotonic() - self.started, 1)

    async def dump_artifacts(self) -> list[Path]:
        directory = project_root() / "artifacts"
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        stem = directory / f"{stamp}-{self.command}"
        paths = []
        log_path = stem.with_suffix(".log")
        log_path.write_text("\n".join(self.console) + ("\n" if self.console else ""), encoding="utf-8", newline="\n")
        paths.append(log_path)
        if self.page is not None:
            png = stem.with_suffix(".png")
            try:
                await self.page.screenshot(path=str(png), full_page=True)
                paths.append(png)
            except Exception as exc:
                self.console.append(f"[screenshot] {exc}")
                log_path.write_text("\n".join(self.console) + "\n", encoding="utf-8", newline="\n")
        return paths

    def _release_lock(self) -> None:
        if self._session_lock is not None:
            self._session_lock.release()
            self._session_lock = None

    async def close(self) -> None:
        try:
            if self.context is not None:
                await self.context.close()
                self.context = None
            if self.browser is not None:
                await self.browser.close()
                self.browser = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None
        finally:
            self._release_lock()
        import gc

        gc.collect()


def prepare_apply_paths(paths: list[Path], assets_dir: Path) -> list[Prepared]:
    prepared = []
    for path in paths:
        label = display_path(path)
        local = logic.local_check(path, assets_dir)
        if not local["ok"]:
            prepared.append(
                Prepared(
                    file=label,
                    document=None,
                    early=logic.apply_result(
                        label,
                        status="error",
                        reason="; ".join(local["errors"]),
                    ),
                )
            )
            continue
        document = local["document"]
        updated, missing = logic.assign_missing_ids(document)
        updated, sized = logic.fill_scene_size(updated, assets_dir)
        if missing or sized:
            try:
                logic.write_json_atomic(path, updated)
            except OSError as exc:
                prepared.append(
                    Prepared(
                        file=label,
                        document=None,
                        early=logic.apply_result(label, status="error", reason=f"Could not write _id to the file: {exc}"),
                    )
                )
                continue
        prepared.append(Prepared(file=label, document=updated, early=None))
    return prepared


async def poll_state(session, js_name: str, doc_id: str, timeout: float, interval: float) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        state = await session.evaluate(js_name, doc_id)
        if state.get("ready") or time.monotonic() >= deadline:
            return state
        await asyncio.sleep(interval)


def _system_missing(state: dict, doc_type: str) -> bool:
    if doc_type == "vehicle":
        return state.get("anyNamed", 0) == 0 and state.get("count", 0) == 0
    return state.get("count", 0) == 0


def _system_reason(state: dict) -> str | None:
    if state.get("ready"):
        return None
    if state.get("count", 0) > 1:
        ids = ", ".join(state.get("ids") or [])
        return f"duplicateSystemItem: {ids}"
    return "missingSystemItem"


async def ensure_system_item(session, doc_id: str, doc_type: str, action: str, poll_timeout: float, poll_interval: float):
    if doc_type == "agent":
        state_name, call_name = "AGENT_STATE", "CALL_UNARMED"
    else:
        state_name, call_name = "VEHICLE_STATE", "CALL_VEHICLE"
    first_timeout = poll_timeout if action == "created" else 0
    state = await poll_state(session, state_name, doc_id, first_timeout, poll_interval)
    if not state.get("ready") and _system_missing(state, doc_type):
        called = await session.evaluate(call_name, doc_id)
        if called and called.get("error") and not called.get("skipped"):
            return f"missingSystemItem: {called['error']}"
        state = await poll_state(session, state_name, doc_id, poll_timeout, poll_interval)
    return _system_reason(state)


async def apply_one(
    session,
    job: ApplyJob,
    *,
    fail_after: str | None,
    poll_timeout: float,
    poll_interval: float,
    extra_warnings: list[str],
) -> dict:
    document_name = job.document["documentName"]
    data = job.document["data"]
    warnings = list(extra_warnings)
    validated = await session.evaluate("VALIDATE", {"documentName": document_name, "data": data})
    validation_errors = logic.validation_errors(document_name, data, validated)
    if validation_errors:
        return logic.apply_result(job.file, status="error", reason="; ".join(validation_errors), warnings=warnings)

    pre_frames = None
    if document_name == "Actor" and data.get("type") == "vehicle":
        pre_frames = await session.evaluate("WORLD_FRAMES")

    upsert = await session.evaluate(
        "UPSERT",
        {
            "documentName": document_name,
            "folder": job.document.get("folder"),
            "data": data,
            "failAfter": fail_after,
        },
    )
    if upsert.get("error"):
        steps = list(upsert.get("stepsDone") or [])
        status = "partial" if steps else "error"
        action = "created" if "create" in steps else ("updated" if "update" in steps else None)
        return logic.apply_result(
            job.file,
            status=status,
            action=action,
            steps=steps,
            uuid=upsert.get("uuid"),
            reason=upsert.get("error"),
            warnings=warnings,
        )

    steps = list(upsert.get("steps") or [])
    doc_id = upsert.get("id")
    doc_type = upsert.get("type") or data.get("type")

    system_reason = None
    if document_name == "Actor" and doc_type in {"agent", "vehicle"} and doc_id:
        system_reason = await ensure_system_item(
            session, doc_id, doc_type, upsert.get("action") or "updated", poll_timeout, poll_interval
        )

    cleaned: list = []
    if pre_frames is not None:
        cleaned = await session.evaluate("DELETE_FRAMES", pre_frames) or []

    fetched = await session.evaluate("GET", {"documentName": document_name, "id": doc_id})
    mismatches: list = []
    if fetched.get("error"):
        mismatches.append({"path": "data", "expected": data.get("_id"), "actual": None})
    else:
        mismatches, html_warnings = logic.compare_document(job.document, fetched["data"])
        warnings.extend(html_warnings)

    status = "ok"
    reason = None
    if system_reason:
        status = "incomplete"
        reason = system_reason
    if mismatches:
        status = "incomplete"
        reason = "mismatches" if reason is None else f"{reason}; mismatches"
    return logic.apply_result(
        job.file,
        status=status,
        action=upsert.get("action"),
        steps=steps,
        uuid=upsert.get("uuid"),
        reason=reason,
        mismatches=mismatches,
        cleaned_world_items=cleaned,
        warnings=warnings,
    )


async def guard_session(session, allow_gm: bool) -> list[str]:
    users = await session.evaluate("OTHER_USERS")
    return logic.guard_from_users(users, allow_gm)


async def apply_in_session(
    session,
    jobs: list[ApplyJob],
    *,
    allow_gm: bool,
    fail_after: str | None,
    poll_timeout: float,
    poll_interval: float,
    settle_seconds: float,
) -> list[dict]:
    warnings = await guard_session(session, allow_gm)
    results: list[dict] = []
    wrote = False
    try:
        for job in jobs:
            result = await apply_one(
                session,
                job,
                fail_after=fail_after,
                poll_timeout=poll_timeout,
                poll_interval=poll_interval,
                extra_warnings=warnings,
            )
            if result["status"] != "error" or result["steps"]:
                wrote = True
            results.append(result)
    except logic.EnvError:
        raise
    except Exception as exc:
        done = {result["file"] for result in results}
        for job in jobs:
            if job.file in done:
                continue
            results.append(logic.apply_result(job.file, status="error", reason=str(exc), warnings=warnings))
        raise logic.EnvError(str(exc), results) from exc
    if settle_seconds and wrote:
        await asyncio.sleep(settle_seconds)
    return results


async def check_in_session(session, paths: list[Path], assets_dir: Path) -> list[dict]:
    results = []
    for path in paths:
        label = display_path(path)
        local = logic.local_check(path, assets_dir)
        if not local["ok"] or local["document"] is None:
            results.append(
                logic.check_result(
                    label,
                    ok=False,
                    errors=local["errors"],
                    missing_ids=local["missingIds"],
                    will_be=None,
                )
            )
            continue
        document = local["document"]
        data = logic.with_temporary_ids(document["data"])
        remote = await session.evaluate(
            "VALIDATE",
            {"documentName": document["documentName"], "data": data},
        )
        errors = logic.validation_errors(document["documentName"], data, remote)
        ok = not errors
        will_be = None
        if ok:
            will_be = "updated" if remote.get("exists") else "created"
        results.append(
            logic.check_result(
                label,
                ok=ok,
                errors=errors,
                missing_ids=local["missingIds"],
                will_be=will_be,
            )
        )
    return results


def post_chat(body: dict, url: str, api_key: str | None) -> str:
    endpoint = url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = Request(endpoint, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urlopen(request, timeout=180) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise UserError(f"The model rejected the request ({exc.code}): {detail}") from exc
    except URLError as exc:
        raise UserError(f"The model does not respond at {url}. {exc}") from exc
    try:
        content = payload["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise UserError(f"Unexpected model response: {payload}") from exc
    return content


async def run_generate(
    session,
    settings: Settings,
    *,
    document_name: str,
    type_name: str,
    name: str,
    brief: str,
    out: Path,
    overwrite: bool,
    post_chat,
    assets_dir: Path,
    artifacts_dir: Path,
) -> int:
    if out.exists() and not overwrite:
        log(f"File already exists: {out}. Use --overwrite.")
        return 1
    schema_document = "JournalEntryPage" if document_name == "JournalEntry" else document_name
    schema = await session.evaluate("SCHEMA", {"documentName": schema_document, "type": type_name})
    if schema.get("error"):
        raise UserError(schema["error"])
    example_name = {"Actor": "npc.json", "Item": "tome.json", "JournalEntry": "handout.json"}[document_name]
    example = json.loads((project_root() / "examples" / example_name).read_text(encoding="utf-8-sig"))
    rules = logic.rules_from_agents(project_root() / "AGENTS.md")
    messages = logic.initial_messages(
        rules=rules,
        schema=schema.get("data") or schema,
        example=example,
        document_name=document_name,
        type_name=type_name,
        name=name,
        brief=brief,
    )
    last_raw = ""
    last_errors: list[str] = []
    for _attempt in range(3):
        last_raw = post_chat(logic.build_chat_body(settings.llm_model, messages), settings.llm_url, settings.llm_api_key)
        try:
            document = logic.extract_json_object(last_raw)
        except (ValueError, json.JSONDecodeError) as exc:
            last_errors = [f"Cannot parse JSON: {exc}"]
            messages.append({"role": "assistant", "content": last_raw})
            messages.append({"role": "user", "content": "Errors:\n" + "\n".join(last_errors)})
            continue
        errors = []
        if document.get("documentName") != document_name:
            errors.append(f"documentName must be {document_name}")
        data = document.get("data") if isinstance(document.get("data"), dict) else {}
        if data.get("name") != name:
            errors.append(f"data.name must be {name}")
        if document_name != "JournalEntry" and data.get("type") != type_name:
            errors.append(f"data.type must be {type_name}")
        if not errors:
            local = logic.local_check_document(document, assets_dir=assets_dir, file_label=str(out))
            errors.extend(local["errors"])
            if not errors and local["document"] is not None:
                temp_data = logic.with_temporary_ids(local["document"]["data"])
                remote = await session.evaluate(
                    "VALIDATE",
                    {
                        "documentName": document["documentName"],
                        "data": temp_data,
                    },
                )
                errors.extend(logic.validation_errors(document["documentName"], temp_data, remote))
        if not errors:
            logic.write_json_atomic(out, document)
            log(f"Saved {out}")
            return 0
        last_errors = errors
        messages.append({"role": "assistant", "content": last_raw})
        messages.append(
            {
                "role": "user",
                "content": "check failed:\n" + "\n".join(f"- {item}" for item in errors) + "\nFix the whole JSON.",
            }
        )
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    artifact = artifacts_dir / f"{stamp}-generate.json"
    artifact.write_text(last_raw, encoding="utf-8", newline="\n")
    log(f"Still failing after 3 attempts. Last version: {artifact}")
    for item in last_errors:
        log(item)
    return 1


def _unarmed(actor: dict) -> list[dict]:
    found = []
    for item in actor.get("items") or []:
        flags = ((item.get("flags") or {}).get("deltagreen") or {})
        if item.get("name") == "Unarmed Attack" or flags.get("SystemName") == "unarmed-attack":
            found.append(item)
    return found


def _frames(actor: dict) -> list[dict]:
    found = []
    for item in actor.get("items") or []:
        flags = ((item.get("flags") or {}).get("deltagreen") or {})
        if item.get("name") == "Vehicle Frame" and flags.get("AutoAdded") is True:
            found.append(item)
    return found


def _row(number: int, title: str, status: str, detail: str) -> dict:
    return {"n": number, "title": title, "status": status, "detail": detail}


async def _fetch(session, document_name: str, doc_id: str) -> dict:
    result = await session.evaluate("GET", {"documentName": document_name, "id": doc_id})
    if result.get("error"):
        raise UserError(f"{document_name} {doc_id}: {result['error']}")
    return result["data"]


def _print_smoke(report: dict) -> None:
    rows = report["results"]
    width = max((len(row["title"]) for row in rows), default=10)
    for row in rows:
        log(f"{row['n']:>2}  {row['status']:<4}  {row['title']:<{width}}  {row['detail']}")
    print(json.dumps(report, ensure_ascii=False, indent=2))


async def smoke_in_session(
    session,
    _settings: Settings,
    *,
    keep: bool,
    allow_gm: bool,
    png_path: Path,
    work_dir: Path,
    settle_seconds: float = 1.0,
    poll_timeout: float = 15.0,
    poll_interval: float = 0.25,
) -> dict:
    await guard_session(session, allow_gm)
    work_dir.mkdir(parents=True, exist_ok=True)
    assets = work_dir / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "smoke.png").write_bytes(png_path.read_bytes())
    ids = {
        key: logic.new_id()
        for key in ("agent", "tome", "npc", "weapon", "weapon2", "vehicle", "journal", "text", "image", "scene")
    }
    files = {
        "agent": _smoke_actor("Smoke Agent", "agent", ids["agent"]),
        "tome": {
            "documentName": "Item",
            "folder": SMOKE_FOLDER,
            "data": {"_id": ids["tome"], "name": "Smoke Tome", "type": "tome"},
        },
        "npc": _smoke_actor(
            "Smoke NPC",
            "npc",
            ids["npc"],
            [{"_id": ids["weapon"], "name": "Smoke Weapon", "type": "weapon"}],
        ),
        "vehicle": _smoke_actor("Smoke Vehicle", "vehicle", ids["vehicle"]),
        "handout": {
            "documentName": "JournalEntry",
            "folder": SMOKE_FOLDER,
            "data": {
                "_id": ids["journal"],
                "name": "Smoke Handout",
                "pages": [
                    {
                        "_id": ids["text"],
                        "name": "Text",
                        "type": "text",
                        "text": {"content": "<p>Smoke.</p>", "format": 1},
                    },
                    {"_id": ids["image"], "name": "Scan", "type": "image", "src": "prep/smoke.png"},
                ],
            },
        },
        "scene": {
            "documentName": "Scene",
            "folder": SMOKE_FOLDER,
            "data": {
                "_id": ids["scene"],
                "name": "Smoke Scene",
                "navigation": False,
                "grid": {"type": 0},
                "tokenVision": False,
                "fog": {"mode": 0},
                "ownership": {"default": 2},
                "levels": [{"name": "Background", "background": {"src": "prep/smoke.png"}}],
            },
        },
    }
    paths = {}
    for name, document in files.items():
        path = work_dir / f"{name}.json"
        logic.write_json_atomic(path, document)
        paths[name] = path
    prepared = prepare_apply_paths(list(paths.values()), assets)
    await publish_assets(session, assets, work_dir / "asset-index.json")
    jobs = [ApplyJob(item.file, item.document) for item in prepared if item.document is not None]
    rows: list[dict] = []
    by_file: dict[str, dict] = {}
    try:
        first = await apply_in_session(
            session,
            jobs,
            allow_gm=allow_gm,
            fail_after=None,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
            settle_seconds=settle_seconds,
        )
        by_file = {result["file"]: result for result in first}
        agent = await _fetch(session, "Actor", ids["agent"])
        tome = await _fetch(session, "Item", ids["tome"])
        npc = await _fetch(session, "Actor", ids["npc"])
        vehicle = await _fetch(session, "Actor", ids["vehicle"])
        journal = await _fetch(session, "JournalEntry", ids["journal"])
        scene = await _fetch(session, "Scene", ids["scene"])
        counts = {
            "agent": len(agent.get("items") or []),
            "npc": len(npc.get("items") or []),
            "vehicle": len(vehicle.get("items") or []),
            "journal": len(journal.get("pages") or []),
            "scene": len(scene.get("levels") or []),
        }
        rows.append(_judge_agent(by_file.get(paths["agent"].name) or _by_display(by_file, paths["agent"]), agent))
        rows.append(_judge_tome(by_file.get(paths["tome"].name) or _by_display(by_file, paths["tome"]), tome))
        rows.append(_judge_npc(by_file.get(paths["npc"].name) or _by_display(by_file, paths["npc"]), npc, ids["weapon"]))
        rows.append(_judge_vehicle(by_file.get(paths["vehicle"].name) or _by_display(by_file, paths["vehicle"]), vehicle))
        rows.append(_judge_handout(by_file.get(paths["handout"].name) or _by_display(by_file, paths["handout"]), journal))
        rows.append(_judge_scene(by_file.get(paths["scene"].name) or _by_display(by_file, paths["scene"]), scene))

        second = await apply_in_session(
            session,
            jobs,
            allow_gm=allow_gm,
            fail_after=None,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
            settle_seconds=settle_seconds,
        )
        agent = await _fetch(session, "Actor", ids["agent"])
        npc = await _fetch(session, "Actor", ids["npc"])
        vehicle = await _fetch(session, "Actor", ids["vehicle"])
        journal = await _fetch(session, "JournalEntry", ids["journal"])
        scene = await _fetch(session, "Scene", ids["scene"])
        rows.append(
            _judge_reapply(
                second,
                counts,
                {
                    "agent": len(agent.get("items") or []),
                    "npc": len(npc.get("items") or []),
                    "vehicle": len(vehicle.get("items") or []),
                    "journal": len(journal.get("pages") or []),
                    "scene": len(scene.get("levels") or []),
                },
                len(_unarmed(agent)),
                len(_frames(vehicle)),
                paths["vehicle"],
            )
        )

        poisoned = json.loads(paths["agent"].read_text(encoding="utf-8"))
        poisoned["data"]["items"] = [{"_id": logic.new_id(), "name": "Unarmed Attack", "type": "weapon"}]
        checked = logic.local_check_document(poisoned, assets_dir=assets, file_label="agent.json")
        again = await _fetch(session, "Actor", ids["agent"])
        if checked["ok"] or not any("Unarmed Attack" in error for error in checked["errors"]):
            rows.append(_row(8, "system item rejected", "FAIL", "check let Unarmed Attack through"))
        elif len(_unarmed(again)) != 1:
            rows.append(_row(8, "system item rejected", "FAIL", "the world changed"))
        else:
            rows.append(_row(8, "system item rejected", "PASS", "check rejected Unarmed Attack, world unchanged"))

        npc_doc = json.loads(paths["npc"].read_text(encoding="utf-8"))
        npc_doc["data"].setdefault("items", []).append(
            {"_id": ids["weapon2"], "name": "Smoke Weapon 2", "type": "weapon"}
        )
        logic.write_json_atomic(paths["npc"], npc_doc)
        npc_job = ApplyJob(display_path(paths["npc"]), npc_doc)
        partial = (
            await apply_in_session(
                session,
                [npc_job],
                allow_gm=allow_gm,
                fail_after="update",
                poll_timeout=poll_timeout,
                poll_interval=poll_interval,
                settle_seconds=settle_seconds,
            )
        )[0]
        repaired = (
            await apply_in_session(
                session,
                [npc_job],
                allow_gm=allow_gm,
                fail_after=None,
                poll_timeout=poll_timeout,
                poll_interval=poll_interval,
                settle_seconds=settle_seconds,
            )
        )[0]
        npc = await _fetch(session, "Actor", ids["npc"])
        rows.append(_judge_partial(partial, repaired, npc, ids["weapon"], ids["weapon2"]))
    except UserError as exc:
        rows.append(_row(len(rows) + 1, "aborted", "FAIL", str(exc)))
    finally:
        if not keep:
            documents = [
                {"documentName": "Actor", "id": ids["agent"]},
                {"documentName": "Item", "id": ids["tome"]},
                {"documentName": "Actor", "id": ids["npc"]},
                {"documentName": "Actor", "id": ids["vehicle"]},
                {"documentName": "JournalEntry", "id": ids["journal"]},
                {"documentName": "Scene", "id": ids["scene"]},
            ]
            try:
                await session.evaluate("DELETE_CREATED", {"documents": documents, "folderName": SMOKE_FOLDER})
            except Exception as exc:
                rows.append(_row(10, "cleanup", "FAIL", str(exc)))
    report = {"ok": all(row["status"] != "FAIL" for row in rows), "results": rows}
    _print_smoke(report)
    return report


def _by_display(results: dict[str, dict], path: Path) -> dict | None:
    return results.get(display_path(path)) or results.get(path.name)


def _smoke_actor(name: str, type_name: str, doc_id: str, items: list | None = None) -> dict:
    data = {"_id": doc_id, "name": name, "type": type_name}
    if items is not None:
        data["items"] = items
    return {"documentName": "Actor", "folder": SMOKE_FOLDER, "data": data}


def _status_detail(result: dict | None) -> str:
    if result is None:
        return "no apply result"
    if result["status"] == "ok":
        return "ok"
    return f"{result['status']}: {result.get('reason')}"


def _judge_agent(result: dict | None, actor: dict) -> dict:
    attacks = _unarmed(actor)
    flagged = [
        item
        for item in attacks
        if ((item.get("flags") or {}).get("deltagreen") or {}).get("SystemName") == "unarmed-attack"
    ]
    linked = ((actor.get("prototypeToken") or {}).get("actorLink") is True)
    if result and result["status"] == "ok" and len(attacks) == 1 and len(flagged) == 1 and linked:
        return _row(1, "agent", "PASS", "one Unarmed Attack and actorLink")
    return _row(
        1,
        "agent",
        "FAIL",
        f"{_status_detail(result)}; attacks={len(attacks)}; flags={len(flagged)}; actorLink={linked}",
    )


def _judge_tome(result: dict | None, item: dict) -> dict:
    if result and result["status"] == "ok" and item.get("img") == TOME_IMG:
        return _row(2, "tome", "PASS", "tome icon set by the hook")
    return _row(2, "tome", "FAIL", f"{_status_detail(result)}; img={item.get('img')}")


def _judge_npc(result: dict | None, actor: dict, weapon_id: str) -> dict:
    weapons = [item for item in actor.get("items") or [] if item.get("_id") == weapon_id]
    if not weapons:
        return _row(3, "npc", "FAIL", f"weapon {weapon_id} missing")
    if len(actor.get("items") or []) != 1:
        ids = [item.get("_id") for item in actor.get("items") or []]
        return _row(3, "npc", "FAIL", f"NPC has {len(ids)} items instead of 1: {ids}")
    if _unarmed(actor):
        return _row(3, "npc", "FAIL", "NPC got an Unarmed Attack")
    img = weapons[0].get("img")
    base = _status_detail(result)
    if result is None or result["status"] != "ok":
        return _row(3, "npc", "FAIL", base)
    if img == WEAPON_IMG:
        return _row(3, "npc", "PASS", "weapon id matches, icon set by the hook")
    return _row(3, "npc", "WARN", f"the hook did not set the weapon icon on the actor (img={img})")


def _judge_vehicle(result: dict | None, actor: dict) -> dict:
    frames = _frames(actor)
    flag = ((actor.get("flags") or {}).get("deltagreen") or {}).get("DefaultVehicleArmorAdded") is True
    cleaned = (result or {}).get("cleanedWorldItems") or []
    if result and result["status"] == "ok" and len(frames) == 1 and flag and len(cleaned) == 1:
        return _row(4, "vehicle", "PASS", "one frame, extra world item removed")
    return _row(
        4,
        "vehicle",
        "FAIL",
        f"{_status_detail(result)}; frames={len(frames)}; flag={flag}; cleaned={len(cleaned)}",
    )


def _judge_handout(result: dict | None, journal: dict) -> dict:
    pages = journal.get("pages") or []
    kinds = [page.get("type") for page in pages]
    src = next((page.get("src") for page in pages if page.get("type") == "image"), None)
    if result and result["status"] == "ok" and kinds == ["text", "image"] and src == "prep/smoke.png":
        return _row(5, "handout", "PASS", "two pages, src matches")
    return _row(5, "handout", "FAIL", f"{_status_detail(result)}; types={kinds}; src={src}")


def _judge_scene(result: dict | None, scene: dict) -> dict:
    levels = scene.get("levels") or []
    level_id = levels[0].get("_id") if len(levels) == 1 else None
    src = ((levels[0].get("background") or {}).get("src")) if len(levels) == 1 else None
    size = (scene.get("width"), scene.get("height"))
    ok = (
        result is not None
        and result["status"] == "ok"
        and level_id == logic.DEFAULT_LEVEL_ID
        and scene.get("initialLevel") == level_id
        and src == "prep/smoke.png"
        and scene.get("thumb") == "prep/smoke.png"
        and size == (1, 1)
    )
    if ok:
        return _row(6, "scene", "PASS", "one level with a background, size from the image, thumbnail set")
    return _row(
        6,
        "scene",
        "FAIL",
        f"{_status_detail(result)}; levels={len(levels)}; initialLevel={scene.get('initialLevel')}; "
        f"src={src}; thumb={scene.get('thumb')}; size={size}",
    )


def _judge_reapply(results: list[dict], before: dict, after: dict, attacks: int, frames: int, vehicle_path: Path) -> dict:
    vehicle = _by_display({item["file"]: item for item in results}, vehicle_path)
    cleaned = (vehicle or {}).get("cleanedWorldItems") or []
    bad = [item for item in results if item["status"] != "ok" or item["action"] != "updated"]
    counts_ok = before == after and attacks == 1 and frames == 1 and cleaned == []
    if not bad and counts_ok:
        return _row(7, "reapply", "PASS", "updated, counts unchanged, no new world frames")
    return _row(
        7,
        "reapply",
        "FAIL",
        f"errors={len(bad)}; before={before}; after={after}; attacks={attacks}; frames={frames}; cleaned={len(cleaned)}",
    )


def _judge_partial(partial: dict, repaired: dict, actor: dict, first_id: str, second_id: str) -> dict:
    ids = [item.get("_id") for item in actor.get("items") or []]
    once = ids.count(first_id) == 1 and ids.count(second_id) == 1 and len(ids) == 2
    if partial["status"] == "partial" and repaired["status"] == "ok" and once:
        return _row(9, "partial", "PASS", "partial first, then each weapon exactly once")
    return _row(
        9,
        "partial",
        "FAIL",
        f"partial={partial['status']}; then={repaired['status']}; ids={ids}",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prep",
        description="Prepare a Foundry world through a headless browser.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Check the world, the user, and the console")

    schema = sub.add_parser("schema", help="Show the default data of one or more document types")
    schema.add_argument("targets", nargs="+", help="Either <Document> <type> or one or more <Document:type> pairs")

    listing = sub.add_parser("list", help="List documents in the world")
    listing.add_argument("document_names", nargs="+", help="One or more of: Actor, Item, JournalEntry, Scene")
    listing.add_argument("--folder", default=None)
    listing.add_argument("--type", dest="type_name", default=None)

    get = sub.add_parser("get", help="Show a document's toObject, by file or UUID")
    get.add_argument("target")

    check = sub.add_parser("check", help="Check files without writing anything")
    check.add_argument("files", nargs="+")

    apply = sub.add_parser("apply", help="Write files to the world")
    apply.add_argument("files", nargs="+")
    apply.add_argument("--allow-gm", action="store_true")
    apply.add_argument("--debug-fail-after", choices=["update", "createEmbedded", "updateEmbedded"])

    smoke = sub.add_parser("smoke", help="End-to-end test on a live world")
    smoke.add_argument("--keep", action="store_true")
    smoke.add_argument("--allow-gm", action="store_true")

    generate = sub.add_parser("generate", help="Draft a prep file with a local model")
    generate.add_argument("document_name", choices=["Actor", "Item", "JournalEntry"])
    generate.add_argument("type_name")
    generate.add_argument("--name", required=True)
    generate.add_argument("--brief", required=True)
    generate.add_argument("--out", required=True)
    generate.add_argument("--overwrite", action="store_true")
    return parser


async def _command_doctor(settings: Settings) -> int:
    async with FoundrySession("doctor", settings) as session:
        info = await session.evaluate("DOCTOR")
        users = await session.evaluate("OTHER_USERS")
    for warning in doctor_warnings(str(info.get("foundry")), str(info.get("system")), session.console_errors):
        log(warning)
    print(
        json.dumps(
            {
                "ok": True,
                "url": settings.url,
                "foundry": info.get("foundry"),
                "world": info.get("world"),
                "system": info.get("system"),
                "user": info.get("user"),
                "role": info.get("role"),
                "noCanvas": info.get("noCanvas"),
                "modules": info.get("modules") or [],
                "otherUsersActive": users or [],
                "consoleErrors": session.console_errors,
                "startupSeconds": session.startup_seconds,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


async def _command_schema(settings: Settings, raw_targets: list[str]) -> int:
    try:
        mode, targets = logic.parse_schema_targets(raw_targets)
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    if mode == "single":
        document_name, type_name = targets[0]
        async with FoundrySession("schema", settings) as session:
            result = await session.evaluate("SCHEMA", {"documentName": document_name, "type": type_name})
        if result.get("error"):
            raise UserError(result["error"])
        print(json.dumps(result["data"], ensure_ascii=False, indent=2))
        return 0
    payload: dict[str, dict] = {}
    all_ok = True
    async with FoundrySession("schema", settings) as session:
        for document_name, type_name in targets:
            key = f"{document_name}:{type_name}"
            result = await session.evaluate("SCHEMA", {"documentName": document_name, "type": type_name})
            if result.get("error"):
                payload[key] = {"ok": False, "error": str(result["error"])}
                all_ok = False
            else:
                payload[key] = {"ok": True, "data": result["data"]}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if all_ok else 1


async def _command_list(
    settings: Settings,
    document_names: list[str],
    folder: str | None,
    type_name: str | None,
) -> int:
    try:
        targets = logic.parse_list_targets(document_names, type_name)
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    async with FoundrySession("list", settings) as session:
        if len(targets) == 1:
            output: list | dict[str, list] = await session.evaluate(
                "LIST",
                {"documentName": targets[0], "folder": folder, "type": type_name},
            )
        else:
            output = {
                document_name: await session.evaluate(
                    "LIST",
                    {"documentName": document_name, "folder": folder, "type": None},
                )
                for document_name in targets
            }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


async def _command_get(settings: Settings, target: str) -> int:
    path = Path(target)
    payload: dict
    if path.suffix == ".json" or path.exists():
        if not path.is_file():
            raise UserError(f"File not found: {target}")
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise UserError(f"Invalid JSON: {exc}") from exc
        if not isinstance(document, dict) or document.get("documentName") not in logic.DOCUMENT_NAMES:
            raise UserError("documentName must be Actor, Item, JournalEntry, or Scene")
        doc_id = (document.get("data") or {}).get("_id")
        if not logic.is_valid_id(doc_id):
            raise UserError("The file has no _id. Run apply first.")
        payload = {"documentName": document["documentName"], "id": doc_id}
    else:
        payload = {"uuid": target}
    async with FoundrySession("get", settings) as session:
        result = await session.evaluate("GET", payload)
    if result.get("error"):
        raise UserError(result["error"])
    print(json.dumps(result["data"], ensure_ascii=False, indent=2))
    return 0


async def _command_check(settings: Settings, files: list[str]) -> int:
    paths = expand_file_args(files)
    assets = project_root() / "content" / "assets"
    asset_errors = logic.asset_path_errors(assets)
    if asset_errors:
        for path in paths:
            emit(logic.check_result(display_path(path), ok=False, errors=asset_errors, missing_ids=[], will_be=None))
        return 1
    if not any(logic.local_check(path, assets)["ok"] for path in paths):
        results = await check_in_session(_NullSession(), paths, assets)
    else:
        async with FoundrySession("check", settings) as session:
            results = await check_in_session(session, paths, assets)
    for result in results:
        emit(result)
    return 0 if all(result["ok"] for result in results) else 1


class _NullSession:
    async def evaluate(self, name, arg=None):
        raise logic.EnvError("The browser session is not open")


async def _command_apply(settings: Settings, files: list[str], allow_gm: bool, fail_after: str | None) -> int:
    paths = expand_file_args(files)
    assets = project_root() / "content" / "assets"
    asset_errors = logic.asset_path_errors(assets)
    if asset_errors:
        for path in paths:
            emit(logic.apply_result(display_path(path), status="error", reason="; ".join(asset_errors)))
        return 1
    prepared = prepare_apply_paths(paths, assets)
    jobs = [ApplyJob(item.file, item.document) for item in prepared if item.document is not None]
    results_by_file: dict[str, dict] = {}
    if jobs:
        async with FoundrySession("apply", settings) as session:
            await guard_session(session, allow_gm)
            await publish_assets(session, assets, project_root() / "artifacts" / "asset-index.json")
            try:
                applied = await apply_in_session(
                    session,
                    jobs,
                    allow_gm=allow_gm,
                    fail_after=fail_after,
                    poll_timeout=15,
                    poll_interval=0.25,
                    settle_seconds=1,
                )
            except logic.EnvError as exc:
                by_file = {item["file"]: item for item in exc.results}
                if all(job.file in by_file for job in jobs):
                    exc.results = [item.early or by_file[item.file] for item in prepared]
                raise
        results_by_file = {item["file"]: item for item in applied}
    exit_code = 0
    for item in prepared:
        result = item.early or results_by_file[item.file]
        emit(result)
        if result["status"] != "ok":
            exit_code = 1
    return exit_code


async def _command_smoke(settings: Settings, keep: bool, allow_gm: bool) -> int:
    async with FoundrySession("smoke", settings) as session:
        report = await smoke_in_session(
            session,
            settings,
            keep=keep,
            allow_gm=allow_gm,
            png_path=resource_path("examples/assets/smoke.png"),
            work_dir=project_root() / "artifacts" / "smoke",
        )
    return 0 if report["ok"] else 1


async def _command_generate(settings: Settings, args) -> int:
    if not settings.llm_url or not settings.llm_model:
        raise UserError("Set LLM_URL and LLM_MODEL in .env")
    out = Path(args.out)
    if out.exists() and not args.overwrite:
        raise UserError(f"File already exists: {out}. Use --overwrite.")
    assets = project_root() / "content" / "assets"
    async with FoundrySession("generate", settings) as session:
        return await run_generate(
            session,
            settings,
            document_name=args.document_name,
            type_name=args.type_name,
            name=args.name,
            brief=args.brief,
            out=out,
            overwrite=args.overwrite,
            post_chat=post_chat,
            assets_dir=assets,
            artifacts_dir=project_root() / "artifacts",
        )


async def async_main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = load_settings()
    if args.command == "doctor":
        return await _command_doctor(settings)
    if args.command == "schema":
        return await _command_schema(settings, args.targets)
    if args.command == "list":
        return await _command_list(settings, args.document_names, args.folder, args.type_name)
    if args.command == "get":
        return await _command_get(settings, args.target)
    if args.command == "check":
        return await _command_check(settings, args.files)
    if args.command == "apply":
        return await _command_apply(settings, args.files, args.allow_gm, args.debug_fail_after)
    if args.command == "smoke":
        return await _command_smoke(settings, args.keep, args.allow_gm)
    if args.command == "generate":
        return await _command_generate(settings, args)
    raise UserError(f"Unknown command {args.command}")


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    try:
        return asyncio.run(async_main(argv))
    except logic.EnvError as exc:
        log(str(exc))
        for result in exc.results:
            emit(result)
        return 2
    except UserError as exc:
        log(str(exc))
        return 1
    except KeyboardInterrupt:
        log("Interrupted.")
        return 1
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        log(f"Unexpected error: {type(exc).__name__}: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
