# 将 InnoGrad 教师成果查询接入 DSH

本文适用于独立 DSH 客户端。主站内置的 DSH 由 InnoGrad 启动，使用每轮授权和 A2UI。主站部署请按 [Agent 接入与联调](Agent接入与联调.md)操作。

配置 DeepSeek Harness（DSH）后，教师可以查询指导学生的论文、软件著作权、科研项目、竞赛与获奖、学术交流和奖学金申请。论文和奖学金申请支持分组统计，教师也可以查看学生画像。

独立客户端使用 MCP Streamable HTTP。DSH 只需要 InnoGrad MCP 地址和当前教师的 Bearer token。对话记录由 DSH 保存，InnoGrad 每次查询都会重新校验登录状态和教师权限。

论文查询可用通用工具 `query_papers`，也可用以下三个专用工具。其余四类成果分别使用对应的列表工具。

- `summarize_papers` 用于统计论文记录数、学生数和分组结果。
- `list_papers` 用于分页列出论文记录或去重学生。
- `get_student_portrait` 用于查看单个学生的画像和论文原件。

独立 DSH 客户端显示文字、Markdown 表格和原件链接。后端返回的分组结果已经包含下一次查询所需的筛选条件，但当前 DSH 通用 MCP 客户端不会把这些条件显示成按钮。因此，教师不能点击统计分组直接查看对应论文。要实现这个交互，需要 DSH 提供自定义结果卡或前端扩展。

## 准备连接信息

准备以下信息。

- 一个可以访问 InnoGrad 的 DSH 环境。官方 DSH `0.2.2-rc.5` 支持本指南使用的配置。
- InnoGrad MCP 地址，例如 `https://<InnoGrad域名>/api/v1/teacher-agent/mcp`。
- 当前教师登录 InnoGrad 后得到的 `session` 值。

MCP 地址必须同时满足两个条件。

- DSH 运行环境可以访问该地址。
- 教师使用 DSH Web 时，浏览器可以访问该地址对应的 InnoGrad 域名。

## 配置 MCP 客户端

把教师 token 放入启动环境变量。不要把真实 token 写入 patch 文件、仓库或对话。

```sh
export INNOGRAD_MCP_URL='https://<InnoGrad域名>/api/v1/teacher-agent/mcp'
export INNOGRAD_TEACHER_TOKEN='<当前教师的session值>'
```

创建 `innograd-mcp.patch.yml`。

```yaml
- insert:
    - id: mcp-innograd
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: innograd
        transport: streamable-http
        url: !!js process.env.INNOGRAD_MCP_URL
        headers:
          Authorization: !!js '`Bearer ${process.env.INNOGRAD_TEACHER_TOKEN}`'
```

如果项目已有 DSH patch 文件，把 `mcp-innograd` 插件加入现有 `insert` 列表。不要重复创建相同的 `id`。

在教师专用的 DSH Web 实例中，可以在同一 patch 中加入以下标准会话配置。教师按姓名或学号提问，DSH 使用上面注册的 MCP 查询，在答复里展示画像页链接。这个配置会替换该实例标准模式的插件列表。

```yaml
- id: preset-standard
  config:
    id: standard
    order: 1
    plugins:
      - id: persona
        name: '@deepseek-ai/dsh-persona'
        config:
          prefix: >-
            你是教师的研究生培养助手。根据当前查询结果回答。教师询问画像时，附上本次返回的画像页链接。
            对未涵盖的数据说明范围；查不到指定学生时，请教师澄清。
            奖学金按申请标题分组时，从同一个分组的 tasks 数组逐项读取任务和份数。
            教师指定完整竞赛奖项时，首次调用 list_competitions 就须传入 award_level 和其他筛选条件。
            指定奖项结果为空时报告零条。
```

启动 DSH Web。

```sh
dsh web --patch ./innograd-mcp.patch.yml
```

启动后，在 DSH 的 MCP 工具列表中确认出现以下工具。

- `query_papers`
- `summarize_papers`
- `list_papers`
- `get_student_portrait`
- `list_software_copyrights`
- `list_research_projects`
- `list_competitions`
- `list_academic_exchanges`
- `summarize_scholarships`
- `list_scholarships`

Pi 与 DSH 共用这份工具清单。Pi 使用单轮授权，DSH 用教师登录凭据。查看清单不代表已获数据权限。每次调用都要提供完整条件。比如 `query_papers` 接收 `{"spec":{"operation":"aggregate","group_by":["degree"]}}`。追问时由智能体决定保留哪些条件，服务端不沿用上一次查询。

