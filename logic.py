"""Pure prep logic: JSON files, assets, comparison, session guard."""

from __future__ import annotations

import copy
import errno
import json
import math
import os
import re
import secrets
import string
import time
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

ID_RE = re.compile(r"^[A-Za-z0-9]{16}$")
ALPHABET = string.ascii_letters + string.digits
DOCUMENT_NAMES = ("Actor", "Item", "JournalEntry", "Scene")
SCHEMA_DOCUMENT_NAMES = ("Actor", "Item", "JournalEntryPage", "Scene", "Level")
EMBEDDED_KEYS = ("items", "pages", "levels")
DEFAULT_LEVEL_ID = "defaultLevel0000"
SCENE_MANUAL_KEYS = ("tokens", "walls", "lights", "sounds", "notes", "drawings", "tiles", "regions")
JPEG_SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
SYSTEM_ITEM_NAMES = {"Unarmed Attack", "Vehicle Frame"}
HTML_SUFFIXES = (".notes", ".description", ".handlerNotes", ".text.content")
SECTION_RE = re.compile(r"^// @name ([A-Z0-9_]+)\s*$", re.MULTILINE)
RULES_HEADING_RE = re.compile(r"^## Rules[ \t]*\r?$", re.MULTILINE)
DEFAULT_MAX_SESSIONS = 30
DEFAULT_SESSION_WINDOW_MINUTES = 30
IGNORED_ASSET_FILES = {"thumbs.db", "desktop.ini"}
WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "123456789¹²³"
}


class EnvError(Exception):
    def __init__(self, message: str, results: list | None = None):
        super().__init__(message)
        self.results = results or []


def new_id() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(16))


def is_valid_id(value) -> bool:
    return isinstance(value, str) and ID_RE.fullmatch(value) is not None


def apply_result(
    file: str,
    *,
    status: str,
    action: str | None = None,
    steps: list | None = None,
    uuid: str | None = None,
    reason: str | None = None,
    mismatches: list | None = None,
    cleaned_world_items: list | None = None,
    warnings: list | None = None,
) -> dict:
    return {
        "file": file,
        "status": status,
        "action": action,
        "steps": list(steps or []),
        "uuid": uuid,
        "reason": reason,
        "mismatches": list(mismatches or []),
        "cleanedWorldItems": list(cleaned_world_items or []),
        "warnings": list(warnings or []),
    }


def check_result(file: str, *, ok: bool, errors: list, missing_ids: list, will_be: str | None) -> dict:
    return {
        "file": file,
        "ok": ok,
        "errors": list(errors),
        "missingIds": list(missing_ids),
        "willBe": will_be,
    }


def load_js(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8-sig")
    matches = list(SECTION_RE.finditer(text))
    sections = {}
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections[match.group(1)] = text[start:end].strip()
    return sections


def local_check(path: Path, assets_dir: Path) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"ok": False, "errors": [f"Invalid JSON: {exc}"], "missingIds": [], "document": None}
    if not isinstance(document, dict):
        return {"ok": False, "errors": ["The JSON file must be an object"], "missingIds": [], "document": None}
    return local_check_document(document, assets_dir=assets_dir, file_label=str(path))


