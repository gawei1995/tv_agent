# tv_agent 迁移到另一台电脑 SOP

适用场景：使用同一个 ChatGPT/Codex 账号，在另一台 macOS 电脑继续开发和运行 `tv_agent`。

推荐以 GitHub 迁移代码，以初始化脚本重建环境。Codex 的本地项目连接当前电脑上的文件夹；即使同账号能看到原任务记录，新电脑仍必须重新建立本地工作目录。官方说明参见 [Projects, chats, and tasks](https://learn.chatgpt.com/docs/projects)。

## 迁移内容

| 内容 | 迁移方式 |
|---|---|
| 源码、Pine、测试、文档 | GitHub `main` 分支 |
| Python 环境 | 新电脑运行初始化脚本重建 |
| Codex MCP 配置 | 从仓库模板按新路径生成 |
| 策略状态和报警 Inbox | 可选复制 `.runtime/tv_agent.db` |
| Codex 任务上下文 | 新任务使用本文末尾的交接提示词 |
| GitHub 推送权限 | 新电脑生成自己的 SSH Key |

不要迁移 `.venv/`，不要提交 `.runtime/`，也不要通过聊天或 GitHub 传输 SSH 私钥。

## 一、旧电脑收尾

确认所有代码已经推送：

```bash
cd /path/to/tv_agent
git status -sb
git pull --ff-only
git push origin main
```

应看到本地 `main` 与 `origin/main` 同步，并且没有未提交的业务文件。

### 可选：备份本地运行状态

只有需要保留活动策略和报警 Inbox 时才执行。先停止本地 `app.server`，再复制数据库：

```bash
cd /path/to/tv_agent
cp .runtime/tv_agent.db ~/Desktop/tv_agent.db
shasum -a 256 ~/Desktop/tv_agent.db
```

通过 AirDrop、加密磁盘或受控的点对点传输把文件送到新电脑。不要上传到 GitHub、网盘公开链接或聊天窗口。

## 二、新电脑准备

1. 安装 Codex App，并登录同一个 ChatGPT/Codex 账号。
2. 安装 Git、Python 3.11 或更高版本。
3. 从 GitHub 克隆项目。首次克隆可使用 HTTPS，不依赖 SSH：

```bash
git clone https://github.com/gawei1995/tv_agent.git
cd tv_agent
./scripts/bootstrap-new-machine.sh
```

初始化脚本会：

- 创建 `.venv`；
- 安装项目和官方 MCP SDK；
- 根据新电脑的绝对路径生成 `.codex/config.toml`；
- 创建本地 `.runtime` 目录；
- 运行完整测试。

脚本不会访问 OpenAI API，不需要 OpenAI API Key，也不会启用真实下单。

## 三、连接 Codex

1. 在 Codex 中选择克隆后的 `tv_agent` 文件夹。
2. 信任该项目。
3. 重启 Codex。
4. 在新任务中输入 `/mcp`。
5. 确认存在 `tv_agent`，工具数量为 5。

项目级 `.codex/config.toml` 只在 trusted project 中加载。Codex App、CLI 和 IDE 扩展可以在同一台主机共享 MCP 配置，但配置不会跨电脑自动复制；参见 [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)。

## 四、恢复可选数据库

如果从旧电脑带来了 `tv_agent.db`，确认服务尚未启动，然后执行：

```bash
cd /path/to/tv_agent
mkdir -p .runtime
cp /path/to/transferred/tv_agent.db .runtime/tv_agent.db
```

数据库不是继续开发的必要条件。不复制时，应用会从默认单一美股示例状态启动。

## 五、启动和验证

```bash
cd /path/to/tv_agent
./scripts/run.sh --host 127.0.0.1 --port 8000
```

另开终端验证：

```bash
curl http://127.0.0.1:8000/healthz
```

预期包含：

```json
{"status":"ok","service":"tv-agent-mvp","version":"0.2.0","execution_enabled":false}
```

浏览器打开 <http://127.0.0.1:8000>，检查：

- 标的是 `NASDAQ:`、`NYSE:` 或 `AMEX:` 命名空间；
- 页面明确显示不下单；
- Pine 能正常生成；
- `/mcp` 中 `get_status` 能读取同一活动配置。

## 六、配置新电脑的 GitHub 推送权限

每台电脑生成自己的 SSH Key，不复制旧电脑私钥：

```bash
ssh-keygen -t ed25519 -C "你的 GitHub 邮箱"
pbcopy < ~/.ssh/id_ed25519.pub
```

在 GitHub 的 **Settings → SSH and GPG keys → New SSH key** 添加公钥，然后：

```bash
ssh -T git@github.com
cd /path/to/tv_agent
git remote set-url origin git@github.com:gawei1995/tv_agent.git
git pull --ff-only
```

只复制以 `ssh-ed25519` 开头的 `.pub` 公钥；不要复制没有 `.pub` 后缀的私钥。

## 七、在新 Codex 任务中继续

同账号下如果能看到原任务，可以把它作为历史参考；但它记录的是旧电脑工作目录。最稳妥的做法是在新电脑的 `tv_agent` 本地项目中新建任务，并粘贴下面这段：

```text
继续开发 tv_agent。当前代码来自 https://github.com/gawei1995/tv_agent 的 main 分支。

开始前请：
1. 阅读 README.md、docs/architecture.md、docs/codex-tradingview-setup.md 和 docs/migrate-to-another-computer.md；
2. 运行 git status -sb、git log -5 --oneline；
3. 运行 .venv/bin/python -m unittest discover -s tests -v；
4. 使用 /mcp 确认 tv_agent 可用。

产品边界：只做单一美股；TradingView Pine 负责图表、回测和实时 Alert；本地端负责策略配置、离线验证和报警 Inbox；不接券商、不真实下单、不使用 TradingView 行情 API，也不需要 OpenAI API Key。修改前先确认当前 main 分支和活动配置状态。
```

## 八、迁移完成检查表

- [ ] `git status -sb` 与 `origin/main` 同步
- [ ] 初始化脚本执行成功
- [ ] 全部测试通过
- [ ] Codex 已信任新电脑的项目目录
- [ ] `/mcp` 显示 `tv_agent`
- [ ] `/healthz` 返回 `execution_enabled=false`
- [ ] 如需旧状态，SQLite 数据库已安全恢复
- [ ] 新电脑使用独立 SSH Key，可以正常拉取和推送
