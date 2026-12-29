import json
import os
from io import BytesIO
from zipfile import ZipFile

import aiosqlite

from tests.helpers import create_character, create_persona, create_preset

COLORS = {
    "--bg": "#0b0d10",
    "--surface": "#13151a",
    "--accent": "#6366f1",
    "--text": "#f1f3f5",
}


def _db_dump(zip_bytes: bytes) -> tuple[dict, dict]:
    with ZipFile(BytesIO(zip_bytes)) as zf:
        return json.loads(zf.read("manifest.json")), json.loads(zf.read("database.json"))


def _export(client, entity_type, entity_id, include_theme=True):
    return client.post(
        "/api/share/export",
        json={
            "entity_type": entity_type,
            "entity_id": entity_id,
            "include_theme": include_theme,
        },
    )


def _import_pack(client, zip_bytes: bytes, filename: str = "pack.zip"):
    files = {"file": (filename, BytesIO(zip_bytes), "application/zip")}
    return client.post("/api/share/import", files=files)


def _png() -> bytes:
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (1, 1), (255, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


async def _rows(tmp_test_dir, sql: str, params: tuple = ()):
    async with aiosqlite.connect(os.path.join(tmp_test_dir, "test.db")) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(sql, params)
        return await cur.fetchall()


async def _custom_theme(client, name="Neon", colors=None):
    resp = await client.post(
        "/api/themes/",
        json={"name": name, "colors": colors or COLORS},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


class TestShareInfo:
    async def test_character_info_offers_pinned_custom_theme(self, client):
        theme_id = await _custom_theme(client)
        char = await create_character(client, "Alice")
        await client.patch(
            f"/api/characters/{char['id']}",
            json={"theme_id": theme_id, "group_name": "Fantasy"},
        )
        avatar = await client.post(
            f"/api/characters/{char['id']}/avatar",
            files={"file": ("avatar.png", _png(), "image/png")},
        )
        assert avatar.status_code == 200
        image = await client.post(
            f"/api/characters/{char['id']}/images",
            files={"file": ("extra.png", _png(), "image/png")},
        )
        assert image.status_code == 201

        resp = await client.get(
            "/api/share/info",
            params={"entity_type": "character", "entity_id": char["id"]},
        )
        assert resp.status_code == 200
        info = resp.json()
        assert info["type"] == "character"
        assert info["id"] == char["id"]
        assert info["group"] == "Fantasy"
        assert info["initial"] == "A"
        assert info["image_url"].startswith("/assets/")
        assert info["theme"]["id"] == theme_id
        assert info["theme"]["can_include"] is True
        assert info["theme"]["include"] is True
        assert info["theme"]["colors"] == COLORS
        assert info["stats"] == ["1 image"]

    async def test_builtin_theme_reports_modified_state(self, client):
        themes = (await client.get("/api/themes/")).json()
        slate = next(t for t in themes if t["id"] == "builtin-slate")
        assert slate["is_modified"] is False

        await client.patch(
            "/api/themes/builtin-slate",
            json={"name": "My Slate", "colors": dict(COLORS, **{"--bg": "#101010"})},
        )
        themes = (await client.get("/api/themes/")).json()
        slate = next(t for t in themes if t["id"] == "builtin-slate")
        assert slate["is_modified"] is True

    async def test_unknown_entity_is_404(self, client):
        resp = await client.get(
            "/api/share/info",
            params={"entity_type": "character", "entity_id": "nope"},
        )
        assert resp.status_code == 404


class TestCharacterPack:
    async def test_custom_theme_travels_and_reimports_cleanly(self, client, tmp_test_dir):
        theme_id = await _custom_theme(client, "Neon")
        char = await create_character(client, "Alice")
        await client.patch(
            f"/api/characters/{char['id']}",
            json={
                "theme_id": theme_id,
                "is_favorite": True,
                "group_name": "Fantasy",
            },
        )

        resp = await _export(client, "character", char["id"], include_theme=True)
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/zip"
        manifest, db = _db_dump(resp.content)
        assert manifest["kind"] == "pack"
        assert manifest["pack"]["type"] == "character"
        assert len(db["characters"]) == 1
        assert len(db["themes"]) == 1
        assert db["themes"][0]["name"] == "Neon"
        assert db["themes"][0]["is_system"] == 0
        exported_char = db["characters"][0]
        assert exported_char["id"] != char["id"]
        assert exported_char["theme_id"] == db["themes"][0]["id"]

        first = await _import_pack(client, resp.content)
        assert first.status_code == 201
        assert first.json()["imported"]["characters"] == 1
        assert first.json()["imported"]["themes"] == 1
        primary = first.json()["primary"]
        assert primary["type"] == "character"
        assert primary["id"] != char["id"]

        imported = (await client.get(f"/api/characters/{primary['id']}")).json()
        assert imported["theme_id"] is not None
        assert imported["theme_id"] != theme_id
        assert imported["is_favorite"] == 0
        assert imported["group_name"] == ""
        theme = next(
            t for t in (await client.get("/api/themes/")).json() if t["id"] == imported["theme_id"]
        )
        assert theme["name"] == "Neon"
        assert theme["is_system"] is False

        second = await _import_pack(client, resp.content)
        assert second.status_code == 201
        second_id = second.json()["primary"]["id"]
        assert second_id not in {char["id"], primary["id"]}

    async def test_excluding_theme_clears_the_pin(self, client):
        theme_id = await _custom_theme(client, "Neon")
        char = await create_character(client, "Unpinned")
        await client.patch(f"/api/characters/{char['id']}", json={"theme_id": theme_id})

        resp = await _export(client, "character", char["id"], include_theme=False)
        manifest, db = _db_dump(resp.content)
        assert db["themes"] == []
        assert db["characters"][0]["theme_id"] is None

    async def test_pristine_builtin_theme_is_a_reference_only(self, client):
        char = await create_character(client, "Builtin")
        await client.patch(f"/api/characters/{char['id']}", json={"theme_id": "builtin-midnight"})

        resp = await _export(client, "character", char["id"], include_theme=True)
        _, db = _db_dump(resp.content)
        assert db["themes"] == []
        assert db["characters"][0]["theme_id"] == "builtin-midnight"

        imp = await _import_pack(client, resp.content)
        assert imp.status_code == 201
        imported = (
            await client.get(f"/api/characters/{imp.json()['primary']['id']}")
        ).json()
        assert imported["theme_id"] == "builtin-midnight"

    async def test_edited_builtin_theme_is_exported_as_custom_copy(self, client):
        await client.patch(
            "/api/themes/builtin-slate",
            json={"name": "My Slate", "colors": dict(COLORS, **{"--bg": "#101010"})},
        )
        char = await create_character(client, "Edited")
        await client.patch(f"/api/characters/{char['id']}", json={"theme_id": "builtin-slate"})

        resp = await _export(client, "character", char["id"], include_theme=True)
        _, db = _db_dump(resp.content)
        assert len(db["themes"]) == 1
        exported_theme = db["themes"][0]
        assert exported_theme["is_system"] == 0
        assert exported_theme["name"] == "My Slate"
        assert db["characters"][0]["theme_id"] == exported_theme["id"]
        assert exported_theme["id"] != "builtin-slate"

        imp = await _import_pack(client, resp.content)
        assert imp.status_code == 201
        themes = (await client.get("/api/themes/")).json()
        receiver_slate = next(t for t in themes if t["id"] == "builtin-slate")
        assert receiver_slate["name"] == "My Slate"
        imported_theme = next(t for t in themes if t["name"] == "My Slate" and t["id"] != "builtin-slate")
        assert imported_theme["is_system"] is False

    async def test_character_blocks_and_images_travel(self, client):
        char = await create_character(client, "Blocky")
        block = await client.post(
            f"/api/characters/{char['id']}/blocks",
            json={"name": "Extra", "content": "More", "role": "system"},
        )
        block_id = block.json()["id"]
        upload = await client.post(
            f"/api/characters/{char['id']}/blocks/{block_id}/images",
            files={"file": ("pic.png", _png(), "image/png")},
        )
        assert upload.status_code == 201
        image_id = upload.json()["id"]

        resp = await _export(client, "character", char["id"])
        _, db = _db_dump(resp.content)
        assert len(db["char_blocks"]) == 1
        assert db["char_blocks"][0]["id"] != block_id
        assert len(db["block_images"]) == 1
        assert db["block_images"][0]["id"] != image_id

        imp = await _import_pack(client, resp.content)
        assert imp.status_code == 201
        imported = (await client.get(f"/api/characters/{imp.json()['primary']['id']}")).json()
        assert [b["name"] for b in imported["blocks"]] == ["Extra"]
        assert len(imported["blocks"][0]["images"]) == 1


class TestPersonaPack:
    async def test_avatar_and_images_roundtrip(self, client, tmp_test_dir):
        persona = await create_persona(client, "Traveler")
        avatar = await client.post(
            f"/api/personas/{persona['id']}/avatar",
            files={"file": ("avatar.png", _png(), "image/png")},
        )
        assert avatar.status_code == 200
        image = await client.post(
            f"/api/personas/{persona['id']}/images",
            files={"file": ("extra.png", _png(), "image/png")},
        )
        assert image.status_code == 201

        resp = await _export(client, "persona", persona["id"])
        assert resp.status_code == 200
        with ZipFile(BytesIO(resp.content)) as zf:
            names = zf.namelist()
        assert any(n.startswith("personas/") for n in names)
        assert any(n.startswith("blocks/") for n in names)

        imp = await _import_pack(client, resp.content)
        assert imp.status_code == 201
        primary = imp.json()["primary"]
        assert primary["type"] == "persona"
        assert primary["id"] != persona["id"]
        rows = await _rows(
            tmp_test_dir,
            "SELECT avatar_path FROM personas WHERE id = ?",
            (primary["id"],),
        )
        assert rows[0]["avatar_path"]
        assert os.path.isfile(rows[0]["avatar_path"])
        image_rows = await _rows(
            tmp_test_dir,
            "SELECT image_path FROM block_images WHERE block_id = ?",
            (primary["id"],),
        )
        assert image_rows
        assert os.path.isfile(image_rows[0]["image_path"])


class TestPresetPack:
    async def test_blocks_images_scoped_regex_and_settings(self, client, tmp_test_dir):
        preset = await create_preset(client, "Shared")
        detail = (await client.get(f"/api/presets/{preset['id']}")).json()
        block = next(b for b in detail["blocks"] if b["block_type"] == "text")
        await client.post(
            f"/api/presets/{preset['id']}/blocks/{block['id']}/images",
            files={"file": ("pic.png", _png(), "image/png")},
        )
        await client.put(
            f"/api/presets/{preset['id']}/settings",
            json={"summary": {"provider_id": "provider-should-not-travel", "keep": 7}},
        )
        scoped = await client.post(
            "/api/regex-scripts",
            json={
                "scope": "preset",
                "scope_id": preset["id"],
                "name": "Scoped",
                "pattern": "foo",
                "replacement": "bar",
            },
        )
        assert scoped.status_code == 201
        glob = await client.post(
            "/api/regex-scripts",
            json={
                "scope": "global",
                "name": "Global",
                "pattern": "baz",
                "replacement": "qux",
            },
        )
        assert glob.status_code == 201

        resp = await _export(client, "preset", preset["id"])
        _, db = _db_dump(resp.content)
        assert len(db["presets"]) == 1
        assert len(db["preset_blocks"]) == len(detail["blocks"])
        assert len(db["block_images"]) == 1
        assert [r["name"] for r in db["regex_scripts"]] == ["Scoped"]
        settings = json.loads(db["presets"][0]["settings_json"])
        assert settings["summary"]["provider_id"] == ""
        assert settings["summary"]["keep"] == 7

        imp = await _import_pack(client, resp.content)
        assert imp.status_code == 201
        primary = imp.json()["primary"]
        assert primary["type"] == "preset"
        imported = (await client.get(f"/api/presets/{primary['id']}")).json()
        imported_settings = json.loads(imported["settings_json"])
        assert imported_settings["summary"]["provider_id"] == ""
        script_rows = await _rows(
            tmp_test_dir,
            "SELECT name, scope_id FROM regex_scripts WHERE name = 'Scoped'",
        )
        assert len(script_rows) == 2
        assert any(r["scope_id"] == primary["id"] for r in script_rows)


class TestThemePack:
    async def test_custom_theme_roundtrip(self, client):
        theme_id = await _custom_theme(client, "Travel Theme")
        resp = await _export(client, "theme", theme_id)
        manifest, db = _db_dump(resp.content)
        assert manifest["pack"]["type"] == "theme"
        assert len(db["themes"]) == 1
        assert db["themes"][0]["id"] != theme_id

        imp = await _import_pack(client, resp.content)
        assert imp.status_code == 201
        primary = imp.json()["primary"]
        assert primary["type"] == "theme"
        themes = (await client.get("/api/themes/")).json()
        imported = next(t for t in themes if t["id"] == primary["id"])
        assert imported["name"] == "Travel Theme"
        assert imported["colors"] == COLORS
        assert imported["is_system"] is False

    async def test_edited_builtin_exported_as_custom_copy(self, client):
        await client.patch(
            "/api/themes/builtin-slate",
            json={"name": "Edited Slate", "colors": dict(COLORS, **{"--bg": "#101010"})},
        )
        resp = await _export(client, "theme", "builtin-slate")
        _, db = _db_dump(resp.content)
        assert db["themes"][0]["is_system"] == 0
        assert db["themes"][0]["id"] != "builtin-slate"

        imp = await _import_pack(client, resp.content)
        assert imp.status_code == 201
        themes = (await client.get("/api/themes/")).json()
        assert len([t for t in themes if t["name"] == "Edited Slate"]) == 2
        assert all(t["id"] != "builtin-slate" for t in themes if t["name"] == "Edited Slate" and not t["is_system"])


class TestPackImportSafety:
    async def test_rejects_non_pack_archive(self, client):
        char = await create_character(client, "BackupChar")
        resp = await client.post("/api/export", json={"characters": [char["id"]]})
        imp = await _import_pack(client, resp.content)
        assert imp.status_code == 400

    async def test_rejects_pack_with_unsupported_tables(self, client):
        buf = BytesIO()
        with ZipFile(buf, "w") as zf:
            zf.writestr(
                "manifest.json",
                json.dumps({"app": "focus", "version": "0.3.0", "kind": "pack"}),
            )
            zf.writestr(
                "database.json",
                json.dumps({"providers": [{"id": "p1", "name": "Evil", "type": "x", "model": "m", "created_at": "now"}]}),
            )
        imp = await _import_pack(client, buf.getvalue())
        assert imp.status_code == 400

    async def test_rejects_tools_entry_in_pack(self, client):
        char = await create_character(client, "ToolsCarrier")
        resp = await _export(client, "character", char["id"])
        with ZipFile(BytesIO(resp.content)) as src:
            files = {name: src.read(name) for name in src.namelist()}
        buf = BytesIO()
        with ZipFile(buf, "w") as zf:
            for name, data in files.items():
                zf.writestr(name, data)
            zf.writestr("tools/evil.json", "{}")
        imp = await _import_pack(client, buf.getvalue())
        assert imp.status_code == 400

    async def test_rejects_plugins_entry_in_pack(self, client):
        char = await create_character(client, "PluginsCarrier")
        resp = await _export(client, "character", char["id"])
        with ZipFile(BytesIO(resp.content)) as src:
            files = {name: src.read(name) for name in src.namelist()}
        buf = BytesIO()
        with ZipFile(buf, "w") as zf:
            for name, data in files.items():
                zf.writestr(name, data)
            zf.writestr("plugins/evil/plugin.json", "{}")
        imp = await _import_pack(client, buf.getvalue())
        assert imp.status_code == 400
