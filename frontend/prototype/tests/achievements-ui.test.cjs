const { test } = require("node:test");
const assert = require("node:assert/strict");
const {
  achievementStatusSummary,
  achievementTitle,
  extractSoftwareCopyrightForm,
  fileRoleLabelsForKind,
  renderAchievementDetail,
  renderResearchProjectFields,
  renderSoftwareCopyrightFields,
  renderVersionStructuredFields,
  safeHttpUrl,
} = require("../achievements-ui.js");
const { renderGrowth } = require("../growth-ui.js");

const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[c],
  );

test("safeHttpUrl permits http/https and rejects dangerous schemes or credentials", () => {
  assert.equal(
    safeHttpUrl("https://github.com/org/repo"),
    "https://github.com/org/repo",
  );
  assert.equal(
    safeHttpUrl("http://127.0.0.1:8000/demo"),
    "http://127.0.0.1:8000/demo",
  );
  assert.equal(safeHttpUrl("javascript:alert(1)"), "");
  assert.equal(safeHttpUrl("data:text/html,<script>alert(1)</script>"), "");
  assert.equal(safeHttpUrl("https://user:pass@example.com/a"), "");
  assert.equal(safeHttpUrl("not a url"), "");
});

test("专利详情、补正记录和教师查询使用专利状态与公开日期", () => {
  const { computeDraftDiff } = require("../attachment-correction.js");
  const {
    resultValue,
    labelFor,
    reviewText,
  } = require("../../teacher-chat/field-labels.js");
  const { renderTaskReferenceFields } = require("../reference-options.js");
  const form = {
    title: "装置<原型>",
    patent_status: "published",
    publication_date: "2026-04-12",
    inventors: "甲、乙",
    inventor_order: 2,
  };
  for (const html of [
    renderAchievementDetail("patent", form, [], esc),
    renderVersionStructuredFields("patent", form, esc),
  ]) {
    assert.match(html, /专利名称.*装置&lt;原型&gt;/);
    assert.match(html, /已公开.*公开日期.*2026-04-12/);
    assert.doesNotMatch(html, /已发表|论文标题|patent_status/);
  }
  const diff = computeDraftDiff({
    kind: "patent",
    baselineVersion: { number: 1, snapshot: { form } },
    currentForm: { ...form, patent_status: "granted" },
  });
  assert.deepEqual(diff.changedFields, [
    {
      key: "patent_status",
      label: "专利状态",
      before: "已公开",
      after: "已授权",
    },
  ]);
  assert.equal(labelFor("publication_date", "patent"), "公开日期");
  assert.equal(resultValue("patent_status", "applied"), "已申请");
  assert.equal(resultValue("patent_status", "preliminary"), "初审通过");
  assert.equal(resultValue("publication_status", "published"), "已发表");
  assert.equal(reviewText("patent_status=published"), "专利状态：已公开");
  assert.match(renderTaskReferenceFields(), /value="patent" checked>专利成果/);
});

test("software copyright form conditionally requires registration fields only when registered", () => {
  const unregHtml = renderSoftwareCopyrightFields(
    {
      software_name: "测试软件<script>",
      version: "V1.0",
      registration_status: "unregistered",
    },
    esc,
  );
  assert.ok(unregHtml.includes("&lt;script&gt;"));
  assert.ok(!unregHtml.includes("<script>"));
  assert.ok(unregHtml.includes('class="sw-reg-only" style="display:none"'));
  assert.ok(unregHtml.includes('name="registration_number" value="" disabled'));

  const regHtml = renderSoftwareCopyrightFields(
    {
      software_name: "已登记系统",
      version: "V2.0",
      registration_status: "registered",
      registration_number: "2026SR1234567",
      registration_date: "2026-10-15",
    },
    esc,
  );
  assert.ok(
    regHtml.includes(
      'name="registration_number" value="2026SR1234567" required',
    ),
  );
  assert.ok(
    regHtml.includes(
      'name="registration_date" type="date" value="2026-10-15" required',
    ),
  );
});

