"""Deterministic single-symbol SMA alert and backtest engine."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any


SUPPORTED_US_EQUITY_EXCHANGES = frozenset({"AMEX", "NASDAQ", "NYSE"})
_US_EQUITY_TICKER_RE = re.compile(r"[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*\Z")


DEFAULT_CONFIG: dict[str, Any] = {
    "strategy_id": "sma_cross_v1",
    "symbol": "NASDAQ:AAPL",
    "timeframe": "D",
    "currency": "USD",
    "fast_period": 20,
    "slow_period": 50,
    "initial_capital": 100_000.0,
    "position_pct": 95.0,
    "commission_bps": 5.0,
    "slippage_bps": 2.0,
}


def generate_demo_bars(
    symbol: str = "NASDAQ:AAPL", count: int = 320
) -> list[dict[str, Any]]:
    """Generate deterministic daily OHLCV for an offline, reproducible demo."""

    normalized_symbol = validate_us_equity_symbol(symbol)
    if isinstance(count, bool) or not isinstance(count, int) or not 80 <= count <= 5_000:
        raise ValueError("count 必须是 80-5000 的整数")

    bars: list[dict[str, Any]] = []
    day = datetime(2025, 1, 2, tzinfo=timezone.utc)
    previous_close = 184.0
    index = 0
    while len(bars) < count:
        if day.weekday() < 5:
            cycle = 13.5 * math.sin(index / 14.0) + 4.2 * math.sin(index / 4.5)
            regime = 0.052 * index + (3.5 if 105 <= index < 190 else 0.0)
            close = max(20.0, 184.0 + regime + cycle)
            open_price = previous_close + 0.75 * math.sin(index * 0.83)
            spread = 1.25 + 0.45 * abs(math.sin(index / 3.0))
            high = max(open_price, close) + spread
            low = min(open_price, close) - spread * 0.9
            volume = 35_000_000 + int(9_000_000 * (1 + math.sin(index / 7.0)))
            bars.append(
                {
                    "timestamp": day.date().isoformat(),
                    "open": round(open_price, 4),
                    "high": round(high, 4),
                    "low": round(low, 4),
                    "close": round(close, 4),
                    "volume": volume,
                    "symbol": normalized_symbol,
                    "timeframe": "D",
                }
            )
            previous_close = close
            index += 1
        day += timedelta(days=1)
    return bars


def validate_config(config: dict[str, Any] | None) -> dict[str, Any]:
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("config 必须是对象")
    merged = dict(DEFAULT_CONFIG)
    merged.update(config)

    symbol = validate_us_equity_symbol(merged.get("symbol"))

    strategy_id = merged.get("strategy_id")
    if not isinstance(strategy_id, str) or not strategy_id.strip():
        raise ValueError("strategy_id 不能为空")
    timeframe = merged.get("timeframe")
    if not isinstance(timeframe, str) or not timeframe.strip():
        raise ValueError("timeframe 不能为空")
    currency = merged.get("currency")
    if (
        not isinstance(currency, str)
        or len(currency.strip()) != 3
        or not currency.strip().isalpha()
    ):
        raise ValueError("currency 必须是 3 位币种代码")
    currency_code = currency.strip().upper()
    if currency_code != "USD":
        raise ValueError("currency 仅支持 USD（美股）")

    fast = _integer(merged.get("fast_period"), "fast_period", 1, 2_000)
    slow = _integer(merged.get("slow_period"), "slow_period", 2, 5_000)
    if fast >= slow:
        raise ValueError("fast_period 必须小于 slow_period")

    initial = _number(
        merged.get("initial_capital"), "initial_capital", minimum=1.0, maximum=1e12
    )
    position_pct = _number(
        merged.get("position_pct"), "position_pct", minimum=0.01, maximum=100.0
    )
    commission = _number(
        merged.get("commission_bps"), "commission_bps", minimum=0.0, maximum=1_000.0
    )
    slippage = _number(
        merged.get("slippage_bps"), "slippage_bps", minimum=0.0, maximum=1_000.0
    )

    return {
        "strategy_id": strategy_id.strip()[:120],
        "symbol": symbol,
        "timeframe": timeframe.strip()[:24],
        "currency": currency_code,
        "fast_period": fast,
        "slow_period": slow,
        "initial_capital": initial,
        "position_pct": position_pct,
        "commission_bps": commission,
        "slippage_bps": slippage,
    }


def strategy_config_hash(config: dict[str, Any] | None) -> str:
    """Return a stable identifier for one validated strategy deployment."""

    normalized = validate_config(config)
    encoded = json.dumps(
        normalized,
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def validate_bars(bars: Any) -> list[dict[str, Any]]:
    if not isinstance(bars, list):
        raise ValueError("bars 必须是数组")
    if not 3 <= len(bars) <= 10_000:
        raise ValueError("bars 数量必须在 3-10000 之间")

    normalized: list[dict[str, Any]] = []
    previous_key: float | None = None
    for index, raw in enumerate(bars):
        if not isinstance(raw, dict):
            raise ValueError(f"bars[{index}] 必须是对象")
        timestamp = raw.get("timestamp", raw.get("date", raw.get("time")))
        key, timestamp_text = _timestamp(timestamp, index)
        if previous_key is not None and key <= previous_key:
            raise ValueError("bars 时间必须严格递增且不能重复")
        previous_key = key

        open_price = _number(raw.get("open"), f"bars[{index}].open", minimum=1e-12)
        high = _number(raw.get("high"), f"bars[{index}].high", minimum=1e-12)
        low = _number(raw.get("low"), f"bars[{index}].low", minimum=1e-12)
        close = _number(raw.get("close"), f"bars[{index}].close", minimum=1e-12)
        volume = _number(raw.get("volume", 0), f"bars[{index}].volume", minimum=0.0)
        if high < max(open_price, close) or low > min(open_price, close) or high < low:
            raise ValueError(f"bars[{index}] 的 OHLC 关系无效")
        item = {
            "timestamp": timestamp_text,
            "open": open_price,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
        if "symbol" in raw:
            item["symbol"] = validate_us_equity_symbol(raw["symbol"])
        if "timeframe" in raw:
            item["timeframe"] = str(raw["timeframe"])
        normalized.append(item)
    return normalized


def run_backtest(bars: Any, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run a long-only SMA cross simulation without any broker interaction.

    Signals are emitted on confirmed bar closes. A simulated fill can happen only
    at the next bar's open, which prevents look-ahead and matches the Pine target.
    """

    cfg = validate_config(config)
    config_hash = strategy_config_hash(cfg)
    rows = validate_bars(bars)
    if len(rows) < cfg["slow_period"] + 2:
        raise ValueError("bars 数量不足，至少需要 slow_period + 2 根")
    _validate_bar_context(rows, cfg)

    closes = [row["close"] for row in rows]
    fast_values = _sma(closes, cfg["fast_period"])
    slow_values = _sma(closes, cfg["slow_period"])
    commission_rate = cfg["commission_bps"] / 10_000.0
    slippage_rate = cfg["slippage_bps"] / 10_000.0

    cash = cfg["initial_capital"]
    quantity = 0
    entry: dict[str, Any] | None = None
    pending: dict[str, Any] | None = None
    signals: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []
    invested_bars = 0

    for index, row in enumerate(rows):
        if pending is not None:
            event = pending["event_type"]
            if event == "ENTRY_LONG" and quantity == 0:
                fill_price = row["open"] * (1.0 + slippage_rate)
                budget = cash * (cfg["position_pct"] / 100.0)
                quantity = math.floor(budget / (fill_price * (1.0 + commission_rate)))
                if quantity > 0:
                    notional = quantity * fill_price
                    fee = notional * commission_rate
                    cash -= notional + fee
                    entry = {
                        "signal_timestamp": pending["timestamp"],
                        "timestamp": row["timestamp"],
                        "index": index,
                        "price": fill_price,
                        "quantity": quantity,
                        "fee": fee,
                        "total_cost": notional + fee,
                    }
                    _mark_executed(pending, row, fill_price, quantity, fee)
                else:
                    pending["status"] = "ignored_insufficient_capital"
            elif event == "EXIT_LONG" and quantity > 0 and entry is not None:
                fill_price = row["open"] * (1.0 - slippage_rate)
                notional = quantity * fill_price
                fee = notional * commission_rate
                proceeds = notional - fee
                cash += proceeds
                pnl = proceeds - entry["total_cost"]
                trades.append(
                    {
                        "entry_signal_timestamp": entry["signal_timestamp"],
                        "entry_timestamp": entry["timestamp"],
                        "exit_signal_timestamp": pending["timestamp"],
                        "exit_timestamp": row["timestamp"],
                        "quantity": quantity,
                        "entry_price": _round(entry["price"]),
                        "exit_price": _round(fill_price),
                        "entry_fee": _round(entry["fee"]),
                        "exit_fee": _round(fee),
                        "pnl": _round(pnl),
                        "return_pct": _round(100.0 * pnl / entry["total_cost"]),
                        "holding_bars": index - entry["index"],
                    }
                )
                _mark_executed(pending, row, fill_price, quantity, fee)
                quantity = 0
                entry = None
            else:
                pending["status"] = "ignored_position_state"
            pending = None

        if quantity > 0:
            invested_bars += 1
        equity = cash + quantity * row["close"]
        equity_curve.append(
            {
                "timestamp": row["timestamp"],
                "equity": _round(equity),
                "cash": _round(cash),
                "position_qty": quantity,
            }
        )

        if index == 0:
            continue
        fast_now, slow_now = fast_values[index], slow_values[index]
        fast_prev, slow_prev = fast_values[index - 1], slow_values[index - 1]
        if None in (fast_now, slow_now, fast_prev, slow_prev):
            continue

        event_type: str | None = None
        if fast_prev <= slow_prev and fast_now > slow_now:
            event_type = "ENTRY_LONG"
        elif fast_prev >= slow_prev and fast_now < slow_now and quantity > 0:
            event_type = "EXIT_LONG"
        if event_type is not None:
            event_epoch_ms = int(_timestamp(row["timestamp"], index)[0] * 1_000)
            signal = {
                "source_event_id": (
                    f"{config_hash}:{cfg['strategy_id']}:{cfg['symbol']}:"
                    f"{cfg['timeframe']}:"
                    f"{event_epoch_ms}:{event_type}"
                ),
                "timestamp": row["timestamp"],
                "bar_index": index,
                "event_type": event_type,
                "price_hint": _round(row["close"]),
                "fast": _round(fast_now),
                "slow": _round(slow_now),
                "status": "pending_next_bar" if index + 1 < len(rows) else "pending_no_next_bar",
                "execution_timestamp": None,
                "execution_price": None,
                "quantity": None,
                "fee": None,
            }
            signals.append(signal)
            if index + 1 < len(rows):
                pending = signal

    final_equity = equity_curve[-1]["equity"]
    max_drawdown = _max_drawdown([point["equity"] for point in equity_curve])
    wins = sum(1 for trade in trades if trade["pnl"] > 0)
    buy_hold = 100.0 * (closes[-1] / closes[0] - 1.0)
    latest_fast = fast_values[-1]
    latest_slow = slow_values[-1]
    if latest_fast is None or latest_slow is None:
        trend = "WARMING_UP"
    else:
        trend = "BULLISH" if latest_fast > latest_slow else "BEARISH"

    unrealized_pnl = 0.0
    if quantity > 0 and entry is not None:
        unrealized_pnl = quantity * closes[-1] - entry["total_cost"]

    return {
        "config": cfg,
        "config_hash": config_hash,
        "metrics": {
            "initial_capital": _round(cfg["initial_capital"]),
            "final_equity": _round(final_equity),
            "total_return_pct": _round(100.0 * (final_equity / cfg["initial_capital"] - 1.0)),
            "max_drawdown_pct": _round(max_drawdown),
            "buy_hold_return_pct": _round(buy_hold),
            "trade_count": len(trades),
            "win_rate_pct": _round(100.0 * wins / len(trades)) if trades else 0.0,
            "alert_count": len(signals),
            "exposure_pct": _round(100.0 * invested_bars / len(rows)),
            "unrealized_pnl": _round(unrealized_pnl),
        },
        "signals": signals,
        "trades": trades,
        "equity_curve": equity_curve,
        "series": {
            "timestamps": [row["timestamp"] for row in rows],
            "closes": [_round(value) for value in closes],
            "fast": [None if value is None else _round(value) for value in fast_values],
            "slow": [None if value is None else _round(value) for value in slow_values],
        },
        "latest_state": {
            "as_of": rows[-1]["timestamp"],
            "symbol": cfg["symbol"],
            "close": _round(closes[-1]),
            "fast": None if latest_fast is None else _round(latest_fast),
            "slow": None if latest_slow is None else _round(latest_slow),
            "trend": trend,
            "position_qty": quantity,
            "last_signal": signals[-1] if signals else None,
        },
    }