## 验证统计和追问

在一个新对话中发送第一句问题。

```text
2026 年我指导的学生有多少条论文申报记录，涉及多少名学生？
```

DSH 应调用 `summarize_papers`，并传入完整参数。

```json
{
  "year": 2026
}
```

继续在同一对话中发送追问。

```text
只看博士生
```

DSH 应保留上一轮的 `year`，并调用 `summarize_papers`。

```json
{
  "year": 2026,
  "degree": "博士"
}
```

发送论文列表请求。

```text
列出这些论文
```

DSH 应调用 `list_papers`，并保留年份和学位条件。

```json
{
  "year": 2026,
  "degree": "博士",
  "subject": "paper"
}
```

核对以下内容。

- 第一次回答包含论文记录数和涉及学生数。
- 第二次回答只统计博士生。
- 第三次调用仍然包含 `year=2026` 和 `degree=博士`。
- 列表中的每条论文包含学生信息、审核状态和 `files`。

## 统计奖学金申请并查看名单

例如，教师想知道「2026-2027 批次有多少名学生申报奖学金，其中有多少份还在待审」。调用 `summarize_scholarships`，在 `tools/call` 的 `params` 中传入批次和分组维度。

```json
{"name": "summarize_scholarships", "arguments": {"period": "2026-2027", "group_by": "review_status"}}
```

从 `metrics` 读取申请份数和去重申请学生数。同一学生在两个任务各提交一份申请，合计为两份、一人。同一份申请补交新版本仍计一份。各组内分别去重，跨组学生会在多个组出现。

从 `breakdown` 中选择待审组。将该组 `drilldown.tool` 作为下一次 `tools/call` 的 `name`，将 `drilldown.arguments` 原样作为 `arguments`。下面是待审组的调用示例。

```json
{"name": "list_scholarships", "arguments": {"period": "2026-2027", "review_status": "pending_review", "subject": "application"}}
```

要看同一批次的去重学生名单，传 `subject: "student"`。`pagination.total` 此时按学生计数。

```json
{"name": "list_scholarships", "arguments": {"period": "2026-2027", "subject": "student", "page": 1, "page_size": 20}}
```

两个工具均支持 `period`、`task_id`、`keyword`、`title`、`review_status`、`degree`、`grade` 和 `major`。`keyword` 匹配申请标题或任务标题中的关键词。要统计同一任务下各奖项分别有多少人申请，使用 `group_by: "title"`。该分组按学生填写的完整标题下钻，可区分名字相近的奖项。

按任务、学位、年级或专业统计时，将 `group_by` 设为 `task`、`degree`、`grade` 或 `major`。任务分组使用 `task_id` 下钻，同名任务也能分别查看。

## 查询软件著作权、科研项目、竞赛与获奖、学术交流

按类别选择工具。四个工具都接受 `keyword`（名称包含的文字）、`degree`、`grade`（入学年级）、`major`、`review_status`、`page` 和 `page_size`。按自然年查时传 `year`。按日期范围查时同时传 `date_from` 和 `date_to`，包含首尾两日。每次调用传入本次查询需要的全部条件。

| 工具 | `year` 和日期范围匹配的字段 | 本类专属筛选条件（精确匹配） |
| --- | --- | --- |
| `list_software_copyrights` | 登记日期 `registration_date` | `registration_status`（`unregistered`、`applying`、`registered`）、`registration_number`（登记号） |
| `list_research_projects` | 阶段完成日期 `completion_date` | `student_role`（`lead`、`core_member`、`participant`、`other`） |
| `list_competitions` | 获奖日期 `award_date` | `award_level`（表单填写的奖项，如 `国家级一等奖`）、`organizer`（主办方） |
| `list_academic_exchanges` | 活动开始日期 `activity_date` | `participation_mode`（`attend`、`talk`、`poster`、`practice_task`） |

例如，查 2026 年以核心成员身份完成的项目阶段成果，向 MCP 发送 `tools/call` 并传入以下 `params`。

```json
{"name": "list_research_projects", "arguments": {"year": 2026, "student_role": "core_member"}}
```

默认查询当前有效归档。传入 `review_status: "pending_review"` 可以查看待审的最新提交版本。省略日期条件时也会返回符合其他条件的无日期记录，例如正在申请登记的软著。

## 查询学生画像和原件

从论文列表中选择一名学生，然后发送以下问题。

