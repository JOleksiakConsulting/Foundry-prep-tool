import copy
import hashlib
import json
import os
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import logic


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def npc(**overrides):
    data = {
        "documentName": "Actor",
        "folder": "Przykłady",
        "data": {
            "_id": "NpcExample000001",
            "name": "Przykładowa postać",
            "type": "npc",
            "items": [
                {
                    "_id": "NpcWeapon0000001",
                    "name": "Przykładowa broń",
                    "type": "weapon",
                }
            ],
        },
    }
    data.update(overrides)
    return data


class LocalCheckTests(unittest.TestCase):
    def test_valid_document_is_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(npc(), assets_dir=Path(tmp), file_label="npc.json")
        self.assertTrue(result["ok"])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["missingIds"], [])

    def test_missing_ids_are_not_an_error(self):
        doc = npc()
        del doc["data"]["_id"]
        del doc["data"]["items"][0]["_id"]
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertTrue(result["ok"])
        self.assertEqual(result["missingIds"], ["data", "data.items[0]"])

    def test_bad_id_format_is_an_error(self):
        doc = npc()
        doc["data"]["_id"] = "za-krótki"
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertFalse(result["ok"])
        self.assertTrue(any("data" in err and "_id" in err for err in result["errors"]))

    def test_duplicate_id_is_an_error(self):
        doc = npc()
        doc["data"]["items"][0]["_id"] = doc["data"]["_id"]
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertFalse(result["ok"])
        self.assertTrue(any("Duplicate" in err for err in result["errors"]))

    def test_unarmed_attack_is_an_error(self):
        doc = npc()
        doc["data"]["items"].append({"_id": "UnarmedAttack0001", "name": "Unarmed Attack", "type": "weapon"})
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertFalse(result["ok"])
        self.assertTrue(any("Unarmed Attack" in err for err in result["errors"]))

    def test_vehicle_frame_is_an_error(self):
        doc = npc()
        doc["data"]["type"] = "vehicle"
        doc["data"]["items"] = [{"_id": "VehicleFrame00001", "name": "Vehicle Frame", "type": "armor"}]
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="veh.json")
        self.assertFalse(result["ok"])
        self.assertTrue(any("Vehicle Frame" in err for err in result["errors"]))

    def test_system_flag_is_an_error(self):
        doc = npc()
        doc["data"]["items"][0]["flags"] = {"deltagreen": {"SystemName": "unarmed-attack"}}
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertFalse(result["ok"])
        self.assertTrue(any("system item" in err.lower() for err in result["errors"]))

    def test_missing_asset_is_an_error(self):
        doc = npc()
        doc["data"]["img"] = "prep/brak.png"
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertFalse(result["ok"])
        self.assertTrue(any("prep/brak.png" in err for err in result["errors"]))

    def test_present_asset_is_ok(self):
        doc = npc()
        doc["data"]["img"] = "prep/portret.png"
        with tempfile.TemporaryDirectory() as tmp:
            asset = Path(tmp) / "portret.png"
            asset.write_bytes(b"png")
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertTrue(result["ok"], result["errors"])

    def test_path_traversal_is_an_error(self):
        doc = npc()
        doc["data"]["img"] = "prep/../sekret.txt"
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertFalse(result["ok"])

    def test_check_does_not_change_file_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "npc.json"
            doc = npc()
            del doc["data"]["_id"]
            path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            before = sha(path)
            result = logic.local_check(path, assets_dir=Path(tmp) / "assets")
            self.assertTrue(result["ok"])
            self.assertEqual(result["missingIds"], ["data"])
            self.assertEqual(sha(path), before)

    def test_invalid_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{", encoding="utf-8")
            result = logic.local_check(path, assets_dir=Path(tmp))
        self.assertFalse(result["ok"])
        self.assertTrue(result["errors"])

    def test_empty_name_is_an_error(self):
        doc = npc()
        doc["data"]["name"] = "  "
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertFalse(result["ok"])

    def test_document_name_must_be_allowed(self):
        doc = npc()
        doc["documentName"] = "Playlist"
        with tempfile.TemporaryDirectory() as tmp:
            result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
        self.assertFalse(result["ok"])
        self.assertTrue(any("Actor" in err for err in result["errors"]))

    def test_examples_pass_local_check(self):
        root = Path(__file__).resolve().parents[1]
        assets = root / "content" / "assets"
        for name in ("npc.json", "tome.json", "handout.json"):
            result = logic.local_check(root / "examples" / name, assets_dir=assets)
            self.assertTrue(result["ok"], (name, result["errors"]))
            self.assertEqual(result["missingIds"], [])

    def test_scene_example_passes_local_check(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "example-scene.png").write_bytes(png_bytes(2048, 1536))
            result = logic.local_check(root / "examples" / "scene.json", assets_dir=Path(tmp))
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["missingIds"], [])

    def test_utf8_bom_json_with_polish_name_passes_local_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agent-lukasz.json"
            doc = {"documentName": "Actor", "data": {"name": "Agent Łukasz", "type": "agent"}}
            raw = b"\xef\xbb\xbf" + json.dumps(doc, ensure_ascii=False).encode("utf-8")
            path.write_bytes(raw)
            result = logic.local_check(path, assets_dir=Path(tmp) / "assets")
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["document"]["data"]["name"], "Agent Łukasz")

    def test_backslash_in_image_paths_is_rejected_but_allowed_in_html_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            (assets / "handouty").mkdir(parents=True)
            (assets / "handouty" / "list.png").write_bytes(b"png")
            for bad_img in ("prep\\handouty\\list.png", "prep/handouty\\list.png", "assets\\list.png"):
                doc = npc()
                doc["data"]["img"] = bad_img
                result = logic.local_check_document(doc, assets_dir=assets, file_label="npc.json")
                self.assertFalse(result["ok"], bad_img)
                self.assertTrue(any("backslash" in err.lower() for err in result["errors"]), result["errors"])

            clean = npc()
            clean["data"]["img"] = "prep/handouty/list.png"
            clean["data"]["system"] = {"notes": "<p>Ścieżka w raporcie: C:\\Users\\Łukasz\\raport.txt</p>"}
            ok_result = logic.local_check_document(clean, assets_dir=assets, file_label="npc.json")
            self.assertTrue(ok_result["ok"], ok_result["errors"])

    def test_case_mismatch_in_filename_or_subdirectory_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            (assets / "handouty").mkdir(parents=True)
            (assets / "handouty" / "mapa.jpg").write_bytes(b"jpg")
            (assets / "łukasz.png").write_bytes(b"png")
            cases = [
                ("prep/handouty/Mapa.JPG", "prep/handouty/mapa.jpg"),
                ("prep/Handouty/mapa.jpg", "prep/handouty/mapa.jpg"),
                ("prep/Łukasz.png", "prep/łukasz.png"),
                ("Prep/łukasz.png", "prep/"),
            ]
            for given, expected_hint in cases:
                doc = npc()
                doc["data"]["img"] = given
                result = logic.local_check_document(doc, assets_dir=assets, file_label="npc.json")
                self.assertFalse(result["ok"], given)
                self.assertTrue(any(expected_hint in err for err in result["errors"]), (given, result["errors"]))

    def test_nfd_on_disk_matches_nfc_in_json_while_nfd_in_json_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            nfd_dir = assets / unicodedata.normalize("NFD", "załączniki")
            nfd_dir.mkdir(parents=True)
            nfd_file = nfd_dir / unicodedata.normalize("NFD", "ściana-łukasza.png")
            nfd_file.write_bytes(b"obraz")

            nfc_ref = unicodedata.normalize("NFC", "prep/załączniki/ściana-łukasza.png")
            doc = npc()
            doc["data"]["img"] = nfc_ref
            ok_result = logic.local_check_document(doc, assets_dir=assets, file_label="npc.json")
            self.assertTrue(ok_result["ok"], ok_result["errors"])

            listed = logic.asset_files(assets)
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["target"], unicodedata.normalize("NFC", "prep/załączniki"))
            self.assertEqual(listed[0]["name"], unicodedata.normalize("NFC", "ściana-łukasza.png"))
            self.assertEqual(listed[0]["path"], nfc_ref)
            self.assertEqual(listed[0]["file"].read_bytes(), b"obraz")

            doc_nfd = npc()
            doc_nfd["data"]["img"] = unicodedata.normalize("NFD", "prep/załączniki/ściana-łukasza.png")
            bad_result = logic.local_check_document(doc_nfd, assets_dir=assets, file_label="npc.json")
            self.assertFalse(bad_result["ok"])
            self.assertTrue(any("NFC" in err for err in bad_result["errors"]), bad_result["errors"])

    def test_drive_colon_and_double_slash_in_prep_ref_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            assets.mkdir()
            (assets / "foo.png").write_bytes(b"png")
            for bad in ("prep/C:foo.png", "prep//foo.png", "prep/a//foo.png"):
                doc = npc()
                doc["data"]["img"] = bad
                result = logic.local_check_document(doc, assets_dir=assets, file_label="npc.json")
                self.assertFalse(result["ok"], bad)

    def test_windows_incompatible_asset_names_are_rejected_before_disk_lookup(self):
        names = [
            "CON.png", "aux.jpg", "NUL", "PRN.tar.png", "COM1.png", "lpt9.jpg",
            "CONIN$", "conout$", "conin$.png", "CONOUT$.jpg",
            "COM¹.png", "LPT².jpg", "CON .png", "map.png.", "map.png ",
            *[f"map{char}.png" for char in '<>:"|?*\x00\x1f'],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for name in names:
                for ref in (f"prep/{name}", f"prep/{name}/map.png"):
                    with self.subTest(ref=ref):
                        doc = npc()
                        doc["data"]["img"] = ref
                        result = logic.local_check_document(doc, assets_dir=Path(tmp), file_label="npc.json")
                        self.assertFalse(result["ok"])
                        self.assertTrue(any("not compatible with Windows" in err for err in result["errors"]), result["errors"])

    def test_portable_asset_names_allow_polish_letters_spaces_and_device_prefixes(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            folder = assets / "Załączniki Łukasza"
            folder.mkdir()
            for name in ("Żółta mapa.png", "CONifer.png", "COM10.png", "LPT0.jpg"):
                with self.subTest(name=name):
                    (folder / name).write_bytes(b"image")
                    doc = npc()
                    doc["data"]["img"] = f"prep/{folder.name}/{name}"
                    result = logic.local_check_document(doc, assets_dir=assets, file_label="npc.json")
                    self.assertTrue(result["ok"], result["errors"])

    def test_asset_name_length_limit_uses_utf16_code_units(self):
        for name in ("a" * 255, "ż" * 255, "😀" * 127 + "a"):
            with self.subTest(name=name):
                self.assertTrue(logic.is_windows_compatible_name(name))
        for name in ("a" * 256, "ż" * 256, "😀" * 128):
            with self.subTest(name=name):
                self.assertFalse(logic.is_windows_compatible_name(name))
                with tempfile.TemporaryDirectory() as tmp:
                    _path, error = logic.check_prep_ref(Path(tmp), f"prep/{name}")
                    self.assertIn("not compatible with Windows", error)


def png_bytes(width: int, height: int) -> bytes:
    ihdr = width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR" + ihdr + b"\x00" * 4


def jpeg_bytes(width: int, height: int) -> bytes:
    app0 = b"\xff\xe0" + (16).to_bytes(2, "big") + b"JFIF\x00" + b"\x00" * 9
    sof = b"\xff\xc2" + (11).to_bytes(2, "big") + b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x01\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def webp_bytes(chunk: bytes, payload: bytes) -> bytes:
    body = b"WEBP" + chunk + len(payload).to_bytes(4, "little") + payload
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def scene(**overrides):
    data = {
        "_id": "SceneTest0000001",
        "name": "Przykładowa scena",
        "levels": [{"_id": logic.DEFAULT_LEVEL_ID, "name": "Tło", "background": {"src": "prep/scena.png"}}],
    }
    data.update(overrides)
    return {"documentName": "Scene", "folder": "Przykłady", "data": data}


class SceneTests(unittest.TestCase):
    def check(self, doc, image=None):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "scena.png").write_bytes(image or png_bytes(2048, 1536))
            return logic.local_check_document(doc, assets_dir=Path(tmp), file_label="scene.json")

    def test_image_size_reads_png_jpeg_webp_and_gif(self):
        cases = {
            "a.png": png_bytes(2048, 1536),
            "a.jpg": jpeg_bytes(1712, 1760),
            "x.webp": webp_bytes(b"VP8X", b"\x00" * 4 + (2047).to_bytes(3, "little") + (1023).to_bytes(3, "little")),
            "l.webp": webp_bytes(b"VP8L", b"\x2f" + (799 | (599 << 14)).to_bytes(4, "little") + b"\x00"),
            "v.webp": webp_bytes(b"VP8 ", b"\x00" * 3 + b"\x9d\x01\x2a" + (640).to_bytes(2, "little") + (480).to_bytes(2, "little")),
            "a.gif": b"GIF89a" + (320).to_bytes(2, "little") + (200).to_bytes(2, "little") + b"\x00" * 3,
            "a.txt": b"to nie obraz",
        }
        expected = {
            "a.png": (2048, 1536),
            "a.jpg": (1712, 1760),
            "x.webp": (2048, 1024),
            "l.webp": (800, 600),
            "v.webp": (640, 480),
            "a.gif": (320, 200),
            "a.txt": None,
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, payload in cases.items():
                path = Path(tmp) / name
                path.write_bytes(payload)
                self.assertEqual(logic.image_size(path), expected[name], name)

    def test_image_size_rejects_truncated_and_non_positive(self):
        png = png_bytes(1, 1)
        cases = {
            "short.png": png[:23],
            "zero.png": png_bytes(0, 1),
            "flat.png": png_bytes(4, 0),
            "no-ihdr.png": b"\x89PNG\r\n\x1a\n" + b"\x00" * 16,
            "short.gif": b"GIF89a",
            "zero.gif": b"GIF87a" + (0).to_bytes(2, "little") + (5).to_bytes(2, "little"),
            "zero.jpg": jpeg_bytes(0, 48),
            "zero.webp": webp_bytes(
                b"VP8 ",
                b"\x00" * 3 + b"\x9d\x01\x2a" + (0).to_bytes(2, "little") + (10).to_bytes(2, "little"),
            ),
        }
        with tempfile.TemporaryDirectory() as tmp:
            boundary = Path(tmp) / "edge.png"
            boundary.write_bytes(png[:24])
            self.assertEqual(logic.image_size(boundary), (1, 1))
            for name, payload in cases.items():
                path = Path(tmp) / name
                path.write_bytes(payload)
                self.assertIsNone(logic.image_size(path), name)

    def test_broken_image_is_an_error_even_with_explicit_size(self):
        truncated = png_bytes(8, 8)[:23]
        for image, needle in (
            (truncated, "truncated"),
            (png_bytes(0, 0), "0 x 0"),
            (b"GIF89a", "truncated"),
            (jpeg_bytes(12, 0), "12 x 0"),
        ):
            without_size = self.check(scene(), image=image)
            self.assertFalse(without_size["ok"], image)
            self.assertTrue(any(needle in err for err in without_size["errors"]), without_size["errors"])
            with_size = self.check(scene(width=100, height=100), image=image)
            self.assertFalse(with_size["ok"], image)
            self.assertTrue(any(needle in err for err in with_size["errors"]), with_size["errors"])
            self.assertFalse(any("Write data.width" in err for err in with_size["errors"]))

    def test_valid_scene_is_ok(self):
        result = self.check(scene())
        self.assertTrue(result["ok"], result["errors"])

    def test_scaled_size_with_same_ratio_is_ok(self):
        result = self.check(scene(width=4096, height=3072))
        self.assertTrue(result["ok"], result["errors"])

    def test_size_with_other_ratio_is_an_error(self):
        result = self.check(scene(width=4000, height=3000 + 200))
        self.assertFalse(result["ok"])
        self.assertTrue(any("aspect ratio" in err for err in result["errors"]))

    def test_only_one_dimension_is_an_error(self):
        result = self.check(scene(width=2048))
        self.assertFalse(result["ok"])
        self.assertTrue(any("both" in err for err in result["errors"]))

    def test_manual_parts_are_rejected_even_when_empty(self):
        for key in logic.SCENE_MANUAL_KEYS:
            result = self.check(scene(**{key: []}))
            self.assertFalse(result["ok"], key)
            self.assertTrue(any(f"data.{key}" in err for err in result["errors"]), key)

    def test_old_background_field_is_rejected(self):
        doc = scene(background={"src": "prep/scena.png"})
        result = self.check(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("levels[0].background.src" in err for err in result["errors"]))

    def test_thumb_is_rejected(self):
        result = self.check(scene(thumb="prep/scena.png"))
        self.assertFalse(result["ok"])

    def test_scene_needs_exactly_one_level_with_background(self):
        for levels in (None, [], [{"name": "A"}], [{"background": {"src": "prep/scena.png"}}] * 2):
            doc = scene()
            if levels is None:
                del doc["data"]["levels"]
            else:
                doc["data"]["levels"] = levels
            result = self.check(doc)
            self.assertFalse(result["ok"], levels)

    def test_background_must_be_a_prep_path(self):
        doc = scene()
        doc["data"]["levels"][0]["background"]["src"] = "assets/scena.webp"
        result = self.check(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("prep/" in err for err in result["errors"]))

    def test_unreadable_image_needs_explicit_size(self):
        result = self.check(scene(), image=b"nie obraz")
        self.assertFalse(result["ok"])
        self.assertTrue(any("size" in err for err in result["errors"]))
        result = self.check(scene(width=100, height=100), image=b"nie obraz")
        self.assertTrue(result["ok"], result["errors"])

    def test_fill_size_puts_image_size_before_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "scena.png").write_bytes(png_bytes(1712, 1760))
            doc = scene()
            updated, filled = logic.fill_scene_size(doc, Path(tmp))
            self.assertEqual(filled, ["data.width", "data.height"])
            self.assertEqual((updated["data"]["width"], updated["data"]["height"]), (1712, 1760))
            self.assertEqual(list(updated["data"].keys()), ["_id", "name", "width", "height", "levels"])
            self.assertNotIn("width", doc["data"])
            given = scene(width=3424, height=3520)
            self.assertEqual(logic.fill_scene_size(given, Path(tmp)), (given, []))
            self.assertEqual(logic.fill_scene_size(npc(), Path(tmp)), (npc(), []))
            (Path(tmp) / "scena.png").write_bytes(png_bytes(0, 0))
            broken = scene()
            self.assertEqual(logic.fill_scene_size(broken, Path(tmp)), (broken, []))

    def test_first_level_gets_the_default_level_id(self):
        doc = scene()
        del doc["data"]["_id"]
        del doc["data"]["levels"][0]["_id"]
        updated, missing = logic.assign_missing_ids(doc)
        self.assertEqual(missing, ["data", "data.levels[0]"])
        self.assertEqual(updated["data"]["levels"][0]["_id"], logic.DEFAULT_LEVEL_ID)


class IdAssignmentTests(unittest.TestCase):
    def test_assigns_missing_ids_and_preserves_key_order_and_unicode(self):
        doc = {
            "documentName": "Actor",
            "folder": "Notatki",
            "data": {
                "name": "Żółć",
                "type": "npc",
                "system": {"notes": "<p>zażółć</p>"},
                "items": [{"name": "Lina", "type": "gear"}],
            },
        }
        updated, missing = logic.assign_missing_ids(doc)
        self.assertEqual(missing, ["data", "data.items[0]"])
        self.assertTrue(logic.is_valid_id(updated["data"]["_id"]))
        self.assertTrue(logic.is_valid_id(updated["data"]["items"][0]["_id"]))
        self.assertEqual(list(updated["data"].keys())[0], "_id")
        self.assertEqual(list(updated.keys()), ["documentName", "folder", "data"])
        self.assertEqual(updated["data"]["name"], "Żółć")
        self.assertNotIn("_id", doc["data"])

    def test_atomic_write_replaces_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.json"
            logic.write_json_atomic(path, {"name": "Żółć", "n": 1})
            raw = path.read_bytes()
            self.assertNotIn(b"\r\n", raw)
            text = path.read_text(encoding="utf-8")
            self.assertIn("Żółć", text)
            self.assertNotIn("\\u", text)
            self.assertEqual(json.loads(text), {"name": "Żółć", "n": 1})
            self.assertTrue(text.endswith("\n"))
            self.assertEqual(text, '{\n  "name": "Żółć",\n  "n": 1\n}\n')

    def test_atomic_write_retries_transient_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lukasz.json"
            real_replace = os.replace
            attempts = {"n": 0}

            def flaky_replace(src, dst):
                attempts["n"] += 1
                if attempts["n"] < 3:
                    raise PermissionError("zablokowane przez indeksowanie")
                return real_replace(src, dst)

            with mock.patch("logic.os.replace", side_effect=flaky_replace):
                logic.write_json_atomic(path, {"name": "Agent Łukasz"}, retries=4, retry_delay=0)
            self.assertEqual(attempts["n"], 3)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"name": "Agent Łukasz"})

    def test_atomic_write_backs_off_and_cleans_temp_file_when_lock_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lukasz.json"
            sleeps: list[float] = []
            with (
                mock.patch("logic.os.replace", side_effect=PermissionError("zablokowane")),
                mock.patch("logic.time.sleep", side_effect=sleeps.append),
            ):
                with self.assertRaises(PermissionError):
                    logic.write_json_atomic(path, {"name": "Agent Łukasz"})
            self.assertEqual(sleeps, [0.05, 0.1, 0.2, 0.4, 0.8])
            self.assertAlmostEqual(sum(sleeps), 1.55)
            self.assertEqual(list(Path(tmp).iterdir()), [])


