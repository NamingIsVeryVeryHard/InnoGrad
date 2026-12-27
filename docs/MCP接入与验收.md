# InnoGrad MCP 接入与验收

Pi 等 Agent 和 Bot 通过 Streamable HTTP 调用 `POST /mcp`，也可通过本地 stdio 转发。导师和管理教师可以成批登记学生材料，学生可以预填论文申报表。换客户端后，用同一账号调用 `list_jobs` 即可找回任务。

## 启动

以下后端命令从 `backend/` 执行。已有数据库先备份数据库和 `FILE_ROOT`。API 和 Worker 使用相同的 `DATABASE_URL` 与 `FILE_ROOT`。按主 README 构建前端并准备测试账号。

```sh
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在另一个终端启动 `uv run --locked python -m app.worker`。配置客户端授权后，在对话中把文件发给 Agent。接收附件的客户端负责传输原件，Worker 负责读取正文并生成处理结果。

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

## 客户端如何转交附件

1. 客户端核实消息发送人并选用本人的凭据。Agent 调用 `prepare_upload`，可附文件清单。每次写入都要传 `idempotency_key`，可用渠道、事件 ID 和动作组成，最多 100 字符。重试同一操作时沿用原键和参数。
2. 客户端用同一 Bearer 令牌向受信服务上的 `file_upload_url` 逐个发送 multipart `file`，可附 `size` 和 `sha256`。只支持文字的客户端可以向本人展示 `upload_url`，由本人登录上传。每份最多 50 MiB，每批合计最多 200 MiB。
3. Agent 调用 `get_upload` 核对文件，再调用 `start_intake` 并传入 `upload_id`。教师登记材料用 `purpose="portfolio"`，每批最多 100 份。省略 `file_ids` 即选中该批已上传的全部文件。管理教师直接导入名单用 `student_records`，学生预填论文用 `paper`，仅解析用 `preview`。这三种用途须列出 `file_ids`，每批最多 30 份。

使用默认的 `auto` 时须传入 `file_ids`。导师上传的材料进入登记预览。管理教师上传的文件中有文档、图片或文件总数超过 30 份时，也会进入登记预览。管理教师仅上传 30 份以内的 CSV 或 XLSX 时，系统按名单导入。成绩单或成果清单建议显式选择 `portfolio`。

## 教师批量登记材料

老师可以发出这样的指令。

> 请把这些学生的论文、录用通知、简历和报告按人整理好。先告诉我哪些材料重复了，哪些需要我确认。合著论文请列出学生和署名顺序。

管理教师可以把 CSV 或 XLSX 名单和证明放在同一批。系统先按学号和姓名匹配档案，名单中的新生可以先建档、后绑定账号。导师可以为指导范围内已有档案的学生登记成果。系统也能识别开题报告、中期报告、实践证明、获奖证书和成绩单。

1. 用 `get_job` 查看处理进度。Worker 完成解析后，调用 `preview_import(job_id, summary_only=true)` 查看各类数量和前 10 个待核对项。表格按行处理，一份文件可以产生多项。用 `action="review"` 和 `offset` 翻页。需要追溯时，按 `key` 调用 `classify_materials`、`match_students` 或 `extract_material_data` 查看分类、候选学生和原文依据。
2. 向老师核实后，调用 `resolve_conflicts`，传入 `job_id`、当前 `expected_version` 和 `resolutions`。每项以预览中的 `key` 定位。用 `student_numbers` 指定一名或多名学生，用 `skip=true` 跳过整项，用 `omit_fields` 忽略个别字段。补充的 `fields` 必须能在该材料原文中定位。
3. 调用 `apply_import`，传入 `job_id` 和上一步返回的 `version` 作为 `expected_version`。系统只登记已就绪的项目，保留待核对项。管理教师的预览中，`profile_updates` 列出简历和报告能补齐的学籍空项。若档案或成果在预览后发生变化，读取最新版本，调用 `resolve_conflicts` 并传空数组 `resolutions=[]` 重算预览。
4. 用 `get_student_portfolio` 按学号或档案 ID 查看成果、署名和来源。合著论文可关联多名学生，每人按自己的权限查看。学生正式申报时另行确认送审。
5. 老师要求撤销时，用 `get_import_history` 核对批次和版本，再调用 `rollback_import`。系统撤回本批登记的关联，还原本批补齐且之后未改动的字段。新建档案如已绑定账号、被人工修改或被其他记录引用，系统会保留该档案。用 `get_receipt` 查询处理记录。

## 学生预填论文与确认送审

1. 用 `get_job` 查看进度。遇到 `needs_input`，向本人核实后调用 `resolve_item`，传入 `job_id`、`key`、当前 `expected_version` 和 `answer`，例如 `{"contribution":"我负责统计分析。"}`。Worker 更新结果后可继续办理。失败项用 `retry_items` 重试。
2. 用 `propose_changes` 逐项提交字段值、原文、附件和页段。正式提交调用 `submit_for_review`，传入 `submission_id` 和当前 `expected_version`。学生登录后打开返回的 `confirmation_url`，核对后批准或拒绝。Agent 用 `get_confirmation` 查询回执。每个确认请求有效 15 分钟。
3. 学生用 `request_grant_change` 为指定工作稿授予或撤回代看、代填、代交权限。代办人使用 `list_grants` 查找有效授权。代办人确认送审时，系统会再次核验代交授权和附件。

## 并发与恢复

使用 PostgreSQL 和共享原件目录运行多进程 MCP API。以下命令关闭同进程内置教师对话，教师原有对话服务可独立以单进程运行。每进程 `MCP_MAX_INFLIGHT` 默认 12，总接纳上限是该值的三倍。等待执行超过 500 毫秒或达到接纳上限时，接口返回 HTTP 503 和 `Retry-After`。PostgreSQL 每进程默认保留最多 12 条连接，最多临时增加 3 条。通过 `DB_POOL_SIZE` 和 `DB_MAX_OVERFLOW` 调整，连接预算需计入全部 API 与 Worker 进程。独立收件 Worker 按租约领取任务，执行令牌用于隔离过期 Worker。

```sh
MCP_ONLY=1 uv run --locked python -m uvicorn app.main:app --host 127.0.0.1 --workers 4
uv run --locked python -m app.worker --intake-only
```

迁移会按原用户 ID 回填已有学号档案。缺学生资料的旧账号保留原有读取路径。无账号新生可先建档，后续由管理教师确认账号绑定。切回旧版本时先停止写入，保留新库及原件快照，再恢复升级前匹配的数据库和文件备份。降级会移除新增表。

## 复验

Pi 脚本使用合成材料和临时 SQLite 数据库。模型从 `PI_MODEL` 或脚本默认值读取。`mcp_portfolio` 生成 30 名学生的 49 份 PDF、49 份 DOCX 和 2 份 CSV，再打乱文件顺序。Pi 创建批次，测试宿主上传原件。Pi 读取预览，根据脚本提供的教师答复处理四项疑问，然后登记并撤销。脚本核对 92 项成果和 93 条学生关联，检查作者顺序、原件、重复请求及撤销后的人工修改。换用 `--seed` 可以改变文件顺序。

`mcp_pi` 验证批量建档和论文申报。Pi 通过 HTTP 创建批次，再以 stdio 找回论文任务并发起提交，测试宿主以学生会话确认。加 `--single-paper` 后，宿主通过 MCP 创建任务并上传单份录用证明，Pi 找回任务并按学生回复补充个人贡献。

```sh
uv run --locked python -m benchmarks.mcp_portfolio --seed 762026
uv run --locked python -m benchmarks.mcp_pi
uv run --locked python -m benchmarks.mcp_pi --single-paper
uv run --locked python -m benchmarks.mcp_load
uv run --locked python verify_local.py --python
```

压测前把 `MCP_BENCHMARK_DATABASE_URL` 指向已完成迁移的空 PostgreSQL 测试库。脚本写入合成账号和档案，在回环地址上交替测量旧教师接口和统一入口的 `list_students`，逐次核对结果与数据库查询记录，再向 4 个 API 进程并发重放同一个建档请求。吞吐和延迟只覆盖 HTTP、鉴权、工具执行和数据库读写。
