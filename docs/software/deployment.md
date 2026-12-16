# 在本机部署和回滚 InnoGrad

本文适用于当前仓库的 Linux 或 macOS 单机演示。使用本地 SQLite、合成账号、规则查询和人工审核。Windows 启动入口见 [start-windows.ps1](../../code/start-windows.ps1)。旧交付包的容器命令见[迁移说明](../../部署与迁移说明.md)，执行前先核对交付包内的文件。

## 发布前确认目标

按[课件第 292 页的发布检查卡](https://bettermorn.github.io/IntelligentSWEPractice/courseware/292)记录发布人、目标版本、上一个可用版本、备份位置和回滚联系人。

1. 在仓库根目录运行 `git rev-parse HEAD` 和 `git status --short`。核对评审版本和本地差异。
2. 准备 Python 3.12、Node.js 22.12 或更高的 22.x 版本和 npm。用 `python3.12 --version`、`node --version`、`npm --version` 确认实际版本。
3. 检查 8000 端口。先停止旧实例。[启动器](../../backend/app/run_local.py)识别到已运行的服务时可能复用它。
4. 如果已有业务库，先按下文备份并试恢复。启动脚本会执行数据库迁移。
5. 检查进程环境和 `backend/.env`。以下步骤使用默认的 `backend/runtime/development.db` 和 `backend/runtime/files/`。若已设置 `DATABASE_URL` 或 `FILE_ROOT`，先确认路径。Alembic 从进程环境读取连接信息。不要把生产连接带入演示环境。

## 首次启动

在仓库根目录运行以下命令。规则模式不需要模型密钥。该配置无法验证真实模型的审核质量。

```bash
export AI_MODE=rules REVIEW_WORKFLOW=manual TEACHER_AGENT_MODE=rules
bash code/start.sh --setup
```

[启动脚本](../../code/start.sh)安装依赖、构建前端、升级数据库并启动 API 和 Worker。保留这个终端。以后在同一配置下运行 `bash code/start.sh`。

另开终端，从仓库根目录激活启动器使用的 Python 3.12 环境。以下示例适用于首次建立的根目录环境。如果启动器复用了 `backend/.venv`，改用 `source backend/.venv/bin/activate`。

```bash
source .venv/bin/activate
cd backend
curl -fsS http://127.0.0.1:8000/health
python -m alembic current
```

确认响应中 `status` 为 `ok`，迁移版本标有 `head`。只有空库需要初始化。已有账号时跳过下列命令。不要把账号文件提交到仓库。

```bash
(
	umask 077
	set -o noclobber
	python -m app.seed > runtime/demo-accounts.txt
)
```

## 发布后验收

| 操作 | 通过条件 | 失败时先查什么 |
| --- | --- | --- |
| 打开 [校园工作台](http://127.0.0.1:8000/prototype/)，用生成的导师账号登录 | 能打开本人指导范围内的工作台 | 检查构建日志、服务端口和账号所属数据库。 |
| 在已登录浏览器中查看 `/api/v1/workspace/status` | `worker_online` 为 `true`，`worker_last_seen` 持续更新 | 检查 Worker 日志和数据库连接。单独访问 `/health` 不能证明任务有人处理。 |
| 在隔离演示库按[演示指南](../模拟学生数据与演示指南.md)准备样例，查询今年论文 | 返回结果或明确的空列表。已有样例时核对姓名、年份和原件。 | 检查合成数据的日期、指导关系和 `TEACHER_AGENT_MODE`。 |
| 用合成学生提交材料，再由有权限的教师处理 | 提交版本与教师看到的版本一致。归档后能下载本次原件。 | 检查后台任务、附件根目录和人工审核待办。 |

记录运行版本、环境、失败步骤和处理人。出现越权、版本错配或持续积压时先暂停受影响操作。按[风险管理计划](../mgmt/risk_mgmt_plan.md)通知负责人。

## 备份、试恢复与回滚

停止所有写入和后台任务。在已激活环境的 `backend/` 目录中运行命令。每次使用新的目标目录。下列默认值只适用于本地默认库和附件目录。

```bash
python -m app.backup create --destination runtime/backups/manual-check
python -m app.backup restore --bundle runtime/backups/manual-check --destination runtime/restore-check
```

[备份工具](../../backend/app/backup.py)校验数据库引用的附件。`restore` 只写入隔离目录。核对返回的附件数和归档数，并抽查原件。单独保管环境配置和凭据。

1. 如果新版本启动失败，保留日志、失败版本的数据库和附件。停止新版本的 API 和 Worker。
2. 在独立目录准备上一个可用版本和匹配的依赖。核对数据库版本。若迁移不兼容，使用升级前已验证的数据库与附件副本。
3. 如果升级后存在新提交，先与业务负责人核对差异。不要直接覆盖现库。
4. 让旧版的迁移进程、API 和 Worker 指向同一份恢复副本。重复发布后验收，再恢复访问。

## 验证范围

2026 年 12 月 16 日在 `7fdb204` 的隔离副本中，使用已有 Python 环境完成空库迁移、账号初始化、备份和试恢复。迁移到 `2c8ce215b9ad`。进程内请求 `/health` 返回 HTTP 200 和 `ok`。空库没有附件或归档。这次检查未覆盖带数据的切换、全新依赖安装或生产环境恢复。