class AssetPathTests(unittest.TestCase):
    def test_missing_assets_are_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(logic.asset_path_errors(Path(tmp) / "missing"), [])

    def test_nested_polish_names_hidden_files_and_windows_metadata_are_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            nested = assets / "Załączniki Łukasza" / ".hidden"
            nested.mkdir(parents=True)
            for name in ("Żółta mapa.png", "Thumbs.db", "desktop.ini", ".DS_Store"):
                (nested / name).write_bytes(b"data")
            self.assertEqual(logic.asset_path_errors(assets), [])

    def test_invalid_unreferenced_files_and_empty_directories_block_upload(self):
        for relative, directory in (("CON.png", False), (".hidden/Icon\r", False), ("map?", True)):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as tmp:
                assets = Path(tmp)
                path = assets / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    if directory:
                        path.mkdir()
                    else:
                        path.write_bytes(b"data")
                except OSError as exc:
                    self.skipTest(f"Filesystem cannot create fixture: {exc}")
                if path.name not in os.listdir(path.parent):
                    self.skipTest("Filesystem did not preserve the fixture name")
                errors = logic.asset_path_errors(assets)
                self.assertTrue(any("not compatible with Windows" in error for error in errors), errors)
                self.assertTrue(any(repr(relative) in error for error in errors), errors)
                with self.assertRaises(logic.EnvError):
                    logic.asset_files(assets)
                self.assertTrue(path.exists())

    def test_real_case_and_unicode_collisions_when_filesystem_supports_them(self):
        cases = (("map.png", "Map.png", False), ("Map", "map", True), ("é.png", "e\u0301.png", False))
        for first, second, directory in cases:
            with self.subTest(first=first, second=second), tempfile.TemporaryDirectory() as tmp:
                assets = Path(tmp)
                try:
                    if directory:
                        (assets / first).mkdir()
                        (assets / second).mkdir(exist_ok=True)
                        (assets / first / "a.png").write_bytes(b"a")
                        (assets / second / "b.png").write_bytes(b"b")
                    else:
                        (assets / first).write_bytes(b"a")
                        (assets / second).write_bytes(b"b")
                except OSError as exc:
                    self.skipTest(f"Filesystem cannot create fixture: {exc}")
                if not {first, second} <= set(os.listdir(assets)):
                    self.skipTest("Filesystem merged or normalized the fixture names")
                errors = logic.asset_path_errors(assets)
                self.assertTrue(any("collide" in error for error in errors), errors)
                with self.assertRaises(logic.EnvError):
                    logic.asset_files(assets)

    def test_collision_rules_on_a_simulated_case_sensitive_tree(self):
        # Exercise the rules even on filesystems that cannot retain these pairs.
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            paths = [assets / name for name in ("Map", "Map/a.png", "map", "map/b.png", "é.png", "e\u0301.png")]
            with mock.patch.object(Path, "rglob", return_value=paths):
                errors = logic.asset_path_errors(assets)
                self.assertEqual(len(errors), 2, errors)
                self.assertTrue(all("collide" in error for error in errors))
                self.assertTrue(any("'Map'" in error and "'map'" in error for error in errors))
                with self.assertRaises(logic.EnvError):
                    logic.asset_files(assets)