def local_check_document(document: dict, *, assets_dir: Path, file_label: str) -> dict:
    del file_label
    errors: list[str] = []
    missing: list[str] = []
    seen: set[str] = set()
    if not isinstance(document, dict):
        return {"ok": False, "errors": ["The JSON file must be an object"], "missingIds": [], "document": None}
    if "documentName" not in document or "data" not in document:
        errors.append("Missing key documentName or data")
    document_name = document.get("documentName")
    if document_name not in DOCUMENT_NAMES:
        errors.append("documentName must be Actor, Item, JournalEntry, or Scene")
    data = document.get("data")
    if not isinstance(data, dict):
        errors.append("data must be an object")
        return {"ok": False, "errors": errors, "missingIds": missing, "document": document}
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("data.name is empty")
    folder = document.get("folder")
    if folder is not None and (not isinstance(folder, str) or not folder.strip()):
        errors.append("folder must be a non-empty name")
    _note_id(data, "data", missing, errors, seen)
    for key in EMBEDDED_KEYS:
        entries = data.get(key)
        if entries is None:
            continue
        if not isinstance(entries, list):
            errors.append(f"data.{key} must be a list")
            continue
        for index, entry in enumerate(entries):
            path = f"data.{key}[{index}]"
            if not isinstance(entry, dict):
                errors.append(f"{path} is not an object")
                continue
            _note_id(entry, path, missing, errors, seen)
            if key == "items" and (reason := system_item_name(entry)):
                errors.append(f"System item in the file: {reason} ({path})")
    if document_name == "Item" and (reason := system_item_name(data)):
        errors.append(f"System item in the file: {reason} (data)")
    for ref in iter_prep_refs(document):
        _resolved, ref_error = check_prep_ref(assets_dir, ref)
        if ref_error is not None:
            errors.append(ref_error)
    for image_ref in _iter_non_prep_image_fields(data):
        if "\\" in image_ref:
            errors.append(f"Image path must not contain a backslash (\\): {image_ref}")
    if document_name == "Scene":
        errors.extend(scene_errors(data, assets_dir))
    return {"ok": not errors, "errors": errors, "missingIds": missing, "document": document}


def scene_errors(data: dict, assets_dir: Path) -> list[str]:
    errors = []
    for key in SCENE_MANUAL_KEYS:
        if key in data:
            errors.append(f"data.{key}: the GM makes walls, lights, tokens, and the rest of the scene by hand in Foundry, not in the file")
    if "background" in data:
        errors.append(
            "In Foundry 14, data.background is a deprecated getter, not a scene field. Put the background in data.levels[0].background.src"
        )
    if "thumb" in data:
        errors.append("apply sets data.thumb, do not write it")
    src = scene_background(data)
    if src is None:
        errors.append("A scene must have exactly one level with background.src in data.levels")
        return errors
    if not src.startswith("prep/"):
        if not src.lower().startswith(("prep/", "prep\\")):
            errors.append("data.levels[0].background.src must be a prep/... path to an image in content/assets/")
        return errors
    given = [key for key in ("width", "height") if key in data]
    for key in given:
        value = data[key]
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            errors.append(f"data.{key} must be a positive integer")
    if errors:
        return errors
    if len(given) == 1:
        errors.append("Give both data.width and data.height or neither; apply fills them in from the image")
        return errors
    path = resolve_prep_ref(assets_dir, src)
    if path is None or not path.is_file():
        return errors
    size, fault = _image_file(path)
    if fault is not None:
        errors.append(f"Cannot read the size of {src}: {fault}")
        return errors
    if size is None:
        if not given:
            errors.append(f"Cannot read the size of {src}. Write data.width and data.height")
        return errors
    if given:
        image_ratio = size[0] / size[1]
        if abs(data["width"] / data["height"] - image_ratio) > 0.01 * image_ratio:
            errors.append(
                f"data.width x data.height ({data['width']}x{data['height']}) has a different aspect ratio "
                f"than the image ({size[0]}x{size[1]}); the background will be stretched"
            )
    return errors


def scene_background(data: dict) -> str | None:
    levels = data.get("levels")
    if not isinstance(levels, list) or len(levels) != 1 or not isinstance(levels[0], dict):
        return None
    background = levels[0].get("background")
    src = background.get("src") if isinstance(background, dict) else None
    return src if isinstance(src, str) and src else None


def fill_scene_size(document: dict, assets_dir: Path) -> tuple[dict, list[str]]:
    data = document.get("data")
    if document.get("documentName") != "Scene" or not isinstance(data, dict):
        return document, []
    if "width" in data or "height" in data:
        return document, []
    src = scene_background(data)
    path = resolve_prep_ref(assets_dir, src) if src else None
    size = image_size(path) if path is not None and path.is_file() else None
    if size is None:
        return document, []
    updated = copy.deepcopy(document)
    rebuilt = {}
    for key, value in updated["data"].items():
        if key == "levels":
            rebuilt["width"], rebuilt["height"] = size
        rebuilt[key] = value
    updated["data"] = rebuilt
    return updated, ["data.width", "data.height"]


