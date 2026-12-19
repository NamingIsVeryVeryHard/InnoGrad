const { test } = require("node:test");
const assert = require("node:assert/strict");

const labels = import("../../teacher-chat/field-labels.js");

test("历史审核意见显示核对项和建议，保留 DOI 和教师原文", async () => {
  const { reviewName, reviewText, reviewOpinion } = await labels;
  const report = "27989764-137f-4bde-b91d-c2b536d05212";
  const approved = "Agent 审核通过：材料检查完整，证据可追溯。报告 " + report;
  assert.equal(
    reviewOpinion({
      actor_type: "agent",
      outcome: "approved",
      opinion: approved,
    }),
    "材料检查完整，审核依据可查。",
  );
  assert.equal(
    reviewText("原件 S49 显示署名，见 S1–S4。"),
    "原文 显示署名，见原文。",
  );
  assert.equal(reviewName("PAPER_LOCAL_DOI"), "DOI");
  assert.equal(reviewName("PAPER_LOCAL_AUTHOR_ORDER"), "本人作者顺序");
  assert.equal(reviewName("paper_doi"), "DOI");
  const check =
    "[不符合] PAPER_LOCAL_DOI：doi 为 10.1234/title，原文 DOI 为 10.1234/V2；建议：核对《项目 V1》。";
  const opinion = "Agent 材料审核退回补正（报告 " + report + "）：\n" + check;
  const visible =
    "[不符合] DOI：DOI 为 10.1234/title，原文 DOI 为 10.1234/V2；建议：核对《项目 V1》。";
  assert.equal(reviewText(check), visible);
  assert.equal(
    reviewText("模型服务拒绝请求（HTTP 500），请联系教师复核"),
    "自动审核未完成，请稍后重试。",
  );
  assert.equal(
    reviewText("材料 DOI 10.1234/title，见 https://doi.org/10.1234/paper"),
    "材料 DOI 10.1234/title，见 https://doi.org/10.1234/paper",
  );
  assert.equal(reviewOpinion({ actor_type: "agent", opinion }), visible);
  assert.equal(reviewOpinion({ actor_type: "human", opinion }), opinion);
});

test("提交次数、筛选任务和分组用业务名称，保留学号和材料名称", async () => {
  const {
    assistantText,
    applicationFilterLabels,
    groupValue,
    resultValue,
    labelFor,
  } = await labels;
  assert.equal(
    assistantText("提交版本 v2，DOI 10.1234/V1"),
    "第 2 次提交，DOI 10.1234/V1",
  );
  assert.equal(assistantText("提交记录 3 条"), "提交记录 3 条");
  assert.equal(resultValue("student_number", "001"), "001");
  assert.equal(resultValue("version", "V1.2"), "V1.2");
  assert.equal(resultValue("title", "paper"), "paper");
  assert.equal(resultValue("software_name", "软件 V1"), "软件 V1");
  assert.equal(labelFor("application_status"), "申请状态");
  assert.equal(labelFor("private_field"), "其他信息");
  const query = { application_filters: { task_id: "task-1" } };
  assert.deepEqual(applicationFilterLabels(query), ["已指定任务"]);
  assert.deepEqual(
    applicationFilterLabels(query, [
      { task_id: "task-1", task_title: "学业奖学金" },
    ]),
    ["任务：学业奖学金"],
  );
  const row = { group_key: { task_id: "task-1" }, label: "task-1" };
  assert.equal(groupValue(row, "task_id"), "未命名任务");
  assert.equal(
    groupValue({ ...row, label: "学业奖学金" }, "task_id"),
    "学业奖学金",
  );
});

test("工具消息和异常提示隐藏内部参数，保留权限和重试说明", async () => {
  const { assistantText } = await labels;
  const { queryError, answerFailure } =
    await import("../../teacher-chat/useTeacherConversation.js");
  assert.doesNotMatch(
    assistantText("工具回执：query_papers student_id=stu-1"),
    /query_papers|stu-1/,
  );
  assert.equal(assistantText("student_id=stu-1"), "指定学生");
  assert.match(queryError({ status: 403, message: "private_tool" }), /无权/);
  assert.match(queryError({ status: 500, message: "Traceback" }), /重试/);
  assert.match(answerFailure("tool_result: r1"), /重新提问/);
  assert.match(answerFailure("会话已失效，请新建对话。"), /新建对话/);
});

test("教师查询合约保留统计、筛选跟进与画像的完整绑定", async () => {
  const { resultEnvelope, querySpec } =
    await import("../../teacher-chat/query.ts");
  const {
    mocks,
    query_spec_schema,
  } = require("../../../fixtures/teacher-agent/schemas_and_mocks.json");
  for (const result of Object.values(mocks)) {
    assert.deepEqual(resultEnvelope.parse(result), result);
  }
  const schema = query_spec_schema.$defs.ScholarshipQuerySpec;
  for (const subject of schema.properties.distinct_subject.enum) {
    const query = {
      domain: "scholarship",
      operation: "list",
      distinct_subject: subject,
      filters: [],
      application_filters: { title: null, review_status: "approved" },
    };
    assert.deepEqual(querySpec.parse(query), query);
  }
  assert.equal(
    querySpec.safeParse({
      domain: "paper",
      operation: "list",
      distinct_subject: "applicant",
    }).success,
    false,
  );
});
