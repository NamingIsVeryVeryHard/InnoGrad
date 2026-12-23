# 在 InnoGrad 主站接入 Pi 或 DSH

按本指南配置一个 API 进程和一个后台 Worker。完成后，教师能在 `/prototype/` 查询指导范围内的成果，学生能在上传时核对识别建议，并在正式提交后收到站内审核通知。

## 1. 准备运行环境

在 Linux 上使用 Python 3.11 或 3.12、uv 和 Node.js 24。以下引擎版本来自[项目联调记录](统一Harness验收.md)。模型网关需要支持所选协议和工具调用，并获准处理查询结果、会话历史和审核材料。

在仓库根目录执行以下命令。后续命令均在 `backend/` 目录执行。

```sh
npm --prefix frontend ci
npm --prefix frontend run build
cd backend
uv sync --locked --python 3.12
mkdir -p runtime
```

## 2. 选择一个运行引擎

在 API 和 Worker 的运行环境中安装同一引擎。使用专用安装目录。把命令打印的绝对路径填入下一步的配置文件。

### Pi RPC

```sh
npm install --prefix "$HOME/.local/share/innograd-agent" @earendil-works/pi-coding-agent@1.10.0
printf '%s\n' "$HOME/.local/share/innograd-agent/node_modules/.bin/pi"
test -x "$HOME/.local/share/innograd-agent/node_modules/.bin/pi"
```

设置 `AI_MODE=pi` 和 `PI_BIN`。服务端通过 RPC 调用 Pi。教师工具由项目扩展注册。

#### 本机从 Chat Completions 切换到 Pi

如果材料审核正常，教师发消息却返回 503，先查看助手的引擎状态。旧的 `AI_MODE=chat` 只支持审核，教师自然语言查询还需要 Pi 或 DSH 和本机 MCP 回调。引擎未启用时，助手会显示配置提示，历史对话仍可查看。

对于使用默认 8000 端口的本机部署，先按上面的步骤安装 Pi，确认 `backend/.env` 中的 `AI_BASE_URL`、`AI_MODEL`、`AI_API_KEY` 允许用于教师问答和材料审核。在仓库根目录运行以下命令。

```sh
backend/.venv/bin/python code/configure_pi.py
```

脚本将本机配置切换为 Pi，填写引擎路径和查询回调，保留现有审核开关和自定义回调。由 chat 切换时，若没有独立的材料整理配置，脚本会用变量引用复用原模型连接。已有专用配置会保留，请确认其地址、模型名和密钥齐全。使用其他端口时请先填写实际的 `TEACHER_AGENT_MCP_URL`。进程环境变量优先于文件配置，需同步检查。

重启 API 和 Worker 后，在助手中点击“重新检查”，用教师账号提问“今年博士生发表了多少篇论文？”，核对年份、学位和已发表状态。仅检查 `/health` 无法确认教师查询链路正常。

### DSH ACP

```sh
npm install --prefix "$HOME/.local/share/innograd-agent" @deepseek-ai/dsh@0.3.0-rc.3
printf '%s\n' "$HOME/.local/share/innograd-agent/node_modules/.bin/dsh"
test -x "$HOME/.local/share/innograd-agent/node_modules/.bin/dsh"
```

设置 `AI_MODE=dsh` 和 `DSH_BIN`。服务端启动 `dsh sdk-minimal`，自动加载 [dsh.yml](../backend/app/harness/dsh.yml) 和流式插件。要把 InnoGrad 连接到独立的 DSH 客户端，请改用[外部 MCP 接入说明](在DSH中接入教师论文查询.md)。

## 3. 配置模型和教师回调

首次部署可用 `cp -n .env.example .env` 创建配置。编辑 `backend/.env`，每个键只保留一个生效值。以下示例选择 Pi。把程序路径、模型地址、模型名和密钥换成部署环境的实际值。

```dotenv
AI_MODE=pi
PI_BIN=/opt/innograd-agent/node_modules/.bin/pi
AI_BASE_URL=https://gateway.example.org/v1
AI_MODEL=your-model
AI_API_KEY=your-server-key
AI_API=openai-completions
TEACHER_AGENT_MCP_URL=http://127.0.0.1:8000/api/v1/teacher-agent/mcp
REVIEW_WORKFLOW=agent
```

- 使用 DSH 时，将前两行替换为 `AI_MODE=dsh` 和 `DSH_BIN=实际绝对路径`。
- 按网关协议选择 `openai-completions`、`openai-responses` 或 `anthropic-messages`。模型基址与 InnoGrad 的 MCP 回调地址各有用途。回调必须到达签发本轮授权的同一 API 进程。
- 普通材料由教师决定时，设置 `REVIEW_WORKFLOW=manual`。启用自动审核时，设置 `REVIEW_WORKFLOW=agent`。单独设置 `AI_MODE=agent` 表示调用外部 `/review` 服务。其他模式见[协议说明](AI接入说明.md)。
- API 和 Worker 必须使用同一数据库和附件目录。两个进程都需读到模型配置。进程环境变量优先于 `.env`。如配置 `AI_CONFIG_FILE`，加载器只从该文件补充未设置的 `AI_BASE_URL`、`AI_MODEL` 和 `AI_API_KEY`。
- 使用校内 MinerU 时配置 `MINERU_BASE_URL` 或 `MINERU_SERVER_URL`。文件解析与勾选模型辅助提取是两个独立步骤。启用远程解析时，PDF 和图片会发给解析服务。
- 奖学金和中期考核默认共用 Pi 的模型配置。使用 DSH 或需要独立评分服务时，同时配置 `ASSESSMENT_MODEL_BASE_URL` 和 `ASSESSMENT_MODEL_NAME`，按需设置 `ASSESSMENT_MODEL_API_KEY`。同一个 Worker 处理普通审核和专项评分。

