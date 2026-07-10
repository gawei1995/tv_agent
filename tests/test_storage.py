import tempfile
import unittest
from pathlib import Path

from app.storage import ActiveStateConflict, AlertStore, IdempotencyConflict


class AlertStoreTests(unittest.TestCase):
    def test_alert_store_deduplicates_by_source_event_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AlertStore(Path(directory) / "alerts.db")
            payload = {
                "schema": "tv.signal.v1",
                "source_event_id": "evt-1",
                "symbol": "NASDAQ:AAPL",
                "event_type": "ENTRY_LONG",
                "timeframe": "D",
                "price_hint": 100.5,
            }

            inserted, first = store.record(payload)
            inserted_again, second = store.record(payload)

            self.assertTrue(inserted)
            self.assertFalse(inserted_again)
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(store.count(), 1)
            self.assertEqual(store.list()[0]["payload"], payload)

            conflicting = dict(payload)
            conflicting["event_type"] = "EXIT_LONG"
            with self.assertRaises(IdempotencyConflict):
                store.record(conflicting)
            self.assertEqual(store.count(), 1)

            config = {"symbol": "NASDAQ:AAPL", "timeframe": "D"}
            bars = [{"timestamp": "2026-01-01", "close": 100}]
            self.assertIsNone(store.load_active_state())
            revision = store.save_active_state(
                config,
                bars,
                expected_revision=0,
                data_source="deterministic_demo",
                config_hash="sha256:" + "a" * 64,
            )
            self.assertEqual(revision, 1)
            self.assertEqual(store.load_active_state(), (config, bars))
            versioned = store.load_active_state_versioned()
            self.assertEqual(versioned[2:], (1, "deterministic_demo", "sha256:" + "a" * 64))

            with self.assertRaises(ActiveStateConflict):
                store.save_active_state(
                    config,
                    bars,
                    expected_revision=0,
                    data_source="deterministic_demo",
                    config_hash="sha256:" + "a" * 64,
                )

            guarded = dict(payload)
            guarded["source_event_id"] = "evt-guarded"
            guarded["config_hash"] = "sha256:" + "a" * 64
            inserted, _ = store.record(
                guarded, active_config_hash="sha256:" + "a" * 64
            )
            self.assertTrue(inserted)
            with self.assertRaises(ActiveStateConflict):
                store.record(guarded, active_config_hash="sha256:" + "b" * 64)


if __name__ == "__main__":
    unittest.main()
