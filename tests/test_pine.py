from pathlib import Path
import unittest

from app.engine import DEFAULT_CONFIG
from app.pine import generate_pine_script


class GeneratePineScriptTests(unittest.TestCase):
    def test_default_strategy_has_backtest_and_confirmed_alert_logic(self) -> None:
        script = generate_pine_script({})

        self.assertTrue(script.startswith("//@version=6\n"))
        self.assertIn("strategy(\"SMA Cross Alert (20/50)\"", script)
        self.assertIn("calc_on_every_tick=false", script)
        self.assertIn("process_orders_on_close=false", script)
        self.assertIn("initial_capital=100000", script)
        self.assertIn("default_qty_value=95", script)
        self.assertIn("commission_value=0.05", script)
        self.assertIn("slippage setting: 2 bps", script)
        self.assertIn("barstate.isconfirmed", script)
        self.assertIn("ta.crossover(fastSma, slowSma)", script)
        self.assertIn("ta.crossunder(fastSma, slowSma)", script)
        self.assertIn('string expectedSymbol = "NASDAQ:AAPL"', script)
        self.assertIn('string expectedTimeframe = "D"', script)
        self.assertIn("string configHash = \"sha256:", script)
        self.assertIn('syminfo.type == "stock"', script)
        self.assertIn("runtime.error", script)
        self.assertIn("strategy.entry", script)
        self.assertIn("strategy.close", script)
        self.assertIn("Broker Emulator only", script)
        self.assertIn("alert(message, alert.freq_once_per_bar_close)", script)
        self.assertIn("int fastLength = 20", script)
        self.assertIn("int slowLength = 50", script)
        self.assertNotIn("input.int", script)

    def test_alert_message_contains_all_contract_fields(self) -> None:
        script = generate_pine_script({})

        for field in (
            "schema",
            "source_event_id",
            "strategy_id",
            "config_hash",
            "symbol",
            "timeframe",
            "bar_time",
            "event_type",
            "price_hint",
        ):
            self.assertIn(f'\\"{field}\\"', script)
        self.assertIn('emitAlert("ENTRY_LONG")', script)
        self.assertIn('emitAlert("EXIT_LONG")', script)
        self.assertIn("sourceEventId = configHash", script)

    def test_flat_nested_and_feature_lengths_are_supported(self) -> None:
        flat = generate_pine_script({"fast_length": 5, "slow_length": 13})
        nested = generate_pine_script({"parameters": {"fast": 8, "slow": 21}})
        features = generate_pine_script(
            {
                "features": [
                    {"id": "fast", "type": "sma", "length": 10},
                    {"id": "slow", "type": "sma", "length": 30},
                ]
            }
        )

        self.assertIn("int fastLength = 5", flat)
        self.assertIn("int slowLength = 13", flat)
        self.assertIn("int fastLength = 8", nested)
        self.assertIn("int slowLength = 21", nested)
        self.assertIn("int fastLength = 10", features)
        self.assertIn("int slowLength = 30", features)

    def test_user_text_is_escaped_and_webhook_metadata_stays_a_comment(self) -> None:
        script = generate_pine_script(
            {
                "strategy_id": 'desk"\\alpha',
                "title": 'Cross "A"\\B',
            },
            webhook_path="/hooks/desk\nstrategy.close_all()",
        )

        self.assertIn('string strategyId = "desk\\"\\\\alpha"', script)
        self.assertIn('strategy("Cross \\"A\\"\\\\B"', script)
        self.assertIn("// /hooks/desk strategy.close_all()", script)
        self.assertNotIn("\nstrategy.close_all()", script)
        self.assertIn("jsonEscape(sourceEventId)", script)
        self.assertIn("jsonEscape(strategyId)", script)

    def test_tradingview_webhook_token_is_redacted_from_comment(self) -> None:
        script = generate_pine_script(
            {}, webhook_path="https://alerts.example/hooks/tradingview/top-secret-token"
        )
        self.assertIn("/hooks/tradingview/[redacted]", script)
        self.assertNotIn("top-secret-token", script)

    def test_invalid_configuration_is_rejected(self) -> None:
        with self.assertRaises(TypeError):
            generate_pine_script(None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            generate_pine_script({"fast_length": 50, "slow_length": 20})
        with self.assertRaises(TypeError):
            generate_pine_script({"fast_length": True})
        with self.assertRaises(ValueError):
            generate_pine_script({}, webhook_path="  ")
        with self.assertRaises(ValueError):
            generate_pine_script({"position_pct": 101})
        with self.assertRaisesRegex(ValueError, "美股"):
            generate_pine_script({"symbol": "BINANCE:BTCUSDT"})

    def test_default_template_is_a_pine_v6_20_50_example(self) -> None:
        template = (
            Path(__file__).resolve().parents[1] / "pine" / "sma_cross_alert.pine"
        ).read_text(encoding="utf-8")

        self.assertTrue(template.startswith("//@version=6\n"))
        self.assertIn("int fastLength = 20", template)
        self.assertIn("int slowLength = 50", template)
        self.assertNotIn("input.int", template)
        self.assertIn("calc_on_every_tick=false", template)
        self.assertIn("process_orders_on_close=false", template)
        self.assertIn("default_qty_value=95", template)
        self.assertIn("commission_value=0.05", template)
        self.assertIn("/hooks/tradingview/[redacted]", template)
        self.assertIn("barstate.isconfirmed", template)

    def test_default_template_matches_current_generator(self) -> None:
        template = (
            Path(__file__).resolve().parents[1] / "pine" / "sma_cross_alert.pine"
        ).read_text(encoding="utf-8")

        self.assertEqual(
            template,
            generate_pine_script(
                DEFAULT_CONFIG, webhook_path="/hooks/tradingview/[redacted]"
            ),
        )


if __name__ == "__main__":
    unittest.main()