def _mark_executed(
    signal: dict[str, Any],
    row: dict[str, Any],
    price: float,
    quantity: int,
    fee: float,
) -> None:
    signal.update(
        {
            "status": "simulated_executed",
            "execution_timestamp": row["timestamp"],
            "execution_price": _round(price),
            "quantity": quantity,
            "fee": _round(fee),
        }
    )


def validate_us_equity_symbol(symbol: Any) -> str:
    """Return a canonical TradingView ticker ID for a supported US equity."""

    if not isinstance(symbol, str) or not symbol.strip() or len(symbol.strip()) > 80:
        raise ValueError("symbol 必须是 1-80 位字符串")

    normalized = symbol.strip().upper()
    parts = normalized.split(":")
    if len(parts) != 2 or not all(parts):
        raise ValueError(
            "symbol 必须包含 TradingView 美股交易所前缀，例如 NASDAQ:AAPL"
        )

    exchange, ticker = parts
    if exchange not in SUPPORTED_US_EQUITY_EXCHANGES:
        supported = "、".join(sorted(SUPPORTED_US_EQUITY_EXCHANGES))
        raise ValueError(f"symbol 仅支持美股交易所：{supported}")
    if len(ticker) > 32 or _US_EQUITY_TICKER_RE.fullmatch(ticker) is None:
        raise ValueError("symbol 的美股代码格式无效")
    return normalized


