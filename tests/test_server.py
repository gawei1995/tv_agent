from __future__ import annotations

import json
import base64
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.engine import DEFAULT_CONFIG, strategy_config_hash
from app.server import AgentHTTPServer, create_server
from app.service import SignalDeskService


DEFAULT_CONFIG_HASH = strategy_config_hash(DEFAULT_CONFIG)


@contextmanager
def running_server(tmp_path: Path, **kwargs: Any) -> Iterator[str]:
    server: AgentHTTPServer = create_server(
        "127.0.0.1",
        0,
        db_path=tmp_path / "server.db",
        webhook_token=kwargs.pop("webhook_token", "test-token"),
        **kwargs,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def request_json(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    raw = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(
        url,
        data=raw,
        method=method,
        headers={
            **({"Content-Type": "application/json"} if raw is not None else {}),
            **(headers or {}),
        },
    )
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except HTTPError as exc:
        return exc.code, json.loads(exc.read())


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.directory.name)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_bootstrap_and_backtest(self) -> None:
        with running_server(self.tmp_path) as base:
            status, bootstrap = request_json(f"{base}/api/bootstrap")
            self.assertEqual(status, 200)
            self.assertFalse(bootstrap["execution_enabled"])
            self.assertEqual(bootstrap["config"]["symbol"], "NASDAQ:AAPL")
            self.assertGreaterEqual(len(bootstrap["bars"]), 100)
            self.assertIn("metrics", bootstrap["result"])
            self.assertIn("//@version=6", bootstrap["pine_script"])

            pine_status, pine = request_json(f"{base}/api/pine")
            self.assertEqual(pine_status, 200)
            self.assertEqual(pine["config_hash"], bootstrap["config_hash"])
            self.assertNotIn("input.int", pine["pine_script"])
            preview_status, preview_error = request_json(
                f"{base}/api/pine?fast_period=8"
            )
            self.assertEqual(preview_status, 422)
            self.assertIn("已激活配置", preview_error["error"]["message"])

            config = dict(bootstrap["config"])
            config.update({"fast_period": 8, "slow_period": 21})
            status, result = request_json(
                f"{base}/api/backtest",
                method="POST",
                body={
                    "config": config,
                    "bars": bootstrap["bars"],
                    "state_revision": bootstrap["state_revision"],
                    "data_source": "user_supplied",
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(result["config"]["fast_period"], 8)
            self.assertEqual(result["config"]["slow_period"], 21)
            self.assertEqual(result["result"]["config"]["symbol"], "NASDAQ:AAPL")
            self.assertEqual(result["data_source"], "user_supplied")

        with running_server(self.tmp_path) as restarted_base:
            status, restored = request_json(f"{restarted_base}/api/bootstrap")
            self.assertEqual(status, 200)
            self.assertEqual(restored["config"]["fast_period"], 8)
            self.assertEqual(restored["config"]["slow_period"], 21)
            self.assertEqual(restored["data_source"], "user_supplied")

    def test_dashboard_reloads_strategy_saved_by_local_mcp_service(self) -> None:
        with running_server(self.tmp_path) as base:
            status, initial = request_json(f"{base}/api/bootstrap")
            self.assertEqual(status, 200)
            self.assertEqual(initial["config"]["fast_period"], 20)

            service = SignalDeskService(self.tmp_path / "server.db")
            service.update_active_strategy(
                {"fast_period": 8, "slow_period": 21}
            )

            status, refreshed = request_json(f"{base}/api/bootstrap")
            self.assertEqual(status, 200)
            self.assertEqual(refreshed["config"]["fast_period"], 8)
            self.assertEqual(refreshed["config"]["slow_period"], 21)

            stale_status, stale = request_json(
                f"{base}/api/backtest",
                method="POST",
                body={
                    "config": initial["config"],
                    "bars": initial["bars"],
                    "state_revision": initial["state_revision"],
                    "data_source": initial["data_source"],
                },
            )
            self.assertEqual(stale_status, 409)
            self.assertEqual(stale["error"]["code"], "state_conflict")

            old_alert_status, old_alert = request_json(
                f"{base}/hooks/tradingview/test-token",
                method="POST",
                body={
                    "schema": "tv.signal.v1",
                    "source_event_id": "stale-config-alert",
                    "strategy_id": "sma_cross_v1",
                    "config_hash": initial["config_hash"],
                    "symbol": "NASDAQ:AAPL",
                    "timeframe": "D",
                    "bar_time": 1783641600000,
                    "event_type": "TEST",
                    "price_hint": 100,
                },
            )
            self.assertEqual(old_alert_status, 409)
            self.assertEqual(old_alert["error"]["code"], "state_conflict")

    def test_webhook_is_alert_only_and_idempotent(self) -> None:
        payload = {
            "schema": "tv.signal.v1",
            "source_event_id": "test:NASDAQ_AAPL:D:1:ENTRY_LONG",
            "strategy_id": "sma_cross_v1",
            "config_hash": DEFAULT_CONFIG_HASH,
            "symbol": "NASDAQ:AAPL",
            "timeframe": "D",
            "bar_time": 1783641600000,
            "event_type": "ENTRY_LONG",
            "price_hint": 210.25,
            "ignored_extra": "must not be persisted",
        }
        with running_server(self.tmp_path) as base:
            url = f"{base}/hooks/tradingview/test-token"
            status, first = request_json(url, method="POST", body=payload)
            status_again, second = request_json(url, method="POST", body=payload)
            self.assertEqual(status, 202)
            self.assertEqual(status_again, 202)
            self.assertFalse(first["duplicate"])
            self.assertTrue(second["duplicate"])
            self.assertFalse(first["execution_created"])

            status, alerts = request_json(f"{base}/api/alerts")
            self.assertEqual(status, 200)
            self.assertEqual(len(alerts["items"]), 1)
            self.assertEqual(alerts["items"][0]["source_event_id"], payload["source_event_id"])
            self.assertNotIn("ignored_extra", alerts["items"][0]["payload"])

            conflicting = dict(payload)
            conflicting["event_type"] = "EXIT_LONG"
            conflict_status, conflict = request_json(
                url, method="POST", body=conflicting
            )
            self.assertEqual(conflict_status, 409)
            self.assertEqual(conflict["error"]["code"], "idempotency_conflict")

    def test_webhook_validation_and_unknown_token(self) -> None:
        with running_server(self.tmp_path) as base:
            oversized_status, oversized = request_json(
                f"{base}/hooks/tradingview/test-token",
                method="POST",
                body={"padding": "x" * 70_000},
            )
            self.assertEqual(oversized_status, 422)
            self.assertIn("65536", oversized["error"]["message"])

            status, invalid = request_json(
                f"{base}/hooks/tradingview/test-token",
                method="POST",
                body={"schema": "tv.signal.v1"},
            )
            self.assertEqual(status, 422)
            self.assertEqual(invalid["error"]["code"], "invalid_request")

            status, missing = request_json(
                f"{base}/hooks/tradingview/wrong-token",
                method="POST",
                body={"schema": "tv.signal.v1"},
            )
            self.assertEqual(status, 404)
            self.assertEqual(missing["error"]["code"], "unknown_webhook")

            mismatch_status, mismatch = request_json(
                f"{base}/hooks/tradingview/test-token",
                method="POST",
                body={
                    "schema": "tv.signal.v1",
                    "source_event_id": "wrong-symbol",
                    "strategy_id": "sma_cross_v1",
                    "config_hash": DEFAULT_CONFIG_HASH,
                    "symbol": "NASDAQ:MSFT",
                    "timeframe": "D",
                    "bar_time": 1783641600000,
                    "event_type": "TEST",
                    "price_hint": 100,
                },
            )
            self.assertEqual(mismatch_status, 422)
            self.assertIn("symbol", mismatch["error"]["message"])

    def test_health_and_home_page(self) -> None:
        with running_server(self.tmp_path) as base:
            status, health = request_json(f"{base}/healthz")
            self.assertEqual(status, 200)
            self.assertEqual(health["status"], "ok")
            self.assertFalse(health["execution_enabled"])

            with urlopen(f"{base}/", timeout=5) as response:
                html = response.read().decode("utf-8")
            self.assertIn("单一美股", html)
            self.assertIn("TradingView", html)

    def test_dashboard_auth_public_url_and_redacted_pine(self) -> None:
        dashboard_password = "dashboard-secret-123"
        webhook_token = "a" * 40
        authorization = "Basic " + base64.b64encode(
            f"agent:{dashboard_password}".encode()
        ).decode()
        with running_server(
            self.tmp_path,
            webhook_token=webhook_token,
            public_base_url="https://alerts.example",
            dashboard_token=dashboard_password,
        ) as base:
            status, unauthorized = request_json(f"{base}/api/bootstrap")
            self.assertEqual(status, 401)
            self.assertEqual(unauthorized["error"]["code"], "unauthorized")

            status, bootstrap = request_json(
                f"{base}/api/bootstrap",
                headers={"Authorization": authorization},
            )
            self.assertEqual(status, 200)
            self.assertEqual(
                bootstrap["webhook_url"],
                f"https://alerts.example/hooks/tradingview/{webhook_token}",
            )
            self.assertNotIn(webhook_token, bootstrap["pine_script"])
            self.assertIn("/hooks/tradingview/[redacted]", bootstrap["pine_script"])

            webhook_status, webhook_result = request_json(
                f"{base}/hooks/tradingview/{webhook_token}",
                method="POST",
                body={
                    "schema": "tv.signal.v1",
                    "source_event_id": "public-hook-test",
                    "strategy_id": "sma_cross_v1",
                    "config_hash": DEFAULT_CONFIG_HASH,
                    "symbol": "NASDAQ:AAPL",
                    "timeframe": "D",
                    "bar_time": 1783641600000,
                    "event_type": "TEST",
                    "price_hint": 200,
                },
            )
            self.assertEqual(webhook_status, 202)
            self.assertTrue(webhook_result["accepted"])

    def test_non_loopback_requires_secure_configuration(self) -> None:
        with self.assertRaisesRegex(ValueError, "DASHBOARD_TOKEN"):
            create_server(
                "0.0.0.0",
                0,
                db_path=self.tmp_path / "public.db",
                webhook_token="a" * 40,
            )
        with self.assertRaisesRegex(ValueError, "ASCII"):
            create_server(
                "127.0.0.1",
                0,
                db_path=self.tmp_path / "unicode-auth.db",
                dashboard_token="中文密码不能用于这里abc123456",
            )


if __name__ == "__main__":
    unittest.main()