test("extractSoftwareCopyrightForm clears registration details unless registered", () => {
  const makeFormData = (obj) => ({ get: (k) => obj[k] ?? null });
  const unreg = extractSoftwareCopyrightForm(
    makeFormData({
      software_name: "工具A",
      version: "V1.0",
      copyright_holders: "华东师范大学，张三\n李四",
      development_work: "核心编码",
      registration_status: "applying",
      registration_number: "2026SR9999999",
      registration_date: "2026-11-01",
    }),
  );
  assert.deepEqual(unreg.copyright_holders, ["华东师范大学", "张三", "李四"]);
  assert.equal(unreg.registration_number, "");
  assert.equal(unreg.registration_date, "");

  const reg = extractSoftwareCopyrightForm(
    makeFormData({
      software_name: "工具A",
      version: "V1.0",
      copyright_holders: "华东师范大学",
      development_work: "核心编码",
      registration_status: "registered",
      registration_number: "2026SR9999999",
      registration_date: "2026-11-01",
    }),
  );
  assert.equal(reg.registration_number, "2026SR9999999");
  assert.equal(reg.registration_date, "2026-11-01");
});

test("research project detail escapes XSS and drops unsafe external artifact links", () => {
  const detail = renderAchievementDetail(
    "research_project",
    {
      project_name: "项目<img src=x onerror=1>",
      student_role: "lead",
      completion_date: "2026-11-10",
      stage_deliverables: "完成原型与实验",
      linked_artifacts: [
        {
          artifact_type: "code",
          name: "恶意链接",
          url: "javascript:alert(1)",
        },
        {
          artifact_type: "prototype",
          name: "演示系统",
          url: "https://example.org/demo",
          file_id: "f1",
        },
      ],
    },
    [{ id: "f1", name: "demo.pdf" }],
    esc,
  );
  assert.ok(!detail.includes("<img src=x"));
  assert.ok(!detail.includes("javascript:alert"));
  assert.ok(detail.includes('href="https://example.org/demo"'));
  assert.ok(detail.includes('rel="noopener noreferrer"'));
  assert.ok(detail.includes("demo.pdf"));

  const fieldsHtml = renderResearchProjectFields(
    { project_name: "测试课题", student_role: "core_member" },
    [],
    esc,
  );
  assert.ok(fieldsHtml.includes("按需关联材料"));
  assert.ok(fieldsHtml.includes("add-artifact-btn"));
});

test("kind-specific role maps, titles, summaries, and growth bars handle new kinds", () => {
  assert.ok(
    "copyright_certificate" in fileRoleLabelsForKind("software_copyright"),
  );
  assert.ok(!("paper_fulltext" in fileRoleLabelsForKind("software_copyright")));
  assert.ok("experiment_report" in fileRoleLabelsForKind("research_project"));
  assert.equal(
    achievementTitle("software_copyright", { software_name: "软著X" }),
    "软著X",
  );
  assert.equal(
    achievementStatusSummary("software_copyright", {
      registration_status: "registered",
      registration_number: "2026SR1111111",
    }),
    "已登记 · 2026SR1111111",
  );
  const verHtml = renderVersionStructuredFields(
    "research_project",
    {
      project_name: "课题A",
      student_role: "other",
      role_description: "算法设计",
      completion_date: "2026-11-01",
      stage_deliverables: "完成基线",
      linked_artifacts: [{ artifact_type: "dataset", name: "数据集1" }],
    },
    esc,
    { fieldLabels: {}, formatValue: (v) => String(v) },
  );
  assert.ok(verHtml.includes("其他（算法设计）"));
  assert.ok(verHtml.includes("数据集：数据集1"));

  const growthHtml = renderGrowth({
    esc,
    icon: () => "",
    btn: () => "",
    heading: (t) => `<h1>${t}</h1>`,
    state: {
      students: [
        {
          id: "s1",
          name: "学生甲",
          year: "2026",
          major: "人工智能",
          number: "001",
          teacher: "导师",
        },
      ],
    },
    role: "student",
    me: { id: "s1" },
    selectedStudent: "s1",
    period: "",
    tab: "personal",
    data: {
      periods: ["2026"],
      warnings: [],
      entries: [],
      counts: {
        materials: 2,
        archives: 2,
        papers: 0,
        annual: 0,
        software_copyrights: 1,
        research_projects: 1,
        pending: 0,
        returned: 0,
      },
      coverage: 2,
      dimensions: [
        "goals",
        "training",
        "contribution",
        "education",
        "exchange",
        "practice",
      ].map((key) => ({
        key,
        label: key,
        count: 0,
        evidence: [],
        score: null,
      })),
      sources: [
        {
          submission_id: "r1",
          title: "系统V1",
          kind: "software_copyright",
          number: 1,
          archived_at: "2026-11-10",
          form: { development_work: "负责后端开发" },
          files: [],
        },
      ],
      trend: [
        {
          month: "2026-11",
          paper: 0,
          annual: 0,
          software_copyright: 1,
          research_project: 1,
        },
      ],
      notice: "材料观察",
    },
  });
  assert.match(growthHtml, /第 1 次提交/);
  assert.match(growthHtml, /系统V1/);
  assert.ok(growthHtml.includes("1 份软著"));
  assert.ok(growthHtml.includes("1 份科研项目"));
  assert.ok(growthHtml.includes("2026-11归档2份"));
});

