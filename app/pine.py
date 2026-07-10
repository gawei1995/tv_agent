"""TradingView Pine Script v6 generation for the single-symbol MVP.

The generated strategy uses TradingView's Broker Emulator for visual backtests.
Its only external side effect is an ``alert()`` call containing a JSON signal;
it does not contain broker credentials or a real-order integration.
"""

from __future__ import annotations

import re
from typing import Any

from app.engine import strategy_config_hash, validate_us_equity_symbol


DEFAULT_WEBHOOK_PATH = "/hooks/tradingview/..."
DEFAULT_SCHEMA = "tv.signal.v1"


def _pine_string(value: str) -> str:
    """Return *value* as a double-quoted Pine string literal."""

    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _text(config: dict[str, Any], key: str, default: str) -> str:
    value = config.get(key, default)
    if not isinstance(value, str):
        raise TypeError(f"{key} must be a string")
    if not value.strip():
        raise ValueError(f"{key} must not be empty")
    unsupported_controls = [
        character
        for character in value
        if ord(character) < 0x20 and character not in "\r\n\t"
    ]
    if unsupported_controls:
        raise ValueError(f"{key} contains an unsupported control character")
    return value


def _length(config: dict[str, Any], name: str, default: int) -> int:
    """Read a length from flat, parameters/params, or StrategySpec features."""

    aliases = (f"{name}_length", f"{name}_period", name)
    value: Any = None
    found = False

    for key in aliases:
        if key in config:
            value = config[key]
            found = True
            break

    if not found:
        for container_name in ("parameters", "params"):
            container = config.get(container_name)
            if isinstance(container, dict):
                for key in aliases:
                    if key in container:
                        value = container[key]
                        found = True
                        break
            if found:
                break

    if not found:
        features = config.get("features")
        if isinstance(features, list):
            for feature in features:
                if (
                    isinstance(feature, dict)
                    and feature.get("id") == name
                    and feature.get("type", "sma") == "sma"
                    and "length" in feature
                ):
                    value = feature["length"]
                    found = True
                    break

    if not found:
        value = default

    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name}_length must be an integer")
    if value <= 0:
        raise ValueError(f"{name}_length must be greater than zero")
    return value


def _number(
    config: dict[str, Any],
    key: str,
    default: float,
    *,
    minimum: float,
    maximum: float,
) -> float:
    value = config.get(key, default)
    if isinstance(value, bool):
        raise TypeError(f"{key} must be a number")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{key} must be a number") from exc
    if not minimum <= numeric <= maximum:
        raise ValueError(f"{key} must be between {minimum} and {maximum}")
    return numeric


def _pine_number(value: float) -> str:
    return format(value, ".12g")


def _comment_text(value: str) -> str:
    """Keep user-supplied metadata on one Pine comment line."""

    one_line = value.replace("\r", " ").replace("\n", " ")
    return re.sub(
        r"(/hooks/tradingview/)[^/?#\s]+",
        r"\1[redacted]",
        one_line,
        flags=re.IGNORECASE,
    )


