"""SQLite persistence for received TradingView alert events."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class IdempotencyConflict(ValueError):
    """The same event ID was reused with a different payload."""


class ActiveStateConflict(ValueError):
    """The active strategy changed before a stateful operation committed."""


MAX_STORED_ALERTS = 10_000


class AlertStore:
    """A small thread-safe store using one SQLite connection per operation."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_event_id TEXT NOT NULL UNIQUE,
                    received_at TEXT NOT NULL,
                    schema_name TEXT NOT NULL,
                    strategy_id TEXT,
                    deployment_id TEXT,
                    symbol TEXT NOT NULL,
                    timeframe TEXT,
                    event_type TEXT NOT NULL,
                    bar_time TEXT,
                    price_hint REAL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS alerts_received_at_idx "
                "ON alerts(received_at DESC)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS runtime_state (
                    state_key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def record(
        self,
        payload: dict[str, Any],
        *,
        active_config_hash: str | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Persist an event. Returns ``(inserted, normalized_record)``."""

        now = datetime.now(timezone.utc).isoformat()
        canonical_payload = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        values = (
            str(payload["source_event_id"]),
            now,
            str(payload.get("schema", "tv.signal.v1")),
            _optional_text(payload.get("strategy_id")),
            _optional_text(payload.get("deployment_id")),
            str(payload["symbol"]),
            _optional_text(payload.get("timeframe")),
            str(payload["event_type"]),
            _optional_text(payload.get("bar_time")),
            _optional_float(payload.get("price_hint")),
            canonical_payload,
        )
        inserted = True
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if active_config_hash is not None:
                state_row = connection.execute(
                    "SELECT value_json FROM runtime_state "
                    "WHERE state_key = 'active_strategy'"
                ).fetchone()
                if state_row is None:
                    raise ActiveStateConflict("活动策略尚未初始化，请刷新后重试")
                state = _decode_active_state(state_row["value_json"])
                if state["config_hash"] != active_config_hash:
                    raise ActiveStateConflict(
                        "报警 config_hash 已过期；请在 TradingView 删除并重建 Alert"
                    )
            try:
                connection.execute(
                    """
                    INSERT INTO alerts (
                        source_event_id, received_at, schema_name, strategy_id,
                        deployment_id, symbol, timeframe, event_type, bar_time,
                        price_hint, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    values,
                )
            except sqlite3.IntegrityError:
                inserted = False
            if inserted:
                connection.execute(
                    "DELETE FROM alerts WHERE id <= "
                    "(SELECT COALESCE(MAX(id), 0) - ? FROM alerts)",
                    (MAX_STORED_ALERTS,),
                )
            row = connection.execute(
                "SELECT * FROM alerts WHERE source_event_id = ?",
                (payload["source_event_id"],),
            ).fetchone()
        if row is None:
            raise RuntimeError("alert could not be persisted")
        if not inserted and json.loads(row["payload_json"]) != payload:
            raise IdempotencyConflict(
                "source_event_id 已存在，但 payload 不一致"
            )
        return inserted, _row_to_record(row)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (safe_limit,)
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def count(self) -> int:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT COUNT(*) AS count FROM alerts").fetchone()
        return int(row["count"] if row is not None else 0)

    def save_active_state(
        self,
        config: dict[str, Any],
        bars: list[dict[str, Any]],
        *,
        expected_revision: int | None = None,
        data_source: str = "unknown",
        config_hash: str | None = None,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT value_json FROM runtime_state "
                "WHERE state_key = 'active_strategy'"
            ).fetchone()
            current_revision = (
                _decode_active_state(row["value_json"])["revision"]
                if row is not None
                else 0
            )
            if (
                expected_revision is not None
                and expected_revision != current_revision
            ):
                raise ActiveStateConflict(
                    "活动策略已被其他本地进程更新，请刷新后重试"
                )
            revision = current_revision + 1
            value = json.dumps(
                {
                    "config": config,
                    "bars": bars,
                    "revision": revision,
                    "data_source": data_source,
                    "config_hash": config_hash,
                },
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            connection.execute(
                """
                INSERT INTO runtime_state (state_key, value_json, updated_at)
                VALUES ('active_strategy', ?, ?)
                ON CONFLICT(state_key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (value, now),
            )
        return revision

    def load_active_state(self) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        value = self.load_active_state_versioned()
        if value is None:
            return None
        return value[0], value[1]

    def load_active_state_versioned(
        self,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int, str, str | None] | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT value_json FROM runtime_state WHERE state_key = 'active_strategy'"
            ).fetchone()
        if row is None:
            return None
        value = _decode_active_state(row["value_json"])
        return (
            value["config"],
            value["bars"],
            value["revision"],
            value["data_source"],
            value["config_hash"],
        )


def _decode_active_state(raw: str) -> dict[str, Any]:
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("stored active state is invalid")
    config = value.get("config")
    bars = value.get("bars")
    revision = value.get("revision", 0)
    data_source = value.get("data_source", "unknown")
    config_hash = value.get("config_hash")
    if not isinstance(config, dict) or not isinstance(bars, list):
        raise ValueError("stored active state is invalid")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise ValueError("stored active state revision is invalid")
    if not isinstance(data_source, str) or not data_source:
        raise ValueError("stored active state data source is invalid")
    if config_hash is not None and not isinstance(config_hash, str):
        raise ValueError("stored active state config hash is invalid")
    return {
        "config": config,
        "bars": bars,
        "revision": revision,
        "data_source": data_source,
        "config_hash": config_hash,
    }


def _row_to_record(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "source_event_id": row["source_event_id"],
        "received_at": row["received_at"],
        "schema": row["schema_name"],
        "strategy_id": row["strategy_id"],
        "deployment_id": row["deployment_id"],
        "symbol": row["symbol"],
        "timeframe": row["timeframe"],
        "event_type": row["event_type"],
        "bar_time": row["bar_time"],
        "price_hint": row["price_hint"],
        "payload": json.loads(row["payload_json"]),
    }


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


__all__ = [
    "ActiveStateConflict",
    "AlertStore",
    "IdempotencyConflict",
    "MAX_STORED_ALERTS",
]
