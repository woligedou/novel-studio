"""DPAPI persistence, legacy migration and deletion without losing novel history."""
import json
from unittest import mock

from novel_studio import credentials
from novel_studio.errors import ApiError
from novel_studio.service import Service
from tests.helpers import DemoTestCase, prepared_memory_factory
from novel_studio.v2 import agent_memory
from tests.test_v2_providers import StubProviderServer


class CredentialTests(DemoTestCase):
    def create(self, key="not-a-prefix-secret-5286"):
        return self.service.v2.create_provider({"name": "私有接入", "mode": "remote",
            "base_url": "https://example.test/v1", "api_key": key})["provider"]

    def test_current_user_encryption_roundtrip_and_no_plaintext_database(self):
        key = "not-a-prefix-secret-5286"
        provider = self.create(key)
        self.service.put_ai_settings({"mode": "demo", "api_key": key})
        with self.service.db.read() as conn:
            encrypted = [conn.execute("SELECT api_key FROM v2_providers WHERE id=?", (provider["id"],)).fetchone()[0],
                         conn.execute("SELECT api_key FROM ai_settings WHERE id=1").fetchone()[0]]
        for value in encrypted:
            self.assertTrue(value.startswith(credentials.PREFIX))
            self.assertNotIn(key, value)
            self.assertEqual(credentials.reveal_key(value), key)
        self.assertNotEqual(encrypted[0], encrypted[1])  # randomized protection
        self.service.v2.put_routes({"routes": {"skeleton": {"provider_id": provider["id"], "model": "m"}}})
        self.assertEqual(self.service.v2.providers.resolve("skeleton")["api_key"], key)
        self.assertNotIn(key, json.dumps(self.service.v2.list_providers()))
        self.service.db.checkpoint()
        self.assertNotIn(key.encode(), (self.data_dir / "novel_studio.db").read_bytes())

    def test_plaintext_legacy_and_v2_migrate_once_without_changing_metadata(self):
        provider = self.create()
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v2_providers SET api_key='legacy-provider-key' WHERE id=?", (provider["id"],))
            conn.execute("UPDATE ai_settings SET api_key='legacy-editor-key' WHERE id=1")
            before = conn.execute("SELECT name,base_url,updated_at FROM v2_providers WHERE id=?", (provider["id"],)).fetchone()
        self.service.close()
        self.service = Service(self.data_dir)
        with self.service.db.read() as conn:
            row = conn.execute("SELECT * FROM v2_providers WHERE id=?", (provider["id"],)).fetchone()
            self.assertEqual(tuple(before), (row["name"], row["base_url"], row["updated_at"]))
            self.assertTrue(row["api_key"].startswith(credentials.PREFIX))
        self.assertEqual(self.service.v2.providers._row(provider["id"])["api_key"], "legacy-provider-key")
        self.assertEqual(set(self.service.v2.providers.secret_values()), {"legacy-provider-key", "legacy-editor-key"})
        self.assertEqual(credentials.migrate_keys(self.service.db), 0)

    def test_protection_failure_rolls_back_and_never_falls_back_to_plaintext(self):
        provider = self.create()
        with self.service.db.tx() as conn:
            conn.execute("UPDATE ai_settings SET api_key='old-editor-key' WHERE id=1")
            conn.execute("UPDATE v2_providers SET api_key='old-provider-key' WHERE id=?", (provider["id"],))
        real_protect = credentials.protect_key
        calls = []

        def fail_second(value):
            calls.append(1)
            if len(calls) == 2:
                raise ApiError("KEY_PROTECTION_FAILED", "测试保护失败", status=500)
            return real_protect(value)

        with mock.patch.object(credentials, "protect_key", side_effect=fail_second):
            with self.assertRaises(ApiError):
                credentials.migrate_keys(self.service.db)
        with self.service.db.read() as conn:
            self.assertEqual(conn.execute("SELECT api_key FROM ai_settings").fetchone()[0], "old-editor-key")
        with mock.patch("novel_studio.v2.providers.protect_key", side_effect=ApiError("KEY_PROTECTION_FAILED", "测试", status=500)):
            with self.assertRaises(ApiError):
                self.create("must-not-save-plain")
        self.assertEqual(len(self.service.v2.list_providers()["providers"]), 1)

    def test_bad_cipher_fails_closed(self):
        with self.assertRaises(ApiError) as caught:
            credentials.reveal_key(credentials.PREFIX + "not-base64")
        self.assertNotIn("not-base64", str(caught.exception))

    def test_clear_and_replace_protected_key(self):
        provider = self.create()
        self.service.v2.update_provider(provider["id"], {"name": "改名", "api_key": ""})
        self.assertEqual(self.service.v2.providers._row(provider["id"])["api_key"], "not-a-prefix-secret-5286")
        self.service.v2.update_provider(provider["id"], {"api_key": "replacement-secret"})
        self.assertEqual(self.service.v2.providers._row(provider["id"])["api_key"], "replacement-secret")
        updated = self.service.v2.update_provider(provider["id"], {"clear_key": True})["provider"]
        self.assertFalse(updated["has_api_key"])

    def test_upstream_echo_cannot_reveal_key_in_test_or_artifact(self):
        reader = mock.patch.object(agent_memory, 'MemorySession', side_effect=prepared_memory_factory(agent_memory.MemorySession))
        reader.start()
        self.addCleanup(reader.stop)
        key = "unprefixed-secret-92648"
        with StubProviderServer(content="echo: " + key) as stub:
            provider = self.service.v2.create_provider({"name": "echo", "mode": "remote", "base_url": stub.base_url,
                                                       "api_key": key, "timeout": 3})["provider"]
            result = self.service.v2.test_provider(provider["id"], {"model": "model-a"})
            self.assertNotIn(key, result["output"])
            self.service.v2.put_routes({"routes": {"skeleton": {"provider_id": provider["id"], "model": "model-a"}}})
            cid = self.chapter()["id"]
            run = self.service.v2.start_run(self.pid, cid, {"node_id": "skeleton", "sequence": False})["run"]
            self.service.v2.engine.wait(run["id"], timeout=5)
            wf = self.service.v2.get_workflow(self.pid, cid)
            self.assertNotIn(key, json.dumps(wf))
            self.assertIn("[REDACTED]", wf["artifacts"][0]["content"])
            self.assertNotIn(key, json.dumps(self.service.v2.logs()))


