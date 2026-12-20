# InnoGrad 研究生培养管理系统技术架构

## 0. 文档信息

本文说明 InnoGrad 项目组在代码版本 `7fdb204` 中采用的技术方案。章节沿用[课程课件](https://bettermorn.github.io/IntelligentSWEPractice/courseware/)第 63 页给出的 [Web 智能体技术架构模板](https://github.com/bettermorn/AIAgent/blob/main/docs/architecture.md)，按[健康智能助手示例](https://github.com/bettermorn/AIAgent/blob/main/code/IndustryAgent/HealthAssistant/HealthAssistant-%E6%8A%80%E6%9C%AF%E6%96%B9%E6%A1%88.md)的方式说明各层输入、输出和失败处理。

[便携版架构说明](../../InnoGrad-portable-20261104/docs/software/architecture.md)记录了 2026 年 11 月的单机演示方案。本文按当前源码说明年度报告分流、教师查询和材料试算。第 12 节保留第三周的两周自学计划，方便对照最初的选型问题。

## 1. 项目概述

学生提交年度报告、论文、软件著作权、科研项目、竞赛获奖和学术交流材料，也可参加奖学金评审与中期考核。导师在指导范围内查看材料、核对疑点、评定分数和查询成果。管理教师按权限处理任务与争议。系统依据提交版本、审核决定和归档记录展示成长画像及预警。

架构要解决一个具体问题。学生补交材料、教师裁定和模型返回结果可能同时发生。每个审核结果都必须能指回当时的材料，旧任务不能改变新版本的结论。

## 2. 开发与运行环境

| 部分 | 当前选择 | 选择依据 |
| --- | --- | --- |
| 浏览器端 | React 19、Vite 7、Chart.js 4 | Vite 同时构建业务工作台与联调台。两个入口复用教师对话组件，现有业务页面仍由 JavaScript 模块渲染。 |
| 服务端 | Python 3.11 或 3.12、FastAPI 0.162.0、Pydantic 2.14.1、Uvicorn 0.54.0 | API、材料解析与任务进程共享 Python 数据模型。请求和模型输出都能校验字段类型与取值范围。 |
| 持久化 | SQLAlchemy 2.1.6、Alembic、默认 SQLite | 本机演示可直接使用文件数据库。Alembic 管理表结构变更。切换 PostgreSQL 仍需单独验证并发写入和恢复流程。 |
| 材料处理 | pypdf 6.21.4、RapidOCR 1.4.4、pypdfium2 5.15.2 | 文本页可保留原文，扫描页可在本机识别。识别进程有时间与页数限制。 |

Python 版本范围与依赖见 [pyproject.toml](../../backend/pyproject.toml) 和[后端锁文件](../../backend/requirements.lock.txt)。前端依赖与构建命令见 [package.json](../../frontend/package.json)。

## 3. 总体架构

```mermaid
flowchart TB
    UI[业务工作台与联调台] -->|HTTP| API[FastAPI 身份与路由]
    API --> CMD[提交、评审与裁定]
    API --> VIEW[工作台、画像与预警]
    API --> QUERY[教师查询规划与执行]
    API --> PDF[独立 PDF 材料试算]
    CMD --> DB[(关系数据库)]
    VIEW --> DB
    QUERY --> DB
    CMD --> FILES[(附件目录)]
    DB -->|待处理任务与事件| WORKER[后台任务进程]
    WORKER -->|报告、决定与归档| DB
    WORKER --> FILES
    WORKER --> PARSE[文本解析与 OCR]
    PDF --> FILES
    PDF --> PARSE
    PDF --> MODEL[材料整理模型]
    WORKER -->|按配置调用| REVIEW[审核模型或 Agent 服务]
    QUERY -->|按配置调用| PLAN[教师查询规划服务]
```

后端采用模块化单体。API 和后台任务进程使用同一套业务模块、数据库和附件目录。提交时，服务端能在同一数据库事务中写入版本、作业和待处理事件。耗时的审核任务交给独立进程，浏览器无需保持提交连接。代价是后台进程依赖数据库轮询，两个进程还必须能访问同一份附件。

### 一次提交如何进入档案

1. 学生提交草稿。[提交命令](../../backend/app/submissions/commands.py)检查所有权、表单、附件状态和预期锁版本，冻结表单、附件引用与审核配置，生成 `Version`。
2. 服务端更新 `Submission.current_version_id`，将状态设为 `pending_review`，同时写入 `AIJob`、`submission.version_created` 事件和审计记录。提交接口返回版本号与作业标识。
3. [后台任务进程](../../backend/app/worker.py)领取作业，读取材料并生成报告。回写时核对执行令牌。自动决定还要检查当前版本和对应作业，避免迟到结果覆盖新提交。
4. 人工确认或满足自动通过条件后，服务端记录 `Decision`。通过时写入 `review.approved` 事件。后台进程消费该事件并调用 `archive_approved`，生成档案。审核已通过和归档已完成是两个可分别观察的状态。

## 4. 前端层

[业务工作台](../../frontend/prototype/main.jsx)位于 `/prototype/`，挂载 `CampusWorkspace` 与 `AgentChat`，再加载 `prototype/app.js`。根路径的[联调台](../../frontend/main.jsx)加载另一套页面脚本。开发时 [Vite](../../frontend/vite.config.js) 将 `/api` 代理到本机 8000 端口。构建后，FastAPI 可直接提供 `frontend/dist` 下的静态资源。

浏览器保存当前页面所用的版本标识和锁版本。教师打开旧页面后，如果学生已换版，后端会拒绝基于旧版本的决定。页面需要重新读取材料与疑点，教师才能继续处理。

## 5. API 层

[应用入口](../../backend/app/main.py)注册各业务路由。[访问控制模块](../../backend/app/access.py)通过会话 Cookie 识别浏览器用户。Cookie 设置 `HttpOnly` 和 `SameSite=Strict`，`COOKIE_SECURE` 控制是否限定 HTTPS。业务命令继续核对指导关系、对象归属和当前状态。

下表以 `/api/v1/submissions/{ident}` 为路径前缀。`ident` 指提交记录，`version_id` 才指某次正式提交。

| 请求 | 用途和约束 |
| --- | --- |
| `POST /submit` | 提交新版本。请求携带 `Idempotency-Key` 和 `expected_lock_version`。相同请求重放可取得先前结果。HTTP 202 表示服务端已受理。 |
| `POST /annual-review/supplement` | 学生针对当前疑点说明已有附件的位置或内容，在原版本上启动新作业。替换材料需提交新版本。 |
| `POST /annual-review/appeal` | 学生对具体疑点提出申诉。 |
| `POST /annual-review/decision` | 有权裁定的教师处理争议项。普通 `/decision` 入口拒绝接管该流程。 |
| `POST /assessment` | 指定且仍有指导权限的教师核定奖学金或中期考核，服务端重算分数并保留原建议。 |
| `POST /material-pipeline` | 调用者确认发送材料文本后，同步处理可见 PDF 并返回试算结果。该接口不写审核决定。 |

请求结构见[提交路由](../../backend/app/submissions/api.py)、[评审路由](../../backend/app/assessments/api.py)和[材料路由](../../backend/app/materials/api.py)。并发冲突返回 HTTP 409。重复提交保护和版本检查分别解决网络重发与多人同时修改的问题。

## 6. Agent 层

### 审核任务按材料类别分流

默认 `REVIEW_WORKFLOW=agent`，普通成果先经过 Agent 报告，再按有效报告决定是否自动通过。需要人工复核基线时显式设置 `REVIEW_WORKFLOW=manual`。

| 材料 | 自动处理范围 | 人工处理条件 |
| --- | --- | --- |
| 普通成果 | [审核判定](../../backend/app/submissions/review.py)检查报告完整性、引文、原件覆盖、引用成果和提交时间。通过前再次检查账号与指导关系。 | 发现异常、无法判断或作业失败时转机构处理。 |
| 年度报告 | [年度审核](../../backend/app/submissions/annual.py)按规则编号保留疑点。作业成功且疑点全部解决后可通过。 | `needs_evidence` 交学生补证，`disputed` 交指定教师或管理教师裁定，`operations` 交运维处理。 |
| 奖学金与中期考核 | [评审模块](../../backend/app/assessments/agent.py)生成建议，保留证据和分项依据。 | 教师核定分项或退回。奖学金记录评分，中期考核按核定总分形成合格或不合格结论。 |

例如，学生指出原报告第 4 页已有证明后，服务端保留原版本，更新该版本的 `AnnualReview.job_id`。原作业此时即使返回，也不能替代新作业。若学生上传修订稿并重新提交，`current_version_id` 随之改变，旧版本的结果同样不能推进审核。

### 教师查询先确定数据范围

[教师对话服务](../../backend/app/teacher_agent/conversation.py)接收问题和会话上下文。[规划器](../../backend/app/teacher_agent/planner.py)将查询意图转换为[结构化条件](../../backend/app/teacher_agent/contract.py)。查询可区分当前有效档案与最新提交，覆盖论文、奖学金、软著、科研项目、竞赛和交流。

以“今年有多少学生发表论文”为例，查询需要区分发表日期与提交日期，还要按学生去重。[查询执行器](../../backend/app/teacher_agent/queries.py)根据当前用户计算可见学生范围，再汇总、分页和返回来源。查看单人画像时，若筛选结果无法唯一定位学生，服务端返回 `clarification_needed`。

原生模式下，论文分析由 Pi 调用论文工具，其他成果查询可分流到本地规则。`chat` 模式可用 `TEACHER_AGENT_FREEFORM_CHAT=1` 启用自由对话。具体分流见[会话实现](../../backend/app/teacher_agent/conversation.py)。

[教师接口](../../backend/app/teacher_agent/api.py)还提供 `/api/v1/teacher-agent/mcp`。DSH 可用教师凭据[直接连接 MCP](../在DSH中接入教师论文查询.md)。`tools/dsh-teacher/` 下的 DSH 独立教师入口是临时适配，不列入 InnoGrad 正式功能和部署依赖。

## 7. 模型层

各调用方独立配置。只查看 `AI_MODE` 无法确定教师对话和材料试算是否调用外部服务。

| 调用方 | 配置与行为 |
| --- | --- |
| 提交审核 | `AI_MODE` 默认 `pi`，通过原生 Pi runtime 审核。`dsh` 使用 DSH ACP，`chat` 使用兼容 Chat Completions 的接口，`agent` 仅用于连接独立的 `/review` 审核服务，`rules` 仅作为显式本地控制组。年度报告启用 Agent 工作流却没有可用语义服务时，提交仍会保存，作业记录配置问题。 |
| 教师对话 | `TEACHER_AGENT_MODE` 默认 `innoagent`，也支持 `chat` 和 `rules`。原生模式需要独立服务地址与授权目录，同一进程对该地址串行请求。`chat` 默认允许 4 个并发请求。两种外部模式的默认排队超时均为 5 秒。 |
| PDF 试算 | `MATERIAL_MODEL_BASE_URL`、`MATERIAL_MODEL_NAME` 和 `MATERIAL_MODEL_API_KEY` 指定材料整理服务。模型返回事实与引文，后端按六维规则试算。 |

[模型请求代码](../../backend/app/model_client/requests.py)定义请求参数。[算法调研](../algorithm/research.md)说明原文匹配、计数条件和评分公式。配置 `MINERU_BASE_URL` 还会启用独立的[文档解析服务](../../backend/app/ocr/mineru.py)，部署时需另行确认原件可发送到该地址。

## 8. 数据层

[数据模型](../../backend/app/db.py)将可编辑内容、提交时的证据和最终决定分别保存。

| 数据对象 | 用途 |
| --- | --- |
| `User`、`Supervision`、`Task`、`Assignment` | 确定账号、指导关系、培养任务和任务接收人。 |
| `Submission`、`Version`、`File` | 保存草稿与当前版本指针、提交快照和附件元数据。附件原件位于 `FILE_ROOT` 指定的目录。 |
| `AIJob`、`AnnualReview`、`AssessmentReview` | 保存审核输入及结果、版本内疑点、教师核定分数。 |
| `Decision`、`Archive`、`Audit` | 分别记录决定、归档材料和操作历史。 |
| `Idempotency`、`Outbox`、`WorkerHeartbeat` | 支持请求重放、事务提交后的事件处理和后台进程状态检查。 |
| `QueryConversation`、`QueryRun` | 保存教师会话与查询执行记录，支持追溯查询条件。 |

`DATABASE_URL` 默认指向 `sqlite:///runtime/development.db`。SQLite 连接启用外键约束和预写日志。业务记录与附件原件分开保存，因此只复制数据库无法恢复原始证明材料。

## 9. 基础设施层

[本机部署与回滚步骤](deployment.md)说明环境准备和检查方法。[本机启动器](../../backend/app/run_local.py)管理 API 和后台任务进程。后台进程依次处理待办事件、导出任务和审核作业，更新心跳后等待 1 秒再进入下一轮。`/health` 提供服务信息，`/api/v1/workspace/status` 提供后台进程在线状态和最近心跳时间。

审核作业领取时写入执行令牌和租约。普通作业租期 10 分钟，评分作业 15 分钟。租约到期后其他执行者可重新领取符合条件的作业。旧执行者不能用过期令牌覆盖新结果。年度审核失败时，同一作业最多尝试 3 次。运维人员修复配置后，可为仍需处理的版本创建重试作业。

[本机备份程序](../../backend/app/backup.py)使用 SQLite 备份接口并复制关联附件。恢复演练需要检查数据库记录、附件内容和可下载性。该程序仅适用于 SQLite。

## 10. 测试方案

| 要验证的问题 | 已有测试入口 |
| --- | --- |
| 归档中断后并发重试，能否保留原版本附件？ | [审核归档](../../backend/tests/integration/test_approval_archiving.py) |
| 学生补证、纠正材料或旧任务回传时，系统是否仍按当前版本处理？ | [年度报告纠正](../../backend/tests/integration/test_annual_correction.py)、[年度作业交付](../../backend/tests/integration/test_annual_worker_delivery.py) |
| 教师核定是否绑定当前评分版本？ | [评审版本](../../backend/tests/integration/test_assessment_versions.py) |
| 模型引用错误身份或其他学年的材料时，试算能否识别？ | [材料处理](../../backend/tests/integration/test_material_pipeline.py) |
| 教师对话是否选对成果类别，外部请求是否限制个人信息？ | [查询分派](../../backend/tests/integration/test_teacher_agent_domain_routing.py)、[外部请求隐私](../../backend/tests/unit/test_teacher_agent_external_privacy.py) |

这些链接指向测试用例。模型准确率、真实教师工作量和部署容量需要独立测量，不能从测试文件的存在推断。

## 11. 风险与应对

| 风险 | 已有控制与待验证事项 |
| --- | --- |
| 引文存在但解释有误 | 后端核对位置和原文。评审人员还需抽检自动通过的材料，记录引文是否支持结论。只查看申诉会遗漏错误放行。 |
| OCR 或外部服务中断 | 页面保留解析质量信息，年度审核区分运维故障和材料疑点。演练时应检查故障恢复后是否仍处理原版本。 |
| 敏感材料发往未授权服务 | 上线前逐一核对审核、查询、材料整理和 MinerU 的接收地址、发送字段与保留期限。材料试算的确认只覆盖该次请求。 |
| 集中提交导致作业积压 | 同时观察最早待执行作业的等待时间和后台心跳。心跳正常只能说明进程近期完成过轮询。 |

## 12. 项目结构与两周自学计划

`frontend/prototype/` 包含业务工作台。`backend/app/submissions/` 管理提交版本与审核，`assessments/` 管理分项评审，`materials/` 负责解析和试算，`teacher_agent/` 负责教师查询，`growth/` 负责画像、成长记录和预警。数据库迁移位于 `backend/migrations/`。

下表保留 `origin/docs/week3-system-design` 中 `docs/software/architecture.md` 的第三周和第四周计划。日期为原课程安排，职责按岗位列示。InnoSpark、Pi SDK 和 LangGraph 是当时的调查对象。表中验收材料是计划产出，不能据此认定实验已经完成。

| 时间与里程碑 | 学习内容与职责 | 练习与验收材料 |
| --- | --- | --- |
| 10 月 15 日至 17 日，M1 接入调查 | 接入负责人研究 InnoSpark 账号、沙箱隔离、Pi SDK、Skills 与许可。业务负责人梳理审核轮次和权限。 | 记录可用入口、依赖版本、固定输入输出与失败条件。若接入受阻，设计 LangGraph 对照实验。 |
| 10 月 18 日至 21 日，M2 单任务验证 | Agent 负责人学习工具参数约束、证据定位和结构校验。界面负责人梳理交互状态。 | 分别重放正常、缺项、冲突、解析失败和越权案例。每类至少保留一个案例、模型输出和人工修正记录。 |
| 10 月 22 日至 24 日，M3 恢复与一致性 | 服务负责人研究事务、幂等、任务租约和授权撤销。 | 模拟超时、重启、重复提交和旧轮次回传。逐例记录恢复结果，检查是否产生重复决定或越权访问。 |
| 10 月 25 日至 28 日，M4 对照与复盘 | 模型与检索负责人学习中文检索评估、模型能力比较和费用计量。 | 使用同一组合成材料对照两种获准配置。记录逐例引用正确性、漏报、误报、耗时和费用，说明样本规模及局限。 |