运行以下命令核对配置格式及引擎路径。成功时只打印模式和协议。这一步只检查本地配置。

```sh
uv run --locked python - <<'PY'
import os
import shutil
from app.model_client.settings import load_model_settings, runtime_settings
load_model_settings()
settings = runtime_settings()
if not shutil.which(settings.executable):
	raise SystemExit("请检查引擎程序路径及执行权限")
if not os.getenv("TEACHER_AGENT_MCP_URL"):
	raise SystemExit("请配置教师 MCP 回调地址")
print(settings.mode, settings.api)
PY
```

## 4. 升级数据库并启动服务

升级已有环境前，停止写入，备份数据库和整个 `FILE_ROOT`。保留隐藏目录 `.agent-sessions`。若使用自定义数据库，请在执行迁移、初始化账号和启动服务的终端中显式导出一致的 `DATABASE_URL`。Alembic 通过进程环境读取数据库地址。默认开发库是 `backend/runtime/development.db`。

```sh
uv run --locked alembic upgrade head
uv run --locked alembic current
```

本次迁移结束后应看到 `b7d91ae3f024`。仅在空的开发库中按 [README 的初始化步骤](../README.md#93-仅在空开发库初始化账号一次)创建演示账号。已有账号的环境直接启动。

```sh
uv run --locked python -m app.run_local
```

该命令启动 API 和 Worker，并打开主站。若 API 已运行，启动器会检查 Worker 心跳。修改配置后先停止旧进程，再启动服务。需要分别管理两者时，在两个终端中各运行一条命令。

```sh
uv run --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

```sh
uv run --locked python -m app.worker
```

## 5. 验证三条业务路径

1. 在另一个终端执行 `curl -fsS http://127.0.0.1:8000/health`。核对 `status`、`ai_mode` 和 `automatic_approval`。登录后查看 `GET /api/v1/workspace/status`，确认 `worker_online` 为真。健康检查只验证服务和配置，下一步会调用模型。
2. 用教师账号打开主站助手。提问“列出我指导的学生”，再要求按学生对比论文数量。对照学生名单和记录核对统计范围。展开有明细的指标，再刷新页面重开对话。只有教师查询获得当轮工具权限。连接配置和密钥留在服务端。
3. 用学生账号新建竞赛获奖申报。勾选 AI 辅助识别，上传含明确奖项和日期的模拟证明。核对原文后只采用一项。若已有明确标签，系统可直接提取，未必调用模型。验证模型提取时使用自然段形式的证明。
4. 正式提交普通成果，记下提交版本。退出后再次登录，核对站内通知中的版本、状态和下一步操作。查看退回样例时，补充材料后重新提交，确认新版本独立审核。[对照流程截图](student-review/操作指南.md)

## 6. 排查接入问题

| 现象 | 检查方法 |
| --- | --- |
| 健康检查成功，教师提问仍失败 | 在 API 的运行账号下检查引擎可执行权限、模型名、协议及网关鉴权。核对回调端口和单进程部署。 |
| 教师能对话，材料一直排队 | 查看 Worker 心跳和日志。核对两个进程的数据库、文件目录和模型配置。常驻服务应运行 `app.worker`，`--once` 只处理一轮。 |
| 页面提示附件无法解析 | 核对文件是否损坏、MinerU 的连通性和本地 OCR 设置。可替换附件或手填。 |
| 切换网关后旧任务失败 | 检查任务记录的模式、地址、协议和模型。由授权人员用新配置重试当前有效版本。 |
| 历史回答无法恢复 | 核对当前指导范围、文件权限、原生日志摘要和数据库备份时间。若授权已变化，按当前范围重新提问。 |
| 图表缺少字段或回答修订失败 | 查看该次查询实际返回的指标和字段，核对前后端是否使用同一份组件目录。重新构建前端后再试。 |

## 7. 用本地模型替身验证引擎

安装两个 CLI 后，向测试进程显式传入绝对路径。只提供一个路径时，pytest 会跳过另一个引擎的用例。测试启动实际 CLI 和本地模拟网关，覆盖教师会话、纠错回放和普通材料审核。

```sh
PI_BIN="$HOME/.local/share/innograd-agent/node_modules/.bin/pi" \
DSH_BIN="$HOME/.local/share/innograd-agent/node_modules/.bin/dsh" \
uv run --locked python -m pytest -q -rs tests/integration/test_harness_engines.py
```

真实网关的样例与限制见[统一运行层验收](统一Harness验收.md)。扩展工具和组件时，查阅[教师助手运行说明](教师助手运行说明.md)。