class ProviderDeletionTests(DemoTestCase):
    def provider(self):
        return self.service.v2.create_provider({"name": "待删除", "mode": "demo", "api_key": "delete-secret"})["provider"]

    def test_delete_clears_only_connection_routes_and_catalog_not_history(self):
        provider = self.provider()
        self.service.v2.provider_models(provider["id"])
        self.service.v2.put_routes({"routes": {"skeleton": {"provider_id": provider["id"], "model": "demo-local"}}})
        cid = self.chapter()["id"]
        run = self.service.v2.start_run(self.pid, cid, {"node_id": "skeleton", "sequence": False})["run"]
        self.service.v2.engine.wait(run["id"], timeout=5)
        before = self.service.v2.get_workflow(self.pid, cid)
        logs = self.service.v2.logs()
        result = self.service.v2.delete_provider(provider["id"], {"confirm": True})
        self.assertEqual(result["cleared_nodes"], ["skeleton"])
        listing = self.service.v2.list_providers()
        self.assertEqual(listing["providers"], [])
        self.assertEqual(listing["routes"], {})
        self.assertEqual(listing["model_catalogs"], {})
        self.assertEqual(before, self.service.v2.get_workflow(self.pid, cid))
        self.assertEqual(logs, self.service.v2.logs())
        self.service.close()
        self.service = Service(self.data_dir)
        self.assertEqual(self.service.v2.list_providers()["providers"], [])

    def test_requires_confirmation_and_repeated_delete_is_404(self):
        provider = self.provider()
        with self.assertRaises(ApiError):
            self.service.v2.delete_provider(provider["id"], {})
        self.service.v2.delete_provider(provider["id"], {"confirm": True})
        with self.assertRaises(ApiError) as caught:
            self.service.v2.delete_provider(provider["id"], {"confirm": True})
        self.assertEqual(caught.exception.status, 404)

    def test_running_draft_or_sample_prevents_deletion(self):
        provider = self.provider()
        cid = self.chapter()["id"]
        for table, extra in (("v2_runs", ",node_id"), ("v2_sample_runs", ",kind")):
            with self.service.db.tx() as conn:
                conn.execute(f"INSERT INTO {table}(id,project_id,chapter_id,status,created_at,updated_at{extra}) VALUES('active',?,?,'running','now','now','skeleton')", (self.pid, cid))
            with self.assertRaises(ApiError) as caught:
                self.service.v2.delete_provider(provider["id"], {"confirm": True})
            self.assertEqual(caught.exception.status, 409)
            with self.service.db.tx() as conn:
                conn.execute(f"DELETE FROM {table} WHERE id='active'")
        self.assertEqual(len(self.service.v2.list_providers()["providers"]), 1)
