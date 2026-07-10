from __future__ import annotations

import unittest

from app.engine import (
    generate_demo_bars,
    run_backtest,
    strategy_config_hash,
    validate_bars,
    validate_config,
    validate_us_equity_symbol,
)


def make_bars(closes: list[float]) -> list[dict[str, float | str]]:
    return [
        {
            "timestamp": f"2026-01-{index + 1:02d}",
            "open": close + 0.25,
            "high": close + 1.0,
            "low": max(close - 0.5, 0.1),
            "close": close,
            "volume": 1_000_000,
        }
        for index, close in enumerate(closes)
    ]


class EngineTests(unittest.TestCase):
    def test_demo_backtest_produces_metrics_and_signals(self) -> None:
        bars = generate_demo_bars(count=320)
        result = run_backtest(bars, {})

        self.assertEqual(result["config"]["symbol"], "NASDAQ:AAPL")
        self.assertEqual(len(result["equity_curve"]), 320)
        self.assertEqual(len(result["series"]["timestamps"]), 320)
        self.assertGreaterEqual(result["metrics"]["alert_count"], 2)
        self.assertGreater(result["metrics"]["final_equity"], 0)
        self.assertIn(result["latest_state"]["trend"], {"BULLISH", "BEARISH"})

    def test_signal_at_close_executes_only_at_next_open(self) -> None:
        bars = make_bars([3, 2, 1, 2, 3, 2, 1, 1, 2])
        result = run_backtest(
            bars,
            {
                "fast_period": 2,
                "slow_period": 3,
                "initial_capital": 10_000,
                "position_pct": 100,
                "commission_bps": 0,
                "slippage_bps": 0,
            },
        )

        entry = next(item for item in result["signals"] if item["event_type"] == "ENTRY_LONG")
        exit_signal = next(item for item in result["signals"] if item["event_type"] == "EXIT_LONG")
        self.assertEqual(entry["timestamp"], "2026-01-05")
        self.assertEqual(entry["execution_timestamp"], "2026-01-06")
        self.assertEqual(entry["execution_price"], bars[5]["open"])
        self.assertEqual(exit_signal["timestamp"], "2026-01-07")
        self.assertEqual(exit_signal["execution_timestamp"], "2026-01-08")
        self.assertEqual(len(result["trades"]), 1)

    def test_last_bar_signal_remains_pending_without_a_fill(self) -> None:
        bars = make_bars([3, 2, 1, 2, 3])
        result = run_backtest(bars, {"fast_period": 2, "slow_period": 3})
        self.assertEqual(result["signals"][-1]["status"], "pending_no_next_bar")
        self.assertIsNone(result["signals"][-1]["execution_timestamp"])

    def test_empty_crossunder_does_not_emit_exit_alert(self) -> None:
        bars = make_bars([1, 2, 3, 2, 1])
        result = run_backtest(bars, {"fast_period": 2, "slow_period": 3})
        self.assertEqual(result["signals"], [])

    def test_validation_rejects_invalid_config_and_bars(self) -> None:
        with self.assertRaisesRegex(ValueError, "fast_period"):
            validate_config({"fast_period": 50, "slow_period": 20})
        with self.assertRaisesRegex(ValueError, "严格递增"):
            validate_bars(make_bars([1, 2]) + [make_bars([3])[0]])
        invalid = make_bars([1, 2, 3])
        invalid[1]["high"] = 0.5
        with self.assertRaisesRegex(ValueError, "OHLC"):
            validate_bars(invalid)
        demo = generate_demo_bars(count=80)
        with self.assertRaisesRegex(ValueError, "symbol"):
            run_backtest(demo, {"symbol": "NASDAQ:MSFT"})

    def test_only_prefixed_us_equity_symbols_are_supported(self) -> None:
        for symbol in ("NASDAQ:AAPL", "NYSE:IBM", "AMEX:BTG"):
            with self.subTest(symbol=symbol):
                self.assertEqual(validate_us_equity_symbol(symbol), symbol)

        self.assertEqual(
            validate_config({"symbol": "  nyse:brk.b  "})["symbol"],
            "NYSE:BRK.B",
        )
        self.assertEqual(generate_demo_bars("nyse:ibm", 80)[0]["symbol"], "NYSE:IBM")

    def test_non_us_unprefixed_crypto_and_forex_symbols_are_rejected(self) -> None:
        invalid_symbols = (
            "AAPL",
            "LSE:VOD",
            "BINANCE:BTCUSDT",
            "COINBASE:BTCUSD",
            "OANDA:EURUSD",
            "FOREXCOM:EURUSD",
            "CME_MINI:ES1!",
            "NASDAQ:",
            "NASDAQ:AAPL:USD",
        )
        for symbol in invalid_symbols:
            with self.subTest(symbol=symbol):
                with self.assertRaisesRegex(ValueError, "symbol"):
                    validate_config({"symbol": symbol})

        with self.assertRaisesRegex(ValueError, "USD"):
            validate_config({"currency": "EUR"})

    def test_bar_context_remains_single_us_equity(self) -> None:
        bars = make_bars([3, 2, 1, 2, 3, 2, 1, 1, 2])
        for bar in bars:
            bar["symbol"] = "NASDAQ:AAPL"
            bar["timeframe"] = "D"
        bars[-1]["symbol"] = "NYSE:IBM"

        with self.assertRaisesRegex(ValueError, "bars symbol"):
            run_backtest(bars, {"fast_period": 2, "slow_period": 3})

        bars[-1]["symbol"] = "BINANCE:BTCUSDT"
        with self.assertRaisesRegex(ValueError, "symbol"):
            run_backtest(bars, {"fast_period": 2, "slow_period": 3})

    def test_strategy_config_hash_is_stable_and_parameter_specific(self) -> None:
        first = strategy_config_hash({})
        second = strategy_config_hash(dict(validate_config({})))
        changed = strategy_config_hash({"fast_period": 10})

        self.assertRegex(first, r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(first, second)
        self.assertNotEqual(first, changed)


if __name__ == "__main__":
    unittest.main()
