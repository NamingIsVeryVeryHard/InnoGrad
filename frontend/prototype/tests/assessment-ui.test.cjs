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
  assert.match(html, /<th>得分<\/th><th>满分<\/th>/);
  assert.doesNotMatch(html, /<script>|<img/);
  const pending = scoreTable(
    { source: "pending", total: null, dimensions: [] },
    schema,
  );
  assert.match(pending, /待评分/);
  assert.match(pending, /信息完整度 \+ 目标达成度/);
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

test("提交截止后仍可补交，核对结束后只保留已提交材料和退回更正入口", async () => {
  const { assessmentPage, editAssessment } =
    await import("../assessment-ui.js");
  const task = {
    id: "task",
    title: "奖学金",
    requirements: { kind: "scholarship" },
    deadline: "2000-01-01T00:00:00Z",
    review_deadline: "2099-01-01T00:00:00Z",
  };
  const context = {
    me: { id: "student" },
    role: "student",
    state: { tasks: [task], records: [] },
    api: async () => ({ publication_status: "ready_to_publish" }),
  };
  const page = () => assessmentPage(context, "scholarship");
  assert.match(page(), /start-task:task/);
  task.review_deadline = "2000-01-02T00:00:00Z";
  assert.doesNotMatch(page(), /start-task:task/);
  const raw = {
    id: "sub",
    student_id: "student",
    task_id: "task",
    status: "draft",
  };
  context.state.records.push({
    id: raw.id,
    task: task.id,
    student: raw.student_id,
    raw,
  });
  assert.doesNotMatch(page(), /start-task:task|edit:sub/);
  await assert.rejects(editAssessment(raw, context), /核对期已结束/);
  raw.current_version_id = "version";
  raw.status = "approved";
  assert.match(page(), /record:sub/);
  raw.status = "returned";
  assert.match(page(), /edit:sub/);
  task.review_deadline = null;
  task.publication_status = "published";
  assert.doesNotMatch(page(), /start-task:task|edit:sub/);
  assert.match(page(), /record:sub/);
  context.state.records = [];
  assert.doesNotMatch(page(), /start-task:task/);
  assert.match(page(), /已发布，未提交/);
  assert.match(page(), /assessment-results:task/);
  task.publication_status = "ready_to_publish";
  assert.doesNotMatch(page(), /start-task:task/);
  assert.match(page(), /核对期已结束，未提交/);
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
    /按评分规则预评/,
  );
  const succeeded = { status: "succeeded", model: "synthetic" };
  assert.match(assessmentStatus(succeeded), /仍需教师核定/);
  assert.doesNotMatch(assessmentStatus(succeeded), /synthetic/);
  assert.match(assessmentStatus({ status: "new_state" }), /待确认/);
  assert.doesNotMatch(
    assessmentStatus({ error: "模型未返回有效JSON" }),
    /JSON/,
  );
  assert.equal(assessmentStatus(succeeded, true), "教师已核定本次提交的评分。");
});

test("评审详情保留原文和附件页码，隐藏片段编号和内部标识", async () => {
  const { openAssessment } = await import("../assessment-ui.js");
  const fileId = "f3a015dd-e09a-4b38-9149-e241d6c96adb";
  const raw = {
    id: "submission",
    kind: "scholarship",
    status: "future_status",
    files: [{ id: fileId, name: "论文V1.pdf" }],
    versions: [
      {
        id: "current",
        number: 2,
        snapshot: {
          file_ids: [fileId],
          form: { title: "研究 V2", metadata_version: "internal_v1" },
        },
      },
    ],
  };
  const data = {
    version_id: "current",
    history: [
      { version_id: "current", conclusion: "scored", result: { total: 0 } },
    ],
    suggestion: {
      evidence: [
        {
          source: "表单·科研应用价值（R0001）",
          quote: "原文（B0003） DOI 10.1234/V1",
        },
        { source: "附件·" + fileId + " 第3页（B0002）", quote: "研究摘要" },
      ],
    },
  };
  const rendered = new Error("modal rendered");
  let html;
  await assert.rejects(
    openAssessment(raw, {
      role: "teacher",
      api: async (path) => (path.endsWith("/assessment") ? data : {}),
      modal: (_, body) => {
        html = body;
        throw rendered;
      },
    }),
    rendered,
  );
  const text = html.replace(/<[^>]+>/g, "");
  assert.match(text, /申报表 · 科研应用价值/);
  assert.match(text, /论文V1.pdf 第3页/);
  assert.match(text, /原文（B0003） DOI 10.1234\/V1/);
  assert.match(text, /第 2 次提交/);
  assert.match(text, /研究 V2/);
  assert.doesNotMatch(text, /f3a015dd|internal_v1|R0001|B0002|future_status/);
});

test("学生在成绩发布前可以看到并提交成绩申诉入口", async () => {
  const { openAssessment } = await import("../assessment-ui.js");
  const raw = {
    id: "submission",
    kind: "scholarship",
    status: "approved",
    student_id: "student",
    lock_version: 3,
    current_version_id: "version",
    versions: [
      {
        id: "version",
        number: 1,
        snapshot: { file_ids: [], form: { title: "奖学金申报" } },
      },
    ],
    files: [],
  };
  const data = {
    version_id: "version",
    publication_status: "reviewing",
    history: [],
    result: { total: 80, scores: {} },
    current_review: { conclusion: "approved" },
    can_correct: false,
    can_review: false,
    agent: { status: "succeeded" },
  };
  const rendered = new Error("modal rendered");
  let html = "";
  await assert.rejects(
    openAssessment(raw, {
      role: "student",
      me: { id: "student" },
      api: async (path) => {
        if (path.endsWith("/assessment/appeal")) {
          return { version_id: "version", can_appeal: true, appeals: [] };
        }
        if (path.endsWith("/assessment")) return data;
        if (path.endsWith("/assessments/schema")) {
          return { scholarship_fields: [] };
        }
        return {};
      },
      modal: (_, body) => {
        html = body;
        throw rendered;
      },
    }),
    rendered,
  );
  assert.match(html, /assessment-appeal-form/);
  assert.match(html, /提交成绩申诉/);
});