def image_size(path: Path) -> tuple[int, int] | None:
    size, _fault = _image_file(path)
    return size


def _image_file(path: Path) -> tuple[tuple[int, int] | None, str | None]:
    """(size, None), (None, fault), or (None, None) for a file that is not a measured image.

    A short PNG or GIF header is a fault, and so is a parsed size that is not positive.
    check reports a fault even when the scene already has width and height.
    WebP and JPEG that never yield a size stay (None, None), same as an unknown file.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return None, None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) < 24:
            return None, "the PNG is truncated"
        if data[12:16] != b"IHDR":
            return None, "the PNG has no IHDR chunk"
        return _positive_size(
            (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")),
            "PNG",
        )
    if data[:6] in (b"GIF87a", b"GIF89a"):
        if len(data) < 10:
            return None, "the GIF is truncated"
        return _positive_size(
            (int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")),
            "GIF",
        )
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        size = _webp_size(data)
        if size is None:
            return None, None
        return _positive_size(size, "WebP")
    if data[:2] == b"\xff\xd8":
        size = _jpeg_size(data)
        if size is None:
            return None, None
        return _positive_size(size, "JPEG")
    return None, None


def _positive_size(size: tuple[int, int], kind: str) -> tuple[tuple[int, int] | None, str | None]:
    width, height = size
    if width > 0 and height > 0:
        return size, None
    return None, f"the {kind} is {width} x {height}"


def _webp_size(data: bytes) -> tuple[int, int] | None:
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    index = 2
    while index + 9 <= len(data):
        if data[index] != 0xFF:
            return None
        marker = data[index + 1]
        if marker == 0xFF:
            index += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            index += 2
            continue
        if marker in JPEG_SOF_MARKERS:
            return int.from_bytes(data[index + 7 : index + 9], "big"), int.from_bytes(data[index + 5 : index + 7], "big")
        index += 2 + int.from_bytes(data[index + 2 : index + 4], "big")
    return None


def system_item_name(item: dict) -> str | None:
    name = item.get("name")
    if isinstance(name, str) and name in SYSTEM_ITEM_NAMES:
        return name
    flags = item.get("flags")
    delta = flags.get("deltagreen") if isinstance(flags, dict) else None
    if isinstance(delta, dict) and ("SystemName" in delta or "AutoAdded" in delta):
        return name if isinstance(name, str) and name else "deltagreen flag"
    return None


def _note_id(obj: dict, path: str, missing: list[str], errors: list[str], seen: set[str]) -> None:
    if "_id" not in obj or obj.get("_id") is None:
        missing.append(path)
        return
    value = obj.get("_id")
    if not is_valid_id(value):
        errors.append(f"Invalid _id format at {path}: {value!r}")
        return
    if value in seen:
        errors.append(f"Duplicate _id in the file: {value}")
    seen.add(value)


def iter_prep_refs(value):
    if isinstance(value, str):
        if value.lower().startswith(("prep/", "prep\\")):
            yield value
        return
    if isinstance(value, dict):
        for item in value.values():
            yield from iter_prep_refs(item)
        return
    if isinstance(value, list):
        for item in value:
            yield from iter_prep_refs(item)


def _iter_non_prep_image_fields(data: dict):
    candidates = [data.get("img")]
    proto = data.get("prototypeToken")
    if isinstance(proto, dict):
        texture = proto.get("texture")
        if isinstance(texture, dict):
            candidates.append(texture.get("src"))
    for key, attr in (("items", "img"), ("pages", "src")):
        entries = data.get(key)
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    candidates.append(entry.get(attr))
    levels = data.get("levels")
    if isinstance(levels, list):
        for level in levels:
            if isinstance(level, dict):
                bg = level.get("background")
                if isinstance(bg, dict):
                    candidates.append(bg.get("src"))
    for item in candidates:
        if isinstance(item, str) and item and not item.lower().startswith(("prep/", "prep\\")):
            yield item


def is_windows_compatible_name(name: str) -> bool:
    return (
        # Windows counts UTF-16 code units, not Python Unicode characters.
        0 < len(name.encode("utf-16-le", errors="surrogatepass")) // 2 <= 255
        and not name.endswith((".", " "))
        and not any(char in '<>:"/\\|?*' or ord(char) < 32 for char in name)
        and name.partition(".")[0].rstrip(" ").upper() not in WINDOWS_RESERVED_NAMES
    )


def asset_path_errors(assets_dir: Path) -> list[str]:
    if not assets_dir.is_dir():
        return []
    errors = []
    seen_paths: dict[str, Path] = {}
    for path in sorted(assets_dir.rglob("*")):
        relative = path.relative_to(assets_dir)
        if not is_windows_compatible_name(path.name):
            errors.append(
                f"Asset path {relative.as_posix()!r} is not compatible with Windows "
                "(reserved name, forbidden character, trailing dot/space, or more than 255 UTF-16 code units). "
                "Rename the file or folder and update any JSON references."
            )
        key = unicodedata.normalize("NFC", relative.as_posix()).casefold()
        if key in seen_paths:
            errors.append(
                f"Asset paths {seen_paths[key].as_posix()!r} and {relative.as_posix()!r} "
                "collide after Unicode NFC normalization and case folding. Rename one of them."
            )
        else:
            seen_paths[key] = relative
    return errors


def check_prep_ref(assets_dir: Path, ref: str) -> tuple[Path | None, str | None]:
    if "\\" in ref:
        return None, f"Image path must not contain a backslash (\\): {ref}"
    if not ref.startswith("prep/"):
        if ref.lower().startswith("prep/"):
            return None, f"The path prefix must be lowercase 'prep/': {ref}"
        return None, f"The path must start with prep/: {ref}"
    if unicodedata.normalize("NFC", ref) != ref:
        return None, f"Path {ref} is not in Unicode NFC form"
    relative = ref[len("prep/") :]
    if not relative or relative.endswith("/"):
        return None, f"No file for {ref} (expected at content/assets/{relative})"
    segments = relative.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        return None, f"Invalid image path: {ref}"
    for seg in segments:
        if not is_windows_compatible_name(seg):
            return None, (
                f"Name {seg!r} in {ref!r} is not compatible with Windows. "
                "Rename the file or folder and update the JSON reference."
            )
    if not assets_dir.is_dir():
        return None, f"No file for {ref} (expected at content/assets/{relative})"
    current = assets_dir
    actual_nfc_parts: list[str] = []
    for index, seg in enumerate(segments):
        try:
            entries = os.listdir(current)
        except OSError:
            return None, f"No file for {ref} (expected at content/assets/{relative})"
        exact = [entry for entry in entries if unicodedata.normalize("NFC", entry) == seg]
        if len(exact) > 1:
            return None, f"Two files on disk match the same NFC name for {ref}"
        if not exact:
            folded = seg.casefold()
            ci_matches = sorted(
                unicodedata.normalize("NFC", entry)
                for entry in entries
                if unicodedata.normalize("NFC", entry).casefold() == folded
            )
            if ci_matches:
                hint = "/".join([*actual_nfc_parts, ci_matches[0], *segments[index + 1 :]])
                return None, f"Letter case in {ref} does not match the file on disk (found prep/{hint})"
            return None, f"No file for {ref} (expected at content/assets/{relative})"
        matched = exact[0]
        actual_nfc_parts.append(seg)
        current = current / matched
        if index == len(segments) - 1:
            if not current.is_file():
                return None, f"No file for {ref} (expected at content/assets/{relative})"
        elif not current.is_dir():
            return None, f"No file for {ref} (expected at content/assets/{relative})"
    root = assets_dir.resolve()
    try:
        current.resolve().relative_to(root)
    except ValueError:
        return None, f"Invalid image path: {ref}"
    return current, None


def resolve_prep_ref(assets_dir: Path, ref: str) -> Path | None:
    resolved, _error = check_prep_ref(assets_dir, ref)
    return resolved


def assign_missing_ids(document: dict) -> tuple[dict, list[str]]:
    updated = copy.deepcopy(document)
    missing: list[str] = []
    data, added = _put_id(updated["data"])
    updated["data"] = data
    if added:
        missing.append("data")
    scene = updated.get("documentName") == "Scene"
    for key in EMBEDDED_KEYS:
        entries = data.get(key)
        if not isinstance(entries, list):
            continue
        rewritten = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                rewritten.append(entry)
                continue
            fixed = DEFAULT_LEVEL_ID if scene and key == "levels" and index == 0 else None
            entry, added = _put_id(entry, fixed)
            rewritten.append(entry)
            if added:
                missing.append(f"data.{key}[{index}]")
        data[key] = rewritten
    return updated, missing


def _put_id(obj: dict, fixed: str | None = None) -> tuple[dict, bool]:
    if is_valid_id(obj.get("_id")):
        return obj, False
    fresh = {"_id": fixed or new_id()}
    for key, value in obj.items():
        if key == "_id":
            continue
        fresh[key] = value
    return fresh, True


def with_temporary_ids(data: dict) -> dict:
    updated, _missing = assign_missing_ids({"documentName": "Actor", "data": copy.deepcopy(data)})
    return updated["data"]


def write_json_atomic(path: Path, document: dict, *, retries: int = 6, retry_delay: float = 0.05) -> None:
    # On Windows, antivirus, OneDrive, or indexing can lock a file for a moment.
    # Delays double each time: 0.05 + 0.1 + 0.2 + 0.4 + 0.8 = about 1.5 s in total.
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(payload, encoding="utf-8", newline="\n")
    delay = retry_delay
    for attempt in range(retries):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt + 1 >= retries:
                try:
                    temporary.unlink()
                except OSError:
                    pass
                raise
            time.sleep(delay)
            delay *= 2


def asset_files(assets_dir: Path) -> list[dict]:
    if not assets_dir.is_dir():
        return []
    errors = asset_path_errors(assets_dir)
    if errors:
        raise EnvError("\n".join(errors))
    files = []
    for src in assets_dir.rglob("*"):
        relative_path = src.relative_to(assets_dir)
        if (
            not src.is_file()
            or any(part.startswith(".") for part in relative_path.parts)
            or src.name.casefold() in IGNORED_ASSET_FILES
        ):
            continue
        nfc_parts = [unicodedata.normalize("NFC", part) for part in relative_path.parts]
        relative = "/".join(nfc_parts)
        parent = "/".join(nfc_parts[:-1])
        remote_path = f"prep/{relative}"
        stat = src.stat()
        files.append(
            {
                "target": "prep" if not parent else f"prep/{parent}",
                "name": nfc_parts[-1],
                "path": remote_path,
                "size": stat.st_size,
                "mtime": stat.st_mtime_ns,
                "file": src,
            }
        )
    files.sort(key=lambda item: item["path"])
    return files


def pending_uploads(files: list[dict], remote_paths: set[str], index: dict) -> list[dict]:
    pending = []
    for item in files:
        known = index.get(item["path"])
        unchanged = (
            isinstance(known, dict)
            and known.get("size") == item["size"]
            and known.get("mtime") == item["mtime"]
        )
        if item["path"] in remote_paths and unchanged:
            continue
        pending.append(item)
    return pending


def normalize_remote_paths(values: list) -> set[str]:
    found = set()
    for value in values:
        if isinstance(value, str) and value:
            found.add(normalize_remote_path(value))
    return found


def normalize_remote_path(value: str) -> str:
    raw = unicodedata.normalize("NFC", unquote(value.split("?", 1)[0].split("#", 1)[0])).replace("\\", "/")
    if "://" in raw:
        raw = urlparse(raw).path
    raw = raw.lstrip("/")
    marker = raw.find("prep/")
    if marker >= 0:
        return raw[marker:]
    return raw


def game_url(base: str, redirect: str | None) -> str:
    target = redirect or "game"
    return urljoin(base.rstrip("/") + "/", target)


def validation_errors(document_name: str, data: dict, remote: dict) -> list[str]:
    errors = list(remote.get("errors") or [])
    doc_id = data.get("_id")
    foreign = remote.get("foreignDocumentName")
    if foreign and foreign != document_name:
        message = f"{doc_id} already exists as {foreign}, but the file says {document_name}"
        if message not in errors:
            errors.append(message)
    existing_type = remote.get("existingType")
    file_type = data.get("type")
    if remote.get("exists") and file_type and existing_type and existing_type != file_type:
        message = f"{doc_id} already exists as {existing_type}, but the file says {file_type}"
        if message not in errors:
            errors.append(message)
    return errors


def load_upload_index(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_upload_index(path: Path, index: dict) -> None:
    write_json_atomic(path, index)


def parse_int_setting(name: str, raw: str | None, *, default: int, minimum: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer >= {minimum} (got {raw!r})") from exc
    if value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum} (got {raw!r})")
    return value


def normalize_session_url(url: str) -> str:
    raw = url.strip().rstrip("/")
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw
    return parsed._replace(scheme=parsed.scheme.lower(), netloc=parsed.netloc.lower()).geturl().rstrip("/")


def load_session_log(path: Path) -> dict[str, list[float]]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    cleaned: dict[str, list[float]] = {}
    for key, entries in data.items():
        if not isinstance(key, str) or not isinstance(entries, list):
            continue
        timestamps = [
            float(value)
            for value in entries
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        ]
        if timestamps:
            cleaned[key] = timestamps
    return cleaned


class FileLock:
    def __init__(self, path: Path, *, blocking: bool = True, busy_message: str | None = None):
        self.path = path
        self.blocking = blocking
        self.busy_message = busy_message or f"Lock is already held: {path}"
        self._handle = None

    def acquire(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = self.path.open("a+b")
        except OSError as exc:
            raise EnvError(f"Could not open lock file {self.path}: {exc}") from exc
        fd = handle.fileno()
        try:
            if fcntl is not None:
                flags = fcntl.LOCK_EX if self.blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    fcntl.flock(fd, flags)
                except BlockingIOError as exc:
                    raise EnvError(self.busy_message) from exc
                except OSError as exc:
                    if not self.blocking and exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                        raise EnvError(self.busy_message) from exc
                    raise EnvError(f"Could not lock {self.path}: {exc}") from exc
            elif msvcrt is not None:  # pragma: no cover - Windows
                mode = msvcrt.LK_LOCK if self.blocking else msvcrt.LK_NBLCK
                try:
                    handle.seek(0)
                    if os.fstat(fd).st_size == 0:
                        handle.write(b"\0")
                        handle.flush()
                    handle.seek(0)
                    msvcrt.locking(fd, mode, 1)
                except OSError as exc:
                    if not self.blocking and exc.errno in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):
                        raise EnvError(self.busy_message) from exc
                    raise EnvError(f"Could not lock {self.path}: {exc}") from exc
        except BaseException:
            handle.close()
            raise
        self._handle = handle

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            fd = handle.fileno()
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:  # pragma: no cover - Windows
                handle.seek(0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            handle.close()

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> bool:
        self.release()
        return False


def active_session_lock(path: Path) -> FileLock:
    return FileLock(path, blocking=False, busy_message="Another prep session is already running.")


def claim_session_slot(
    path: Path,
    url: str,
    *,
    max_sessions: int,
    window_minutes: int,
    now: float | None = None,
) -> int:
    if max_sessions <= 0:
        return 0
    if window_minutes <= 0:
        raise ValueError("FOUNDRY_SESSION_WINDOW_MINUTES must be an integer >= 1")
    current = time.time() if now is None else float(now)
    window_seconds = window_minutes * 60
    cutoff = current - window_seconds
    key = normalize_session_url(url)
    with FileLock(path.with_suffix(".lock"), blocking=True):
        log = load_session_log(path)
        pruned: dict[str, list[float]] = {}
        for entry_key, entries in log.items():
            recent = sorted(ts for ts in entries if ts > cutoff)
            if recent:
                pruned[entry_key] = recent
        active = pruned.get(key, [])
        if len(active) >= max_sessions:
            oldest_blocking = active[len(active) - max_sessions]
            wait_seconds = max(1, math.ceil(oldest_blocking + window_seconds - current))
            wait_minutes = max(1, math.ceil(wait_seconds / 60))
            unit = "minute" if wait_minutes == 1 else "minutes"
            raise EnvError(
                f"Session limit reached: {len(active)} sessions in the last {window_minutes} minutes for {key} "
                f"(limit {max_sessions}). Wait about {wait_minutes} {unit} before trying again "
                "(the GM can change FOUNDRY_MAX_SESSIONS or FOUNDRY_SESSION_WINDOW_MINUTES in .env)."
            )
        updated = [*active, current]
        pruned[key] = updated
        write_json_atomic(path, pruned)
        return len(updated)


def normalize_ws(value: str) -> str:
    return " ".join(value.split())


def is_html_path(path: str) -> bool:
    return path.endswith(HTML_SUFFIXES)


def compare_document(file_doc: dict, actual: dict) -> tuple[list[dict], list[str]]:
    mismatches: list[dict] = []
    warnings: list[str] = []
    compare_values(file_doc.get("data"), actual, "data", mismatches, warnings)
    return mismatches, warnings


def compare_values(expected, actual, path: str, mismatches: list[dict], warnings: list[str]) -> None:
    if is_html_path(path) and isinstance(expected, str) and isinstance(actual, str):
        if normalize_ws(expected) != normalize_ws(actual):
            warnings.append(f"htmlNormalized: {path}")
        return
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            mismatches.append({"path": path, "expected": expected, "actual": actual})
            return
        for key, value in expected.items():
            child = f"{path}.{key}" if path else key
            if key not in actual:
                mismatches.append({"path": child, "expected": value, "actual": None})
            else:
                compare_values(value, actual[key], child, mismatches, warnings)
        return
    if isinstance(expected, list):
        if _is_embedded_list(expected):
            if not isinstance(actual, list):
                mismatches.append({"path": path, "expected": expected, "actual": actual})
                return
            by_id = {
                item.get("_id"): item
                for item in actual
                if isinstance(item, dict) and item.get("_id") is not None
            }
            for index, item in enumerate(expected):
                child = f"{path}[{index}]"
                found = by_id.get(item.get("_id"))
                if found is None:
                    mismatches.append({"path": child, "expected": item.get("_id"), "actual": None})
                else:
                    compare_values(item, found, child, mismatches, warnings)
            return
        if expected != actual:
            mismatches.append({"path": path, "expected": expected, "actual": actual})
        return
    if expected != actual:
        mismatches.append({"path": path, "expected": expected, "actual": actual})


def _is_embedded_list(value: list) -> bool:
    return bool(value) and all(isinstance(item, dict) and "_id" in item for item in value)


def guard_from_users(users: list[dict], allow_gm: bool) -> list[str]:
    players = [user["name"] for user in users if not user.get("isGM")]
    gamemasters = [user["name"] for user in users if user.get("isGM")]
    if players:
        names = ", ".join(players)
        raise EnvError(f"Players are logged in: {names}. prep does not run during a game session.")
    if gamemasters and not allow_gm:
        names = ", ".join(gamemasters)
        raise EnvError(
            f"Another GM is logged in: {names}. A second GM may be editing the world at the same time."
        )
    if gamemasters:
        return [f"otherGmActive: {', '.join(gamemasters)}"]
    return []


def build_chat_body(model: str, messages: list[dict]) -> dict:
    return {
        "model": model,
        "messages": messages,
        "temperature": 0.4,
        "max_tokens": 4000,
        "response_format": {"type": "json_object"},
    }


def extract_json_object(text: str) -> dict:
    raw = text.strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("The model response is not a JSON object")
    return value


def parse_list_targets(document_names: list[str], type_name: str | None) -> list[str]:
    if not document_names:
        raise ValueError("Give at least one document collection")
    seen: set[str] = set()
    targets: list[str] = []
    available = ", ".join(DOCUMENT_NAMES)
    for name in document_names:
        if name not in DOCUMENT_NAMES:
            raise ValueError(f"Unknown document collection {name!r}. Available: {available}")
        if name in seen:
            raise ValueError(f"Duplicate document collection: {name}")
        seen.add(name)
        targets.append(name)
    if type_name is not None and len(targets) > 1:
        raise ValueError("--type cannot be used with multiple collections")
    return targets


def parse_schema_targets(raw_args: list[str]) -> tuple[str, list[tuple[str, str]]]:
    if not raw_args:
        raise ValueError("Use 'schema <Document> <type>' or 'schema <Document:type>...'")
    available = ", ".join(SCHEMA_DOCUMENT_NAMES)
    has_colon = [":" in arg for arg in raw_args]
    if any(has_colon):
        if not all(has_colon):
            raise ValueError("Do not mix '<Document> <type>' with '<Document:type>' arguments")
        seen: set[tuple[str, str]] = set()
        targets: list[tuple[str, str]] = []
        for arg in raw_args:
            if arg.count(":") != 1:
                raise ValueError(f"Invalid schema target {arg!r}. Use <Document:type>")
            doc, type_name = arg.split(":", 1)
            if not doc or not type_name or doc != doc.strip() or type_name != type_name.strip():
                raise ValueError(f"Invalid schema target {arg!r}. Use <Document:type>")
            if doc not in SCHEMA_DOCUMENT_NAMES:
                raise ValueError(f"Unknown document {doc!r} in {arg!r}. Available: {available}")
            pair = (doc, type_name)
            if pair in seen:
                raise ValueError(f"Duplicate schema target: {doc}:{type_name}")
            seen.add(pair)
            targets.append(pair)
        return "batch", targets
    if len(raw_args) != 2:
        raise ValueError("Use 'schema <Document> <type>' or 'schema <Document:type>...'")
    doc, type_name = raw_args
    if doc not in SCHEMA_DOCUMENT_NAMES:
        raise ValueError(f"Unknown document {doc!r}. Available: {available}")
    if not type_name or type_name != type_name.strip():
        raise ValueError("Type name cannot be empty")
    return "single", [(doc, type_name)]


def rules_from_agents(path: Path) -> str:
    text = path.read_text(encoding="utf-8-sig")
    match = RULES_HEADING_RE.search(text)
    if match is None:
        raise ValueError("AGENTS.md has no Rules section")
    return text[match.end() :].strip()


def initial_messages(
    *,
    rules: str,
    schema: dict,
    example: dict,
    document_name: str,
    type_name: str,
    name: str,
    brief: str,
) -> list[dict]:
    system = (
        "You write one Foundry prep file as JSON. "
        "Return only a JSON object with the keys documentName, optionally folder, and data. "
        "Do not add markdown.\n\n## Rules\n"
        + rules
    )
    user = "\n".join(
        [
            f"documentName: {document_name}",
            f"type: {type_name}",
            f"name: {name}",
            f"brief: {brief}",
            "",
            "Type schema (toObject, use only these keys):",
            json.dumps(schema, ensure_ascii=False, indent=2),
            "",
            "Example file:",
            json.dumps(example, ensure_ascii=False, indent=2),
        ]
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
