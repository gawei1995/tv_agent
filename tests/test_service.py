from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.service import SignalDeskService


class SignalDeskServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.db_path = Path(self.directory.name) / "service.db"
        self.service = SignalDeskService(self.db_path)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_status_is_local_us_equity_alert_only(self) -> None:
        status = self.service.status()

        self.assertEqual(status["market"], "US_EQUITIES")
        self.assertEqual(status["active_config"]["symbol"], "NASDAQ:AAPL")
        self.assertEqual(status["active_config"]["currency"], "USD")
        self.assertEqual(status["tradingview_asset_type_required"], "stock")
        self.assertEqual(
            status["local_symbol_validation"], "exchange_prefix_and_syntax_only"
        )
        self.assertTrue(status["single_symbol_only"])
        self.assertFalse(status["execution_enabled"])
        self.assertFalse(status["broker_connected"])
        self.assertFalse(status["market_data_api_connected"])
        self.assertFalse(status["openai_api_key_required"])

    def test_preview_does_not_persist_but_update_does(self) -> None:
        preview = self.service.preview_backtest(
            config_overrides={"fast_period": 8, "slow_period": 21}
        )
        self.assertEqual(preview["config"]["fast_period"], 8)
        self.assertEqual(self.service.status()["active_config"]["fast_period"], 20)

        saved = self.service.update_active_strategy(
            {"fast_period": 8, "slow_period": 21}
        )
        self.assertEqual(saved["config"]["fast_period"], 8)
        self.assertEqual(self.service.status()["active_config"]["fast_period"], 8)

    def test_symbol_change_requires_matching_data_or_daily_demo(self) -> None:
        with self.assertRaisesRegex(ValueError, "更换 symbol/timeframe"):
            self.service.update_active_strategy({"symbol": "NYSE:IBM"})

        saved = self.service.update_active_strategy(
            {"symbol": "NYSE:IBM", "timeframe": "D"},
            use_demo_data=True,
        )
        self.assertEqual(saved["config"]["symbol"], "NYSE:IBM")
        self.assertEqual(saved["data_source"], "deterministic_demo")
        self.assertEqual(self.service.status()["active_config"]["symbol"], "NYSE:IBM")

    def test_preview_rejects_non_us_assets(self) -> None:
        with self.assertRaisesRegex(ValueError, "美股"):
            self.service.preview_backtest(
                config_overrides={"symbol": "OANDA:EURUSD"}
            )

    def test_backtest_output_is_bounded(self) -> None:
        result = self.service.preview_backtest()
        self.assertLessEqual(len(result["signals"]), 50)
        self.assertLessEqual(len(result["trades"]), 20)
        self.assertEqual(result["total_signal_count"], result["metrics"]["alert_count"])
        self.assertNotIn("equity_curve", result)

        with_series = self.service.preview_backtest(include_series=True)
        self.assertIn("series", with_series)
        self.assertIn("equity_curve", with_series)

    def test_mcp_alert_view_omits_raw_payload(self) -> None:
        self.service.store.record(
            {
                "schema": "tv.signal.v1",
                "source_event_id": "service-alert-1",
                "strategy_id": "sma_cross_v1",
                "symbol": "NASDAQ:AAPL",
                "timeframe": "D",
                "bar_time": "2026-07-10T00:00:00Z",
                "event_type": "TEST",
                "price_hint": 200,
                "untrusted_extra": "must not be returned through MCP",
            }
        )

        item = self.service.alerts(1)["items"][0]
        self.assertEqual(item["source_event_id"], "service-alert-1")
        self.assertNotIn("payload", item)
        self.assertNotIn("untrusted_extra", item)


if __name__ == "__main__":
    unittest.main()
