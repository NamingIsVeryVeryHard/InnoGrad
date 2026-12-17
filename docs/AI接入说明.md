# 校内 / 自部署 AI Agent 接入说明

## 当前能力

正式提交会创建绑定冻结版本的初审任务。Worker 解析原件并执行规则检查。默认 `AI_MODE=rules` 在本机运行，页面显示“未调用语言模型”。启用模型后，Worker 才会向配置的服务发送审核请求。人工审核流程由复核教师决定。启用 `REVIEW_WORKFLOW=agent` 时，服务端可依据当前版本的有效报告决定普通材料是否通过，执行失败则转交机构处理。奖学金与中期考核由指定教师核定。

初审直接提取 PDF 原生文本和 DOCX 段落。文字不足的 PDF 页、PNG 和 JPEG 由本机 RapidOCR 子进程识别。关闭 `OCR_ENABLED`（设为 `0`）、依赖缺失或识别质量不足时，详情会列出相应限制。显式材料整理接口另用 Tesseract 识别扫描页。

## 教师助手接入运行引擎

在 API 和 Worker 所在主机上部署同一个引擎。已验证 Linux、Node.js 24 和以下固定版本。选择一组命令执行。使用受限服务账号，模型网关须获准同时处理教师查询与审核材料。

```sh
AGENT_HOME="$HOME/.local/share/innograd-agent"
npm install --prefix "$AGENT_HOME" @earendil-works/pi-coding-agent@1.10.0
export AI_MODE=pi
export PI_BIN="$AGENT_HOME/node_modules/.bin/pi"
```

```sh
AGENT_HOME="$HOME/.local/share/innograd-agent"
npm install --prefix "$AGENT_HOME" @deepseek-ai/dsh@0.3.0-rc.3
export AI_MODE=dsh
export DSH_BIN="$AGENT_HOME/node_modules/.bin/dsh"
```

在同一环境启动服务，或将所选程序绝对路径和模式写入 `backend/.env`。API 和 Worker 读取同一组配置。部署时选定，不开放会话内切换，也不自动换供应商。

| 参数 | 用途 |
| --- | --- |
| `AI_BASE_URL` | 模型网关。OpenAI 兼容服务通常以 `/v1` 结尾。不要填写工作区或 Agent 地址 |
| `AI_MODEL`、`AI_API_KEY` | 模型标识和服务端密钥 |
| `AI_API` | 默认 `openai-completions`，也支持 `openai-responses`、`anthropic-messages`。未设置时可读取旧 `PI_API` |
| `TEACHER_AGENT_MCP_URL` | 仅教师 API 需要。例如 `http://127.0.0.1:8000/api/v1/teacher-agent/mcp`。回调必须到达签发令牌的同一个进程，只支持一个 API 实例及一个 API Worker |

按[运行说明](教师助手运行说明.md)启动工作台，以教师身份打开 Agent。右上角「更多」可查看历史、运行记录、当前引擎和本人偏好。浏览器只接收已验证的结果。连接和授权由服务端管理。

## 材料审核

`backend/app/harness/runtime.py` 为教师对话和审核提供共同入口。审核进程不获得教师凭据、MCP、文件或 Shell 工具。按批次发送冻结表单、要求、原文片段和输出契约，由服务端按 source_id 回填原文和位置。模型返回损坏 JSON 时可在剩余时限内重试一次。已排队任务如果发现模式、地址、模型或协议改变，拒绝继续发送。

`REVIEW_WORKFLOW` 独立决定人工复核或自动审批策略。年度报告沿用原核验与裁决流程。奖学金、中期考核评分及材料整理使用各自的独立配置。保留 `AI_MODE=rules` 时不启用教师 Agent，也不向模型发送审核材料。

## 配置校内模型

将 `backend/.env.example` 复制为 `backend/.env`，按实际服务配置，重启 API 和 Worker。`.env` 被 Git 忽略；密钥不填写在前端和聊天中。

兼容 Chat Completions 的校内或自部署模型：

```dotenv
AI_MODE=chat
AI_BASE_URL=https://学校实际模型域名/v1
AI_MODEL=学校实际模型名
AI_API_KEY=在本机填写
```

程序请求 `{AI_BASE_URL}/chat/completions`，使用 `messages` 和 `response_format: {"type":"json_object"}`。服务须支持这一契约；不兼容时需要按服务文档调整适配器，而非直接认为接入成功。无需 API Key 的内部服务可以不设置 `AI_API_KEY`。

普通材料使用原生 InnoAgent 时，在服务端安装 [submission-review](../backend/skills/submission-review/SKILL.md)，配置可用的模型，并启用审核工作区的只读权限。InnoGrad 的 API 和 Worker 使用 `AI_MODE=innoagent`，`AI_BASE_URL` 指向原生服务；自动审核流程另设 `REVIEW_WORKFLOW=agent`。Worker 创建独立工作区和会话，上传冻结材料与输出格式，通过 `/api/chat/stream` 收取报告，再清理会话与工作区。连接地址、模型配置或时限改变后，需要对同一材料版本新建重试作业，历史作业保留原配置与结果。

同一实例需要为奖学金和中期考核评分时，保留普通材料的 `AI_MODE=innoagent`，另设 `ASSESSMENT_MODEL_BASE_URL` 和 `ASSESSMENT_MODEL_NAME`。前者填写模型 API 的基址（通常以 `/v1` 结尾）。专项 Worker 向该服务的 `/chat/completions` 发送评分请求。如果该网关要求认证，再设置 `ASSESSMENT_MODEL_API_KEY`。未设置专项密钥时，请求不带 Authorization。作业在入队时记录协议、地址和模型，密钥在执行时读取。切换到 `innoagent` 后，仅当旧专项 Chat 作业的冻结地址匹配当前专项地址时，Worker 才发送专项密钥。旧普通 Chat 作业和旧 `/review` 作业不会收到新原生密钥。若旧端点要求认证，可在切换前执行完待处理作业，或在切换后按新配置重审同一冻结版本。