test("自动退回按审核人类型识别，兼容旧意见并保留教师原话", () => {
  const { extractReviewFeedback } = require("../attachment-correction.js");
  const feedback = (actor_type, opinion, checks = []) =>
    extractReviewFeedback(
      { decisions: [{ actor_type, outcome: "returned", opinion }] },
      { result: { checks } },
    ).items;
  const text = "请按以下意见修改材料后重新提交。\n请补充本人贡献证明。";
  const [auto] = feedback("agent", text);
  assert.equal(auto.title, "退回补正意见");
  assert.equal(auto.summary, text);
  const [legacy] = feedback(undefined, "Agent 材料审核退回补正\n请补交证明。");
  assert.equal(legacy.title, "退回补正意见");
  assert.equal(legacy.summary, "请补交证明。");
  const [teacher] = feedback("human", text);
  assert.equal(teacher.title, "教师复核退回意见");
  assert.equal(teacher.summary, text);
  const checks = [
    {
      rule_id: "paper_title",
      conclusion: "non_compliant",
      explanation: "请核对标题",
    },
  ];
  assert.deepEqual(
    feedback("agent", text, checks).map((item) => item.summary),
    ["请核对标题"],
  );
});

test("未知类别与角色使用中文提示，保留用户填写的名称与软件版本", () => {
  const { renderFrozenReferences } = require("../reference-options.js");
  const ref = renderFrozenReferences(
    [{ title: "课题 V1", kind: "future_kind", version_number: 2 }],
    { esc },
  );
  assert.match(ref, /课题 V1/);
  assert.match(ref, /第 2 次提交/);
  assert.doesNotMatch(ref, /future_kind|V2/);
  const project = renderAchievementDetail(
    "research_project",
    {
      student_role: "future_role",
      linked_artifacts: [{ artifact_type: "future_type", name: "报告" }],
    },
    [],
    esc,
  );
  assert.match(project, /角色待确认/);
  assert.match(project, /其他材料/);
  assert.doesNotMatch(project, /future_/);
  const software = renderSoftwareCopyrightFields({ version: "V1.2" }, esc);
  assert.match(software, /软件版本号/);
  assert.match(software, /value="V1.2"/);
});

test("补正核对显示提交次数和选项名称，保留标题与 DOI 原文", () => {
  const {
    computeDraftDiff,
    renderDiffListHtml,
    renderSubmitConfirmPanel,
  } = require("../attachment-correction.js");
  const diff = computeDraftDiff({
    kind: "paper",
    baselineVersion: {
      number: 1,
      snapshot: { form: { publication_status: "submitted" } },
    },
    currentForm: {
      title: "paper",
      doi: "10.1234/V2",
      publication_status: "future_state",
    },
  });
  const html = renderDiffListHtml(diff, esc);
  assert.match(html, /已投稿 → 待确认/);
  assert.match(html, /paper/);
  assert.match(html, /10\.1234\/V2/);
  assert.doesNotMatch(html, /publication_status|future_state/);
  const panel = renderSubmitConfirmPanel({
    diff,
    esc,
    effectiveArchive: { number: 1 },
  });
  assert.match(panel, /第 2 次提交/);
  assert.match(panel, /原有效归档（第 1 次提交）/);
});