def generate_pine_script(
    config: dict[str, Any], webhook_path: str = DEFAULT_WEBHOOK_PATH
) -> str:
    """Generate a Pine v6 SMA-cross alert strategy for one chart symbol.

    Supported configuration keys are ``strategy_id``, ``title``, ``schema``,
    ``fast_length`` and ``slow_length``. Lengths may alternatively live under
    ``parameters``/``params`` or in StrategySpec-style ``features`` entries.

    ``webhook_path`` is emitted only as setup guidance because a Pine script
    cannot configure a TradingView Alert's webhook URL. The user supplies that
    URL when creating the Alert in TradingView.
    """

    if not isinstance(config, dict):
        raise TypeError("config must be a dict")
    if not isinstance(webhook_path, str):
        raise TypeError("webhook_path must be a string")
    if not webhook_path.strip():
        raise ValueError("webhook_path must not be empty")

    fast_length = _length(config, "fast", 20)
    slow_length = _length(config, "slow", 50)
    if fast_length >= slow_length:
        raise ValueError("fast_length must be smaller than slow_length")

    strategy_id = _text(config, "strategy_id", "sma_cross_v1")
    schema = _text(config, "schema", DEFAULT_SCHEMA)
    expected_symbol = validate_us_equity_symbol(
        _text(config, "symbol", "NASDAQ:AAPL")
    )
    expected_timeframe = _text(config, "timeframe", "D")
    currency = _text(config, "currency", "USD")
    title = _text(
        config,
        "title",
        f"SMA Cross Alert ({fast_length}/{slow_length})",
    )
    initial_capital = _number(
        config, "initial_capital", 100_000.0, minimum=1.0, maximum=1e12
    )
    position_pct = _number(
        config, "position_pct", 95.0, minimum=0.01, maximum=100.0
    )
    commission_bps = _number(
        config, "commission_bps", 5.0, minimum=0.0, maximum=1_000.0
    )
    slippage_bps = _number(
        config, "slippage_bps", 2.0, minimum=0.0, maximum=1_000.0
    )
    commission_percent = commission_bps / 100.0
    config_hash = strategy_config_hash(
        {
            "strategy_id": strategy_id,
            "symbol": expected_symbol,
            "timeframe": expected_timeframe,
            "currency": currency,
            "fast_period": fast_length,
            "slow_period": slow_length,
            "initial_capital": initial_capital,
            "position_pct": position_pct,
            "commission_bps": commission_bps,
            "slippage_bps": slippage_bps,
        }
    )

    lines = [
        "//@version=6",
        "// Single-US-equity alert strategy. strategy.entry/close are simulated by",
        "// TradingView's Broker Emulator only; this script never places real orders.",
        "// Parameters are frozen; change them in Signal Desk and regenerate this script.",
        (
            "// Internal engine slippage setting: "
            f"{_pine_number(slippage_bps)} bps. Pine's tick-based slippage is omitted."
        ),
        "// Configure this path in the TradingView Create Alert dialog:",
        f"// {_comment_text(webhook_path)}",
        (
            f"strategy({_pine_string(title)}, overlay=true, pyramiding=0, "
            "calc_on_every_tick=false, process_orders_on_close=false, "
            f"initial_capital={_pine_number(initial_capital)}, "
            "default_qty_type=strategy.percent_of_equity, "
            f"default_qty_value={_pine_number(position_pct)}, "
            "commission_type=strategy.commission.percent, "
            f"commission_value={_pine_number(commission_percent)})"
        ),
        "",
        f"string schemaId = {_pine_string(schema)}",
        f"string strategyId = {_pine_string(strategy_id)}",
        f"string configHash = {_pine_string(config_hash)}",
        f"string expectedSymbol = {_pine_string(expected_symbol)}",
        f"string expectedTimeframe = {_pine_string(expected_timeframe)}",
        f"int fastLength = {fast_length}",
        f"int slowLength = {slow_length}",
        "",
        (
            "bool contextMatches = syminfo.tickerid == expectedSymbol and "
            "timeframe.period == expectedTimeframe and syminfo.type == \"stock\""
        ),
        "if barstate.isfirst and not contextMatches",
        (
            '    runtime.error("Expected stock chart " + expectedSymbol + " @ " + '
            'expectedTimeframe)'
        ),
        "",
        "float fastSma = ta.sma(close, fastLength)",
        "float slowSma = ta.sma(close, slowLength)",
        'plot(fastSma, "Fast SMA", color=color.orange)',
        'plot(slowSma, "Slow SMA", color=color.blue)',
        "",
        "jsonEscape(string value) =>",
        '    string escaped = str.replace_all(value, "\\\\", "\\\\\\\\")',
        '    escaped := str.replace_all(escaped, "\\\"", "\\\\\\\"")',
        '    escaped := str.replace_all(escaped, "\\n", "\\\\n")',
        '    escaped := str.replace_all(escaped, "\\r", "\\\\r")',
        '    escaped := str.replace_all(escaped, "\\t", "\\\\t")',
        "    escaped",
        "",
        "emitAlert(string eventType) =>",
        (
            '    string sourceEventId = configHash + ":" + strategyId + ":" + '
            'syminfo.tickerid + ":" + '
            'timeframe.period + ":" + str.tostring(time) + ":" + eventType'
        ),
        (
            r'    string message = "{\"schema\":\"" + jsonEscape(schemaId) + '
            r'"\",\"source_event_id\":\"" + jsonEscape(sourceEventId) + '
            r'"\",\"strategy_id\":\"" + jsonEscape(strategyId) + '
            r'"\",\"config_hash\":\"" + jsonEscape(configHash) + '
            r'"\",\"symbol\":\"" + jsonEscape(syminfo.tickerid) + '
            r'"\",\"timeframe\":\"" + jsonEscape(timeframe.period) + '
            r'"\",\"bar_time\":" + str.tostring(time) + '
            r'",\"event_type\":\"" + jsonEscape(eventType) + '
            r'"\",\"price_hint\":" + str.tostring(close, format.mintick) + "}"'
        ),
        "    alert(message, alert.freq_once_per_bar_close)",
        "",
        (
            "bool enterLong = contextMatches and barstate.isconfirmed and "
            "ta.crossover(fastSma, slowSma)"
        ),
        (
            "bool exitLong = contextMatches and barstate.isconfirmed and "
            "ta.crossunder(fastSma, slowSma)"
        ),
        "",
        "if enterLong",
        '    strategy.entry("LONG", strategy.long, comment="Broker Emulator only")',
        '    emitAlert("ENTRY_LONG")',
        "",
        "if exitLong and strategy.position_size > 0",
        '    strategy.close("LONG", comment="Broker Emulator only")',
        '    emitAlert("EXIT_LONG")',
    ]
    return "\n".join(lines) + "\n"


__all__ = ["generate_pine_script"]