class AssetUploadTests(unittest.TestCase):
    def test_skips_windows_metadata_files_in_all_directories_case_insensitively(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            nested = assets / "handouts"
            nested.mkdir()
            for directory in (assets, nested):
                for name in ("Thumbs.db", "DESKTOP.INI", "thumbs.db.png"):
                    (directory / name).write_bytes(b"data")
            files = logic.asset_files(assets)
            self.assertEqual(
                [item["path"] for item in files],
                ["prep/handouts/thumbs.db.png", "prep/thumbs.db.png"],
            )
            self.assertTrue((assets / "Thumbs.db").is_file())
            self.assertTrue((nested / "DESKTOP.INI").is_file())

    def test_lists_files_and_skips_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            src = assets / "handouty" / "list.png"
            src.parent.mkdir(parents=True)
            src.write_bytes(b"obraz")
            (assets / ".hidden").write_bytes(b"nie")
            (assets / "folder").mkdir()
            (assets / "folder" / ".keep").write_bytes(b"nie")
            files = logic.asset_files(assets)
        self.assertEqual([item["path"] for item in files], ["prep/handouty/list.png"])
        self.assertEqual(files[0]["target"], "prep/handouty")
        self.assertEqual(files[0]["name"], "list.png")
        self.assertEqual(files[0]["size"], len(b"obraz"))

    def test_file_in_assets_root_targets_prep(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            assets.mkdir()
            (assets / "a.png").write_bytes(b"x")
            files = logic.asset_files(assets)
        self.assertEqual(files[0]["target"], "prep")
        self.assertEqual(files[0]["path"], "prep/a.png")

    def test_missing_assets_dir_lists_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(logic.asset_files(Path(tmp) / "brak"), [])

    def test_pending_skips_only_when_remote_copy_matches_the_index(self):
        item = {"path": "prep/a.png", "size": 5, "mtime": 10, "target": "prep", "name": "a.png"}
        remote = {"prep/a.png"}
        index = {"prep/a.png": {"size": 5, "mtime": 10}}
        self.assertEqual(logic.pending_uploads([item], remote, index), [])
        self.assertEqual(logic.pending_uploads([item], set(), index), [item])
        self.assertEqual(logic.pending_uploads([item], remote, {}), [item])
        changed = {**item, "mtime": 11}
        self.assertEqual(logic.pending_uploads([changed], remote, index), [changed])

    def test_normalize_remote_paths_keeps_the_prep_suffix(self):
        self.assertEqual(
            logic.normalize_remote_paths(
                [
                    "https://host/prep/a.png?x=1",
                    "/prep/b.png",
                    "https://assets.forge-vtt.com/99/prep/c.png",
                    "prep/d.png",
                    "prep\\handouty\\list.png",
                    "https://host/worlds/w/prep%5Cportrety%5C%C5%82ukasz.png",
                    "https://host/prep/s%CC%81ciana.png",
                ]
            ),
            {
                "prep/a.png",
                "prep/b.png",
                "prep/c.png",
                "prep/d.png",
                "prep/handouty/list.png",
                "prep/portrety/łukasz.png",
                "prep/ściana.png",
            },
        )

    def test_game_url_accepts_a_path_or_an_absolute_redirect(self):
        self.assertEqual(logic.game_url("https://h.example", "/game"), "https://h.example/game")
        self.assertEqual(logic.game_url("https://h.example/", None), "https://h.example/game")
        self.assertEqual(logic.game_url("https://h.example", "game"), "https://h.example/game")
        self.assertEqual(
            logic.game_url("https://h.example", "https://cdn.example/game"),
            "https://cdn.example/game",
        )
        self.assertEqual(
            logic.game_url("https://example.com/foundry", "/foundry/game"),
            "https://example.com/foundry/game",
        )
        self.assertEqual(
            logic.game_url("https://example.com/foundry/", "/foundry/game"),
            "https://example.com/foundry/game",
        )
        self.assertEqual(
            logic.game_url("https://example.com/foundry", "/game"),
            "https://example.com/game",
        )
        self.assertEqual(
            logic.game_url("https://example.com/foundry", "game"),
            "https://example.com/foundry/game",
        )
        self.assertEqual(
            logic.game_url("https://example.com/foundry", None),
            "https://example.com/foundry/game",
        )
        self.assertEqual(
            logic.game_url("https://example.com/foundry/", "sub/game"),
            "https://example.com/foundry/sub/game",
        )

    def test_validation_errors_checks_type_mismatch_and_foreign_collection(self):
        data = {"_id": "A" * 16, "name": "Anna", "type": "npc"}
        self.assertEqual(
            logic.validation_errors("Actor", data, {"errors": [], "exists": True, "existingType": "npc"}),
            [],
        )
        mismatch = logic.validation_errors("Actor", data, {"errors": [], "exists": True, "existingType": "agent"})
        self.assertEqual(mismatch, [f"{'A' * 16} already exists as agent, but the file says npc"])
        deduped = logic.validation_errors(
            "Actor",
            data,
            {"errors": [f"{'A' * 16} already exists as agent, but the file says npc"], "exists": True, "existingType": "agent"},
        )
        self.assertEqual(len(deduped), 1)
        foreign = logic.validation_errors(
            "Actor",
            data,
            {"errors": [], "exists": False, "existingType": None, "foreignDocumentName": "Item"},
        )
        self.assertEqual(foreign, [f"{'A' * 16} already exists as Item, but the file says Actor"])


class CompareTests(unittest.TestCase):
    def test_ignores_keys_absent_from_the_file(self):
        expected = {"documentName": "Actor", "data": {"_id": "A" * 16, "name": "A", "type": "npc"}}
        actual = {"_id": "A" * 16, "name": "A", "type": "npc", "system": {"health": {"max": 10}}}
        mismatches, warnings = logic.compare_document(expected, actual)
        self.assertEqual(mismatches, [])
        self.assertEqual(warnings, [])

    def test_reports_changed_and_missing_keys(self):
        expected = {"documentName": "Actor", "data": {"name": "A", "system": {"sytem": 1}}}
        actual = {"name": "B", "system": {}}
        mismatches, _warnings = logic.compare_document(expected, actual)
        paths = {item["path"] for item in mismatches}
        self.assertIn("data.name", paths)
        self.assertIn("data.system.sytem", paths)

    def test_compares_embedded_by_id_and_ignores_extras(self):
        expected = {
            "documentName": "Actor",
            "data": {
                "items": [
                    {"_id": "B" * 16, "name": "Broń"},
                ]
            },
        }
        actual = {
            "items": [
                {"_id": "C" * 16, "name": "Unarmed Attack"},
                {"_id": "B" * 16, "name": "Broń", "img": "ikona.svg"},
            ]
        }
        mismatches, _warnings = logic.compare_document(expected, actual)
        self.assertEqual(mismatches, [])

    def test_html_whitespace_matches_but_sanitized_html_is_a_warning(self):
        expected = {"documentName": "Actor", "data": {"system": {"notes": "<p>Ala</p>"}}}
        same, warnings = logic.compare_document(
            expected, {"system": {"notes": "<p>Ala</p>\n"}}
        )
        self.assertEqual(same, [])
        self.assertEqual(warnings, [])
        mismatches, warnings = logic.compare_document(
            expected, {"system": {"notes": "<p class=\"x\">Ala</p>"}}
        )
        self.assertEqual(mismatches, [])
        self.assertEqual(warnings, ["htmlNormalized: data.system.notes"])

    def test_journal_html_path(self):
        expected = {
            "documentName": "JournalEntry",
            "data": {"pages": [{"_id": "D" * 16, "text": {"content": "<p>A</p>"}}]},
        }
        mismatches, warnings = logic.compare_document(
            expected,
            {"pages": [{"_id": "D" * 16, "text": {"content": "<p>B</p>"}}]},
        )
        self.assertEqual(mismatches, [])
        self.assertEqual(warnings, ["htmlNormalized: data.pages[0].text.content"])


class GuardTests(unittest.TestCase):
    def test_players_always_block(self):
        with self.assertRaises(logic.EnvError) as caught:
            logic.guard_from_users([{"name": "Ewa", "isGM": False}], allow_gm=True)
        self.assertIn("Players are logged in: Ewa", str(caught.exception))
        self.assertIn("prep does not run during a game session.", str(caught.exception))

    def test_other_gm_blocks_without_flag(self):
        with self.assertRaises(logic.EnvError) as caught:
            logic.guard_from_users([{"name": "Mistrz", "isGM": True}], allow_gm=False)
        self.assertIn("Another GM is logged in: Mistrz", str(caught.exception))
        self.assertIn("A second GM may be editing the world at the same time.", str(caught.exception))

    def test_allow_gm_returns_warning(self):
        warnings = logic.guard_from_users(
            [{"name": "Mistrz", "isGM": True}, {"name": "Asystent", "isGM": True}],
            allow_gm=True,
        )
        self.assertEqual(warnings, ["otherGmActive: Mistrz, Asystent"])

    def test_nobody_else_is_quiet(self):
        self.assertEqual(logic.guard_from_users([], allow_gm=False), [])


class JsAndGenerateTests(unittest.TestCase):
    def test_js_sections_exist(self):
        root = Path(__file__).resolve().parents[1]
        sections = logic.load_js(root / "foundry_page.js")
        expected = {
            "LOGIN",
            "OTHER_USERS",
            "DOCTOR",
            "SCHEMA",
            "LIST",
            "GET",
            "VALIDATE",
            "UPSERT",
            "AGENT_STATE",
            "VEHICLE_STATE",
            "WORLD_FRAMES",
            "CALL_UNARMED",
            "CALL_VEHICLE",
            "DELETE_FRAMES",
            "DELETE_CREATED",
            "LIST_REMOTE",
            "UPLOAD_ASSET",
        }
        self.assertTrue(expected <= set(sections))
        self.assertIn('action: "join"', sections["LOGIN"])
        self.assertIn('getRoute("game")', sections["LOGIN"])
        self.assertIn("foreignDocumentName", sections["VALIDATE"])
        self.assertIn("existingType !== base.type", sections["VALIDATE"])
        self.assertIn("keepId: true", sections["UPSERT"])
        self.assertIn("debug-fail-after", sections["UPSERT"])
        self.assertNotIn("@name AGENT_STATE", sections["UPSERT"])
        self.assertIn("FilePicker.upload", sections["UPLOAD_ASSET"])
        self.assertIn('notify: false', sections["UPLOAD_ASSET"])

    def test_temporary_ids_do_not_mutate_source(self):
        doc = npc()
        del doc["data"]["_id"]
        original = copy.deepcopy(doc)
        filled = logic.with_temporary_ids(doc["data"])
        self.assertNotIn("_id", doc["data"])
        self.assertEqual(doc, original)
        self.assertTrue(logic.is_valid_id(filled["_id"]))

    def test_chat_body_uses_standard_openai_fields(self):
        body = logic.build_chat_body("gemma4", [{"role": "user", "content": "x"}])
        self.assertEqual(
            body,
            {
                "model": "gemma4",
                "messages": [{"role": "user", "content": "x"}],
                "temperature": 0.4,
                "max_tokens": 4000,
                "response_format": {"type": "json_object"},
            },
        )
        self.assertNotIn("chat_template_kwargs", body)

    def test_extract_json_from_fence(self):
        parsed = logic.extract_json_object('```json\n{"documentName": "Actor"}\n```')
        self.assertEqual(parsed["documentName"], "Actor")

    def test_rules_come_from_agents(self):
        root = Path(__file__).resolve().parents[1]
        rules = logic.rules_from_agents(root / "AGENTS.md")
        self.assertTrue(rules.startswith("- One file is one document."))
        self.assertNotIn("prep doctor", rules)
        self.assertNotIn("PROGRESS.md", rules)
        self.assertNotIn("in parallel", rules)
        self.assertNotIn("sessions.json", rules)
        self.assertNotIn("--allow-gm", rules)
        self.assertIn("Unarmed Attack", rules)
        self.assertIn("Vehicle Frame", rules)
        messages = logic.initial_messages(
            rules=rules,
            schema={"name": "_"},
            example={"documentName": "Actor"},
            document_name="Actor",
            type_name="npc",
            name="Anna",
            brief="strażniczka",
        )
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("Unarmed Attack", messages[0]["content"])
        self.assertIn("Anna", messages[1]["content"])
        self.assertIn("strażniczka", messages[1]["content"])

    def test_rules_from_agents_ignores_inline_marker_and_handles_crlf(self):
        raw = (
            b"# Header\r\n"
            b"Do not cut at inline ## Rules in a sentence.\r\n"
            b"Run prep doctor first.\r\n"
            b"## Rules  \r\n"
            b"- One file is one document.\r\n"
            b"- Second rule.\r\n"
        )
        match = logic.RULES_HEADING_RE.search(raw.decode("utf-8"))
        self.assertIsNotNone(match)
        self.assertTrue(raw.decode("utf-8")[match.end() :].strip().startswith("- One file is one document."))
        with tempfile.TemporaryDirectory() as tmp:
            agents = Path(tmp) / "AGENTS.md"
            agents.write_bytes(raw)
            rules = logic.rules_from_agents(agents)
        self.assertTrue(rules.startswith("- One file is one document."))
        self.assertNotIn("prep doctor", rules)
        self.assertIn("- Second rule.", rules)

        with tempfile.TemporaryDirectory() as tmp:
            agents = Path(tmp) / "AGENTS.md"
            agents.write_text("Only inline ## Rules here.\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                logic.rules_from_agents(agents)


class CliTargetParsingTests(unittest.TestCase):
    def test_parse_list_targets(self):
        self.assertEqual(logic.parse_list_targets(["Actor"], "npc"), ["Actor"])
        self.assertEqual(
            logic.parse_list_targets(["Actor", "Item", "JournalEntry", "Scene"], None),
            ["Actor", "Item", "JournalEntry", "Scene"],
        )
        for bad_names, bad_type in (
            ([], None),
            (["Unknown"], None),
            (["Actor", "Unknown"], None),
            (["Actor", "Actor"], None),
            (["Actor", "Item"], "npc"),
        ):
            with self.subTest(bad_names=bad_names, bad_type=bad_type):
                with self.assertRaises(ValueError):
                    logic.parse_list_targets(bad_names, bad_type)

    def test_parse_schema_targets(self):
        self.assertEqual(logic.parse_schema_targets(["Actor", "npc"]), ("single", [("Actor", "npc")]))
        self.assertEqual(logic.parse_schema_targets(["Actor:npc"]), ("batch", [("Actor", "npc")]))
        self.assertEqual(
            logic.parse_schema_targets(["Actor:npc", "Item:weapon", "JournalEntryPage:text", "Scene:base", "Level:base"]),
            (
                "batch",
                [
                    ("Actor", "npc"),
                    ("Item", "weapon"),
                    ("JournalEntryPage", "text"),
                    ("Scene", "base"),
                    ("Level", "base"),
                ],
            ),
        )
        for bad_args in (
            [],
            ["Actor"],
            ["Actor", "npc", "extra"],
            ["Actor", "npc", "Item:weapon"],
            ["Actor:"],
            [":npc"],
            ["Actor:npc:extra"],
            ["Actor: npc"],
            ["Actor", " "],
            ["Unknown", "npc"],
            ["Unknown:npc"],
            ["Actor:npc", "Actor:npc"],
        ):
            with self.subTest(bad_args=bad_args):
                with self.assertRaises(ValueError):
                    logic.parse_schema_targets(bad_args)


class SessionLimitTests(unittest.TestCase):
    def test_parse_int_setting(self):
        self.assertEqual(logic.parse_int_setting("X", None, default=30, minimum=0), 30)
        self.assertEqual(logic.parse_int_setting("X", "   ", default=30, minimum=0), 30)
        self.assertEqual(logic.parse_int_setting("X", "0", default=30, minimum=0), 0)
        self.assertEqual(logic.parse_int_setting("X", " 45 ", default=30, minimum=1), 45)
        for raw, minimum in (("abc", 0), ("-1", 0), ("0", 1), ("3.5", 0)):
            with self.subTest(raw=raw, minimum=minimum):
                with self.assertRaises(ValueError):
                    logic.parse_int_setting("X", raw, default=30, minimum=minimum)

    def test_claim_session_slot_tracks_window_per_url_and_expires(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            url_a = "https://MyWorld.forge-vtt.com/"
            url_a_norm = "https://myworld.forge-vtt.com"
            url_b = "http://127.0.0.1:30000"

            self.assertEqual(
                logic.claim_session_slot(path, url_a, max_sessions=2, window_minutes=30, now=1000.0),
                1,
            )
            self.assertEqual(
                logic.claim_session_slot(path, url_a_norm, max_sessions=2, window_minutes=30, now=1060.0),
                2,
            )
            with self.assertRaises(logic.EnvError) as caught:
                logic.claim_session_slot(path, url_a, max_sessions=2, window_minutes=30, now=1120.0)
            self.assertIn("2 sessions in the last 30 minutes", str(caught.exception))
            self.assertIn("Wait about 28 minutes", str(caught.exception))
            self.assertIn("FOUNDRY_MAX_SESSIONS", str(caught.exception))

            # A different Foundry URL has its own independent quota
            self.assertEqual(
                logic.claim_session_slot(path, url_b, max_sessions=2, window_minutes=30, now=1120.0),
                1,
            )

            # Once the first slot ages out (>30 min), a new slot succeeds and prunes stale entries
            self.assertEqual(
                logic.claim_session_slot(path, url_a, max_sessions=2, window_minutes=30, now=2800.0),
                2,
            )
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(stored[url_a_norm], [1060.0, 2800.0])

    def test_claim_session_slot_zero_disables_and_corrupt_file_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            self.assertEqual(
                logic.claim_session_slot(path, "http://127.0.0.1:30000", max_sessions=0, window_minutes=30, now=100.0),
                0,
            )
            self.assertFalse(path.exists())

            path.write_text("{corrupt", encoding="utf-8")
            self.assertEqual(
                logic.claim_session_slot(path, "http://127.0.0.1:30000", max_sessions=2, window_minutes=30, now=100.0),
                1,
            )
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(stored, {"http://127.0.0.1:30000": [100.0]})

    def test_claim_session_slot_concurrent_calls_do_not_exceed_limit_or_lose_updates(self):
        from concurrent.futures import ThreadPoolExecutor

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            url = "https://myworld.forge-vtt.com"

            def worker(idx: int) -> bool:
                try:
                    logic.claim_session_slot(path, url, max_sessions=5, window_minutes=30, now=1000.0 + idx)
                    return True
                except logic.EnvError:
                    return False

            with ThreadPoolExecutor(max_workers=10) as pool:
                outcomes = list(pool.map(worker, range(10)))
            self.assertEqual(outcomes.count(True), 5)
            self.assertEqual(outcomes.count(False), 5)
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(len(stored[url]), 5)

    def test_session_lock_oserror_raises_env_error(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            fake_msvcrt = mock.Mock()
            fake_msvcrt.LK_LOCK = 1
            fake_msvcrt.locking.side_effect = OSError("Resource deadlock avoided")
            with (
                mock.patch.object(logic, "fcntl", None),
                mock.patch.object(logic, "msvcrt", fake_msvcrt),
            ):
                with self.assertRaises(logic.EnvError) as caught:
                    logic.claim_session_slot(path, "http://127.0.0.1:30000", max_sessions=5, window_minutes=30, now=100.0)
            self.assertIn("Could not lock", str(caught.exception))
            self.assertIn("sessions.lock", str(caught.exception))

    def test_active_session_lock_rejects_second_holder_and_releases(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "active.lock"
            first = logic.active_session_lock(lock_path)
            second = logic.active_session_lock(lock_path)
            first.acquire()
            try:
                with self.assertRaises(logic.EnvError) as caught:
                    second.acquire()
                self.assertIn("Another prep session is already running", str(caught.exception))
            finally:
                first.release()
            second.acquire()
            second.release()

    def test_active_session_lock_windows_contention_raises_env_error(self):
        import errno
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "active.lock"
            fake_msvcrt = mock.Mock()
            fake_msvcrt.LK_NBLCK = 2
            fake_msvcrt.locking.side_effect = PermissionError(errno.EACCES, "Permission denied")
            with (
                mock.patch.object(logic, "fcntl", None),
                mock.patch.object(logic, "msvcrt", fake_msvcrt),
            ):
                lock = logic.active_session_lock(lock_path)
                with self.assertRaises(logic.EnvError) as caught:
                    lock.acquire()
            self.assertIn("Another prep session is already running", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