```text
查看这名学生的画像和原件
```

如果 DSH 已经知道学生 ID，应调用 `get_student_portrait` 并传入 `student_id`。

```json
{
  "student_id": "<列表中的student_id>"
}
```

也可以按姓名或学号查询。

```json
{
  "student_name": "<学生姓名>"
}
```

```json
{
  "student_number": "<学生学号>"
}
```

姓名匹配到多名学生时，工具返回 `candidates`。让教师根据候选中的学号选择学生，再用选中的 `student_id` 重新调用工具。

教师可以直接问「明天要和这名学生谈一谈，帮我看看最近的成长情况」。`portrait.portrait_url` 打开该生的成长画像，`records[].files[].download_url` 下载支撑某条成果的原件。浏览器需要登录同一个有指导权限的 InnoGrad 教师账号，打开链接时服务端会重新核对权限。

如果客户端代码自己下载文件，请使用当前教师的 Bearer token 发起 `GET` 请求。

## 检查权限边界

使用当前教师账号查询一名不在其指导范围内的学生。

```json
{
  "student_id": "<范围外学生ID>"
}
```

工具应返回 `NOT_FOUND`。不要根据错误响应推断该学生是否存在。

指导关系被撤销后，InnoGrad 会按当前权限处理新的 MCP 查询、原件下载和画像链接。普通 DSH 接入由 DSH 自身存储和回放旧对话，也会将旧消息用于后续模型请求。

需要撤权后收回历史查看和模型上下文权限的教师场景，应使用固定版本的教师入口。入口实时校验当前指导范围，范围发生变化时在原 Web 地址切换到干净的 DSH 上下文。教师可以重新查询当前授权数据。原对话日志仍由服务操作方保管。[教师入口部署说明](../tools/dsh-teacher/README.md)

## 处理常见错误

| 现象 | 处理 |
| --- | --- |
| 工具列表不完整 | 核对后端版本和 `/api/v1/teacher-agent/mcp` 地址，重新加载客户端工具清单。 |
| 返回 `401` | 重新登录 InnoGrad，更新 `INNOGRAD_TEACHER_TOKEN`，然后重启 DSH。 |
| 返回 `403` | 确认 token 对应的账号角色是教师或管理教师。 |
| 追问没有保留年份或学位 | 查看 `tools/call` 的 `arguments`。DSH 每次调用都必须传入完整筛选条件。 |
| 原件点击返回 `401` | 在同一个浏览器中登录 InnoGrad。DSH 的 MCP Bearer header 不会自动附加到浏览器点击请求。 |
| 原件点击返回 `404` | 确认教师仍有权查看该学生的申报，且附件已随某个版本提交。待审版本的附件也可以下载。 |

## 读取 MCP 返回值

程序化客户端从 `structuredContent` 读取业务 JSON。

- `summarize_papers` 返回 `metrics`、`breakdown` 和 `data_as_of`。
- `list_papers` 返回 `items`、`pagination` 和每条记录的 `files`。
- `get_student_portrait` 返回 `portrait`，重名时返回 `candidates`。
- `summarize_scholarships` 的 `metrics` 分别用 `application_count` 表示申请份数、`applicant_count` 表示去重学生数。`breakdown` 中每组的 `record_count` 和 `student_count` 使用相同口径。按申请标题分组时，`breakdown[].tasks` 逐项列出所属任务的 `task_id`、`task_title` 和 `record_count`。同一申请标题可对应多个任务，未关联任务的 `task_id` 和 `task_title` 为 `null`。
- `list_scholarships` 默认列出每份申请最近一次提交的版本，涵盖待审、退回、已通过和已归档。申请明细中的 `title` 是学生提交的标题，`task_title` 和 `period` 标明所属任务与批次。`total` 是该版本的核定总分，未核定时为 `null`。`files[].download_url` 指向该版本的附件。按学生查询时，`items[].applications` 保留该生符合条件的全部申请明细。
- 其余四个列表工具返回 `items` 和 `pagination`。用 `items[].title` 显示成果名称，用 `submission_id` 和 `version_id` 核对申报与版本。业务日期和专属字段也在该条记录中。仅用公示链接作证明的竞赛可读取 `publicity_url`，学术交流的活动链接位于 `reference_url`。

`content[0].text` 是同一份结构化 JSON 的序列化文本，适合只读取文本内容的客户端。DSH 不需要安装 `teacher-query-planner`。该 skill 继续供原 Pi 入口使用。
