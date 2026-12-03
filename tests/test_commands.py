import asyncio
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import logic
import prep

ROOT = Path(__file__).resolve().parents[1]


def run_cli(*args: str, env: dict[str, str | None] | None = None, timeout: int | None = None):
    child_env = os.environ.copy()
    for key, value in (env or {}).items():
        if value is None:
            child_env.pop(key, None)
        else:
            child_env[key] = value
    return subprocess.run(
        [sys.executable, str(ROOT / "prep.py"), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env=child_env,
        timeout=timeout,
    )


class ScriptedSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def evaluate(self, name, arg=None):
        self.calls.append((name, arg))
        value = self.handler(name, arg, self.calls)
        if asyncio.iscoroutine(value):
            return await value
        return value


def run(coro):
    return asyncio.run(coro)


class ApplyTests(unittest.TestCase):
    def test_create_then_second_apply_updates_without_duplicating(self):
        world = {}

        def handler(name, arg, calls):
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                exists = arg["data"]["_id"] in world
                return {"errors": [], "exists": exists, "existingType": world.get(arg["data"]["_id"], {}).get("type")}
            if name == "UPSERT":
                data = json.loads(json.dumps(arg["data"]))
                doc_id = data["_id"]
                if doc_id not in world:
                    world[doc_id] = data
                    return {
                        "action": "created",
                        "steps": ["create"],
                        "id": doc_id,
                        "uuid": f"Actor.{doc_id}",
                        "type": "npc",
                    }
                world[doc_id].update({k: v for k, v in data.items() if k != "items"})
                return {
                    "action": "updated",
                    "steps": ["update", "updateEmbedded"],
                    "id": doc_id,
                    "uuid": f"Actor.{doc_id}",
                    "type": "npc",
                }
            if name == "GET":
                return {"data": world[arg["id"]]}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="npc.json",
            document={
                "documentName": "Actor",
                "folder": "NPC",
                "data": {
                    "_id": "A" * 16,
                    "name": "Anna",
                    "type": "npc",
                    "items": [{"_id": "B" * 16, "name": "Lina", "type": "gear"}],
                },
            },
        )
        session = ScriptedSession(handler)
        first = run(
            prep.apply_in_session(
                session, [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )
        self.assertEqual(first[0]["status"], "ok")
        self.assertEqual(first[0]["action"], "created")
        second = run(
            prep.apply_in_session(
                session, [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )
        self.assertEqual(second[0]["status"], "ok")
        self.assertEqual(second[0]["action"], "updated")
        self.assertEqual(len(world["A" * 16]["items"]), 1)

    def test_players_block_before_upsert(self):
        def handler(name, arg, calls):
            if name == "OTHER_USERS":
                return [{"name": "Ewa", "isGM": False}]
            raise AssertionError(name)

        job = prep.ApplyJob(file="a.json", document={"documentName": "Item", "data": {"_id": "C" * 16, "name": "X", "type": "gear"}})
        with self.assertRaises(logic.EnvError) as caught:
            run(
                prep.apply_in_session(
                    ScriptedSession(handler),
                    [job],
                    allow_gm=True,
                    fail_after=None,
                    poll_timeout=0,
                    poll_interval=0,
                    settle_seconds=0,
                )
            )
        self.assertIn("Players are logged in: Ewa", str(caught.exception))

    def test_allow_gm_warns_and_continues(self):
        def handler(name, arg, calls):
            if name == "OTHER_USERS":
                return [{"name": "Mistrz", "isGM": True}]
            if name == "VALIDATE":
                return {"errors": [], "exists": False, "existingType": None}
            if name == "UPSERT":
                return {"action": "created", "steps": ["create"], "id": arg["data"]["_id"], "uuid": "Item." + arg["data"]["_id"], "type": "gear"}
            if name == "GET":
                return {"data": {"_id": "D" * 16, "name": "X", "type": "gear"}}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="item.json",
            document={"documentName": "Item", "data": {"_id": "D" * 16, "name": "X", "type": "gear"}},
        )
        result = run(
            prep.apply_in_session(
                ScriptedSession(handler),
                [job],
                allow_gm=True,
                fail_after=None,
                poll_timeout=0,
                poll_interval=0,
                settle_seconds=0,
            )
        )[0]
        self.assertEqual(result["status"], "ok")
        self.assertIn("otherGmActive: Mistrz", result["warnings"])

    def test_validation_error_does_not_upsert(self):
        def handler(name, arg, calls):
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                return {"errors": ["Actor: unknown type npcc. Available: npc, agent"], "exists": False, "existingType": None}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="bad.json",
            document={"documentName": "Actor", "data": {"_id": "E" * 16, "name": "Z", "type": "npcc"}},
        )
        result = run(
            prep.apply_in_session(
                ScriptedSession(handler), [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(result["status"], "error")
        self.assertIn("npcc", result["reason"])
        self.assertIn("npc, agent", result["reason"])

    def test_foreign_document_is_error(self):
        def handler(name, arg, calls):
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                return {"errors": [], "exists": False, "existingType": None}
            if name == "UPSERT":
                return {"error": f"{arg['data']['_id']} already exists as Item, but the file says Actor", "stepsDone": []}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="clash.json",
            document={"documentName": "Actor", "data": {"_id": "F" * 16, "name": "Z", "type": "npc"}},
        )
        result = run(
            prep.apply_in_session(
                ScriptedSession(handler), [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["steps"], [])
        self.assertIn("already exists as Item", result["reason"])

    def test_debug_fail_after_update_is_partial_and_retry_is_ok(self):
        phase = {"fail": True}
        stored = {}

        def handler(name, arg, calls):
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                return {"errors": [], "exists": True, "existingType": "npc"}
            if name == "UPSERT":
                if phase["fail"]:
                    phase["fail"] = False
                    stored["name"] = arg["data"]["name"]
                    return {
                        "error": "debug-fail-after update",
                        "stepsDone": ["update"],
                        "id": arg["data"]["_id"],
                        "uuid": "Actor." + arg["data"]["_id"],
                        "type": "npc",
                    }
                stored["items"] = arg["data"]["items"]
                return {
                    "action": "updated",
                    "steps": ["update", "createEmbedded"],
                    "id": arg["data"]["_id"],
                    "uuid": "Actor." + arg["data"]["_id"],
                    "type": "npc",
                }
            if name == "GET":
                return {"data": {"_id": "G" * 16, "name": "Anna", "type": "npc", "items": stored.get("items", [])}}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="npc.json",
            document={
                "documentName": "Actor",
                "data": {
                    "_id": "G" * 16,
                    "name": "Anna",
                    "type": "npc",
                    "items": [
                        {"_id": "H" * 16, "name": "Pierwsza", "type": "weapon"},
                        {"_id": "I" * 16, "name": "Druga", "type": "weapon"},
                    ],
                },
            },
        )
        session = ScriptedSession(handler)
        partial = run(
            prep.apply_in_session(
                session, [job], allow_gm=False, fail_after="update", poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["steps"], ["update"])
        self.assertNotIn("GET", [name for name, _arg in session.calls])
        ok = run(
            prep.apply_in_session(
                session, [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(ok["status"], "ok")
        self.assertEqual(len(stored["items"]), 2)

    def test_typo_field_is_incomplete_mismatch(self):
        def handler(name, arg, calls):
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                return {"errors": [], "exists": False, "existingType": None}
            if name == "UPSERT":
                return {"action": "created", "steps": ["create"], "id": arg["data"]["_id"], "uuid": "Actor." + arg["data"]["_id"], "type": "npc"}
            if name == "GET":
                return {"data": {"_id": arg["id"], "name": "Anna", "type": "npc", "system": {}}}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="typo.json",
            document={
                "documentName": "Actor",
                "data": {"_id": "J" * 16, "name": "Anna", "type": "npc", "system": {"proficency": 10}},
            },
        )
        result = run(
            prep.apply_in_session(
                ScriptedSession(handler), [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "mismatches")
        self.assertTrue(any(item["path"] == "data.system.proficency" for item in result["mismatches"]))

    def test_html_normalization_stays_ok(self):
        def handler(name, arg, calls):
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                return {"errors": [], "exists": False, "existingType": None}
            if name == "UPSERT":
                return {"action": "created", "steps": ["create"], "id": arg["data"]["_id"], "uuid": "Actor." + arg["data"]["_id"], "type": "npc"}
            if name == "GET":
                return {"data": {"_id": "K" * 16, "name": "Anna", "type": "npc", "system": {"notes": "<p class=\"x\">Ala</p>"}}}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="html.json",
            document={"documentName": "Actor", "data": {"_id": "K" * 16, "name": "Anna", "type": "npc", "system": {"notes": "<p>Ala</p>"}}},
        )
        result = run(
            prep.apply_in_session(
                ScriptedSession(handler), [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["mismatches"], [])
        self.assertTrue(any(item.startswith("htmlNormalized:") for item in result["warnings"]))

    def test_agent_calls_method_only_when_attack_is_missing(self):
        state = {"ready": False, "count": 0, "ids": []}
        calls = []

        def handler(name, arg, _calls):
            calls.append(name)
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                return {"errors": [], "exists": False, "existingType": None}
            if name == "UPSERT":
                return {"action": "created", "steps": ["create"], "id": arg["data"]["_id"], "uuid": "Actor." + arg["data"]["_id"], "type": "agent"}
            if name == "AGENT_STATE":
                return dict(state)
            if name == "CALL_UNARMED":
                state.update({"ready": True, "count": 1, "ids": ["L" * 16]})
                return {"ok": True}
            if name == "GET":
                return {"data": {"_id": "M" * 16, "name": "Agent", "type": "agent"}}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="agent.json",
            document={"documentName": "Actor", "data": {"_id": "M" * 16, "name": "Agent", "type": "agent"}},
        )
        result = run(
            prep.apply_in_session(
                ScriptedSession(handler), [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(calls.count("CALL_UNARMED"), 1)

    def test_vehicle_does_not_call_method_when_frame_exists_and_cleans_world_item(self):
        calls = []

        def handler(name, arg, _calls):
            calls.append(name)
            if name == "OTHER_USERS":
                return []
            if name == "WORLD_FRAMES":
                return []
            if name == "VALIDATE":
                return {"errors": [], "exists": False, "existingType": None}
            if name == "UPSERT":
                return {"action": "created", "steps": ["create"], "id": arg["data"]["_id"], "uuid": "Actor." + arg["data"]["_id"], "type": "vehicle"}
            if name == "VEHICLE_STATE":
                return {"ready": True, "count": 1, "ids": ["N" * 16], "anyNamed": 1, "actorFlag": True}
            if name == "DELETE_FRAMES":
                self.assertEqual(arg, [])
                return ["P" * 16]
            if name == "GET":
                return {"data": {"_id": "O" * 16, "name": "Auto", "type": "vehicle"}}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="veh.json",
            document={"documentName": "Actor", "data": {"_id": "O" * 16, "name": "Auto", "type": "vehicle"}},
        )
        result = run(
            prep.apply_in_session(
                ScriptedSession(handler), [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["cleanedWorldItems"], ["P" * 16])
        self.assertNotIn("CALL_VEHICLE", calls)

    def test_vehicle_calls_method_only_without_a_frame(self):
        calls = []
        state = {"ready": False, "count": 0, "ids": [], "anyNamed": 0, "actorFlag": False}

        def handler(name, arg, _calls):
            calls.append(name)
            if name == "OTHER_USERS":
                return []
            if name == "WORLD_FRAMES":
                return ["Q" * 16]
            if name == "VALIDATE":
                return {"errors": [], "exists": True, "existingType": "vehicle"}
            if name == "UPSERT":
                return {"action": "updated", "steps": ["update"], "id": arg["data"]["_id"], "uuid": "Actor." + arg["data"]["_id"], "type": "vehicle"}
            if name == "VEHICLE_STATE":
                return dict(state)
            if name == "CALL_VEHICLE":
                state.update({"ready": True, "count": 1, "ids": ["R" * 16], "anyNamed": 1, "actorFlag": True})
                return {"ok": True}
            if name == "DELETE_FRAMES":
                self.assertEqual(arg, ["Q" * 16])
                return []
            if name == "GET":
                return {"data": {"_id": "S" * 16, "name": "Auto", "type": "vehicle"}}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="veh.json",
            document={"documentName": "Actor", "data": {"_id": "S" * 16, "name": "Auto", "type": "vehicle"}},
        )
        result = run(
            prep.apply_in_session(
                ScriptedSession(handler), [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(result["status"], "ok")
        self.assertEqual(calls.count("CALL_VEHICLE"), 1)
        self.assertEqual(result["cleanedWorldItems"], [])

    def test_duplicate_system_item_is_incomplete(self):
        def handler(name, arg, _calls):
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                return {"errors": [], "exists": True, "existingType": "agent"}
            if name == "UPSERT":
                return {"action": "updated", "steps": ["update"], "id": arg["data"]["_id"], "uuid": "Actor." + arg["data"]["_id"], "type": "agent"}
            if name == "AGENT_STATE":
                return {"ready": False, "count": 2, "ids": ["T" * 16, "U" * 16]}
            if name == "GET":
                return {"data": {"_id": "V" * 16, "name": "Agent", "type": "agent"}}
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="agent.json",
            document={"documentName": "Actor", "data": {"_id": "V" * 16, "name": "Agent", "type": "agent"}},
        )
        session = ScriptedSession(handler)
        result = run(
            prep.apply_in_session(
                session, [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("duplicateSystemItem", result["reason"])
        self.assertIn("T" * 16, result["reason"])
        self.assertNotIn("CALL_UNARMED", [name for name, _arg in session.calls])

    def test_embedded_id_lost_on_create_is_incomplete_without_second_create(self):
        def handler(name, arg, _calls):
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                return {"errors": [], "exists": False, "existingType": None}
            if name == "UPSERT":
                return {"action": "created", "steps": ["create"], "id": arg["data"]["_id"], "uuid": "Actor." + arg["data"]["_id"], "type": "npc"}
            if name == "GET":
                return {
                    "data": {
                        "_id": "W" * 16,
                        "name": "Anna",
                        "type": "npc",
                        "items": [{"_id": "Y" * 16, "name": "Broń", "type": "weapon"}],
                    }
                }
            raise AssertionError(name)

        job = prep.ApplyJob(
            file="npc.json",
            document={
                "documentName": "Actor",
                "data": {
                    "_id": "W" * 16,
                    "name": "Anna",
                    "type": "npc",
                    "items": [{"_id": "X" * 16, "name": "Broń", "type": "weapon"}],
                },
            },
        )
        result = run(
            prep.apply_in_session(
                ScriptedSession(handler), [job], allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )[0]
        self.assertEqual(result["steps"], ["create"])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["mismatches"][0]["path"], "data.items[0]")

    def test_prepare_writes_ids_before_any_session_and_skips_bad_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "good.json"
            bad = root / "bad.json"
            good.write_text(
                json.dumps({"documentName": "Actor", "data": {"name": "Anna", "type": "npc"}}, indent=2) + "\n",
                encoding="utf-8",
            )
            bad.write_text(
                json.dumps(
                    {
                        "documentName": "Actor",
                        "data": {
                            "name": "Zły",
                            "type": "agent",
                            "items": [{"name": "Unarmed Attack", "type": "weapon"}],
                        },
                    }
                ),
                encoding="utf-8",
            )
            before_bad = bad.read_bytes()
            prepared = prep.prepare_apply_paths([good, bad], assets_dir=root / "assets")
            saved = json.loads(good.read_text(encoding="utf-8"))
            self.assertTrue(logic.is_valid_id(saved["data"]["_id"]))
            self.assertEqual(bad.read_bytes(), before_bad)
            self.assertIsNotNone(prepared[0].document)
            self.assertIsNone(prepared[1].document)
            self.assertEqual(prepared[1].early["status"], "error")
            self.assertIn("Unarmed Attack", prepared[1].early["reason"])

    def test_prepare_writes_scene_size_and_level_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "assets"
            assets.mkdir()
            png = b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR"
            (assets / "scena.png").write_bytes(png + (1712).to_bytes(4, "big") + (1760).to_bytes(4, "big") + b"\x08\x02\x00\x00\x00")
            path = root / "scena.json"
            doc = {
                "documentName": "Scene",
                "data": {"name": "Przykładowa scena", "levels": [{"name": "Tło", "background": {"src": "prep/scena.png"}}]},
            }
            path.write_text(json.dumps(doc, ensure_ascii=False) + "\n", encoding="utf-8")
            prepared = prep.prepare_apply_paths([path], assets_dir=assets)
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(prepared[0].document, saved)
        self.assertEqual((saved["data"]["width"], saved["data"]["height"]), (1712, 1760))
        self.assertEqual(saved["data"]["levels"][0]["_id"], logic.DEFAULT_LEVEL_ID)
        self.assertTrue(logic.is_valid_id(saved["data"]["_id"]))

    def test_check_reports_browser_errors_without_writing(self):
        def handler(name, arg, _calls):
            if name == "VALIDATE":
                self.assertTrue(logic.is_valid_id(arg["data"]["_id"]))
                return {
                    "errors": ['Actor: unknown type npcc. Available: npc, agent'],
                    "exists": False,
                    "existingType": None,
                }
            raise AssertionError(name)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(
                json.dumps({"documentName": "Actor", "data": {"name": "Z", "type": "npcc"}}) + "\n",
                encoding="utf-8",
            )
            before = path.read_bytes()
            results = run(prep.check_in_session(ScriptedSession(handler), [path], assets_dir=Path(tmp) / "assets"))
            self.assertEqual(path.read_bytes(), before)
        self.assertFalse(results[0]["ok"])
        self.assertIn("npcc", results[0]["errors"][0])
        self.assertIn("npc, agent", results[0]["errors"][0])
        self.assertEqual(results[0]["missingIds"], ["data"])
        self.assertIsNone(results[0]["willBe"])

    def test_check_and_apply_reject_type_mismatch_and_foreign_id_before_upsert(self):
        world = FoundryStandIn()
        actor_id = "ExistingAgent001"
        item_id = "ExistingItem0001"
        world.docs["Actor"][actor_id] = {"_id": actor_id, "name": "Agent", "type": "agent"}
        world.docs["Item"][item_id] = {"_id": item_id, "name": "Knife", "type": "weapon"}

        type_clash_doc = {"documentName": "Actor", "data": {"_id": actor_id, "name": "Agent", "type": "npc"}}
        foreign_clash_doc = {"documentName": "Actor", "data": {"_id": item_id, "name": "Car", "type": "vehicle"}}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            type_path = root / "type-clash.json"
            foreign_path = root / "foreign-clash.json"
            type_path.write_text(json.dumps(type_clash_doc) + "\n", encoding="utf-8")
            foreign_path.write_text(json.dumps(foreign_clash_doc) + "\n", encoding="utf-8")

            check_session = ScriptedSession(lambda name, arg, _calls: world.dispatch(name, arg))
            checked = run(prep.check_in_session(check_session, [type_path, foreign_path], assets_dir=root))

        self.assertFalse(checked[0]["ok"])
        self.assertIsNone(checked[0]["willBe"])
        self.assertTrue(any("already exists as agent, but the file says npc" in err for err in checked[0]["errors"]))

        self.assertFalse(checked[1]["ok"])
        self.assertIsNone(checked[1]["willBe"])
        self.assertTrue(any("already exists as Item, but the file says Actor" in err for err in checked[1]["errors"]))

        apply_session = ScriptedSession(lambda name, arg, _calls: world.dispatch(name, arg))
        jobs = [
            prep.ApplyJob(file="type-clash.json", document=type_clash_doc),
            prep.ApplyJob(file="foreign-clash.json", document=foreign_clash_doc),
        ]
        applied = run(
            prep.apply_in_session(
                apply_session, jobs, allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
            )
        )
        self.assertEqual([r["status"] for r in applied], ["error", "error"])
        self.assertEqual([r["steps"] for r in applied], [[], []])
        self.assertIn("already exists as agent, but the file says npc", applied[0]["reason"])
        self.assertIn("already exists as Item, but the file says Actor", applied[1]["reason"])
        called_names = [name for name, _arg in apply_session.calls]
        self.assertNotIn("UPSERT", called_names)
        self.assertNotIn("WORLD_FRAMES", called_names)

    def test_check_and_apply_reject_existing_type_mismatch_even_when_validate_errors_empty(self):
        doc_id = "TypeMismatch0001"
        doc = {"documentName": "Actor", "data": {"_id": doc_id, "name": "Anna", "type": "npc"}}

        def handler(name, arg, _calls):
            if name == "OTHER_USERS":
                return []
            if name == "VALIDATE":
                return {"errors": [], "exists": True, "existingType": "agent"}
            raise AssertionError(f"Unexpected call after type mismatch: {name}")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mismatch.json"
            path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
            checked = run(prep.check_in_session(ScriptedSession(handler), [path], assets_dir=Path(tmp)))
        self.assertFalse(checked[0]["ok"])
        self.assertIsNone(checked[0]["willBe"])
        self.assertIn(f"{doc_id} already exists as agent, but the file says npc", checked[0]["errors"])

        applied = run(
            prep.apply_in_session(
                ScriptedSession(handler),
                [prep.ApplyJob(file="mismatch.json", document=doc)],
                allow_gm=False,
                fail_after=None,
                poll_timeout=0,
                poll_interval=0,
                settle_seconds=0,
            )
        )
        self.assertEqual(applied[0]["status"], "error")
        self.assertEqual(applied[0]["steps"], [])
        self.assertIn(f"{doc_id} already exists as agent, but the file says npc", applied[0]["reason"])

    def test_check_ok_with_missing_ids_keeps_checksum_and_will_create(self):
        def handler(name, arg, _calls):
            if name == "VALIDATE":
                return {"errors": [], "exists": False, "existingType": None}
            raise AssertionError(name)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "npc.json"
            doc = {"documentName": "Actor", "data": {"name": "Anna", "type": "npc", "system": {"notes": "<p>A</p>"}}}
            path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            before = path.read_bytes()
            results = run(prep.check_in_session(ScriptedSession(handler), [path], assets_dir=Path(tmp)))
            self.assertEqual(path.read_bytes(), before)
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["missingIds"], ["data"])
        self.assertEqual(results[0]["willBe"], "created")

    def test_agent_lukasz_full_apply_and_publish_with_polish_diacritics(self):
        world = FoundryStandIn()
        remote: set[str] = set()

        def handler(name, arg, _calls):
            if name == "LIST_REMOTE":
                return {"files": [f"https://host/{path}" for path in sorted(remote)]}
            if name == "UPLOAD_ASSET":
                remote.add(arg["path"])
                return {"path": "https://host/" + arg["path"]}
            return world.dispatch(name, arg)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "assets"
            nfd_dir = assets / unicodedata.normalize("NFD", "portrety")
            nfd_dir.mkdir(parents=True)
            (nfd_dir / unicodedata.normalize("NFD", "łukasz-ścibor.png")).write_bytes(b"png")
            index_path = root / "asset-index.json"
            actor_path = root / "agent-lukasz.json"
            doc = {
                "documentName": "Actor",
                "folder": "Zespół Łukasza",
                "data": {
                    "name": "Agent Łukasz",
                    "type": "agent",
                    "img": "prep/portrety/łukasz-ścibor.png",
                    "system": {"notes": "<p>Śledczy z Łodzi — zażółć gęślą jaźń.</p>"},
                },
            }
            actor_path.write_bytes(b"\xef\xbb\xbf" + json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8"))

            prepared = prep.prepare_apply_paths([actor_path], assets)
            self.assertIsNone(prepared[0].early)
            saved_bytes = actor_path.read_bytes()
            self.assertFalse(saved_bytes.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r\n", saved_bytes)
            saved_doc = json.loads(saved_bytes.decode("utf-8"))
            doc_id = saved_doc["data"]["_id"]
            self.assertTrue(logic.is_valid_id(doc_id))
            self.assertEqual(saved_doc["data"]["name"], "Agent Łukasz")

            session = ScriptedSession(handler)
            with contextlib.redirect_stderr(io.StringIO()):
                uploaded_first = run(prep.publish_assets(session, assets, index_path))
                uploaded_second = run(prep.publish_assets(session, assets, index_path))
            self.assertEqual(uploaded_first, ["prep/portrety/łukasz-ścibor.png"])
            self.assertEqual(uploaded_second, [])

            jobs = [prep.ApplyJob(prepared[0].file, prepared[0].document)]
            first = run(
                prep.apply_in_session(
                    session, jobs, allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
                )
            )[0]
            self.assertEqual(first["status"], "ok", first)
            self.assertEqual(first["action"], "created")
            self.assertEqual(first["mismatches"], [])

            second = run(
                prep.apply_in_session(
                    session, jobs, allow_gm=False, fail_after=None, poll_timeout=0, poll_interval=0, settle_seconds=0
                )
            )[0]
            self.assertEqual(second["status"], "ok", second)
            self.assertEqual(second["action"], "updated")
            stored = world.docs["Actor"][doc_id]
            self.assertEqual(stored["name"], "Agent Łukasz")
            self.assertEqual(len(prep._unarmed(stored)), 1)


class GenerateTests(unittest.TestCase):
    def test_retries_then_writes_without_touching_existing_file(self):
        posts = {"n": 0}

        def post(body, url, api_key):
            posts["n"] += 1
            self.assertEqual(body["temperature"], 0.4)
            self.assertNotIn("chat_template_kwargs", body)
            self.assertEqual(api_key, "sekret")
            if posts["n"] == 1:
                return '{"documentName": "Actor", "data": {"name": "Anna", "type": "npc", "items": [{"name": "Unarmed Attack", "type": "weapon"}]}}'
            return '{"documentName": "Actor", "folder": "NPC", "data": {"name": "Anna", "type": "npc", "system": {"notes": "<p>Noc.</p>"}}}'

        def handler(name, arg, _calls):
            if name == "SCHEMA":
                return {"data": {"name": "_", "type": "npc", "system": {"notes": ""}}}
            if name == "VALIDATE":
                return {"errors": [], "exists": False, "existingType": None}
            raise AssertionError(name)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "content" / "actors" / "anna.json"
            taken = Path(tmp) / "zajete.json"
            taken.write_text("{}", encoding="utf-8")
            settings = prep.Settings(
                url="http://127.0.0.1:30000",
                user="Prep",
                password="x",
                llm_url="http://127.0.0.1:6969/v1",
                llm_model="gemma4",
                llm_api_key="sekret",
            )
            code = run(
                prep.run_generate(
                    ScriptedSession(handler),
                    settings,
                    document_name="Actor",
                    type_name="npc",
                    name="Anna",
                    brief="nocna strażniczka",
                    out=taken,
                    overwrite=False,
                    post_chat=post,
                    assets_dir=Path(tmp) / "assets",
                    artifacts_dir=Path(tmp) / "artifacts",
                )
            )
            self.assertEqual(code, 1)
            self.assertEqual(posts["n"], 0)
            self.assertEqual(taken.read_text(encoding="utf-8"), "{}")
            code = run(
                prep.run_generate(
                    ScriptedSession(handler),
                    settings,
                    document_name="Actor",
                    type_name="npc",
                    name="Anna",
                    brief="nocna strażniczka",
                    out=out,
                    overwrite=False,
                    post_chat=post,
                    assets_dir=Path(tmp) / "assets",
                    artifacts_dir=Path(tmp) / "artifacts",
                )
            )
            self.assertEqual(code, 0)
            self.assertEqual(posts["n"], 2)
            saved = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(saved["data"]["name"], "Anna")
            self.assertNotIn("items", saved["data"])

    def test_three_failures_land_in_artifacts(self):
        def post(body, url, api_key):
            return "to nie jest json"

        def handler(name, arg, _calls):
            if name == "SCHEMA":
                return {"data": {"name": "_"}}
            raise AssertionError(name)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.json"
            artifacts = Path(tmp) / "artifacts"
            settings = prep.Settings(
                url="http://127.0.0.1:9",
                user="Prep",
                password="",
                llm_url="http://127.0.0.1:6969/v1",
                llm_model="gemma4",
                llm_api_key=None,
            )
            code = run(
                prep.run_generate(
                    ScriptedSession(handler),
                    settings,
                    document_name="Actor",
                    type_name="npc",
                    name="Anna",
                    brief="opis",
                    out=out,
                    overwrite=False,
                    post_chat=post,
                    assets_dir=Path(tmp) / "assets",
                    artifacts_dir=artifacts,
                )
            )
            self.assertEqual(code, 1)
            self.assertFalse(out.exists())
            saved = list(artifacts.glob("*generate*"))
            self.assertEqual(len(saved), 1)
            self.assertIn("to nie jest json", saved[0].read_text(encoding="utf-8"))


class PublishTests(unittest.TestCase):
    def test_invalid_asset_tree_stops_before_any_remote_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "assets"
            assets.mkdir()
            session = ScriptedSession(lambda *_args: self.fail("No remote call should occur"))
            with mock.patch("logic.asset_path_errors", return_value=["Invalid asset path: CON.png"]):
                with self.assertRaises(logic.EnvError):
                    run(prep.publish_assets(session, assets, root / "index.json"))
            self.assertEqual(session.calls, [])
            self.assertFalse((root / "index.json").exists())

    def test_publish_uploads_then_skips_the_same_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "assets"
            src = assets / "handouty" / "list.png"
            src.parent.mkdir(parents=True)
            src.write_bytes(b"obraz")
            index = root / "asset-index.json"
            remote: set[str] = set()
            uploads: list[str] = []

            def handler(name, arg, _calls):
                if name == "LIST_REMOTE":
                    self.assertEqual(arg["dirs"], ["prep/handouty"])
                    return {"files": [f"https://host/{path}" for path in sorted(remote)]}
                if name == "UPLOAD_ASSET":
                    self.assertEqual(arg["target"], "prep/handouty")
                    self.assertEqual(arg["name"], "list.png")
                    uploads.append(arg["path"])
                    remote.add(arg["path"])
                    return {"path": "https://host/" + arg["path"]}
                raise AssertionError(name)

            session = ScriptedSession(handler)
            first = run(prep.publish_assets(session, assets, index))
            second = run(prep.publish_assets(session, assets, index))
        self.assertEqual(first, ["prep/handouty/list.png"])
        self.assertEqual(second, [])
        self.assertEqual(uploads, ["prep/handouty/list.png"])

    def test_publish_stops_when_the_server_rejects_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "assets"
            assets.mkdir()
            (assets / "a.png").write_bytes(b"x")
            session = ScriptedSession(lambda name, _arg, _calls: {"error": "za duży"} if name == "UPLOAD_ASSET" else {"files": []})
            with self.assertRaises(logic.EnvError) as caught:
                run(prep.publish_assets(session, assets, root / "asset-index.json"))
        self.assertIn("prep/a.png", str(caught.exception))
        self.assertIn("za duży", str(caught.exception))


class CliTests(unittest.TestCase):
    def test_asset_errors_stop_check_and_apply_before_browser_or_id_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            document = root / "npc.json"
            document.write_text('{"documentName":"Actor","data":{"name":"Guard","type":"npc"}}', encoding="utf-8")
            original = document.read_bytes()
            errors = ["Invalid asset path: CON.png"]
            settings = prep.Settings("http://127.0.0.1:9", "Prep", "", None, None, None)
            for command in ("check", "apply"):
                with (
                    self.subTest(command=command),
                    mock.patch.object(prep, "project_root", return_value=root),
                    mock.patch("logic.asset_path_errors", return_value=errors) as scan,
                    mock.patch.object(prep, "FoundrySession") as browser,
                    mock.patch.object(prep, "prepare_apply_paths") as prepare,
                    contextlib.redirect_stdout(io.StringIO()) as stdout,
                ):
                    if command == "check":
                        code = run(prep._command_check(settings, [str(document)]))
                    else:
                        code = run(prep._command_apply(settings, [str(document)], False, None))
                    self.assertEqual(code, 1)
                    result = json.loads(stdout.getvalue())
                    if command == "check":
                        self.assertFalse(result["ok"])
                        self.assertEqual(result["errors"], errors)
                    else:
                        self.assertEqual(result["status"], "error")
                        self.assertIn(errors[0], result["reason"])
                    scan.assert_called_once_with(root / "content" / "assets")
                    browser.assert_not_called()
                    prepare.assert_not_called()
                    self.assertEqual(document.read_bytes(), original)

    def test_apply_blocks_before_uploading_assets_when_other_users_active(self):
        class DummyContext:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, exc_type, exc, tb):
                return False

        cases = [
            ([{"name": "Ewa", "isGM": False}], True, "Players are logged in: Ewa"),
            ([{"name": "Mistrz", "isGM": True}], False, "Another GM is logged in: Mistrz"),
        ]
        settings = prep.Settings("http://127.0.0.1:30000", "Prep", "x", None, None, None)
        for users, allow_gm, expected_message in cases:
            with self.subTest(users=users, allow_gm=allow_gm), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                assets = root / "content" / "assets"
                assets.mkdir(parents=True)
                (assets / "portret.png").write_bytes(b"png")
                document = root / "npc.json"
                document.write_text(
                    json.dumps(
                        {
                            "documentName": "Actor",
                            "data": {
                                "_id": "GuardApply000001",
                                "name": "Guard",
                                "type": "npc",
                                "img": "prep/portret.png",
                            },
                        }
                    ),
                    encoding="utf-8",
                )

                def handler(name, _arg, _calls, active_users=users):
                    if name == "OTHER_USERS":
                        return list(active_users)
                    raise AssertionError(f"Unexpected call after blocked guard: {name}")

                session = ScriptedSession(handler)
                with (
                    mock.patch.object(prep, "project_root", return_value=root),
                    mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(session)),
                ):
                    with self.assertRaises(logic.EnvError) as caught:
                        run(prep._command_apply(settings, [str(document)], allow_gm, None))
                self.assertIn(expected_message, str(caught.exception))
                self.assertEqual(session.calls, [("OTHER_USERS", None)])
                self.assertFalse((root / "artifacts" / "asset-index.json").exists())

    def test_apply_with_allow_gm_checks_users_before_uploading_assets_and_warns(self):
        class DummyContext:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, exc_type, exc, tb):
                return False

        world = FoundryStandIn()
        world.users = [{"name": "Mistrz", "isGM": True}]
        settings = prep.Settings("http://127.0.0.1:30000", "Prep", "x", None, None, None)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "content" / "assets"
            assets.mkdir(parents=True)
            (assets / "portret.png").write_bytes(b"png")
            document = root / "npc.json"
            document.write_text(
                json.dumps(
                    {
                        "documentName": "Actor",
                        "data": {
                            "_id": "GuardApply000002",
                            "name": "Guard",
                            "type": "npc",
                            "img": "prep/portret.png",
                        },
                    }
                ),
                encoding="utf-8",
            )
            session = ScriptedSession(lambda name, arg, _calls: world.dispatch(name, arg))
            stdout = io.StringIO()
            with (
                mock.patch.object(prep, "project_root", return_value=root),
                mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(session)),
                mock.patch.object(prep.asyncio, "sleep", new=mock.AsyncMock()),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = run(prep._command_apply(settings, [str(document)], True, None))
            self.assertEqual(code, 0)
            result = json.loads(stdout.getvalue())
            self.assertEqual(result["status"], "ok")
            self.assertIn("otherGmActive: Mistrz", result["warnings"])
            call_names = [name for name, _arg in session.calls]
            self.assertEqual(call_names[0], "OTHER_USERS")
            self.assertLess(call_names.index("OTHER_USERS"), call_names.index("LIST_REMOTE"))
            self.assertLess(call_names.index("LIST_REMOTE"), call_names.index("UPLOAD_ASSET"))
            self.assertTrue((root / "artifacts" / "asset-index.json").is_file())

    def test_apply_mid_batch_session_crash_raises_enverror_skips_sleep_and_merges_early_results(self):
        seen_exit: list[type | None] = []

        class RecordingContext:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, exc_type, exc, tb):
                seen_exit.append(exc_type)
                return False

        world = FoundryStandIn()

        def handler(name, arg, _calls):
            if name == "VALIDATE" and arg["data"]["_id"] == "SecondCrash00001":
                raise RuntimeError("Target page closed")
            return world.dispatch(name, arg)

        settings = prep.Settings("http://127.0.0.1:30000", "Prep", "x", None, None, None)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            early_bad = root / "01-bad.json"
            first_ok = root / "02-first.json"
            second_crash = root / "03-second.json"
            third_skipped = root / "04-third.json"
            early_bad.write_text("{", encoding="utf-8")
            first_ok.write_text(
                json.dumps({"documentName": "Item", "data": {"_id": "FirstOkItem00001", "name": "One", "type": "gear"}}),
                encoding="utf-8",
            )
            second_crash.write_text(
                json.dumps({"documentName": "Item", "data": {"_id": "SecondCrash00001", "name": "Two", "type": "gear"}}),
                encoding="utf-8",
            )
            third_skipped.write_text(
                json.dumps({"documentName": "Item", "data": {"_id": "ThirdAfter000001", "name": "Three", "type": "gear"}}),
                encoding="utf-8",
            )
            session = ScriptedSession(handler)
            sleep_mock = mock.AsyncMock()
            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                mock.patch.object(prep, "project_root", return_value=root),
                mock.patch.object(prep, "load_settings", return_value=settings),
                mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: RecordingContext(session)),
                mock.patch.object(prep.asyncio, "sleep", new=sleep_mock),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                code = prep.main(["apply", str(early_bad), str(first_ok), str(second_crash), str(third_skipped)])

        self.assertEqual(code, 2)
        self.assertEqual(seen_exit, [logic.EnvError])
        sleep_mock.assert_not_awaited()
        self.assertIn("Target page closed", stderr.getvalue())
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 4)
        self.assertEqual([Path(item["file"]).name for item in lines], ["01-bad.json", "02-first.json", "03-second.json", "04-third.json"])
        self.assertEqual([item["status"] for item in lines], ["error", "ok", "error", "error"])
        self.assertIn("Invalid JSON", lines[0]["reason"])
        self.assertIn("Target page closed", lines[2]["reason"])
        self.assertIn("Target page closed", lines[3]["reason"])

    def test_apply_guard_error_with_mixed_batch_keeps_empty_enverror_results(self):
        class DummyContext:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, exc_type, exc, tb):
                return False

        settings = prep.Settings("http://127.0.0.1:30000", "Prep", "x", None, None, None)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            early_bad = root / "bad.json"
            valid_doc = root / "ok.json"
            early_bad.write_text("{", encoding="utf-8")
            valid_doc.write_text(
                json.dumps({"documentName": "Item", "data": {"_id": "MixedGuard000001", "name": "One", "type": "gear"}}),
                encoding="utf-8",
            )
            session = ScriptedSession(lambda name, _arg, _calls: [{"name": "Ewa", "isGM": False}] if name == "OTHER_USERS" else None)
            with (
                mock.patch.object(prep, "project_root", return_value=root),
                mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(session)),
            ):
                with self.assertRaises(logic.EnvError) as caught:
                    run(prep._command_apply(settings, [str(early_bad), str(valid_doc)], True, None))
        self.assertEqual(caught.exception.results, [])
        self.assertIn("Players are logged in: Ewa", str(caught.exception))

    def test_help_lists_commands(self):
        proc = run_cli("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in ("doctor", "schema", "list", "get", "check", "apply", "smoke", "generate"):
            self.assertIn(name, proc.stdout)

    def test_generate_refuses_existing_out_before_starting_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "zajete.json"
            out.write_text("{}", encoding="utf-8")
            proc = run_cli(
                "generate",
                "Actor",
                "npc",
                "--name",
                "A",
                "--brief",
                "b",
                "--out",
                str(out),
                env={"FOUNDRY_URL": "http://127.0.0.1:9", "LLM_URL": "http://127.0.0.1:9/v1", "LLM_MODEL": "m"},
                timeout=30,
            )
            self.assertEqual(out.read_text(encoding="utf-8"), "{}")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("File already exists", proc.stderr)
        self.assertNotIn("Foundry does not respond", proc.stderr)

    def test_unexpected_error_exits_with_code_2(self):
        async def boom(_argv=None):
            raise RuntimeError("strona padła")

        original = prep.async_main
        prep.async_main = boom
        try:
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = prep.main([])
        finally:
            prep.async_main = original
        self.assertEqual(code, 2)
        self.assertIn("Unexpected error: RuntimeError: strona padła", stderr.getvalue())

    def test_configure_stdio_reconfigures_cp1252_and_tolerates_stringio(self):
        raw_out = io.BytesIO()
        raw_err = io.BytesIO()
        out = io.TextIOWrapper(raw_out, encoding="cp1252")
        err = io.TextIOWrapper(raw_err, encoding="cp1252", errors="backslashreplace")
        prep.configure_stdio(out, err)
        self.assertEqual(out.errors, "strict")
        self.assertEqual(err.errors, "backslashreplace")
        out.write("Agent Łukasz\n")
        err.write("Nie udało się\n")
        err.write("zły bajt: \udcff\n")
        out.flush()
        err.flush()
        self.assertEqual(raw_out.getvalue().decode("utf-8"), "Agent Łukasz\n")
        self.assertEqual(raw_err.getvalue().decode("utf-8"), "Nie udało się\nzły bajt: \\udcff\n")
        prep.configure_stdio(io.StringIO(), None)

    def test_subprocess_pipe_with_cp1252_env_still_outputs_utf8_for_polish_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actor = root / "agent-łukasz.json"
            doc = {"documentName": "Actor", "data": {"name": "Agent Łukasz", "type": "agent", "items": [{"name": "Unarmed Attack", "type": "weapon"}]}}
            actor.write_bytes(b"\xef\xbb\xbf" + json.dumps(doc, ensure_ascii=False).encode("utf-8"))
            pattern = (root / "*.json").as_posix()
            proc = run_cli("check", pattern, env={"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": None}, timeout=30)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        parsed = json.loads(proc.stdout.strip())
        self.assertIn("agent-łukasz.json", parsed["file"])
        self.assertTrue(any("System item" in err for err in parsed["errors"]))

    def test_expand_file_args_expands_globs_in_order_and_rejects_empty_glob(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = root / "items"
            items.mkdir()
            (items / "b-łukasz.json").write_text("{}", encoding="utf-8")
            (items / "a-żółć.json").write_text("{}", encoding="utf-8")
            (items / "podkatalog.json").mkdir()
            pattern = (items / "*.json").as_posix()
            expanded = prep.expand_file_args([pattern])
            self.assertEqual([p.name for p in expanded], ["a-żółć.json", "b-łukasz.json"])

            literal_missing = (root / "brak.json").as_posix()
            self.assertEqual(prep.expand_file_args([literal_missing]), [Path(literal_missing)])

            empty_pattern = (root / "pusto" / "*.json").as_posix()
            with self.assertRaises(prep.UserError) as caught:
                prep.expand_file_args([empty_pattern])
            self.assertIn("No files match the pattern", str(caught.exception))

    def test_get_accepts_utf8_bom_file_with_polish_name(self):
        class DummyContext:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, exc_type, exc, tb):
                return False

        doc_id = "LukaszAgent00001"
        session = ScriptedSession(
            lambda name, arg, _c: {"data": {"_id": arg["id"], "name": "Agent Łukasz", "type": "agent"}}
            if name == "GET"
            else None
        )
        settings = prep.Settings("http://127.0.0.1:30000", "Prep", "x", None, None, None)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agent-lukasz.json"
            payload = {"documentName": "Actor", "data": {"_id": doc_id, "name": "Agent Łukasz", "type": "agent"}}
            path.write_bytes(b"\xef\xbb\xbf" + json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            stdout = io.StringIO()
            with (
                mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(session)),
                contextlib.redirect_stdout(stdout),
            ):
                code = run(prep._command_get(settings, str(path)))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["name"], "Agent Łukasz")

    def test_list_single_and_multiple_collections_in_one_session(self):
        class DummyContext:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, exc_type, exc, tb):
                return False

        def handler(name, arg, _calls):
            self.assertEqual(name, "LIST")
            if arg["documentName"] == "Actor":
                return [] if arg["folder"] == "Handouts" else [{"_id": "A" * 16, "name": "Guard", "type": "npc", "folder": None}]
            if arg["documentName"] == "JournalEntry":
                return [{"_id": "J" * 16, "name": "Note", "type": None, "folder": arg["folder"]}]
            return []

        settings = prep.Settings("http://127.0.0.1:30000", "Prep", "x", None, None, None)

        single_session = ScriptedSession(handler)
        single_out = io.StringIO()
        with (
            mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(single_session)) as browser,
            contextlib.redirect_stdout(single_out),
        ):
            code = run(prep._command_list(settings, ["Actor"], None, "npc"))
        self.assertEqual(code, 0)
        self.assertEqual(browser.call_count, 1)
        self.assertEqual(json.loads(single_out.getvalue()), [{"_id": "A" * 16, "name": "Guard", "type": "npc", "folder": None}])
        self.assertEqual(single_session.calls, [("LIST", {"documentName": "Actor", "folder": None, "type": "npc"})])

        multi_session = ScriptedSession(handler)
        multi_out = io.StringIO()
        with (
            mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(multi_session)) as browser,
            contextlib.redirect_stdout(multi_out),
        ):
            code = run(prep._command_list(settings, ["Actor", "JournalEntry"], "Handouts", None))
        self.assertEqual(code, 0)
        self.assertEqual(browser.call_count, 1)
        self.assertEqual(
            json.loads(multi_out.getvalue()),
            {
                "Actor": [],
                "JournalEntry": [{"_id": "J" * 16, "name": "Note", "type": None, "folder": "Handouts"}],
            },
        )
        self.assertEqual(
            multi_session.calls,
            [
                ("LIST", {"documentName": "Actor", "folder": "Handouts", "type": None}),
                ("LIST", {"documentName": "JournalEntry", "folder": "Handouts", "type": None}),
            ],
        )

    def test_list_invalid_args_exit_1_before_browser(self):
        for argv, expected in (
            (["list", "Unknown"], "Unknown document collection"),
            (["list", "Actor", "Actor"], "Duplicate document collection"),
            (["list", "Actor", "Item", "--type", "npc"], "--type cannot be used with multiple collections"),
        ):
            with self.subTest(argv=argv):
                stderr = io.StringIO()
                with (
                    mock.patch.object(prep, "FoundrySession") as browser,
                    contextlib.redirect_stderr(stderr),
                ):
                    code = prep.main(argv)
                self.assertEqual(code, 1)
                self.assertIn(expected, stderr.getvalue())
                browser.assert_not_called()

    def test_schema_single_and_batch_in_one_session(self):
        class DummyContext:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self.session

            async def __aexit__(self, exc_type, exc, tb):
                return False

        known = {
            ("Actor", "npc"): {"name": "_", "type": "npc", "system": {}},
            ("Item", "weapon"): {"name": "_", "type": "weapon", "system": {}},
        }

        def handler(name, arg, _calls):
            self.assertEqual(name, "SCHEMA")
            pair = (arg["documentName"], arg["type"])
            if pair in known:
                return {"data": known[pair]}
            return {"error": f"Unknown type {arg['type']} for {arg['documentName']}. Available: weapon, gear"}

        settings = prep.Settings("http://127.0.0.1:30000", "Prep", "x", None, None, None)

        # Classic single mode keeps bare schema object
        single_out = io.StringIO()
        with (
            mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(ScriptedSession(handler))) as browser,
            contextlib.redirect_stdout(single_out),
        ):
            code = run(prep._command_schema(settings, ["Actor", "npc"]))
        self.assertEqual(code, 0)
        self.assertEqual(browser.call_count, 1)
        self.assertEqual(json.loads(single_out.getvalue()), known[("Actor", "npc")])

        # Classic single mode unknown type raises UserError (exit code 1 via main)
        single_err = io.StringIO()
        with (
            mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(ScriptedSession(handler))),
            contextlib.redirect_stderr(single_err),
        ):
            code = prep.main(["schema", "Item", "typo"])
        self.assertEqual(code, 1)
        self.assertIn("Available: weapon, gear", single_err.getvalue())

        # Batch mode with a single Doc:type pair still returns keyed object
        one_pair_out = io.StringIO()
        with (
            mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(ScriptedSession(handler))) as browser,
            contextlib.redirect_stdout(one_pair_out),
        ):
            code = run(prep._command_schema(settings, ["Actor:npc"]))
        self.assertEqual(code, 0)
        self.assertEqual(browser.call_count, 1)
        self.assertEqual(json.loads(one_pair_out.getvalue()), {"Actor:npc": {"ok": True, "data": known[("Actor", "npc")]}})

        # Batch mode with multiple pairs runs in one session
        batch_out = io.StringIO()
        with (
            mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(ScriptedSession(handler))) as browser,
            contextlib.redirect_stdout(batch_out),
        ):
            code = run(prep._command_schema(settings, ["Actor:npc", "Item:weapon"]))
        self.assertEqual(code, 0)
        self.assertEqual(browser.call_count, 1)
        self.assertEqual(
            json.loads(batch_out.getvalue()),
            {
                "Actor:npc": {"ok": True, "data": known[("Actor", "npc")]},
                "Item:weapon": {"ok": True, "data": known[("Item", "weapon")]},
            },
        )

        # Partial failure in batch mode prints valid schemas + error on the bad key and exits with code 1
        partial_out = io.StringIO()
        with (
            mock.patch.object(prep, "FoundrySession", side_effect=lambda *_a, **_kw: DummyContext(ScriptedSession(handler))) as browser,
            contextlib.redirect_stdout(partial_out),
        ):
            code = run(prep._command_schema(settings, ["Actor:npc", "Item:typo"]))
        self.assertEqual(code, 1)
        self.assertEqual(browser.call_count, 1)
        parsed = json.loads(partial_out.getvalue())
        self.assertEqual(parsed["Actor:npc"], {"ok": True, "data": known[("Actor", "npc")]})
        self.assertFalse(parsed["Item:typo"]["ok"])
        self.assertIn("Available: weapon, gear", parsed["Item:typo"]["error"])

    def test_schema_invalid_args_exit_1_before_browser(self):
        for argv, expected in (
            (["schema", "Actor", "npc", "Item:weapon"], "Do not mix"),
            (["schema", "Actor:"], "Invalid schema target"),
            (["schema", "Unknown", "npc"], "Unknown document"),
            (["schema", "Unknown:npc"], "Unknown document"),
            (["schema", "Actor:npc", "Actor:npc"], "Duplicate schema target"),
            (["schema", "Actor"], "Use 'schema <Document> <type>'"),
        ):
            with self.subTest(argv=argv):
                stderr = io.StringIO()
                with (
                    mock.patch.object(prep, "FoundrySession") as browser,
                    contextlib.redirect_stderr(stderr),
                ):
                    code = prep.main(argv)
                self.assertEqual(code, 1)
                self.assertIn(expected, stderr.getvalue())
                browser.assert_not_called()

    def test_foundry_session_blocks_before_starting_browser_when_limit_reached(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions_path = root / "artifacts" / "sessions.json"
            logic.claim_session_slot(
                sessions_path,
                "https://myworld.forge-vtt.com",
                max_sessions=2,
                window_minutes=30,
            )
            logic.claim_session_slot(
                sessions_path,
                "https://myworld.forge-vtt.com",
                max_sessions=2,
                window_minutes=30,
            )
            settings = prep.Settings(
                "https://myworld.forge-vtt.com",
                "Prep",
                "x",
                None,
                None,
                None,
                max_sessions=2,
                session_window_minutes=30,
            )
            session = prep.FoundrySession("list", settings)
            with (
                mock.patch.object(prep, "project_root", return_value=root),
                mock.patch.object(session, "_start", new_callable=mock.AsyncMock) as start_browser,
                mock.patch.object(session, "_capture", new_callable=mock.AsyncMock) as capture,
            ):
                with self.assertRaises(logic.EnvError) as caught:
                    run(session.__aenter__())
            self.assertIn("Session limit reached", str(caught.exception))
            start_browser.assert_not_called()
            capture.assert_not_called()

            # Through main(), hitting the session limit exits with code 2 (EnvError)
            stderr = io.StringIO()
            with (
                mock.patch.object(prep, "project_root", return_value=root),
                mock.patch.object(prep, "load_settings", return_value=settings),
                mock.patch.object(prep.FoundrySession, "_start", new_callable=mock.AsyncMock) as start_browser,
                contextlib.redirect_stderr(stderr),
            ):
                code = prep.main(["doctor"])
            self.assertEqual(code, 2)
            self.assertIn("Session limit reached", stderr.getvalue())
            start_browser.assert_not_called()

            # Active lock was released when claim_session_slot rejected the session
            probe = logic.active_session_lock(root / "artifacts" / "active.lock")
            probe.acquire()
            probe.release()

    def test_foundry_session_rejects_parallel_session_before_claiming_slot_or_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            holder = logic.active_session_lock(root / "artifacts" / "active.lock")
            holder.acquire()
            try:
                settings = prep.Settings(
                    "https://myworld.forge-vtt.com",
                    "Prep",
                    "x",
                    None,
                    None,
                    None,
                    max_sessions=30,
                    session_window_minutes=30,
                )
                session = prep.FoundrySession("list", settings)
                with (
                    mock.patch.object(prep, "project_root", return_value=root),
                    mock.patch.object(session, "_start", new_callable=mock.AsyncMock) as start_browser,
                    mock.patch.object(session, "_capture", new_callable=mock.AsyncMock) as capture,
                ):
                    with self.assertRaises(logic.EnvError) as caught:
                        run(session.__aenter__())
                self.assertIn("Another prep session is already running", str(caught.exception))
                start_browser.assert_not_called()
                capture.assert_not_called()
                self.assertFalse((root / "artifacts" / "sessions.json").exists())
            finally:
                holder.release()

    def test_load_settings_reads_and_validates_session_limit_env_vars(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            clean_env = {k: v for k, v in os.environ.items() if not k.startswith(("FOUNDRY_", "LLM_"))}
            with (
                mock.patch.object(prep, "project_root", return_value=root),
                mock.patch.dict(os.environ, clean_env, clear=True),
            ):
                settings = prep.load_settings()
            self.assertEqual(settings.max_sessions, 30)
            self.assertEqual(settings.session_window_minutes, 30)

            with (
                mock.patch.object(prep, "project_root", return_value=root),
                mock.patch.dict(
                    os.environ,
                    {**clean_env, "FOUNDRY_MAX_SESSIONS": "0", "FOUNDRY_SESSION_WINDOW_MINUTES": "15"},
                    clear=True,
                ),
            ):
                disabled = prep.load_settings()
            self.assertEqual(disabled.max_sessions, 0)
            self.assertEqual(disabled.session_window_minutes, 15)

            for bad_env in (
                {"FOUNDRY_MAX_SESSIONS": "-1"},
                {"FOUNDRY_MAX_SESSIONS": "many"},
                {"FOUNDRY_SESSION_WINDOW_MINUTES": "0"},
            ):
                with self.subTest(bad_env=bad_env):
                    with (
                        mock.patch.object(prep, "project_root", return_value=root),
                        mock.patch.dict(os.environ, {**clean_env, **bad_env}, clear=True),
                    ):
                        with self.assertRaises(prep.UserError):
                            prep.load_settings()

    def test_doctor_when_foundry_is_down(self):
        if importlib.util.find_spec("playwright") is None:
            self.skipTest("playwright is not installed")
        env = {
            "FOUNDRY_URL": "http://127.0.0.1:39991",
            "FOUNDRY_USER": "Prep",
            "FOUNDRY_PASSWORD": "zle",
            "FOUNDRY_MAX_SESSIONS": "0",
        }
        proc = run_cli("doctor", env=env, timeout=90)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("Foundry does not respond at", proc.stderr)


class SmokeFlowTests(unittest.TestCase):
    def test_smoke_passes_on_a_scripted_world(self):
        world = FoundryStandIn()

        def handler(name, arg, _calls):
            return world.dispatch(name, arg)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = prep.Settings(
                url="http://127.0.0.1:30000",
                user="Prep",
                password="x",
                llm_url=None,
                llm_model=None,
                llm_api_key=None,
            )
            report = run(
                prep.smoke_in_session(
                    ScriptedSession(handler),
                    settings,
                    keep=False,
                    allow_gm=False,
                    png_path=ROOT / "examples" / "assets" / "smoke.png",
                    work_dir=root / "work",
                    settle_seconds=0,
                    poll_timeout=0,
                    poll_interval=0,
                )
            )
        self.assertTrue(report["ok"], json.dumps(report, ensure_ascii=False, indent=2))
        self.assertEqual([row["n"] for row in report["results"]], list(range(1, len(report["results"]) + 1)))
        self.assertTrue(all(row["status"] != "FAIL" for row in report["results"]))
        self.assertEqual(world.docs["Actor"], {})
        self.assertEqual(world.docs["Item"], {})
        self.assertEqual(world.docs["JournalEntry"], {})
        self.assertEqual(world.docs["Scene"], {})
        self.assertFalse(any(folder["name"] == prep.SMOKE_FOLDER for folder in world.folders))
        scene_row = next(row for row in report["results"] if row["title"] == "scene")
        self.assertEqual(scene_row["status"], "PASS")

    def test_smoke_fails_when_create_drops_embedded_ids(self):
        world = FoundryStandIn(drop_embedded_ids=True)
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            settings = prep.Settings(
                url="http://127.0.0.1:30000",
                user="Prep",
                password="x",
                llm_url=None,
                llm_model=None,
                llm_api_key=None,
            )
            report = run(
                prep.smoke_in_session(
                    ScriptedSession(lambda name, arg, _calls: world.dispatch(name, arg)),
                    settings,
                    keep=False,
                    allow_gm=False,
                    png_path=ROOT / "examples" / "assets" / "smoke.png",
                    work_dir=root / "work",
                    settle_seconds=0,
                    poll_timeout=0,
                    poll_interval=0,
                )
            )
        self.assertFalse(report["ok"])
        npc_row = next(row for row in report["results"] if row["n"] == 3)
        self.assertEqual(npc_row["status"], "FAIL")

    def test_smoke_reports_missing_document_instead_of_aborting(self):
        world = FoundryStandIn()
        real_upsert = world.js_upsert

        def upsert(arg):
            if arg["data"].get("name") == "Smoke Tome":
                return {"error": "odmowa", "stepsDone": []}
            return real_upsert(arg)

        world.js_upsert = upsert
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            root = Path(tmp)
            settings = prep.Settings(
                url="http://127.0.0.1:30000",
                user="Prep",
                password="x",
                llm_url=None,
                llm_model=None,
                llm_api_key=None,
            )
            report = run(
                prep.smoke_in_session(
                    ScriptedSession(lambda name, arg, _calls: world.dispatch(name, arg)),
                    settings,
                    keep=False,
                    allow_gm=False,
                    png_path=ROOT / "examples" / "assets" / "smoke.png",
                    work_dir=root / "work",
                    settle_seconds=0,
                    poll_timeout=0,
                    poll_interval=0,
                )
            )
        self.assertFalse(report["ok"])
        self.assertEqual(report["results"][-1]["title"], "aborted")
        self.assertEqual(world.docs["Actor"], {})

    def test_smoke_blocks_before_uploading_assets_or_cleanup_when_other_users_active(self):
        cases = [
            ([{"name": "Ewa", "isGM": False}], True, "Players are logged in: Ewa"),
            ([{"name": "Mistrz", "isGM": True}], False, "Another GM is logged in: Mistrz"),
        ]
        settings = prep.Settings(
            url="http://127.0.0.1:30000",
            user="Prep",
            password="x",
            llm_url=None,
            llm_model=None,
            llm_api_key=None,
        )
        for users, allow_gm, expected_message in cases:
            with self.subTest(users=users, allow_gm=allow_gm), tempfile.TemporaryDirectory() as tmp:
                work_dir = Path(tmp) / "work"

                def handler(name, _arg, _calls, active_users=users):
                    if name == "OTHER_USERS":
                        return list(active_users)
                    raise AssertionError(f"Unexpected call after blocked guard: {name}")

                session = ScriptedSession(handler)
                with self.assertRaises(logic.EnvError) as caught:
                    run(
                        prep.smoke_in_session(
                            session,
                            settings,
                            keep=False,
                            allow_gm=allow_gm,
                            png_path=ROOT / "examples" / "assets" / "smoke.png",
                            work_dir=work_dir,
                            settle_seconds=0,
                            poll_timeout=0,
                            poll_interval=0,
                        )
                    )
                self.assertIn(expected_message, str(caught.exception))
                self.assertEqual(session.calls, [("OTHER_USERS", None)])
                self.assertFalse(work_dir.exists())


class FoundryStandIn:
    """Small fake world for smoke: hooks, keepId, and frame cleanup."""

    def __init__(self, drop_embedded_ids=False):
        self.docs = {"Actor": {}, "Item": {}, "JournalEntry": {}, "Scene": {}}
        self.folders = []
        self.users = []
        self.drop_embedded_ids = drop_embedded_ids

    def dispatch(self, name, arg):
        method = getattr(self, "js_" + name.lower())
        return method(arg)

    def js_list_remote(self, _arg):
        return {"files": []}

    def js_upload_asset(self, arg):
        return {"path": arg["path"]}

    def js_other_users(self, _arg):
        return list(self.users)

    def js_validate(self, arg):
        types = {
            "Actor": ["npc", "agent", "unnatural", "vehicle"],
            "Item": ["weapon", "armor", "gear", "tome", "ritual", "motivation", "bond", "profession"],
            "JournalEntryPage": ["text", "image"],
        }
        document_name = arg["documentName"]
        data = arg["data"]
        errors = []
        known = types.get(document_name)
        if known and data.get("type") and data["type"] not in known:
            errors.append(f"{document_name}: unknown type {data['type']}. Available: {', '.join(known)}")
        value = (((data.get("system") or {}).get("statistics") or {}).get("str") or {}).get("value")
        if isinstance(value, str):
            errors.append("Actor: statistics.str.value must be a number")
        embedded_key = {"Actor": "items", "JournalEntry": "pages", "Scene": "levels"}.get(document_name)
        embedded_name = {"Actor": "Item", "JournalEntry": "JournalEntryPage", "Scene": "Level"}.get(document_name)
        for entry in data.get(embedded_key) or []:
            embedded_types = types.get(embedded_name, [])
            if entry.get("type") and embedded_types and entry["type"] not in embedded_types:
                errors.append(
                    f"{embedded_name} {entry.get('name')}: unknown type {entry['type']}. Available: {', '.join(embedded_types)}"
                )
        doc_id = data.get("_id")
        foreign_document_name = None
        if doc_id:
            for name, coll in self.docs.items():
                if name != document_name and doc_id in coll:
                    foreign_document_name = name
                    errors.append(f"{doc_id} already exists as {name}, but the file says {document_name}")
                    break
        existing = self.docs[document_name].get(doc_id) if doc_id else None
        existing_type = (existing or {}).get("type")
        if existing is not None and data.get("type") and existing_type and existing_type != data["type"]:
            errors.append(f"{doc_id} already exists as {existing_type}, but the file says {data['type']}")
        return {
            "errors": errors,
            "exists": existing is not None,
            "existingType": existing_type,
            "foreignDocumentName": foreign_document_name,
        }

    def js_upsert(self, arg):
        document_name = arg["documentName"]
        data = json.loads(json.dumps(arg["data"]))
        fail_after = arg.get("failAfter")
        embedded_key = {"Actor": "items", "JournalEntry": "pages", "Scene": "levels"}.get(document_name)
        embedded = []
        if embedded_key:
            embedded = data.pop(embedded_key, []) or []
        for name, coll in self.docs.items():
            if name != document_name and data["_id"] in coll:
                return {"error": f"{data['_id']} already exists as {name}, but the file says {document_name}", "stepsDone": []}
        folder = arg.get("folder")
        if folder:
            if not any(item["name"] == folder and item["type"] == document_name for item in self.folders):
                self.folders.append({"name": folder, "type": document_name, "id": logic.new_id()})
        coll = self.docs[document_name]
        if data["_id"] not in coll:
            stored = data
            if embedded_key:
                if self.drop_embedded_ids:
                    embedded = [{**entry, "_id": logic.new_id()} for entry in embedded]
                stored[embedded_key] = embedded
            self._hooks(document_name, stored)
            coll[stored["_id"]] = stored
            return {
                "action": "created",
                "steps": ["create"],
                "id": stored["_id"],
                "uuid": f"{document_name}.{stored['_id']}",
                "type": stored.get("type"),
            }
        doc = coll[data["_id"]]
        if data.get("type") and doc.get("type") != data["type"]:
            return {
                "error": f"{data['_id']} already exists as {doc.get('type')}, but the file says {data['type']}",
                "stepsDone": [],
            }
        for key, value in data.items():
            if key == "_id":
                continue
            doc[key] = value
        steps = ["update"]
        if fail_after == "update":
            return {
                "error": "debug-fail-after update",
                "stepsDone": steps,
                "id": doc["_id"],
                "uuid": f"{document_name}.{doc['_id']}",
                "type": doc.get("type"),
            }
        if embedded_key and embedded:
            have = {item["_id"]: item for item in doc.get(embedded_key, [])}
            created = [entry for entry in embedded if entry["_id"] not in have]
            updated = [entry for entry in embedded if entry["_id"] in have]
            if created:
                for entry in created:
                    self._hook_item(entry)
                    doc.setdefault(embedded_key, []).append(entry)
                steps.append("createEmbedded")
            if updated:
                for entry in updated:
                    target = have[entry["_id"]]
                    target.update(entry)
                steps.append("updateEmbedded")
        return {
            "action": "updated",
            "steps": steps,
            "id": doc["_id"],
            "uuid": f"{document_name}.{doc['_id']}",
            "type": doc.get("type"),
        }

    def js_get(self, arg):
        doc = self.docs[arg["documentName"]].get(arg["id"])
        if not doc:
            return {"error": "Document not found"}
        return {"data": json.loads(json.dumps(doc))}

    def js_agent_state(self, doc_id):
        doc = self.docs["Actor"].get(doc_id) or {}
        items = [
            item
            for item in doc.get("items") or []
            if item.get("name") == "Unarmed Attack"
            or ((item.get("flags") or {}).get("deltagreen") or {}).get("SystemName") == "unarmed-attack"
        ]
        flagged = [
            item
            for item in items
            if ((item.get("flags") or {}).get("deltagreen") or {}).get("SystemName") == "unarmed-attack"
        ]
        return {
            "ready": len(items) == 1 and len(flagged) == 1,
            "count": len(items),
            "ids": [item["_id"] for item in items],
        }

    def js_vehicle_state(self, doc_id):
        doc = self.docs["Actor"].get(doc_id) or {}
        named = [item for item in doc.get("items") or [] if item.get("name") == "Vehicle Frame"]
        frames = [
            item
            for item in named
            if ((item.get("flags") or {}).get("deltagreen") or {}).get("AutoAdded") is True
        ]
        flag = ((doc.get("flags") or {}).get("deltagreen") or {}).get("DefaultVehicleArmorAdded") is True
        return {
            "ready": len(frames) == 1 and flag,
            "count": len(frames),
            "ids": [item["_id"] for item in frames],
            "anyNamed": len(named),
            "actorFlag": flag,
        }

    def js_world_frames(self, _arg):
        return [
            item["_id"]
            for item in self.docs["Item"].values()
            if item.get("name") == "Vehicle Frame" and item.get("type") == "armor"
        ]

    def js_call_unarmed(self, doc_id):
        doc = self.docs["Actor"][doc_id]
        if any(item.get("name") == "Unarmed Attack" for item in doc.get("items") or []):
            return {"ok": True}
        doc.setdefault("items", []).append(
            {
                "_id": logic.new_id(),
                "name": "Unarmed Attack",
                "type": "weapon",
                "flags": {"deltagreen": {"SystemName": "unarmed-attack", "AutoAdded": True}},
            }
        )
        return {"ok": True}

    def js_call_vehicle(self, doc_id):
        doc = self.docs["Actor"][doc_id]
        if any(item.get("name") == "Vehicle Frame" for item in doc.get("items") or []):
            return {"ok": False, "skipped": True}
        self._add_vehicle_frame(doc)
        return {"ok": True}

    def js_delete_frames(self, keep_ids):
        keep = set(keep_ids or [])
        removed = []
        for doc_id, item in list(self.docs["Item"].items()):
            if item.get("name") == "Vehicle Frame" and item.get("type") == "armor" and doc_id not in keep:
                removed.append(doc_id)
                del self.docs["Item"][doc_id]
        return removed

    def js_delete_created(self, arg):
        deleted = []
        for entry in arg["documents"]:
            coll = self.docs[entry["documentName"]]
            if entry["id"] in coll:
                del coll[entry["id"]]
                deleted.append(entry["id"])
        removed_folders = []
        folder_name = arg.get("folderName")
        if folder_name:
            kept = []
            for folder in self.folders:
                if folder["name"] != folder_name:
                    kept.append(folder)
                    continue
                contents = [
                    doc
                    for doc in self.docs[folder["type"]].values()
                    if doc.get("folder") == folder["id"] or doc.get("folderName") == folder_name
                ]
                if contents:
                    kept.append(folder)
                else:
                    removed_folders.append(folder["id"])
            self.folders = kept
        return {"deleted": deleted, "removedFolders": removed_folders}

    def _hooks(self, document_name, stored):
        if document_name == "Actor" and stored.get("type") == "agent":
            stored["prototypeToken"] = {"actorLink": True, "disposition": 1}
            stored.setdefault("items", []).append(
                {
                    "_id": logic.new_id(),
                    "name": "Unarmed Attack",
                    "type": "weapon",
                    "flags": {"deltagreen": {"SystemName": "unarmed-attack"}},
                }
            )
        if document_name == "Actor" and stored.get("type") == "vehicle":
            self._add_vehicle_frame(stored)
        if document_name == "Scene" and stored.get("levels"):
            stored.setdefault("initialLevel", stored["levels"][0]["_id"])
            stored.setdefault("thumb", stored["levels"][0]["background"]["src"])
        if document_name == "Item" and stored.get("type") == "tome" and "img" not in stored:
            stored["img"] = "systems/deltagreen/assets/icons/book-cover.svg"
        if document_name == "Actor":
            for item in stored.get("items") or []:
                if item.get("name") != "Unarmed Attack":
                    self._hook_item(item)

    def _hook_item(self, item):
        if item.get("type") == "weapon" and "img" not in item:
            item["img"] = "systems/deltagreen/assets/icons/swap-bag-black-bg.svg"

    def _add_vehicle_frame(self, stored):
        stored.setdefault("items", []).append(
            {
                "_id": logic.new_id(),
                "name": "Vehicle Frame",
                "type": "armor",
                "flags": {"deltagreen": {"AutoAdded": True}},
            }
        )
        stored.setdefault("flags", {}).setdefault("deltagreen", {})["DefaultVehicleArmorAdded"] = True
        world_id = logic.new_id()
        self.docs["Item"][world_id] = {"_id": world_id, "name": "Vehicle Frame", "type": "armor"}


if __name__ == "__main__":
    unittest.main()