显式材料整理在学生或教师确认后调用模型，返回带原文位置的材料包。使用原生 InnoAgent 审核普通材料时，需为整理流程独立配置 `MATERIAL_MODEL_BASE_URL`、`MATERIAL_MODEL_NAME` 和 `MATERIAL_MODEL_API_KEY`（也可使用 `MODEL_*` 对应配置）。整理默认以 `MATERIAL_MODEL_STREAM=1` 接收流式回答。仅支持非流式响应的服务可设为 `0`。流式请求总时限为 240 秒，非流式为 120 秒。

如果学校部署的是实现 `POST /review` 的独立审核服务，使用以下配置。

```dotenv
AI_MODE=agent
AI_BASE_URL=https://学校实际Agent域名
AI_API_KEY=在本机填写
```

程序向 `{AI_BASE_URL}/review` POST 以下结构：

```json
{
  "schema_version": "1.0",
  "instruction": "服务端固定的审核边界说明",
  "input": {
    "version_id": "提交版本UUID",
    "form": {"title": "示例论文"},
    "requirements": {"version": "paper-1", "review_policy": "manual_all"},
    "blocks": [
      {"file_id": "文件UUID", "page_number": 1, "paragraph_id": null, "text": "论文已录用"}
    ],
    "limitations": [],
    "output_schema": {}
  }
}
```

`output_schema` 实际发送完整的 `AgentResult` JSON Schema，以上空对象只为缩短示例。请求不携带对象存储键、服务器路径、账号密码或学生全量历史。业务表单中包含的信息及限定长度正文会被发送至配置的服务，因此真实材料接入须使用学校批准的地址。

Agent 响应必须为以下 JSON；Chat 模式则将同样 JSON 放在 `choices[0].message.content` 字符串中：

```json
{
  "checks": [
    {
      "rule_id": "PAPER_STATUS_CONSISTENCY",
      "conclusion": "compliant",
      "severity": "info",
      "explanation": "指定证明中存在录用表述，仍需教师核对其真实性和归属。",
      "evidence": [
        {"file_id": "文件UUID", "page_number": 1, "paragraph_id": null, "quote": "已录用"}
      ],
      "suggestion": "核对论文标题、作者及通知来源。",
      "limitations": []
    }
  ]
}
```

枚举：

- `conclusion`：`compliant`、`non_compliant`、`unable_to_determine`、`not_applicable`。
- `severity`：`blocking`、`suggestion`、`info`。
- PDF 使用从 1 开始的物理页码；DOCX 使用 `paragraph_id=p-N`，页码为空，不伪造 Word 分页。

模型作出符合或不符合结论时必须提供证据，文件、页码/段落及摘录必须在本次实际发送的文本中匹配。包外引用、虚构摘录、结构错误将导致任务失败，不会成为有效结果。模型语义判断准确性仍需独立标注评测。

## 网络与运行限制

- 默认允许 HTTPS 和本机 HTTP 服务。如学校批准的内网服务仅提供 HTTP，显式设置 `AI_ALLOW_INTERNAL_HTTP=1`；只在受控内网使用。
- 地址只能由服务端配置提供，材料和模型输出中的 URL 不会被当作工具调用执行；不跟随 HTTP 重定向。
- 普通材料的 Chat 和 `/review` 请求超时为 60 秒，连接超时为 10 秒。原生 InnoAgent 审核默认总时限为 360 秒，可通过 `AI_TIMEOUT_SECONDS` 设为 30 至 450 秒。超时后另给会话中止和清理预留时间。发送正文最多约 60000 字符，截断以局限说明显示。当前原生 PDF 解析最多 200 页。
- 每个作业保存版本、输入摘要、规则/解析/提示词版本和模型标识；密钥不写入作业配置。
- 运行中的任务使用 10 分钟租约和执行令牌；中断后最多领取 3 次。取消或旧执行者的迟到结果不会写回。
- 模型异常/输出错误不会自动无限重试，可从界面“重新执行当前版本初审”创建新运行；过期租约恢复不等于外部调用精确执行一次。
- 初审的 RapidOCR 子进程最多处理 30 页，时间预算为 120 秒。跨 Worker 模型限流和正式质量评测仍待完成。

## 接入验收步骤

1. 先使用合成/脱敏材料验证 DNS、TLS、认证、模型名和响应格式。
2. 提交一份有原生文本的 PDF 或 DOCX，确认页面出现实际模型模式与任务成功结果。
3. 核对证据位置及原文，记录模型输出和人工结论；输出合法不能代替语义质量评测。
4. 验证超时、错误响应、包外证据和取消后的迟到输出；人工审批应始终可继续。
5. 按开发计划 AI-06 组织独立样本评测，再决定是否启用真实业务辅助审核。

隔离环境已用合成材料实测原生 InnoAgent 和 `ecnu/ecnu-qwen-flash` 网关。年度报告原生初审完成后转交机构复核，奖学金和中期考核通过独立的 Chat Completions 连接完成评分。学校 InnoSpark 生产部署和模型判断准确率仍待验证。各流程的样本、首次失败和复测结果见[业务验收与待修项](业务验收与待修项.md)。
