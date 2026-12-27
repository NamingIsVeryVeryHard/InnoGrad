# InnoGrad MCP 接入与验收

外部 Agent 使用 `POST /mcp`。支持 Streamable HTTP 和本地 stdio 转发。学校工作台沿用登录会话，通过 `POST /api/v1/workspace/mcp` 调用同一份工具目录。学生、导师和管理教师在不同客户端登录同一账号后，可以通过 `list_jobs` 找回任务。技术管理员使用运维工具。

## 启动

以下后端命令从 `backend/` 执行。已有数据库先备份数据库和 `FILE_ROOT`。API 和 Worker 使用相同的 `DATABASE_URL` 与 `FILE_ROOT`。按主 README 构建前端并准备测试账号。

```sh
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在另一个终端启动 `uv run --locked python -m app.worker`。打开 `/prototype/`，登录后在首页投递文件。管理教师可以混合上传不同表头的名单和证明。学生上传论文 PDF，系统保存有证据的字段，缺少的信息出现在任务详情中。

## 给 Pi 或其他 MCP 客户端授权

本地模式下，先通过 `POST /api/v1/auth/login` 登录，保存响应的会话 Cookie 和 `csrf_token`。携带 Cookie 和请求头 `X-CSRF-Token`，向 `POST /api/v1/mcp/tokens` 发送以下 JSON。

```json
{"client_id":"pi","scopes":["read","write"]}
```

宿主把响应的 `access_token` 放入环境变量 `INNOGRAD_MCP_TOKEN`。个人令牌最多有效 15 分钟，退出会话后失效。携带同一会话和 CSRF 头调用 `DELETE /api/v1/mcp/tokens/{token_id}` 可提前撤回。只查询时申请 `["read"]`。令牌由宿主管理，模型只接触工具参数和结果。

把以下配置合并到 Pi 的 `~/.pi/agent/mcp.json`。使用 `pi mcp list` 检查发现结果。选择 `deferred` 可以按需搜索工具。使用 Pi 1.12.0 验收时应启用内置 MCP 扩展。

```json
{
  "mcpServers": {
    "innograd": {
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {"Authorization": "Bearer ${INNOGRAD_MCP_TOKEN}"},
      "exposure": "deferred"
    }
  }
}
```

仅支持 stdio 的宿主可在 `backend/` 运行 `uv run --locked python -m app.mcp.stdio`，环境中设置 `INNOGRAD_MCP_URL` 和 `INNOGRAD_MCP_TOKEN`。服务地址使用 HTTPS 或本机回环地址。远端接口支持 `2026-07-28` 的 `server/discover`，兼容 `2025-11-25`、`2025-06-18`、`2025-03-26` 的 `initialize`。角色和令牌范围决定 `tools/list` 的结果。

校方 OAuth 接入需共同配置 `MCP_OAUTH_ISSUER`、`MCP_OAUTH_AUDIENCE`、`MCP_OAUTH_JWKS_URL` 和 `MCP_OAUTH_CLIENT_IDS`。用 `MCP_PUBLIC_BASE_URL` 指定对外 HTTPS 根地址。管理员核验身份后，在 `mcp_subject_mappings` 中为 issuer 和 subject 绑定校内用户、角色，启用映射并明确是否授权写入。客户端使用校方签发的 RS256 JWT 访问令牌，资源发现地址为 `/.well-known/oauth-protected-resource/mcp`。

## Bot 附件转交

1. 宿主验证消息发送人，选用该用户的凭据。调用 `prepare_upload`，可附文件清单。每个写操作传 `idempotency_key`，建议由渠道、事件 ID 和动作组成，最多 100 字符。重试同一操作时沿用原键和参数。
2. 对每个附件，宿主用相同的 Bearer 令牌向受信服务上的 `file_upload_url` 发送 multipart `file` 字段，可附 `size` 和 `sha256`。文字客户端可直接向本人展示 `upload_url`。每批最多 30 个文件，单文件 50 MiB，合计 200 MiB。
3. Agent 调用 `get_upload` 核对文件，再调用 `start_intake`，传 `upload_id`、`file_ids` 和 `purpose`。可选 `auto`、`student_records`、`paper`、`preview`。宿主直接传原件，模型按需调用 `get_file_analysis`、`get_evidence` 查看出处。
4. 用 `get_job` 查看进度。遇到 `needs_input`，向本人核实后调用 `resolve_item`，传 `job_id`、`key`、当前 `expected_version` 和 `answer`。例如 `{"contribution":"我负责统计分析。"}`。指定学号用 `student_number`。补充结果由 Worker 更新。失败项用 `retry_items` 重试。
5. 论文建议可用 `propose_changes` 逐项提交字段值、原文、附件和页段。正式提交调用 `submit_for_review`，传 `submission_id` 和当前 `expected_version`。用户在登录状态下打开返回的 `confirmation_url`，核对后批准或拒绝。Agent 用 `get_confirmation` 查询回执。每个确认请求有效 15 分钟。
6. 学生用 `request_grant_change` 为指定工作稿授予或撤回代看、代填、代交权限。代办人使用 `list_grants` 查找有效授权。正式代交也需要可信确认。

## 并发与恢复

使用 PostgreSQL 和共享原件目录运行多进程 MCP API。以下命令关闭同进程内置教师对话，教师原有对话服务可独立以单进程运行。每进程 `MCP_MAX_INFLIGHT` 默认 12，总接纳上限是该值的三倍。等待执行超过 500 毫秒或达到接纳上限时，接口返回 HTTP 503 和 `Retry-After`。PostgreSQL 每进程默认保留最多 12 条连接，最多临时增加 3 条。通过 `DB_POOL_SIZE` 和 `DB_MAX_OVERFLOW` 调整，连接预算需计入全部 API 与 Worker 进程。独立收件 Worker 按租约领取任务，执行令牌用于隔离过期 Worker。

```sh
MCP_ONLY=1 uv run --locked python -m uvicorn app.main:app --host 127.0.0.1 --workers 4
uv run --locked python -m app.worker --intake-only
```

迁移会按原用户 ID 回填已有学号档案。缺学生资料的旧账号保留原有读取路径。无账号新生可先建档，后续由管理教师确认账号绑定。切回旧版本时先停止写入，保留新库及原件快照，再恢复升级前匹配的数据库和文件备份。降级会移除新增表。

## 复验

Pi 脚本使用合成材料和临时 SQLite 数据库。模型从 `PI_MODEL` 或脚本默认值读取。第一个场景由 Pi 通过 HTTP 创建批次，再以 stdio 找回论文任务并发起提交，测试宿主以学生会话确认。第二个场景从学校工作台接口上传单份录用 PDF，由 Pi 补个人贡献。压测单独使用已迁移的空 PostgreSQL 测试库，写入合成账号、查询记录和一条学生档案。

```sh
uv run --locked python -m benchmarks.mcp_pi
uv run --locked python -m benchmarks.mcp_pi --single-paper
uv run --locked python -m benchmarks.mcp_load
uv run --locked python verify_local.py --python
```

压测前设置 `MCP_BENCHMARK_DATABASE_URL`。脚本在回环地址上交替测量旧教师接口和统一入口的 `list_students`，逐次核对结果与数据库查询记录，再向 4 个 API 进程并发重放同一个建档请求。吞吐和延迟只覆盖 HTTP、鉴权、工具执行和数据库读写。
