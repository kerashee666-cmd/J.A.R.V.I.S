import base64
import tempfile
import unittest
from pathlib import Path

from presence.session_store import (
    PresenceStore,
    PresenceStoreError,
    SqliteTemplateStore,
)


_FEATURE = [1.0] + [0.0] * 127


class _Protector:
    @staticmethod
    def protect(value):
        return b"enc:" + base64.b64encode(value)

    @staticmethod
    def unprotect(value):
        if not value.startswith(b"enc:"):
            raise ValueError("invalid test ciphertext")
        return base64.b64decode(value[4:])


class _LegacyStore:
    def __init__(self, templates):
        self.templates = templates
        self.deleted = False

    def enrolled(self):
        return bool(self.templates)

    def load(self):
        return self.templates

    def delete(self):
        self.deleted = True


class PresenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "presence.sqlite3"
        self.store = PresenceStore(self.path, _Protector)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_embeddings_are_protected_and_loaded_by_modality(self):
        count = self.store.replace_embeddings(
            {"rgb": [_FEATURE], "ir": [_FEATURE]},
            quality_scores={"rgb": [0.8], "ir": [0.9]},
            created_at=100,
        )
        self.assertEqual(count, 2)
        self.assertEqual(self.store.load_embeddings(), {
            "rgb": [_FEATURE], "ir": [_FEATURE],
        })
        self.assertEqual(self.store.load_embeddings("rgb"), {"rgb": [_FEATURE]})
        with self.store._lock:
            blob = self.store._db.execute(
                "SELECT embedding_blob FROM owner_embeddings LIMIT 1"
            ).fetchone()[0]
        self.assertTrue(blob.startswith(b"enc:"))
        self.assertNotIn(b"[1.0,0.0", blob)

    def test_invalid_embedding_update_does_not_replace_existing_records(self):
        self.store.replace_embeddings({"rgb": [_FEATURE]}, created_at=1)
        with self.assertRaises(PresenceStoreError):
            self.store.replace_embeddings({"rgb": [[float("nan")] * 128]}, created_at=2)
        self.assertEqual(self.store.load_embeddings(), {"rgb": [_FEATURE]})

    def test_legacy_migration_is_verified_idempotent_and_preserves_source(self):
        legacy = _LegacyStore({"rgb": [_FEATURE], "ir": [_FEATURE]})
        self.assertEqual(self.store.migrate_legacy_templates(legacy, created_at=10), 2)
        self.assertEqual(self.store.migrate_legacy_templates(legacy, created_at=11), 0)
        self.assertFalse(legacy.deleted)
        self.assertEqual(self.store.load_embeddings(), {
            "rgb": [_FEATURE], "ir": [_FEATURE],
        })

    def test_service_compatible_adapter_migrates_saves_and_removes_all_templates(self):
        legacy = _LegacyStore({"rgb": [_FEATURE]})
        adapter = SqliteTemplateStore(self.store, legacy)
        self.assertTrue(adapter.enrolled())
        self.assertEqual(adapter.load(), {"rgb": [_FEATURE]})
        adapter.save({"ir": [_FEATURE]})
        self.assertEqual(adapter.load(), {"ir": [_FEATURE]})
        adapter.delete()
        self.assertFalse(adapter.enrolled())
        self.assertTrue(legacy.deleted)

    def test_malformed_legacy_templates_do_not_partially_insert(self):
        legacy = _LegacyStore({"rgb": [_FEATURE, [0.0]]})
        with self.assertRaises(PresenceStoreError):
            self.store.migrate_legacy_templates(legacy)
        self.assertEqual(self.store.load_embeddings(), {})

    def test_session_heartbeat_close_and_restart_snapshot(self):
        session_id = self.store.create_session(
            now=100, state="OWNER_PRESENT", trigger_reason="startup_arrival",
        )
        self.assertTrue(self.store.heartbeat(
            session_id, now=110, state="OWNER_OBSCURED",
        ))
        self.assertFalse(self.store.heartbeat(
            session_id, now=109, state="OWNER_PRESENT",
        ))
        current = self.store.latest_session()
        self.assertEqual(current["id"], session_id)
        self.assertEqual(current["last_seen_at"], 110)
        self.assertTrue(self.store.close_session(session_id, ended_at=170))
        self.assertFalse(self.store.close_session(session_id, ended_at=171))
        self.assertEqual(self.store.get_session(session_id)["ended_at"], 170)

    def test_greeting_claim_is_atomic_once_per_session_and_cooldown_limited(self):
        first = self.store.create_session(now=100, state="OWNER_PRESENT")
        self.assertTrue(self.store.claim_greeting(
            first, now=100, cooldown_seconds=60,
        ))
        self.assertFalse(self.store.claim_greeting(
            first, now=101, cooldown_seconds=60,
        ))
        self.assertTrue(self.store.record_greeting(
            first, "A fresh greeting.", "time_of_day=morning",
            used_gemini=True, now=105,
        ))
        self.assertFalse(self.store.claim_greeting(
            first, now=106, cooldown_seconds=60,
        ))
        second = self.store.create_session(now=110, state="OWNER_PRESENT")
        self.assertFalse(self.store.claim_greeting(
            second, now=110, cooldown_seconds=60,
        ))
        self.assertEqual(self.store.recent_greetings()[0]["greeting_text"], "A fresh greeting.")
        self.assertTrue(self.store.claim_greeting(
            second, now=165, cooldown_seconds=60,
        ))

    def test_greeting_claim_can_be_released_after_generation_failure(self):
        session_id = self.store.create_session(now=10, state="OWNER_PRESENT")
        self.assertTrue(self.store.claim_greeting(
            session_id, now=10, cooldown_seconds=0,
        ))
        self.store.release_greeting_claim(session_id)
        self.assertTrue(self.store.claim_greeting(
            session_id, now=11, cooldown_seconds=0,
        ))

    def test_bad_values_and_nonexistent_sessions_are_rejected_or_noops(self):
        with self.assertRaises(ValueError):
            self.store.replace_embeddings({"rgb": [_FEATURE]}, created_at=True)
        with self.assertRaises(PresenceStoreError):
            self.store.replace_embeddings({"rgb": [[True] * 128]})
        self.assertFalse(self.store.heartbeat(
            "missing", now=1, state="OWNER_PRESENT",
        ))
        with self.assertRaises(ValueError):
            self.store.recent_greetings(0)


if __name__ == "__main__":
    unittest.main()
