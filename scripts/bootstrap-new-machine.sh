#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$PROJECT_ROOT"

if ! command -v python3 >/dev/null 2>&1; then
  echo "错误：未找到 python3。请先安装 Python 3.11 或更高版本。" >&2
  exit 1
fi

python3 - <<'PY'
import sys

if sys.version_info < (3, 11):
    raise SystemExit(
        f"错误：需要 Python 3.11+，当前为 {sys.version.split()[0]}"
    )
PY

echo "[1/4] 创建 Python 虚拟环境"
python3 -m venv .venv

echo "[2/4] 安装项目和本地 MCP 依赖"
.venv/bin/python -m pip install -e '.[mcp]'

echo "[3/4] 生成本机 Codex MCP 配置"
mkdir -p .runtime .codex
if [[ -f .codex/config.toml ]]; then
  echo "保留现有 .codex/config.toml"
else
  TV_AGENT_PROJECT_ROOT="$PROJECT_ROOT" .venv/bin/python - <<'PY'
import os
from pathlib import Path

root = Path(os.environ["TV_AGENT_PROJECT_ROOT"])
template = (root / ".codex" / "config.toml.example").read_text()
config = template.replace("/absolute/path/to/tv_agent", str(root))
(root / ".codex" / "config.toml").write_text(config)
PY
fi

echo "[4/4] 运行完整测试"
.venv/bin/python -m unittest discover -s tests -q

cat <<'EOF'

初始化完成。

下一步：
1. 在 Codex 中打开这个 tv_agent 文件夹并信任项目。
2. 重启 Codex，然后输入 /mcp，确认 tv_agent 已连接。
3. 启动 Dashboard：./scripts/run.sh --host 127.0.0.1 --port 8000
4. 浏览器打开：http://127.0.0.1:8000
EOF
