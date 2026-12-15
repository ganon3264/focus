"""Unit tests for provider multi-key resolution helpers.

These cover the pure selection logic (no DB): which list of refs a provider
exposes and which one is active, plus how a `SECRET:` ref resolves against
the secrets table.
"""

import aiosqlite

from focus.db.providers import active_key_ref, provider_key_refs, resolve_secret_key


class TestProviderKeyRefs:
    def test_legacy_single_key_fallback(self):
        assert provider_key_refs({"api_key": "sk-legacy", "config_json": "{}"}) == ["sk-legacy"]

    def test_api_keys_take_precedence_over_legacy(self):
        row = {"api_key": "sk-legacy", "config_json": '{"api_keys": ["SECRET:a", "SECRET:b"]}'}
        assert provider_key_refs(row) == ["SECRET:a", "SECRET:b"]

    def test_empty_or_malformed_list_falls_back_to_legacy(self):
        for params in ("{}", '{"api_keys": []}', '{"api_keys": "nope"}', "not json", ""):
            row = {"api_key": "sk-legacy", "config_json": params}
            assert provider_key_refs(row) == ["sk-legacy"]

    def test_no_keys_at_all(self):
        assert provider_key_refs({"api_key": None, "config_json": "{}"}) == []

    def test_raw_keys_pass_through(self):
        row = {"config_json": '{"api_keys": ["SECRET:a", "sk-raw"]}'}
        assert provider_key_refs(row) == ["SECRET:a", "sk-raw"]


class TestActiveKeyRef:
    def test_defaults_to_first(self):
        row = {"config_json": '{"api_keys": ["SECRET:a", "SECRET:b"]}'}
        assert active_key_ref(row) == "SECRET:a"

    def test_explicit_active(self):
        row = {"config_json": '{"api_keys": ["SECRET:a", "SECRET:b"], "active_key": "SECRET:b"}'}
        assert active_key_ref(row) == "SECRET:b"

    def test_stale_active_falls_back_to_first(self):
        row = {"config_json": '{"api_keys": ["SECRET:a", "SECRET:b"], "active_key": "SECRET:gone"}'}
        assert active_key_ref(row) == "SECRET:a"

    def test_legacy_ref_is_active(self):
        assert active_key_ref({"api_key": "sk-legacy", "config_json": "{}"}) == "sk-legacy"

    def test_no_keys_is_none(self):
        assert active_key_ref({"api_key": None, "config_json": "{}"}) is None


class TestResolveSecretKey:
    async def test_plain_keys_passthrough(self, tmp_path):
        async with aiosqlite.connect(tmp_path / "t.db") as db:
            assert await resolve_secret_key(db, "plain") == "plain"
            assert await resolve_secret_key(db, "") == ""

    async def test_resolves_and_misses(self, tmp_path):
        async with aiosqlite.connect(tmp_path / "t.db") as db:
            db.row_factory = aiosqlite.Row
            await db.execute("CREATE TABLE secrets (name TEXT, value TEXT)")
            await db.execute("INSERT INTO secrets VALUES ('k1', 'v1')")
            await db.commit()
            assert await resolve_secret_key(db, "SECRET:k1") == "v1"
            assert await resolve_secret_key(db, "SECRET:missing") == ""

    async def test_db_error_returns_empty(self):
        class _BrokenDB:
            def execute(self, *a, **k):
                raise RuntimeError("boom")

        assert await resolve_secret_key(_BrokenDB(), "SECRET:x") == ""