def _validate_bar_context(
    rows: list[dict[str, Any]], config: dict[str, Any]
) -> None:
    symbols = {str(row["symbol"]) for row in rows if row.get("symbol") not in (None, "")}
    if symbols and symbols != {config["symbol"]}:
        found = ", ".join(sorted(symbols))
        raise ValueError(f"bars symbol 与 config.symbol 不一致：{found}")
    timeframes = {
        str(row["timeframe"])
        for row in rows
        if row.get("timeframe") not in (None, "")
    }
    if timeframes and timeframes != {config["timeframe"]}:
        found = ", ".join(sorted(timeframes))
        raise ValueError(f"bars timeframe 与 config.timeframe 不一致：{found}")


def _sma(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    rolling = 0.0
    for index, value in enumerate(values):
        rolling += value
        if index >= period:
            rolling -= values[index - period]
        if index >= period - 1:
            result[index] = rolling / period
    return result


def _max_drawdown(values: list[float]) -> float:
    peak = values[0]
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = 100.0 * (peak - value) / peak if peak else 0.0
        worst = max(worst, drawdown)
    return worst


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是整数")
    try:
        numeric = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是整数") from exc
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{name} 必须是整数")
    if not minimum <= numeric <= maximum:
        raise ValueError(f"{name} 必须在 {minimum}-{maximum} 之间")
    return numeric


def _number(
    value: Any,
    name: str,
    *,
    minimum: float,
    maximum: float | None = None,
) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是数字")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是数字") from exc
    if not math.isfinite(numeric) or numeric < minimum:
        raise ValueError(f"{name} 必须不小于 {minimum}")
    if maximum is not None and numeric > maximum:
        raise ValueError(f"{name} 必须不大于 {maximum}")
    return numeric


def _timestamp(value: Any, index: int) -> tuple[float, str]:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"bars[{index}].timestamp 无效")
    if isinstance(value, (int, float)):
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError(f"bars[{index}].timestamp 无效")
        return numeric, str(value)
    text = str(value).strip()
    if not text:
        raise ValueError(f"bars[{index}].timestamp 无效")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"bars[{index}].timestamp 必须是 ISO 时间或 Unix 时间") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp(), text


def _round(value: float) -> float:
    return round(float(value), 4)


__all__ = [
    "DEFAULT_CONFIG",
    "SUPPORTED_US_EQUITY_EXCHANGES",
    "generate_demo_bars",
    "run_backtest",
    "strategy_config_hash",
    "validate_bars",
    "validate_config",
    "validate_us_equity_symbol",
]
