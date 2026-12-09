const { test } = require("node:test");
const assert = require("node:assert/strict");
test("assessment tables escape user content and distinguish pending from zero", async () => {
  const { scoreTable, assessmentPage } = await import("../assessment-ui.js");
  const schema = {
    scholarship_fields: [{ key: "papers", label: "论文", max: 28 }],
  };
  const html = scoreTable(
    {
      source: "rules",
      total: 0,
      scores: { papers: 0 },
      papers: [
        {
          title: "<img src=x onerror=alert(1)>",
          score: 0,
          reason: "<script>bad</script>",
        },
      ],
    },
    schema,
  );
  assert.match(html, /0 \/ 100/);
  assert.match(html, /未调用大模型/);
  assert.doesNotMatch(html, /<script>|<img/);
  const pending = scoreTable(
    { source: "pending", total: null, dimensions: [] },
    schema,
  );
  assert.match(pending, /待评分/);
  assert.doesNotMatch(pending, /0 \/ 100/);
  const page = assessmentPage({ state: { tasks: [] }, role: "student" });
  assert.doesNotMatch(page, /data-action="new-task"/);
  const mixedTasks = [
    {
      id: "t1",
      title: "奖学金任务A",
      deadline: "2099-12-31T23:59:59+08:00",
      requirements: { kind: "scholarship", version: "v1" },
    },
    {
      id: "t2",
      title: "中期考核任务B",
      deadline: "2099-12-31T23:59:59+08:00",
      requirements: { kind: "midterm", version: "v1" },
    },
  ];
  const scholarshipPage = assessmentPage(
    { state: { tasks: mixedTasks }, role: "manager" },
    "scholarship",
  );
  assert.match(scholarshipPage, /奖学金任务A/);
  assert.doesNotMatch(scholarshipPage, /中期考核任务B/);
  assert.match(scholarshipPage, /data-action="new-task:scholarship"/);
  const midtermPage = assessmentPage(
    { state: { tasks: mixedTasks }, role: "manager" },
    "midterm",
  );
  assert.match(midtermPage, /中期考核任务B/);
  assert.doesNotMatch(midtermPage, /奖学金任务A/);
  assert.match(midtermPage, /data-action="new-task:midterm"/);
});

test("assessment progress distinguishes processing, failure, cancellation and rules", async () => {
  const { assessmentStatus } = await import("../assessment-ui.js");
  assert.match(
    assessmentStatus({
      status: "running",
      mode: "rules",
      progress: { stage: "ocr" },
    }),
    /识别扫描件/,
  );
  assert.match(assessmentStatus({ status: "cancelled" }), /取消/);
  assert.match(assessmentStatus({ status: "failed" }), /失败/);
  assert.match(
    assessmentStatus({ status: "succeeded", assessment_error: "模型响应超时" }),
    /超时/,
  );
  assert.match(
    assessmentStatus({ status: "succeeded", mode: "rules" }),
    /本地规则/,
  );
  const succeeded = { status: "succeeded", model: "synthetic" };
  assert.match(assessmentStatus(succeeded), /仍需教师核定/);
  assert.equal(assessmentStatus(succeeded, true), "教师已核定本版本评分。");
});
