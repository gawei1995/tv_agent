"""Dependency-free local HTTP server for the single-symbol alerting MVP."""

from __future__ import annotations

import argparse
import base64
import json
import math
import mimetypes
import os
import re
import secrets
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from app.engine import (
    DEFAULT_CONFIG,
    generate_demo_bars,
    run_backtest,
    strategy_config_hash,
    validate_bars,
    validate_config,
)
from app.pine import generate_pine_script
from app.storage import ActiveStateConflict, AlertStore, IdempotencyConflict

MAX_REQUEST_BYTES = 5 * 1024 * 1024
MAX_WEBHOOK_REQUEST_BYTES = 64 * 1024
ALLOWED_EVENT_TYPES = {"ENTRY_LONG", "EXIT_LONG", "TEST"}


class AppState:
    def __init__(
        self,
        root: Path,
        db_path: Path,
        webhook_token: str,
        *,
        public_base_url: str | None = None,
        dashboard_token: str | None = None,
    ) -> None:
        self.root = root
        self.static_root = root / "static"
        self.store = AlertStore(db_path)
        self.webhook_token = webhook_token
        self.public_base_url = public_base_url
        self.dashboard_token = dashboard_token
        self.demo_bars = generate_demo_bars(DEFAULT_CONFIG["symbol"])
        self._active_lock = threading.RLock()
        self._active_config = validate_config(dict(DEFAULT_CONFIG))
        self._active_bars = validate_bars(self.demo_bars)
        self._active_revision = 0
        self._active_data_source = "deterministic_demo"
        self._active_config_hash = strategy_config_hash(self._active_config)
        try:
            stored = self.store.load_active_state_versioned()
            if stored is not None:
                stored_config = validate_config(stored[0])
                stored_bars = validate_bars(stored[1])
                run_backtest(stored_bars, stored_config)
                computed_hash = strategy_config_hash(stored_config)
                if stored[4] is not None and stored[4] != computed_hash:
                    raise ValueError("stored active state config hash is invalid")
                self._active_config = stored_config
                self._active_bars = stored_bars
                self._active_revision = stored[2]
                self._active_data_source = stored[3]
                self._active_config_hash = computed_hash
                if stored[4] is None:
                    self._active_revision = self.store.save_active_state(
                        stored_config,
                        stored_bars,
                        expected_revision=stored[2],
                        data_source=stored[3],
                        config_hash=computed_hash,
                    )
            else:
                self._active_revision = self.store.save_active_state(
                    self._active_config,
                    self._active_bars,
                    expected_revision=0,
                    data_source=self._active_data_source,
                    config_hash=self._active_config_hash,
                )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            print(f"忽略无效的持久化策略状态：{exc}", file=sys.stderr)

    def active_snapshot(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        config, bars, _revision, _data_source, _config_hash = (
            self.active_snapshot_with_metadata()
        )
        return config, bars

    def active_snapshot_with_metadata(
        self,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int, str, str]:
        with self._active_lock:
            # MCP and the Dashboard are separate local processes. Reload the
            # shared SQLite snapshot so a Codex-approved update is visible to
            # the HTTP UI and webhook context checks without a server restart.
            try:
                stored = self.store.load_active_state_versioned()
                if stored is not None:
                    stored_config = validate_config(stored[0])
                    stored_bars = validate_bars(stored[1])
                    run_backtest(stored_bars, stored_config)
                    computed_hash = strategy_config_hash(stored_config)
                    if stored[4] is not None and stored[4] != computed_hash:
                        raise ValueError("stored active state config hash is invalid")
                    self._active_config = stored_config
                    self._active_bars = stored_bars
                    self._active_revision = stored[2]
                    self._active_data_source = stored[3]
                    self._active_config_hash = computed_hash
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                print(f"忽略无效的持久化策略状态：{exc}", file=sys.stderr)
            return (
                dict(self._active_config),
                [dict(bar) for bar in self._active_bars],
                self._active_revision,
                self._active_data_source,
                self._active_config_hash,
            )

    def set_active(
        self,
        config: dict[str, Any],
        bars: list[dict[str, Any]],
        *,
        expected_revision: int,
        data_source: str,
    ) -> int:
        with self._active_lock:
            config_hash = strategy_config_hash(config)
            revision = self.store.save_active_state(
                config,
                bars,
                expected_revision=expected_revision,
                data_source=data_source,
                config_hash=config_hash,
            )
            self._active_config = dict(config)
            self._active_bars = [dict(bar) for bar in bars]
            self._active_revision = revision
            self._active_data_source = data_source
            self._active_config_hash = config_hash
            return revision


class AgentHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], state: AppState) -> None:
        super().__init__(address, AgentRequestHandler)
        self.app_state = state


