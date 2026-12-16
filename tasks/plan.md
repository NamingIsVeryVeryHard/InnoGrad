# 阶段交付与验收

## 课程交付索引

[课件第 23 页](https://bettermorn.github.io/IntelligentSWEPractice/courseware/23)列出仓库结构。需求文档沿用[第三周提交](https://github.com/NamingIsVeryVeryHard/InnoGrad/tree/d487e7b/docs)的编号。下表把当时的目标与本轮可核实的交付分开。

| 核对项 | 设计或计划 | 当前证据与限制 |
| --- | --- | --- |
| 问题与范围 | [问题定义](../docs/requirements/problem_definition.md)、[功能规格](../docs/requirements/functional_spec.md)、[非功能规格](../docs/requirements/nonfunctional_spec.md) | [工作台](../README.md)覆盖在读学生培养。招生和学位审查仍按需求范围看待。 |
| 用户故事与交互 | [故事地图](../docs/requirements/user_stories.md)、[原型](../docs/software/prototype/README.md) | [年度报告补证](../docs/年度报告疑点分流验收.md)、[教师论文查询](../docs/software/teacher_visual_acceptance.md) |
| 技术方案 | [调研与选型](../docs/algorithm/research.md)、[系统架构](../docs/software/architecture.md) | [接口定义](../docs/openapi.json)、[画像算法](../docs/algorithm/graduate_portrait.md) |
| 过程管理 | [沟通计划](../docs/mgmt/communication_mgmt_plan.md)、[风险计划](../docs/mgmt/risk_mgmt_plan.md) | [迭代复盘](../docs/retrospection/README.md)记录变更依据和待验证事项。 |
| 质量与发布 | [代码质量](../docs/software/code_quality.md)、[代码评审](../docs/software/code_review.md)、[部署](../docs/software/deployment.md) | [安全审查](../docs/software/code_quality_security_09de277.md)记录检查范围和遗留风险。 |
| 测试 | [单元测试](../tests/unit/)、[集成测试](../tests/integration/)、[智能体用例](../docs/智能体测试用例表.md) | [教师智能体用户测试](../tests/teacher_agent_demo_user_test.md)区分浏览器观察与教师反馈。 |

## 第一周：问题定义与协作基础

第一周完成项目问题定义、产品描述、仓库说明和基础协作流程。任务通过 [GitHub Issues](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues) 跟踪。

### 交付内容

| 任务 | 交付内容 | 验收标准 |
| --- | --- | --- |
| [#1 定义工程问题](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/1) | [5W1H 与产品描述](../docs/requirements/problem_definition.md)、[产品范围](../docs/requirements/product_scope.md) | 问题、用户、价值与衡量方式清楚，四项核心功能、学生端与管理端职责及业务边界清楚，事实与假设有明确区分 |
| [#2 完善项目 README](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/2) | [README](../README.md) | 首次访问者能了解项目背景、目标用户、功能规划和当前状态，并找到详细文档 |
| [#3 建立基础项目管理流程](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/3) | [协作流程](../docs/mgmt/project_workflow.md)、[Issue 模板](../.github/ISSUE_TEMPLATE/)、[PR 模板](../.github/PULL_REQUEST_TEMPLATE.md)及 Project | 当前任务能在看板中跟踪，迭代计划和缺陷跟踪视图有明确用途和入口 |

问题定义与产品范围确定后，同步更新 README。看板视图与任务状态保存在 [InnoGrad Project](https://github.com/orgs/NamingIsVeryVeryHard/projects/1) 中。

[#11 用简洁的语句表达产品描述](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/11) 要求的句式已写入问题定义的“产品描述”。发布日期、试点规模和团队背景仍待确认。

### 检查清单

- [x] 核对 5W1H、产品范围与 README，确认内容一致、目录和链接有效。
- [x] 完成第一周基础文档评审并纳入仓库；后续需求变更另行评审。
- [x] 建立或调整 Project 的七个视图，关联任务并检查状态；名称与用途见[协作流程](../docs/mgmt/project_workflow.md)。
- [ ] 确认评审人能够访问仓库、文档和看板，提交仓库链接。
- [ ] 在对应 Issue 中记录第一轮反馈、修改结果及验收情况。

## 第二周：角色、功能需求与领域模型

第二周将已定义的产品范围细化为可评审的需求与领域模型。交付内容以[问题定义](../docs/requirements/problem_definition.md)、[产品范围](../docs/requirements/product_scope.md)和[平台边界](../docs/software/platform_reuse.md)为依据，仍属于需求分析阶段。

本次迭代为 **2026 年 10 月 8 日（周四）至 10 月 14 日（周三）**，任务安排在 Project 的“迭代 1”，对应[第二周里程碑](https://github.com/NamingIsVeryVeryHard/InnoGrad/milestone/1)。五项任务的 Priority 均为 P1，负责人和故事点在团队计划时补充。

按双端系统编写需求，管理端是重点，学生端提供简洁的本人材料、整改、进度、提醒与反馈入口。两端均属于当前范围，共用流程保持同一组业务记录。

角色、功能树、功能需求、非功能需求和领域类图需要相互对应。已有范围编号保留，详细功能需求另用 `FR-x.y` 编号，非功能需求用 `NFR-x` 编号。功能树与功能需求共用同一组 FR 编号。

[#12 提交功能和非功能需求规范](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/12) 另要求提交[功能规格说明书](../docs/requirements/functional_spec.md)和[非功能需求规范](../docs/requirements/nonfunctional_spec.md)。两份文件汇总本周草案，不新增功能范围；输入、处理和验收场景仍以功能需求和非功能需求为准。

### 交付文件与顺序

下表文档已形成草案，尚待业务评审。五项任务已加入 GitHub Issues 与 Project；任务卡包含做法、验收标准、验证方法、依赖和适用 skill。前四项处于“待评审”，评审并提交仓库的任务处于“进行中”，已开展本地一致性与链接检查。草案集中维护在[第二周交付分支](https://github.com/NamingIsVeryVeryHard/InnoGrad/tree/docs/week2-requirements)，评审与修订沿用对应 Issue，任务状态以 Project 为准。

| 任务 | 交付文件 | 前置条件 | 验收标准 |
| --- | --- | --- | --- |
| [W2-01 明确系统角色（#4）](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/4) | [系统角色与权限](../docs/requirements/actors.md) | 第一周问题定义与产品范围 | 每类用户的目标、可执行操作、可访问数据和确认权限清楚；能识别越权场景 |
| [W2-02 编写功能树（#5）](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/5) | [功能树与范围映射](../docs/requirements/feature_tree.md) | W2-01 | 管理端重点与学生端简洁入口清楚；功能编号稳定，覆盖现有范围；双端共用功能关系清楚 |
| [W2-03 编写需求（#6）](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/6) | [功能需求](../docs/requirements/functional_requirements.md)、[非功能需求](../docs/requirements/nonfunctional_requirements.md) | W2-01、W2-02 | 每个叶子功能有输入、处理、输出和验收场景；非功能需求说明基本质量要求和待确认内容 |
| [W2-04 绘制 UML 领域类图（#7）](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/7) | [UML 领域模型](../docs/software/domain_model.md) | W2-02、W2-03 | 核心业务对象、关键属性、关系及多重性清楚；模型支持需求中的业务记录与追溯关系 |
| [W2-05 评审并提交仓库（#8）](https://github.com/NamingIsVeryVeryHard/InnoGrad/issues/8) | README 文档导航、上述五份文档、阶段计划与对应任务记录 | W2-01 至 W2-04 | 文档一致、链接有效、类图可渲染；评审反馈有处理结果；获授权后提交并推送，确认 GitHub 可访问 |

### W2-01：明确系统角色

- 按学生、导师、审核与培养管理人员三类 Actor 描述使用目标和业务操作。申请与在读作为学生的业务阶段；复核、组织管理与正式确认作为分别授权的职责。
- 编写权限矩阵，至少覆盖材料提交、规则查看与维护、任务分配、意见复核、整改处理、正式结果确认、档案和画像查看。
- 区分提供意见与确认结论；导师、审核与培养管理人员是否具有某项确认权限，以具体授权为准。智能体接入属于系统能力，正式结论仍由有权限的人员复核确认。

**验证：** 用“学生查看自己的材料”“导师查看负责学生”“仅有复核权限的人员尝试确认结果或组织任务”“其他用户访问无权查看的档案”等场景逐项检查权限矩阵；业务上尚未确定的授权规则列为待确认项。

### W2-02：编写功能树

- 按业务职责拆分模块，再将模块细化为用户或系统能完成的具体功能。四项核心能力、各类用户场景和公共能力均需覆盖。
- 为叶子功能分配 `FR-x.y` 编号。学生端与管理端作为功能入口关联 FR，共用流程保持同一编号；招生、评奖、匹配与帮扶等独立业务分别细化。
- 在功能树文档中保留“FR 编号—功能名称—入口—Actor—原范围编号”的映射。覆盖 `AUD`、`REV`、`ARC`、`PRO`、`STU`、`TEA`、`ADM` 和 `BASE` 条目；`VAL` 条目用于关联双端集成与试点验收。

**验证：** 逐项对照产品范围，检查遗漏、重复功能和无来源的新功能；确认每个叶子节点都能找到对应需求条目。编号确定后保持稳定，调整时保留变更说明。

### 检查点：角色与功能树

业务评审人员核对角色职责、数据范围、模块划分及范围映射，评审意见用于修订需求草案。涉及范围变化的内容确认后再定稿，不自行删减现有功能范围。

### W2-03：编写功能需求与非功能需求

功能需求按以下结构逐条编写；必要时为同一功能拆分子场景。

| 字段 | 要说明的内容 |
| --- | --- |
| 编号与名称 | 与功能树一致的 FR 编号、功能名称及原范围编号 |
| Actor 与前置条件 | 谁发起、需要什么权限、业务记录处于什么状态 |
| 输入 | 数据或材料、必填条件、来源及适用版本 |
| 处理 | 业务规则、权限检查、状态变化、人工处理与 AI 辅助的职责 |
| 输出 | 用户看到的结果、保存的记录、关联的依据与版本 |
| 异常与边界 | 缺材料、证据冲突、规则歧义、解析失败、重复操作及权限限制等适用情况 |
| 验收场景 | 给定条件、执行操作、预期结果；关联相关领域对象 |

优先描述“学生提交—AI 初审—管理端复核—学生补交—确认归档—双端更新成长信息”的闭环，再补齐其余功能。管理端细化规则与流程，学生端复用共用功能；每个叶子功能均需具备需求说明与验收场景。

非功能需求按 `NFR-x` 编号，简要说明性能、安全与权限、数据保护、可靠性、可追溯性、AI 辅助质量、易用性与兼容性、可维护性与扩展性等基本要求。

当前列出待确认的使用规模、部署条件、质量标准和使用环境。具体指标与验证方法在相关条件确定后补充。

**验证：** 核对每个 FR 的正常流程及适用异常；检查非功能要求是否符合双端职责和数据边界，是否将未确定的内容明确列为待确认。

### W2-04：绘制 UML 领域类图

- 从功能需求中识别业务对象，优先检查学生档案、培养计划、培养节点、规则及版本、材料及版本、审核任务、初审意见、复核记录、整改记录、正式结论、成果和画像证据。
- 根据功能树补充申请、评选、匹配、监测与帮扶所需对象；为对象说明关键属性和含义，为关系标注业务语义及端点多重性。
- 在 `domain_model.md` 中保存 Mermaid 类图和对象说明，关联 FR 编号。领域模型描述业务概念；框架、数据库表和部署方式留待工程设计确定。

**验证：** 沿审核闭环检查能否找到每一步产生的记录，能否关联当时使用的规则版本、材料版本、证据和人工处理者；检查同一材料多次补交、意见修正及跨节点使用等情况。再逐项核对其余功能需要的数据与关系。

### 检查点：需求与领域模型

评审时抽取一条完整业务流程，检查“Actor—FR—范围编号—领域对象—验收场景”能否对应；再核对所有范围条目是否都有去向。待确认项应写明影响，交付状态区分草稿、已评审和已确认。

### W2-05：评审并提交 GitHub

1. 在 README 中增加五份交付文档的导航，更新目录说明；核对角色、功能编号、状态名称和模型关系的一致性。
2. 检查本地文档链接、类图渲染和待提交差异，保留其他人的改动；暂存后运行 `git diff --cached --check`。
3. 按仓库授权约定，在获得明确授权后提交、推送或创建 PR；使用 `docs:` 类型的提交信息，PR 关联对应任务并说明实际完成的验证。
4. 在 GitHub 查看目标分支中的文档、链接和类图，记录评审反馈及处理结果，通过验收后更新 Issue 与 Project 状态。确认提交和推送成功后再记录交付完成。

当前尚无应用构建和测试命令。第二周验证以需求覆盖、权限场景、跨文档一致性、链接和类图检查为主；文档通过检查不代表系统功能已经实现或性能目标已经达到。

### 第二周完成检查

- [x] 角色说明与权限矩阵草案已形成，待确认授权事项已列出。
- [x] 功能树的 51 个叶子功能均有 FR 编号，现有 37 个范围条目均有映射。
- [x] 51 条 FR 写明输入、处理、输出和验收场景，8 条 NFR 说明基本质量要求，具体指标列为待确认。
- [x] UML 领域类图草案已形成，关键属性、关系、多重性与追溯约束已说明。
- [x] README 已增加五份文档与阶段计划的导航。
- [x] 已按 #11、#12 整理产品描述句式、功能规格说明书和非功能需求规范；内容来自现有草案，业务评审尚未完成。
- [x] 本地文档链接、编号、范围映射与领域对象检查完成。
- [x] 最终版本的五张领域类图完成本地 Mermaid 渲染检查。
- [ ] 关键业务规则和非功能要求通过评审，反馈已有处理结果。
- [ ] 文档已获授权提交并推送，GitHub 链接和类图已核验，任务状态已更新。

已勾选项表示相应草案或本地检查已完成，不表示通过业务评审、已提交 GitHub 或已实现功能。

## 画像方法原型与历史研究指导

画像分支在第二周需求与领域模型基础上，形成了可本地运行的画像 Skill、历史画像更新和研究指导方法原型。本节记录代码交付和验证边界，不替代学生端、管理端及正式审核业务的验收。

### 已完成的交付

- 画像 Skill：保存材料来源、证据引用、规则结果、隐性评价和结构化画像。
- 历史画像：按版本更新研究特征、目标和计划状态，保留前后版本及来源引用。
- 研究指导：支持当前材料与历史材料对照、建议输出、结构校验、引用校验和失败记录。
- 安全与边界：拒绝已撤销或不可用来源，限制结果目录、结果文件和失败记录的权限；不把计划、材料相似或模型输出直接当作正式完成结论。

### 已验证结果

- `demos/portrait-history-guidance`：24 项测试通过。
- `demos/graduate-portrait`：30 项测试通过。
- `demos/graduate-portrait` 的 TypeScript 类型检查和构建通过。
- PR #19 的评审意见已处理，当前代码分支可合并；正式交付仍需以 `main` 为基线完成整合。

### 尚未完成的事项

- 画像结果接入统一业务任务、数据库、文件存储、服务端鉴权和审计。
- 教师复核、学生补证和正式发布状态接入业务记录。
- 六维年度表现方案的学校规则确认、教师校准和效果验证。
- 真实业务效果评估；当前测试主要证明结构、来源和流程边界，不证明指导建议或能力评价的实际效果。

已完成的代码验证表示方法原型可运行，不表示完整业务系统已经上线或正式评价标准已经确认。
