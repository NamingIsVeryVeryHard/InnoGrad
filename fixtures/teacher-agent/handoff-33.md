# 教师助手多查询回合

`turn.answer` 表达 Pi 生成的内容和界面。每轮独立绑定 `results`，下钻和原件只能使用该次查询返回的受控操作。完整的消息类型和数据边界见[教师助手运行说明](../../docs/教师助手运行说明.md)。

|场景|前端读取方式|
|---|---|
|提交回合|按顺序渲染 `turn.answer.blocks` 和可选 `surfaces`。`r1` 指向 `turn.run_ids[0]`，据此查找 `query_run_id` 相符的结果。|
|展示无法验证|`turn.answer_error` 说明错误。只要 `results` 有授权数据，就可以展开查看。|
|恢复和幂等重放|按当前权限重新生成结果，用 `turn.answer` 中保留的事实和布局重新绑定。模型生成的文字和追问不持久化。|
|浏览历史|`latest_results` 是最近回合的结果。早期结果按需重放，`access_revoked` 为真时隐藏受限内容。|
|澄清和普通对话|没有查询时 `run_ids` 为空。候选人来自授权查询的 `turn.clarification`。|

点击下钻会发送 `input.mode=drilldown_patch`、`input.parent_run_id` 和该指标或分组的 `input.patch`。引用某次查询继续提问时提交 `input.mode=natural_language`、`input.context_run_id` 和 `message`。服务端核对教师与会话归属。`result` 和 `turn.run_id` 保留最后一个结果，遇到已有列表字段时以列表为准。

`schemas_and_mocks.json` 包括 `agent_answer_schema`、`turn_request_schema`、`turn_response_schema` 和 `conversation_detail_schema`。`turn_mocks.paper_multirun_turn` 演示双查询，`turn_mocks.paper_multirun_answer_error` 演示无效展示后仍能访问两份数据。可在仓库根目录重新生成并核对。

```sh
PYTHONPATH=backend backend/.venv/bin/python fixtures/teacher-agent/generate.py > fixtures/teacher-agent/schemas_and_mocks.json
PYTHONPATH=backend backend/.venv/bin/python -m pytest -q backend/tests/unit/test_teacher_agent_contract.py
```