class AgentRequestHandler(BaseHTTPRequestHandler):
    server: AgentHTTPServer
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/healthz":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "tv-agent-mvp",
                        "version": "0.2.0",
                        "execution_enabled": False,
                    },
                )
                return
            if not self._dashboard_authorized():
                self._send_unauthorized()
                return
            if parsed.path == "/api/bootstrap":
                self._handle_bootstrap()
                return
            if parsed.path == "/api/alerts":
                query = parse_qs(parsed.query)
                limit = int(query.get("limit", ["50"])[0])
                self._send_json(
                    HTTPStatus.OK,
                    {"items": self.server.app_state.store.list(limit=limit)},
                )
                return
            if parsed.path == "/api/pine":
                if parsed.query:
                    raise ValueError(
                        "Pine 只为已激活配置生成；请先运行 /api/backtest 保存配置"
                    )
                config, _, revision, _data_source, config_hash = (
                    self.server.app_state.active_snapshot_with_metadata()
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "config": config,
                        "config_hash": config_hash,
                        "state_revision": revision,
                        "pine_script": self._pine_script(config),
                    },
                )
                return
            if parsed.path in {"/", "/index.html"}:
                self._serve_static("index.html")
                return
            if parsed.path.startswith("/static/"):
                self._serve_static(unquote(parsed.path.removeprefix("/static/")))
                return
            self._send_error(HTTPStatus.NOT_FOUND, "not_found", "资源不存在")
        except (TypeError, ValueError) as exc:
            self._send_error(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_request", str(exc))
        except Exception as exc:  # pragma: no cover - defensive HTTP boundary
            self._internal_error(exc)

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        parsed = urlparse(self.path)
        try:
            expected_hook = f"/hooks/tradingview/{self.server.app_state.webhook_token}"
            if parsed.path == expected_hook:
                self._handle_webhook(self._read_json(MAX_WEBHOOK_REQUEST_BYTES))
                return
            if parsed.path.startswith("/hooks/tradingview/"):
                self._send_error(HTTPStatus.NOT_FOUND, "unknown_webhook", "Webhook 地址无效")
                return
            if not self._dashboard_authorized():
                self._send_unauthorized()
                return
            if parsed.path == "/api/backtest":
                self._handle_backtest(self._read_json())
                return
            self._send_error(HTTPStatus.NOT_FOUND, "not_found", "资源不存在")
        except json.JSONDecodeError:
            self._send_error(HTTPStatus.BAD_REQUEST, "invalid_json", "请求体不是合法 JSON")
        except IdempotencyConflict as exc:
            self._send_error(HTTPStatus.CONFLICT, "idempotency_conflict", str(exc))
        except ActiveStateConflict as exc:
            self._send_error(HTTPStatus.CONFLICT, "state_conflict", str(exc))
        except (TypeError, ValueError) as exc:
            self._send_error(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_request", str(exc))
        except Exception as exc:  # pragma: no cover - defensive HTTP boundary
            self._internal_error(exc)

    def do_OPTIONS(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _handle_bootstrap(self) -> None:
        config, bars, revision, data_source, config_hash = (
            self.server.app_state.active_snapshot_with_metadata()
        )
        result = run_backtest(bars, config)
        self._send_json(
            HTTPStatus.OK,
            {
                "config": config,
                "config_hash": config_hash,
                "state_revision": revision,
                "data_source": data_source,
                "bars": bars,
                "demo_config": validate_config(dict(DEFAULT_CONFIG)),
                "demo_bars": validate_bars(self.server.app_state.demo_bars),
                "result": result,
                "pine_script": self._pine_script(config),
                "webhook_url": self._webhook_url(),
                "execution_enabled": False,
                "data_notice": (
                    "本地页面不读取 TradingView 行情 API；数据来自确定性示例、"
                    "持久化快照或用户提供的单一美股 CSV。"
                ),
            },
        )

    def _handle_backtest(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        raw_config = body.get("config", {})
        if not isinstance(raw_config, dict):
            raise ValueError("config 必须是对象")
        config = dict(DEFAULT_CONFIG)
        config.update(raw_config)
        normalized_config = validate_config(config)
        revision = body.get("state_revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise ValueError("state_revision 必须是非负整数，请刷新页面后重试")
        data_source = body.get(
            "data_source",
            "user_supplied" if "bars" in body else "deterministic_demo",
        )
        if data_source not in {"deterministic_demo", "user_supplied"}:
            raise ValueError("data_source 无效")
        raw_bars = body.get("bars", self.server.app_state.demo_bars)
        _require_explicit_bar_context(raw_bars)
        bars = validate_bars(raw_bars)
        result = run_backtest(bars, normalized_config)
        next_revision = self.server.app_state.set_active(
            normalized_config,
            bars,
            expected_revision=revision,
            data_source=data_source,
        )
        config_hash = strategy_config_hash(normalized_config)
        self._send_json(
            HTTPStatus.OK,
            {
                "config": normalized_config,
                "config_hash": config_hash,
                "state_revision": next_revision,
                "data_source": data_source,
                "bars": bars,
                "result": result,
                "pine_script": self._pine_script(normalized_config),
            },
        )

    def _handle_webhook(self, body: Any) -> None:
        payload = validate_webhook_payload(body)
        active_config, _, _revision, _data_source, active_config_hash = (
            self.server.app_state.active_snapshot_with_metadata()
        )
        for field in ("strategy_id", "symbol", "timeframe"):
            if payload[field] != active_config[field]:
                raise ValueError(
                    f"Webhook {field} 与当前单标的配置不一致"
                )
        if payload["config_hash"] != active_config_hash:
            raise ActiveStateConflict(
                "报警 config_hash 已过期；请在 TradingView 删除并重建 Alert"
            )
        inserted, record = self.server.app_state.store.record(
            payload, active_config_hash=active_config_hash
        )
        self._send_json(
            HTTPStatus.ACCEPTED,
            {
                "accepted": True,
                "duplicate": not inserted,
                "event_id": record["source_event_id"],
                "execution_created": False,
            },
        )

    def _pine_script(self, config: dict[str, Any]) -> str:
        return generate_pine_script(
            config, webhook_path="/hooks/tradingview/[redacted]"
        )

    def _webhook_url(self) -> str:
        path = f"/hooks/tradingview/{self.server.app_state.webhook_token}"
        if self.server.app_state.public_base_url:
            return f"{self.server.app_state.public_base_url}{path}"
        host = str(self.server.server_address[0])
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.server.server_port}{path}"

    def _dashboard_authorized(self) -> bool:
        expected = self.server.app_state.dashboard_token
        if expected is None:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(header[6:], validate=True).decode("utf-8")
            username, password = decoded.split(":", 1)
        except (ValueError, UnicodeDecodeError):
            return False
        if not username.isascii() or not password.isascii():
            return False
        return secrets.compare_digest(username, "agent") and secrets.compare_digest(
            password, expected
        )

    def _send_unauthorized(self) -> None:
        raw = json.dumps(
            {"error": {"code": "unauthorized", "message": "Dashboard 需要认证"}},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self._send_bytes(
            HTTPStatus.UNAUTHORIZED,
            raw,
            "application/json; charset=utf-8",
            extra_headers={"WWW-Authenticate": 'Basic realm="Signal Desk"'},
        )

    def _read_json(self, max_bytes: int = MAX_REQUEST_BYTES) -> Any:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise ValueError("缺少 Content-Length")
        length = int(raw_length)
        if length < 0 or length > max_bytes:
            raise ValueError(f"请求体必须小于 {max_bytes} 字节")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_static(self, relative_path: str) -> None:
        static_root = self.server.app_state.static_root.resolve()
        target = (static_root / relative_path).resolve()
        if target != static_root and static_root not in target.parents:
            self._send_error(HTTPStatus.NOT_FOUND, "not_found", "资源不存在")
            return
        if not target.is_file():
            self._send_error(HTTPStatus.NOT_FOUND, "not_found", "资源不存在")
            return
        mime, _ = mimetypes.guess_type(target.name)
        self._send_bytes(
            HTTPStatus.OK,
            target.read_bytes(),
            mime or "application/octet-stream",
            cache_control="no-cache",
        )

    def _send_json(self, status: HTTPStatus, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def _send_error(self, status: HTTPStatus, code: str, message: str) -> None:
        self._send_json(status, {"error": {"code": code, "message": message}})

    def _send_bytes(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        cache_control: str = "no-store",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _internal_error(self, exc: Exception) -> None:
        print(f"request failed: {exc!r}", file=sys.stderr)
        self._send_error(
            HTTPStatus.INTERNAL_SERVER_ERROR,
            "internal_error",
            "服务处理请求失败",
        )

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        path = urlparse(self.path).path
        if path.startswith("/hooks/tradingview/"):
            path = "/hooks/tradingview/[redacted]"
        print(f"{self.address_string()} - {self.command} {path} {code} {size}")

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"{self.address_string()} - {fmt % args}")


def validate_webhook_payload(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ValueError("Webhook 请求体必须是 JSON 对象")
    allowed_fields = {
        "schema",
        "source_event_id",
        "strategy_id",
        "config_hash",
        "deployment_id",
        "symbol",
        "timeframe",
        "bar_time",
        "event_type",
        "price_hint",
    }
    payload = {key: value for key, value in body.items() if key in allowed_fields}
    required = (
        "schema",
        "source_event_id",
        "strategy_id",
        "config_hash",
        "symbol",
        "timeframe",
        "event_type",
    )
    for field in required:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Webhook 缺少有效字段：{field}")
        payload[field] = value.strip()
    bar_time = payload.get("bar_time")
    if isinstance(bar_time, bool) or bar_time in (None, ""):
        raise ValueError("Webhook 缺少有效字段：bar_time")
    if isinstance(bar_time, (int, float)) and not math.isfinite(float(bar_time)):
        raise ValueError("Webhook bar_time 无效")
    payload["bar_time"] = str(bar_time)[:240]
    if payload["schema"] != "tv.signal.v1":
        raise ValueError("仅支持 schema=tv.signal.v1")
    if re.fullmatch(r"sha256:[0-9a-f]{64}", payload["config_hash"]) is None:
        raise ValueError("config_hash 格式无效")
    if len(payload["source_event_id"]) > 512:
        raise ValueError("source_event_id 过长")
    if len(payload["symbol"]) > 80:
        raise ValueError("symbol 过长")
    payload["event_type"] = payload["event_type"].upper()
    if payload["event_type"] not in ALLOWED_EVENT_TYPES:
        allowed = ", ".join(sorted(ALLOWED_EVENT_TYPES))
        raise ValueError(f"event_type 必须是：{allowed}")
    if "price_hint" in payload and payload["price_hint"] is not None:
        price = float(payload["price_hint"])
        if not math.isfinite(price) or price <= 0:
            raise ValueError("price_hint 必须是正数")
        payload["price_hint"] = price
    for field in ("timeframe", "strategy_id", "deployment_id", "bar_time"):
        if field in payload and payload[field] is not None:
            payload[field] = str(payload[field])[:240]
    return payload


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    db_path: str | Path | None = None,
    webhook_token: str | None = None,
    public_base_url: str | None = None,
    dashboard_token: str | None = None,
    root: str | Path | None = None,
) -> AgentHTTPServer:
    project_root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    database = Path(db_path) if db_path is not None else project_root / ".runtime" / "tv_agent.db"
    token = webhook_token or os.environ.get("TV_AGENT_WEBHOOK_TOKEN") or "demo-alert-token"
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", token):
        raise ValueError("webhook token 必须是 8-200 位 URL-safe 字符")
    external_base = public_base_url or os.environ.get("TV_AGENT_PUBLIC_BASE_URL")
    if external_base is not None:
        external_base = _validate_public_base_url(external_base)
    dashboard_secret = dashboard_token or os.environ.get("TV_AGENT_DASHBOARD_TOKEN")
    if dashboard_secret is not None and len(dashboard_secret) < 12:
        raise ValueError("dashboard token 至少需要 12 位")
    if dashboard_secret is not None and not dashboard_secret.isascii():
        raise ValueError("dashboard token 必须使用 ASCII 字符")
    public_mode = external_base is not None or not _is_loopback_host(host)
    if public_mode:
        if dashboard_secret is None:
            raise ValueError("公网模式必须设置 TV_AGENT_DASHBOARD_TOKEN")
        if external_base is None or not external_base.startswith("https://"):
            raise ValueError("公网模式必须设置 HTTPS TV_AGENT_PUBLIC_BASE_URL")
        if token == "demo-alert-token" or len(token) < 32:
            raise ValueError("公网模式必须设置至少 32 位 Webhook token")
    state = AppState(
        project_root,
        database,
        token,
        public_base_url=external_base,
        dashboard_token=dashboard_secret,
    )
    return AgentHTTPServer((host, port), state)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行单一美股 TradingView 报警 MVP")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite 路径；默认固定为项目目录下 .runtime/tv_agent.db",
    )
    parser.add_argument("--webhook-token", default=None)
    parser.add_argument("--public-base-url", default=None)
    parser.add_argument("--dashboard-token", default=None)
    args = parser.parse_args(argv)

    token = args.webhook_token or os.environ.get("TV_AGENT_WEBHOOK_TOKEN")
    if token is None:
        token = "demo-alert-token"
    server = create_server(
        args.host,
        args.port,
        db_path=args.db,
        webhook_token=token,
        public_base_url=args.public_base_url,
        dashboard_token=args.dashboard_token,
    )
    host, port = server.server_address[:2]
    print(f"TV Agent MVP: http://{host}:{port}")
    print("仅提供监控、回测和报警；真实下单能力已禁用。")
    if token == "demo-alert-token":
        print("提示：当前使用演示 Webhook token；公开部署前请设置 TV_AGENT_WEBHOOK_TOKEN。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止服务…")
    finally:
        server.server_close()
    return 0


def _is_loopback_host(host: str) -> bool:
    return host in {"127.0.0.1", "::1", "localhost"}


def _validate_public_base_url(value: str) -> str:
    candidate = value.strip().rstrip("/")
    parsed = urlparse(candidate)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("public base URL 必须是无 query/fragment 的 http(s) URL")
    return candidate


def _require_explicit_bar_context(bars: Any) -> None:
    if not isinstance(bars, list):
        return
    for index, bar in enumerate(bars):
        if not isinstance(bar, dict):
            continue
        for field in ("symbol", "timeframe"):
            value = bar.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"bars[{index}] 必须包含有效 {field}")


if __name__ == "__main__":
    raise SystemExit(main())
