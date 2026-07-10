"""Shared local service layer for HTTP and MCP entry points.

The service never contacts a broker, a market-data provider, or an LLM API.
It only works with the active SQLite snapshot, deterministic demo bars, or
bars explicitly supplied by the user.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from app.engine import (
    DEFAULT_CONFIG,
    generate_demo_bars,
    run_backtest,
    strategy_config_hash,
    validate_bars,
    validate_config,
)
from app.pine import generate_pine_script
from app.storage import AlertStore


class SignalDeskService:
    """Local-only operations exposed to Codex through MCP."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.store = AlertStore(self.db_path)
        self._lock = threading.RLock()

    def active_snapshot(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Load and validate the latest active state from SQLite."""

        config, bars, _revision, _data_source, _config_hash = (
            self.active_snapshot_with_metadata()
        )
        return config, bars

    def active_snapshot_with_metadata(
        self,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int, str, str]:
        """Load the active state together with its optimistic-lock metadata."""

        with self._lock:
            stored = self.store.load_active_state_versioned()
            if stored is None:
                config = validate_config(dict(DEFAULT_CONFIG))
                bars = validate_bars(generate_demo_bars(config["symbol"]))
                return (
                    config,
                    bars,
                    0,
                    "deterministic_demo",
                    strategy_config_hash(config),
                )

            config = validate_config(stored[0])
            bars = validate_bars(stored[1])
            run_backtest(bars, config)
            computed_hash = strategy_config_hash(config)
            if stored[4] is not None and stored[4] != computed_hash:
                raise ValueError("stored active state config hash is invalid")
            return config, bars, stored[2], stored[3], computed_hash

    def status(self) -> dict[str, Any]:
        config, bars, revision, data_source, config_hash = (
            self.active_snapshot_with_metadata()
        )
        result = run_backtest(bars, config)
        return {
            "service": "signal-desk",
            "version": "0.2.0",
            "market": "US_EQUITIES",
            "supported_exchanges": ["AMEX", "NASDAQ", "NYSE"],
            "local_symbol_validation": "exchange_prefix_and_syntax_only",
            "tradingview_asset_type_required": "stock",
            "single_symbol_only": True,
            "execution_enabled": False,
            "broker_connected": False,
            "market_data_api_connected": False,
            "openai_api_key_required": False,
            "active_config": config,
            "active_config_hash": config_hash,
            "state_revision": revision,
            "data_source": data_source,
            "bar_count": len(bars),
            "latest_state": result["latest_state"],
            "alert_inbox_count": self.store.count(),
            "data_notice": (
                "本地服务不读取 TradingView 行情 API；当前数据来自持久化快照、"
                "确定性示例或用户显式提供的 K 线。"
            ),
        }

    def update_active_strategy(
        self,
        overrides: dict[str, Any] | None = None,
        *,
        bars: list[dict[str, Any]] | None = None,
        use_demo_data: bool = False,
    ) -> dict[str, Any]:
        """Validate, backtest, and persist the active local strategy.

        Changing symbol requires matching explicit bars or ``use_demo_data=True``.
        Demo data is daily and never real-time.
        """

        if overrides is None:
            overrides = {}
        if not isinstance(overrides, dict):
            raise ValueError("overrides 必须是对象")

        with self._lock:
            (
                current_config,
                current_bars,
                current_revision,
                current_data_source,
                _current_hash,
            ) = self.active_snapshot_with_metadata()
            candidate = dict(current_config)
            candidate.update(overrides)
            config = validate_config(candidate)

            context_changed = (
                config["symbol"] != current_config["symbol"]
                or config["timeframe"] != current_config["timeframe"]
            )
            if bars is not None and use_demo_data:
                raise ValueError("bars 与 use_demo_data 不能同时使用")
            if bars is not None:
                _require_explicit_bar_context(bars)
                active_bars = validate_bars(bars)
                data_source = "user_supplied"
            elif use_demo_data:
                if config["timeframe"] != "D":
                    raise ValueError("确定性示例数据仅支持 TradingView 日线周期 D")
                active_bars = validate_bars(generate_demo_bars(config["symbol"]))
                data_source = "deterministic_demo"
            else:
                if context_changed:
                    raise ValueError(
                        "更换 symbol/timeframe 时必须提交匹配 K 线运行回测，"
                        "或设置 use_demo_data=true（日线示例）"
                    )
                active_bars = current_bars
                data_source = current_data_source

            result = run_backtest(active_bars, config)
            config_hash = strategy_config_hash(config)
            revision = self.store.save_active_state(
                config,
                active_bars,
                expected_revision=current_revision,
                data_source=data_source,
                config_hash=config_hash,
            )
            return _compact_backtest(
                result,
                data_source=data_source,
                config_hash=config_hash,
                state_revision=revision,
            )

    def preview_backtest(
        self,
        bars: list[dict[str, Any]] | None = None,
        config_overrides: dict[str, Any] | None = None,
        *,
        include_series: bool = False,
    ) -> dict[str, Any]:
        """Preview a single-US-equity local backtest without changing state."""

        if config_overrides is None:
            config_overrides = {}
        if not isinstance(config_overrides, dict):
            raise ValueError("config_overrides 必须是对象")

        with self._lock:
            (
                current_config,
                current_bars,
                current_revision,
                current_data_source,
                _current_hash,
            ) = self.active_snapshot_with_metadata()
            candidate = dict(current_config)
            candidate.update(config_overrides)
            config = validate_config(candidate)

            if bars is None:
                normalized_bars = current_bars
                data_source = current_data_source
            else:
                _require_explicit_bar_context(bars)
                normalized_bars = validate_bars(bars)
                data_source = "user_supplied"

            result = run_backtest(normalized_bars, config)
            compact = _compact_backtest(
                result,
                data_source=data_source,
                config_hash=strategy_config_hash(config),
                state_revision=current_revision,
            )
            if include_series:
                compact["series"] = result["series"]
                compact["equity_curve"] = result["equity_curve"]
            return compact

    def pine_script(self) -> dict[str, Any]:
        """Generate deployable Pine v6 for the active strategy only."""

        config, _ = self.active_snapshot()
        config_hash = strategy_config_hash(config)
        return {
            "config": config,
            "config_hash": config_hash,
            "pine_script": generate_pine_script(
                config, webhook_path="/hooks/tradingview/[redacted]"
            ),
            "execution_enabled": False,
            "setup_notice": (
                "该脚本只对应已激活配置。把它粘贴到 TradingView Pine Editor，"
                "不要在 TradingView 内改参数，并由用户在图表 UI 创建 Alert。"
            ),
        }

    def alerts(self, limit: int = 20) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit 必须是整数")
        if not 1 <= limit <= 100:
            raise ValueError("limit 必须在 1-100 之间")
        records = self.store.list(limit=limit)
        safe_fields = (
            "id",
            "source_event_id",
            "received_at",
            "schema",
            "strategy_id",
            "deployment_id",
            "symbol",
            "timeframe",
            "event_type",
            "bar_time",
            "price_hint",
        )
        return {
            "items": [
                {field: record.get(field) for field in safe_fields}
                for record in records
            ],
            "execution_enabled": False,
            "notice": "报警只用于 Inbox 和人工查看，不会创建订单。",
        }


def _compact_backtest(
    result: dict[str, Any], *, data_source: str, config_hash: str, state_revision: int
) -> dict[str, Any]:
    signal_limit = 50
    trade_limit = 20
    signals = result["signals"]
    trades = result["trades"]
    return {
        "config": result["config"],
        "metrics": result["metrics"],
        "latest_state": result["latest_state"],
        "signals": signals[-signal_limit:],
        "trades": trades[-trade_limit:],
        "returned_signal_count": min(len(signals), signal_limit),
        "total_signal_count": len(signals),
        "returned_trade_count": min(len(trades), trade_limit),
        "total_trade_count": len(trades),
        "data_source": data_source,
        "config_hash": config_hash,
        "state_revision": state_revision,
        "execution_enabled": False,
        "notice": "所有成交均为本地模拟；没有券商连接或真实下单能力。",
    }


def _require_explicit_bar_context(bars: Any) -> None:
    if not isinstance(bars, list):
        raise ValueError("bars 必须是数组")
    for index, bar in enumerate(bars):
        if not isinstance(bar, dict):
            continue
        for field in ("symbol", "timeframe"):
            value = bar.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"bars[{index}] 必须包含有效 {field}")


def load_service(db_path: str | Path) -> SignalDeskService:
    """Create a service and convert malformed persisted JSON into a clear error."""

    try:
        service = SignalDeskService(db_path)
        service.active_snapshot()
        return service
    except json.JSONDecodeError as exc:
        raise ValueError("本地数据库中的活动策略 JSON 无效") from exc


__all__ = ["SignalDeskService", "load_service"]
