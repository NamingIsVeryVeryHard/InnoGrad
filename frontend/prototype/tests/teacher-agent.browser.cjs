const { after, before, test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

// Stored 0.9 answers include a positional component tree alongside the answer.
function surfaceMessages(answer, ids, target) {
  const region = target ?? "main";
  const surfaceId = "answer";
  const components = [];
  function add(component, indices, children) {
    const id = [region, component, ...(indices ?? [children[0]])].join("-");
    components.push({ id, component, region, indices, children });
    return id;
  }
  function visit(node, path) {
    return add(
      node.component,
      path,
      node.children?.map((child, i) => visit(child, [...path, i])) ?? [],
    );
  }
  const blocks = [
    ...(answer?.blocks ?? []),
    ...(answer?.surfaces ?? []).map((node) => ({ type: "UI", node })),
  ];
  const children = [];
  for (let i = 0; i < blocks.length;) {
    const start = i;
    if (blocks[i].type === "UI") {
      const visuals = [];
      while (blocks[i]?.type === "UI") {
        visuals.push(visit(blocks[i].node, [i]));
        i++;
      }
      children.push(add("Visual", undefined, visuals));
      continue;
    }
    if (
      (!i || blocks[i - 1].type === "UI") &&
      blocks[i].type === "Fact" &&
      blocks[i + 1]?.type === "Text"
    )
      i++;
    if (blocks[i].type === "Text") {
      while (blocks[i + 1]?.type === "Fact" && blocks[i + 2]?.type === "Text")
        i += 2;
    }
    children.push(add("Paragraph", [start, ++i]));
  }
  components.push({ id: region, component: "Region", region, children });
  if (region === "main")
    components.push({
      id: "detail",
      component: "Region",
      region: "detail",
      children: [],
    });
  const messages = [];
  if (!target) {
    components.push({
      id: "root",
      component: "Reply",
      children: ["main", "detail"],
    });
    messages.push({
      createSurface: {
        surfaceId,
        catalogId: "https://innograd.local/teacher/catalog.json",
      },
    });
  }
  messages.push(
    { updateDataModel: { surfaceId, path: "/" + region, value: ids } },
    { updateComponents: { surfaceId, components } },
  );
  return messages.map((message) => ({ version: "v0.9", ...message }));
}

function attachSurface(turn) {
  if (turn.messages?.[0]?.version === "1.0") return;
  if (turn.answer || turn.run_ids?.length)
    turn.messages = surfaceMessages(turn.answer, turn.run_ids);
}

let server;
let browser;
let origin;

before(async () => {
  const { createServer } = await import("vite");
  server = await createServer({
    root: path.resolve(__dirname, "../.."),
    server: { host: "127.0.0.1", port: 0, hmr: false, watch: null },
    optimizeDeps: {
      entries: ["index.html", "prototype/index.html", "console.html"],
    },
    logLevel: "error",
  });
  await server.listen();
  origin = `http://127.0.0.1:${server.httpServer.address().port}`;
  browser = await chromium.launch();
});

after(async () => {
  await browser?.close();
  await server?.close();
});

const stamp = "2026-11-22T12:00:00+00:00";
const firstRun = "run-overview";
const secondRun = "run-published";
const thirdRun = "run-doctor-published";
const clearedRun = "run-all-years";
const portraitRun = "run-portrait";
const csrfToken = "teacher-csrf";
const include = ["metrics", "items", "sources"];
const yearRange = {
  from: "2026-01-01",
  to: "2026-12-31",
  field: "status_date",
};
const patch = {
  operation: "list",
  basis: null,
  time_range: null,
  clear_time_range: false,
  set_filters: [],
  remove_filter_fields: [],
  group_by: [],
  distinct_subject: "paper_record",
  include,
  sort: null,
  page: 1,
  page_size: null,
  reset_page: true,
};
const publishedAction = {
  group_key: { publication_status: "published" },
  measure: "record_count",
};
const publishedPatch = {
  ...patch,
  set_filters: [
    { field: "publication_status", operator: "eq", value: "published" },
  ],
};
const unsafeText = '<span data-untrusted-markup="true">不可信文本</span>';
const unrelatedRun = "run-outside-this-turn";
const externalMarkdown = "[外部资料](https://example.invalid/reference)";
const firstQuestion = "今年论文发表情况";
const secondQuestion = "只看博士";
const namedQuestion = "请列出联调学生甲已发表的论文。";
const savedNamedQuestion = "请列出指定学生已发表的论文";
async function captureVisual(page, filename) {
  if (process.env.VISUAL_ACCEPTANCE_DIR) {
    await page.screenshot({
      path: path.join(process.env.VISUAL_ACCEPTANCE_DIR, filename),
      animations: "disabled",
    });
  }
}
const metricNode = {
  component: "Metric",
  run: "r1",
  metric: "paper_record_count",
};
function withVisual(reply, surfaces, blocks = []) {
  return { ...reply, turn: { ...reply.turn, answer: { surfaces, blocks } } };
}

const narrative = {
  type: "Text",
  text: `先统计论文 [${unrelatedRun}]。\n${unsafeText}\n${externalMarkdown}`,
  runs: ["r1"],
};
function visualResponse(reply) {
  return withVisual(
    reply,
    [
      {
        component: "Section",
        text: "年度论文统计",
        children: [
          {
            component: "Row",
            children: [
              metricNode,
              { component: "Metric", run: "r1", metric: "paper_student_count" },
            ],
          },
          { component: "BarChart", run: "r1", dimension: "publication_status" },
        ],
      },
      {
        component: "Column",
        children: [
          {
            component: "Grid",
            children: [
              { component: "DonutChart", run: "r1" },
              { component: "LineChart", run: "r1", measure: "student_count" },
            ],
          },
          {
            component: "DataTable",
            run: "r1",
            fields: ["title", "publication_status"],
          },
          {
            component: "Accordion",
            text: "材料",
            children: [{ component: "Evidence", run: "r1" }],
          },
        ],
      },
    ],
    [narrative, { type: "Fact", run: "r1", metric: "paper_record_count" }],
  );
}

function nativeSurface(surfaceId, components, results = []) {
  const messages = [
    {
      version: "1.0",
      createSurface: {
        surfaceId,
        catalogId: "https://innograd.local/teacher/catalog.json",
        components,
      },
    },
  ];
  if (results.length) {
    messages.push({
      version: "1.0",
      updateDataModel: {
        surfaceId,
        path: "/results",
        value: Object.fromEntries(
          results.map((result, index) => [
            `r${index + 1}`,
            {
              metrics: Object.fromEntries(
                result.summary.metrics
                  .filter((metric) => metric.group_key == null)
                  .map(({ key, value }) => [key, value]),
              ),
            },
          ]),
        ),
      },
    });
  }
  return messages;
}

function query(filters = [], overrides = {}) {
  return {
    domain: "paper",
    operation: "aggregate",
    basis: "current_effective_archives",
    time_range: yearRange,
    filters,
    group_by: ["publication_status"],
    distinct_subject: "paper_record",
    include,
    sort: { field: "status_date", direction: "desc" },
    page: 1,
    page_size: 50,
    ...overrides,
  };
}

function filter(field, value, operator = "eq") {
  return { field, value, operator };
}

function paper(overrides = {}) {
  const submissionId = overrides.submission_id || "sub-1";
  const studentId = overrides.student_id || "stu-1";
  return {
    item_kind: "paper_record",
    submission_id: submissionId,
    version_id: `version-${submissionId}`,
    archive_id: `arch-${submissionId}`,
    student_id: studentId,
    student_name: "联调学生甲",
    student_number: "001",
    year: "2026级",
    title: "合成甲当年发表",
    publication_status: "published",
    status_date: "2026-10-20",
    submission_date: "2026-06-11",
    publication_date: "2026-10-20",
    journal: "教育研究",
    contribution: "负责实验与论文撰写",
    major: "智能教育",
    direction: "教育数据挖掘",
    stage: "博士阶段",
    degree: "博士",
    version_number: 1,
    review_status: "archived",
    review_actor_type: "human",
    archived_at: stamp,
    source_ids: [`version-${submissionId}`],
    links: {
      submission_url: `/api/v1/submissions/${submissionId}`,
      portrait_url: `/api/v1/students/${studentId}/portrait`,
    },
    ...overrides,
  };
}

function result(id, headline, appliedQuery, items, metrics, breakdown = []) {
  return {
    schema_version: "teacher-agent-result-1",
    conversation_id: "c1",
    query_run_id: id,
    status: "ok",
    applied_query: appliedQuery,
    summary: {
      headline,
      metrics: metrics.map((metric, i) => ({
        key: [
          "paper_record_count",
          "paper_student_count",
          "paper_submitted_record_count",
          "paper_accepted_record_count",
          "paper_published_record_count",
        ][i],
        ...metric,
      })),
      breakdown,
      scope_student_count: 2,
      data_as_of: stamp,
      basis: appliedQuery.basis,
      notice: "同一成果可能有多条申报记录。",
    },
    items,
    portrait: null,
    pagination: {
      page: 1,
      page_size: 50,
      total: items.length,
      has_more: false,
    },
    sources: items.map((item) => ({
      source_id: item.version_id,
      kind: "paper",
      student_id: item.student_id,
      submission_id: item.submission_id,
      version_id: item.version_id,
      version_number: item.version_number,
      archive_id: item.archive_id,
      field_pointers: [
        "title",
        "publication_status",
        "submission_date",
        "publication_date",
        "contribution",
      ]
        .filter((field) => item[field])
        .map((field) => ({
          field,
          pointer: `/form/${field}`,
          value: item[field],
          verification: "human_approved_submission",
        })),
      ...item.links,
      files: [
        {
          file_id: "file-1",
          name: "发表证明.pdf",
          download_url: "/api/v1/files/file-1/download",
        },
        {
          file_id: "invalid-file",
          name: "无效地址",
          download_url: "data:text/plain,invalid",
        },
      ],
    })),
  };
}

function buildScenario() {
  const doctorQuery = query([filter("degree", "博士")]);
  const publishedQuery = query(
    [filter("degree", "博士"), filter("publication_status", "published")],
    { operation: "list", group_by: [] },
  );
  const doctorItems = [
    paper(),
    paper({
      submission_id: "sub-2",
      version_number: 2,
      status_date: "2026-03-14",
      publication_date: "2026-03-14",
    }),
    paper({
      submission_id: "sub-3",
      title: "合成甲当年录用",
      publication_status: "accepted",
      status_date: "2026-02-18",
      acceptance_date: "2026-02-18",
      publication_date: null,
    }),
  ];
  const overview = result(
    firstRun,
    "年度论文统计",
    query(),
    [
      ...doctorItems,
      paper({
        submission_id: "sub-4",
        student_id: "stu-2",
        student_name: "联调学生乙",
        degree: "硕士",
        title: "合成乙当年发表",
        status_date: "2026-02-09",
        publication_date: "2026-02-09",
      }),
      paper({
        submission_id: "sub-6",
        student_id: "stu-2",
        student_name: "联调学生乙",
        degree: "硕士",
        title: "合成乙当年投稿",
        publication_status: "submitted",
        status_date: "2026-01-11",
        submission_date: "2026-01-11",
        publication_date: null,
      }),
    ],
    [
      { label: "论文申报记录数", value: 5, unit: "条", drilldown_patch: patch },
      {
        label: "涉及学生人数",
        value: 2,
        unit: "人",
        drilldown_patch: { ...patch, distinct_subject: "student" },
      },
      { label: "已投稿论文记录数", value: 1, unit: "条" },
      { label: "已录用论文记录数", value: 1, unit: "条" },
      {
        label: "已发表论文记录数",
        value: 3,
        unit: "条",
        drilldown_patch: patch,
      },
    ],
    [
      {
        group_key: { publication_status: "submitted" },
        label: "submitted",
        record_count: 1,
        student_count: 1,
        drilldown_patch: patch,
      },
      {
        group_key: { publication_status: "accepted" },
        label: "accepted",
        record_count: 1,
        student_count: 1,
        drilldown_patch: patch,
      },
      {
        group_key: { publication_status: "published" },
        label: "published",
        record_count: 3,
        student_count: 2,
        drilldown_patch: publishedPatch,
      },
    ],
  );
  const doctor = result(
    secondRun,
    "博士生论文统计",
    doctorQuery,
    doctorItems,
    [
      { label: "论文申报记录数", value: 3, unit: "条", drilldown_patch: patch },
      {
        label: "涉及学生人数",
        value: 1,
        unit: "人",
        drilldown_patch: { ...patch, distinct_subject: "student" },
      },
      {
        label: "已发表论文记录数",
        value: 2,
        unit: "条",
        drilldown_patch: patch,
      },
      { label: "已录用论文记录数", value: 1, unit: "条" },
      { label: "已投稿论文记录数", value: 0, unit: "条" },
    ],
    [
      {
        group_key: { publication_status: "published" },
        label: "published",
        record_count: 2,
        student_count: 1,
        drilldown_patch: publishedPatch,
      },
    ],
  );
  const published = result(
    thirdRun,
    "已发表论文明细",
    publishedQuery,
    doctor.items.slice(0, 2),
    [
      {
        key: "paper_record_count",
        label: "论文申报记录数",
        value: 2,
        unit: "条",
        drilldown_patch: patch,
      },
      {
        key: "paper_student_count",
        label: "涉及学生人数",
        value: 1,
        unit: "人",
        drilldown_patch: { ...patch, distinct_subject: "student" },
      },
      {
        key: "paper_submitted_record_count",
        label: "已投稿论文记录数",
        value: 0,
        unit: "条",
      },
      {
        key: "paper_accepted_record_count",
        label: "已录用论文记录数",
        value: 0,
        unit: "条",
      },
      {
        key: "paper_published_record_count",
        label: "已发表论文记录数",
        value: 2,
        unit: "条",
        drilldown_patch: patch,
      },
      {
        key: "paper_published_student_count",
        label: "已发表涉及学生数",
        value: 1,
        unit: "人",
        drilldown_patch: { ...publishedPatch, distinct_subject: "student" },
      },
    ],
    [
      {
        group_key: { publication_status: "published" },
        label: "published",
        record_count: 2,
        student_count: 1,
        drilldown_patch: publishedPatch,
      },
    ],
  );
  const older = paper({
    submission_id: "sub-5",
    title: "往年正式归档论文",
    status_date: "2025-09-18",
    submission_date: "2025-06-11",
    publication_date: "2025-09-18",
  });
  const cleared = result(
    clearedRun,
    "不限日期的已发表论文",
    { ...publishedQuery, time_range: null },
    [...published.items, older],
    [{ label: "已发表论文记录数", value: 3, unit: "条" }],
  );
  const [item] = published.items;
  const named = result(
    firstRun,
    "联调学生甲已发表论文",
    query(
      [
        filter("publication_status", "published"),
        filter("student_id", "stu-1"),
      ],
      {
        operation: "list",
        time_range: null,
        group_by: [],
      },
    ),
    published.items,
    published.summary.metrics,
  );
  const portrait = result(
    portraitRun,
    "联调学生甲的成长画像",
    query([filter("student_id", item.student_id)], {
      operation: "portrait",
      time_range: null,
      group_by: [],
    }),
    [],
    [],
  );
  portrait.sources = published.sources.slice(0, 1);
  portrait.portrait = {
    student_id: item.student_id,
    student_name: item.student_name,
    student_number: item.student_number,
    year: item.year,
    degree: item.degree,
    major: item.major,
    direction: item.direction,
    stage: item.stage,
    teachers: [{ id: "teacher", name: "指导教师甲" }],
    basis: "current_effective_archives",
    counts: { paper_records: 2, annual_records: 1 },
    pending_snapshot_count: 0,
    ability_assessment: "待评价",
    inferences: [],
    records: [
      {
        source_id: item.version_id,
        archive_id: item.archive_id,
        submission_id: item.submission_id,
        version_id: item.version_id,
        version_number: item.version_number,
        decision_id: "decision-1",
        review_actor_type: "human",
        archived_at: stamp,
        title: item.title,
        publication_status: item.publication_status,
        status_date: item.status_date,
        journal: item.journal,
        doi: "",
        contribution: item.contribution,
      },
    ],
    portrait_url: item.links.portrait_url,
    notice: "画像只汇总可核实的归档材料。",
  };
  return { overview, doctor, published, cleared, named, portrait };
}

function holdResponse() {
  const entered = Promise.withResolvers();
  const released = Promise.withResolvers();
  return {
    entered: entered.promise,
    release: released.resolve,
    async wait() {
      entered.resolve();
      await released.promise;
    },
  };
}

async function openWorkspace(
  testContext,
  role,
  entry = "/prototype/",
  options = {},
) {
  const context = await browser.newContext();
  const heldResponses = [];
  testContext.after(async () => {
    for (const response of heldResponses) response.release();
    await context.close();
  });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const errors = [];
  const reads = [];
  const writes = [];
  const scenario = buildScenario();
  const turns = [];
  let drillCount = 0;
  const receipts = new Map();
  const faults = {
    revoked: false,
    revokedTurn: null,
    detailStatus: 200,
    runStatus: 200,
    loseNextReceipt: false,
    holdDetail: null,
    holdRun: null,
    holdTurn: null,
  };
  let created = false;

  const summary = () => ({
    id: "c1",
    title: "论文查询",
    active_domain: turns.at(-1)?.turn.resolved_query?.domain ?? "paper",
    turn_count: turns.length,
    lock_version: turns.length,
    updated_at: stamp,
  });
  const detail = () => {
    const latest = turns.at(-1);
    const isRevoked = (turn) =>
      faults.revoked || turn?.id === faults.revokedTurn;
    const latestRevoked = isRevoked(latest?.turn);
    return {
      conversation: summary(),
      active_query: latestRevoked ? null : latest?.turn.resolved_query || null,
      turns: turns.map(({ turn }) =>
        isRevoked(turn)
          ? {
              ...turn,
              user_message: "当时的查询范围已变更",
              resolved_query: null,
              access_revoked: true,
              run_id: null,
              run_ids: [],
              messages: [],
              clarification: null,
            }
          : {
              ...turn,
              answer: null,
              clarification:
                turn.answer?.kind === "clarification" &&
                !turn.clarification?.student_candidates?.length
                  ? null
                  : turn.clarification,
            },
      ),
      earlier_results: Object.fromEntries(
        turns
          .slice(0, -1)
          .filter(
            ({ turn, results }) =>
              !isRevoked(turn) &&
              turn.messages?.[0]?.version === "1.0" &&
              results?.length,
          )
          .map(({ turn, results }) => [turn.id, results]),
      ),
      latest_results: latestRevoked ? [] : latest?.results,
      latest_result: latestRevoked ? null : latest?.result,
    };
  };
  const responseFor = (index, input) => {
    const mode = options.resultMode?.[index];
    const card =
      input.patch?.remove_filter === "degree"
        ? scenario.overview
        : input.message === "查看学生画像"
          ? scenario.portrait
          : input.message === namedQuestion
            ? scenario.named
            : [
                scenario.overview,
                scenario.doctor,
                scenario.published,
                scenario.cleared,
              ][index - 1];
    const batches = (
      ["fallback", "empty", "duplicate"].includes(mode)
        ? [scenario.overview, scenario.doctor]
        : [card]
    ).map((result) => ({ ...result, turn_id: `turn-${index}` }));
    const latest = batches.at(-1);
    const turn = {
      id: `turn-${index}`,
      turn_index: index,
      created_at: stamp,
      input_mode: input.mode,
      user_message:
        input.mode === "drilldown_patch"
          ? "筛选查询"
          : input.message === namedQuestion
            ? savedNamedQuestion
            : input.message,
      resolved_query: latest.applied_query,
      status: "succeeded",
      access_revoked: false,
      run_id: latest.query_run_id,
      run_ids: batches.map((item) => item.query_run_id),
      clarification: null,
      error_code: null,
      answer_error: null,
    };
    return {
      conversation_id: "c1",
      turn,
      conversation_lock_version: index,
      ...(mode === "fallback"
        ? { result: latest }
        : {
            results:
              mode === "empty"
                ? []
                : mode === "duplicate"
                  ? [...batches, latest]
                  : batches,
            result: latest,
          }),
    };
  };

  page.on("pageerror", (error) => errors.push(error.message));
  await context.route(
    (url) =>
      ["http:", "https:"].includes(url.protocol) && url.origin !== origin,
    (route) => {
      errors.push(`External request: ${new URL(route.request().url()).origin}`);
      return route.abort();
    },
  );
  const hold = (kind) => {
    const barrier = holdResponse();
    faults[kind] = barrier;
    heldResponses.push(barrier);
    return barrier;
  };
  await context.route(
    (url) => url.origin === origin && url.pathname.startsWith("/api/v1/"),
    async (route) => {
      const request = route.request();
      const endpoint = new URL(request.url()).pathname.slice("/api/v1".length);
      if (endpoint === "/me") {
        await faults.holdIdentity?.wait();
        return route.fulfill({
          json: { id: role, name: "测试账号", role, csrf_token: csrfToken },
        });
      }
      if (
        role === "student" &&
        endpoint === "/review-notifications" &&
        request.method() === "GET"
      )
        return route.fulfill({ json: [] });
      if (endpoint === "/workbench/summary")
        return route.fulfill({
          json: {
            student_count: 1,
            status_counts: { archived: 1 },
            archived: 1,
            todos: Object.fromEntries(
              ["all", "pending", "returned"].map((filter) => [
                filter,
                { count: 0, items: [] },
              ]),
            ),
            task_count: 0,
            tasks: [],
            reminder_count: 0,
            reminders: [],
            students: [{ id: "stu-1", name: "联调学生甲", number: "001" }],
          },
        });
      if (endpoint === "/ai/capabilities")
        return route.fulfill({
          json: { workflow: "manual", model_configured: false },
        });
      if (endpoint === "/people")
        return route.fulfill({
          json: [{ id: "stu-1", name: "联调学生甲", role: "student" }],
        });
      if (endpoint === "/students")
        return route.fulfill({
          json: [
            {
              id: "stu-1",
              name: "联调学生甲",
              number: "001",
              year: "2026",
              degree: "博士",
              major: "计算机科学",
              stage: "博士阶段",
              teachers: [],
            },
          ],
        });
      if (endpoint === "/submissions/sub-1")
        return route.fulfill({
          json: {
            id: "sub-1",
            student_id: "stu-1",
            reviewer_id: "teacher",
            kind: "paper",
            status: "archived",
            lock_version: 1,
            current_version_id: "version-sub-1",
            versions: [
              {
                id: "version-sub-1",
                number: 1,
                created_at: "2026-06-11T00:00:00Z",
                snapshot: {
                  form: {
                    title: "合成甲当年发表",
                    publication_status: "published",
                    submission_date: "2026-06-11",
                    publication_date: "2026-10-20",
                    contribution: "负责实验与论文撰写",
                  },
                  file_ids: ["file-1"],
                  references: [],
                },
              },
            ],
            files: [{ id: "file-1", name: "发表证明.pdf", size: 100 }],
            decisions: [],
            reviewer_changes: [],
            created_at: "2026-06-01T00:00:00Z",
            ai_jobs: [],
          },
        });
      if (endpoint === "/students/stu-1/portrait")
        return route.fulfill({
          json: {
            student_id: "stu-1",
            student_name: "联调学生甲",
            records: [
              {
                submission_id: "sub-1",
                version_id: "version-sub-1",
                version_number: 1,
                kind: "paper",
                archived_at: stamp,
                facts: [
                  {
                    field: "title",
                    value: "合成甲当年发表",
                    verification: "human_approved_submission",
                  },
                ],
              },
            ],
            periods: ["2026"],
            warnings: [],
            entries: [],
            counts: { paper_records: 1, annual_records: 0 },
            dimensions: [],
            sources: [],
            trend: [],
            coverage: 1,
            notice: "材料观察",
          },
        });
      if (endpoint === "/students/stu-1/growth")
        return route.fulfill({
          json: {
            periods: ["2026"],
            warnings: [],
            entries: [],
            counts: {
              materials: 2,
              archives: 2,
              papers: 2,
              annual: 0,
              pending: 0,
              returned: 0,
            },
            dimensions: [],
            sources: [],
            trend: [],
            coverage: 1,
            notice: "材料观察",
          },
        });
      if (!endpoint.startsWith("/teacher-agent/"))
        return route.fulfill({ json: [] });
      if (endpoint === "/teacher-agent/harness")
        return route.fulfill({ json: options.harness ?? {} });
      if (endpoint === "/teacher-agent/preferences") {
        options.harness.preferences = request.postDataJSON();
        return route.fulfill({ json: options.harness.preferences });
      }
      if (endpoint === "/teacher-agent/history") {
        const q = new URL(request.url()).searchParams.get("q");
        return route.fulfill({ json: q === "竞赛" ? [summary()] : [] });
      }
      if (endpoint.endsWith("/runtime/events")) return options.events(route);
      if (endpoint.endsWith("/runtime")) {
        return (
          options.runtime?.(route, endpoint) ??
          route.fulfill({
            json: { status: "finished", tools: [], steering: [] },
          })
        );
      }
      if (request.method() === "GET") {
        reads.push(endpoint);
        if (endpoint.endsWith("/conversations"))
          return route.fulfill({ json: created ? [summary()] : [] });
        if (endpoint.includes("/runs/")) {
          await faults.holdRun?.wait();
          const runId = endpoint.split("/").at(-1);
          const card = turns
            .flatMap(({ results, result }) => results ?? [result])
            .find((item) => item.query_run_id === runId);
          const revoked =
            faults.revoked || card?.turn_id === faults.revokedTurn;
          if (revoked || faults.runStatus !== 200) {
            return route.fulfill({
              status: revoked ? 404 : faults.runStatus,
              json: { detail: "查询结果不可访问", code: "not_found" },
            });
          }
          return card
            ? route.fulfill({ json: card })
            : route.fulfill({
                status: 404,
                json: { detail: "查询结果不可访问" },
              });
        }
        await faults.holdDetail?.wait();
        if (faults.detailStatus !== 200) {
          return route.fulfill({
            status: faults.detailStatus,
            json: { detail: "对话不可访问" },
          });
        }
        return route.fulfill({ json: detail() });
      }
      const body = request.postDataJSON();
      writes.push({ endpoint, body, headers: request.headers() });
      if (endpoint.endsWith("/drilldown")) {
        const reply = responseFor(turns.length + ++drillCount, { patch: body });
        const region = new URL(request.url()).searchParams.get("region");
        if (region === "inline")
          return route.fulfill({ json: { result: reply.result } });
        const { result } = options.turnResponse?.(reply) ?? reply;
        const fields =
          result.items[0]?.item_kind === "student_summary"
            ? ["student_name", "matched_record_count"]
            : ["student_name", "title"];
        const surfaces = [
          { component: "Filters", run: "r1" },
          ...(result.items.length
            ? [{ component: "DataTable", run: "r1", fields }]
            : []),
          { component: "Pagination", run: "r1" },
        ];
        const target = body.metric || body.measure ? "detail" : region;
        const messages = surfaceMessages(
          { surfaces },
          [result.query_run_id],
          target,
        );
        return route.fulfill({
          json: { result, answer: { surfaces }, target, messages },
        });
      }
      if (endpoint.endsWith("/conversations")) {
        created = true;
        return route.fulfill({ status: 201, json: summary() });
      }
      const key = request.headers()["idempotency-key"];
      await faults.holdTurn?.wait();
      if (faults.cancelTurn) {
        faults.cancelTurn = false;
        return route.fulfill({
          status: 409,
          json: { code: "TURN_CANCELLED", detail: "本轮已停止" },
        });
      }
      if (receipts.has(key)) return route.fulfill({ json: receipts.get(key) });
      if (
        faults.rejectNextTurn ||
        body.expected_lock_version !== turns.length
      ) {
        faults.rejectNextTurn = false;
        return route.fulfill({
          status: 409,
          json: { detail: "对话版本已更新" },
        });
      }
      const reply = responseFor(turns.length + 1, body.input);
      const response = options.turnResponse?.(reply) ?? reply;
      attachSurface(response.turn);
      turns.push(response);
      receipts.set(key, response);
      if (faults.loseNextReceipt) {
        faults.loseNextReceipt = false;
        return route.abort();
      }
      return route.fulfill({ json: response });
    },
  );

  const panel = page.getByRole("dialog", { name: "InnoGrad Agent 对话" });
  const openAgent = async () => {
    await page
      .getByRole("button", { name: "打开 Agent 助手", exact: true })
      .click();
    await panel.waitFor();
    if (options.harness?.runs.length) return;
    await panel
      .getByLabel(
        role === "teacher" || role === "manager" ? "你的问题" : "输入消息",
      )
      .waitFor();
  };
  const sendQuestion = async (question) => {
    const label =
      role === "teacher" || role === "manager" ? "你的问题" : "输入消息";
    await panel.getByLabel(label).fill(question);
    await panel
      .getByRole("button", {
        name:
          role === "teacher" || role === "manager"
            ? /发送问题|发送追问/
            : "发送消息",
      })
      .click();
  };
  await page.goto(origin + entry);
  await page
    .getByRole("button", {
      name: entry === "/console.html" ? "退出" : "当前账号与系统设置",
      exact: true,
    })
    .waitFor();
  return {
    page,
    panel,
    openAgent,
    sendQuestion,
    errors,
    reads,
    writes,
    turns,
    faults,
    hold,
  };
}

const conversationEndpoint = "/teacher-agent/conversations/c1";
const turnEndpoint = `${conversationEndpoint}/turns`;
const runEndpoint = (id) => `/teacher-agent/runs/${id}`;
const resultCard = (panel, id) => panel.locator(`#agent-run-${id}`);
const userBubbles = (panel) => panel.locator(".teacher-turn .bubble.user");
const currentConversation = (panel) =>
  panel.locator(".teacher-chat").getAttribute("data-conversation");
async function reopenConversation(panel) {
  await panel.getByRole("button", { name: "更多", exact: true }).click();
  await panel.locator('nav [aria-current="true"]').click();
}
async function menuAction(panel, name) {
  await panel.getByRole("button", { name: "更多", exact: true }).click();
  await panel
    .getByRole("navigation", { name: "助手菜单" })
    .getByRole("button", { name, exact: true })
    .click();
}

test("教师引擎未配置时提示检查配置，恢复后可以发送", async (t) => {
  const harness = { runtime: "disabled", runs: [] };
  const { panel, openAgent, writes } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    { harness },
  );
  await openAgent();
  await panel.getByText(/智能问答未启用/).waitFor();
  const input = panel.getByLabel("你的问题");
  assert.ok(await input.isDisabled());
  assert.equal(writes.length, 0);
  harness.runtime = "pi";
  await panel.getByRole("button", { name: "重新检查" }).click();
  await input.fill("今年博士生发表了多少篇论文？");
  assert.ok(await panel.locator("button.send").isEnabled());
});

test("更多菜单可键盘导航、点外收起，Escape 不关闭对话", async (t) => {
  const { panel, openAgent, page } = await openWorkspace(
    t,
    "teacher",
    "/console.html",
  );
  await openAgent();
  const more = panel.getByRole("button", { name: "更多", exact: true });
  const list = panel.getByRole("navigation", { name: "助手菜单" });
  assert.equal(await list.count(), 0);
  await more.press("Enter");
  await list.getByRole("button").first().and(panel.locator(":focus")).waitFor();
  await page.keyboard.press("End");
  await list
    .getByRole("button", { name: "偏好设置" })
    .and(panel.locator(":focus"))
    .waitFor();
  await page.keyboard.press("Escape");
  assert.equal(await list.count(), 0);
  assert.ok(await more.evaluate((el) => el.matches(":focus")));
  await more.click();
  await panel.getByLabel("你的问题").click();
  assert.equal(await list.count(), 0);
  await menuAction(panel, "全部历史记录");
  await panel.getByLabel("搜索对话").press("Escape");
  assert.ok(await panel.getByLabel("你的问题").isVisible());
});

test("管理面板可检索历史、保存和清除偏好，隐藏部署引擎", async (t) => {
  const harness = {
    runtime: "pi",
    can_steer: true,
    runs: [],
    reviews: { running: 1, queued: 2 },
    preferences: { verbosity: null, presentation: null },
  };
  const { panel, openAgent, errors, page } = await openWorkspace(
    t,
    "teacher",
    "/console.html",
    { harness },
  );
  await page.setViewportSize({ width: 360, height: 640 });
  await openAgent();
  await menuAction(panel, "运行记录");
  await panel.getByText("最近的查询", { exact: true }).waitFor();
  assert.doesNotMatch(await panel.innerText(), /当前引擎|Pi/);
  await panel.getByText("运行中 1 · 排队中 2").waitFor();
  await menuAction(panel, "偏好设置");
  await panel.getByLabel("回答详略").selectOption("brief");
  await panel.getByLabel("呈现方式").selectOption("chart");
  await panel.getByText("保存偏好").click();
  await panel.getByText("偏好已保存").waitFor();
  assert.deepEqual(harness.preferences, {
    verbosity: "brief",
    presentation: "chart",
  });
  await panel.getByText("清除偏好").click();
  await panel.getByText("偏好已清除").waitFor();
  assert.deepEqual(harness.preferences, {
    verbosity: null,
    presentation: null,
  });
  await menuAction(panel, "全部历史记录");
  await panel.getByLabel("搜索对话").fill("竞赛");
  await panel.getByLabel("搜索对话").press("Enter");
  assert.ok(
    await panel.evaluate((node) => node.scrollWidth <= node.clientWidth),
  );
  await panel.getByRole("button", { name: /成果查询/ }).click();
  await panel.getByLabel("你的问题").waitFor();
  assert.equal(await currentConversation(panel), "c1");
  assert.deepEqual(errors, []);
});

test("全部历史支持翻页、冲突重试、重命名、归档当前对话和恢复", async (t) => {
  const { page, panel, openAgent, errors } = await openWorkspace(
    t,
    "teacher",
    "/console.html",
  );
  await page.setViewportSize({ width: 360, height: 640 });
  const items = Array.from({ length: 55 }, (_, i) => ({
    id: "c" + (i + 1),
    status: "active",
    title: "历史问题 " + (i + 1),
    turn_count: 0,
    lock_version: 2,
    updated_at: stamp,
  }));
  const first = items[0];
  const changes = [];
  await page.route("**/teacher-agent/conversations**", (route) => {
    const request = route.request();
    const { pathname, searchParams } = new URL(request.url());
    if (pathname.endsWith("/conversations")) {
      const offset = Number(searchParams.get("offset"));
      const limit = Number(searchParams.get("limit") || 50);
      const status = searchParams.get("status") || "active";
      return route.fulfill({
        json: items
          .filter((item) => item.status === status)
          .slice(offset, offset + limit),
      });
    }
    if (request.method() === "GET")
      return route.fulfill({ json: { conversation: first, turns: [] } });
    assert.equal(request.method(), "PATCH");
    assert.ok(pathname.endsWith(conversationEndpoint));
    const { expected_lock_version, ...patch } = request.postDataJSON();
    changes.push({ expected_lock_version, ...patch });
    if (changes.length === 1) {
      first.title = "其他窗口更新";
      first.lock_version++;
      return route.fulfill({ status: 409, json: { detail: "stale" } });
    }
    if (changes.length === 4) {
      return route.fulfill({
        status: 409,
        json: { detail: "查询范围已变更，无法恢复对话" },
      });
    }
    Object.assign(first, patch);
    first.lock_version++;
    return route.fulfill({ json: first });
  });
  await openAgent();
  const draft = panel.getByLabel("你的问题");
  await draft.fill("保留草稿");
  await menuAction(panel, "全部历史记录");
  const history = panel.getByRole("region", { name: "全部历史记录" });
  const button = (name) => history.getByRole("button", { name, exact: true });
  const more = button("加载更多");
  await more.click();
  await history.getByText(/历史问题 55/).waitFor();
  const row = history.locator('[data-conversation-id="c1"]');
  async function rename() {
    await row.getByText("重命名").click();
    await history.getByLabel("对话标题").fill("  新标题  ");
    await button("保存").click();
  }
  await rename();
  await history.getByText(/其他窗口更新/).waitFor();
  await history.getByText(/已变更/).waitFor();
  await rename();
  await row.getByText(/新标题/).waitFor();
  await page.keyboard.press("Escape");
  assert.equal(await draft.inputValue(), "保留草稿");
  await menuAction(panel, "全部历史记录");
  await row.getByText("归档", { exact: true }).click();
  await row.waitFor({ state: "detached" });
  assert.equal(await currentConversation(panel), "");
  await button("已归档").click();
  await row.getByText(/新标题/).waitFor();
  await row.getByText("恢复").click();
  await history.getByText(/查询范围已变更/).waitFor();
  await row.getByText("恢复").click();
  await history.getByText("暂无已归档对话").waitFor();
  await button("未归档").click();
  await row.getByText(/新标题/).waitFor();
  await page.keyboard.press("Escape");
  assert.equal(await draft.inputValue(), "");
  assert.deepEqual(changes, [
    { expected_lock_version: 2, title: "新标题" },
    { expected_lock_version: 3, title: "新标题" },
    { expected_lock_version: 4, status: "archived" },
    { expected_lock_version: 5, status: "active" },
    { expected_lock_version: 5, status: "active" },
  ]);
  assert.deepEqual(errors, []);
});

test("切换账号后忽略旧账号未完成的重命名", async (t) => {
  const { page, panel, openAgent, errors } = await openWorkspace(
    t,
    "teacher",
    "/console.html",
  );
  const switchAccount = (title) =>
    page.evaluate((title) => {
      const conversation = {
        id: title,
        title,
        status: "active",
        turn_count: 0,
        lock_version: 0,
      };
      const api = async (path, options) => {
        if (path.endsWith("/harness")) return {};
        if (options.method === "PATCH") {
          await new Promise((resolve) => {
            window.finishRename = resolve;
          });
          return { ...conversation, title: "旧账号的新标题", lock_version: 1 };
        }
        if (path.endsWith("/" + title)) return { conversation, turns: [] };
        return [conversation];
      };
      window.dispatchEvent(
        new CustomEvent("innograd:session", {
          detail: { user: { role: "teacher", id: title }, api },
        }),
      );
    }, title);
  await switchAccount("first");
  await openAgent();
  await menuAction(panel, "全部历史记录");
  await panel.getByText("重命名").click();
  await panel.getByLabel("对话标题").fill("旧账号的新标题");
  await panel.getByText("保存", { exact: true }).click();
  await page.waitForFunction(() => !!window.finishRename);
  await switchAccount("second");
  await openAgent();
  await page.evaluate(() => window.finishRename());
  await panel.getByRole("button", { name: "更多", exact: true }).click();
  const menu = panel.getByRole("navigation", { name: "助手菜单" });
  await menu.getByText("second").waitFor();
  assert.doesNotMatch(await menu.innerText(), /first|旧账号/);
  assert.deepEqual(errors, []);
});

test(
  "重开窗口恢复 DSH 进度，断线后按序续传，只能停止",
  { timeout: 15000 },
  async (t) => {
    const run = {
      conversation_id: "c1",
      key: "secret-key",
      tools: ["query_papers"],
      status: "running",
      updated_at: stamp,
      seq: 1,
    };
    const harness = {
      runtime: "dsh",
      can_steer: false,
      runs: [run],
      preferences: {},
    };
    const cursors = [];
    const resumed = Promise.withResolvers();
    const { panel, openAgent, errors } = await openWorkspace(
      t,
      "teacher",
      "/prototype/",
      {
        harness,
        runtime(route) {
          if (route.request().postDataJSON()?.action === "stop") {
            run.status = "cancelled";
            run.seq = cursors.length + 2;
          }
          return route.fulfill({ json: run });
        },
        events(route) {
          cursors.push(
            new URL(route.request().url()).searchParams.get("after"),
          );
          const seq = cursors.length + 1;
          const tools = [seq === 2 ? "list_competitions" : "summarize_papers"];
          if (seq === 3) resumed.resolve();
          return route.fulfill({
            contentType: "text/event-stream",
            body: `id: ${seq}\ndata: ${JSON.stringify({ ...run, tools, seq })}\n\n`,
          });
        },
      },
    );
    await openAgent();
    await resumed.promise;
    await panel.getByText("正在重新连接…").waitFor();
    assert.deepEqual(cursors.slice(0, 2), ["1", "2"]);
    await panel.getByRole("button", { name: "收起对话" }).click();
    await openAgent();
    await menuAction(panel, "运行记录");
    await panel.getByText("最近的查询", { exact: true }).waitFor();
    assert.doesNotMatch(await panel.innerText(), /当前引擎|DSH/);
    assert.doesNotMatch(
      await panel.innerText(),
      /secret-key|query_papers|查询论文/,
    );
    await panel.getByRole("button", { name: /运行中/ }).click();
    await panel.getByRole("button", { name: "停止查询" }).waitFor();
    assert.equal(await panel.getByLabel("追加指令").count(), 0);
    await panel.getByRole("button", { name: "停止查询" }).click();
    await panel.getByText(/已停止.*重新提问/).waitFor();
    assert.equal(run.status, "cancelled");
    assert.deepEqual(errors, []);
  },
);

test("提交后收起并重开窗口，运行结束后读取原结果，不重复提问", async (t) => {
  const harness = { runtime: "pi", can_steer: true, runs: [], preferences: {} };
  const saved = Promise.withResolvers();
  const run = {
    conversation_id: "c1",
    status: "running",
    tools: ["query_papers"],
    updated_at: stamp,
    seq: 1,
  };
  let streams = 0;
  const { panel, openAgent, sendQuestion, errors, writes, hold } =
    await openWorkspace(t, "teacher", "/console.html", {
      harness,
      runtime: (route) => route.fulfill({ json: run }),
      turnResponse(reply) {
        saved.resolve();
        return reply;
      },
      async events(route) {
        streams++;
        await saved.promise;
        await route.fulfill({
          contentType: "text/event-stream",
          body: 'id: 2\ndata: {"seq":2,"status":"finished"}\n\n',
        });
      },
    });
  await openAgent();
  const pending = hold("holdTurn");
  await sendQuestion(firstQuestion);
  await pending.entered;
  harness.runs.push({ ...run, key: writes.at(-1).headers["idempotency-key"] });
  await panel.getByRole("button", { name: "停止查询" }).waitFor();
  await panel.getByRole("button", { name: "收起对话" }).click();
  await openAgent();
  await panel.getByRole("button", { name: "停止查询" }).waitFor();
  pending.release();
  await resultCard(panel, firstRun).waitFor();
  assert.ok(streams >= 1);
  assert.equal(await panel.getByLabel("你的问题").inputValue(), "");
  assert.equal(
    writes.filter((item) => item.endpoint === turnEndpoint).length,
    1,
  );
  assert.deepEqual(errors, []);
});

test("同一进度序号更新公开回答，断线清空，最终只保留提交结果", async (t) => {
  const snapshot = {
    seq: 3,
    status: "running",
    preview: { phase: "querying", text: "" },
    steps: [
      { tool: "list_papers", status: "retry" },
      { tool: "list_papers", status: "completed" },
      { tool: "private_tool", status: "running", args: "private_args" },
    ],
  };
  const { page, panel, openAgent, sendQuestion, hold, errors } =
    await openWorkspace(t, "teacher", "/console.html", {
      runtime: (route) => route.fulfill({ json: snapshot }),
    });
  // Control delivery and disconnect independently of the response body ending.
  await page.evaluate(() => {
    window.EventSource = class {
      constructor() {
        window.progressStream = this;
      }
      close() {
        window.progressStream = null;
      }
    };
  });
  const emit = (phase, text, surface) =>
    page.evaluate(
      (next) => {
        window.progressStream.onmessage({ data: JSON.stringify(next) });
      },
      { ...snapshot, preview: { phase, text, surface } },
    );
  await openAgent();
  const pending = hold("holdTurn");
  await sendQuestion(firstQuestion);
  await page.waitForFunction(() => window.progressStream);
  await panel
    .getByText("正在查询 · 已完成 1 项查询", { exact: true })
    .waitFor();
  assert.doesNotMatch(
    await panel.innerText(),
    /正在处理…|查询论文明细|查询成果/,
  );
  assert.equal(await panel.getByRole("list", { name: "执行步骤" }).count(), 0);
  snapshot.activity = "核对论文明细";
  await emit("querying", "");
  await panel.getByText("正在核对论文明细 · 已完成 1 项查询").waitFor();
  delete snapshot.activity;
  await emit("reasoning", "");
  await panel.getByText("正在思考", { exact: true }).waitFor();
  await emit("writing", "今年共");
  await panel.getByText("今年共", { exact: true }).waitFor();
  await emit("writing", "今年共发表 12 篇论文。\n其中，博士生发表 8 篇。");
  await panel.getByText("生成中", { exact: true }).waitFor();
  await panel
    .getByText("今年共发表 12 篇论文。 其中，博士生发表 8 篇。", {
      exact: true,
    })
    .waitFor();
  assert.doesNotMatch(
    await panel.innerText(),
    /private_|list_papers|今年共今年共/,
  );
  await panel.getByText(/今年共发表/).click();
  await captureVisual(page, "teacher-stream-desktop.png");
  await page.setViewportSize({ width: 360, height: 640 });
  assert.equal(await panel.locator("summary").count(), 0);
  await captureVisual(page, "teacher-stream-mobile.png");
  const { overview } = buildScenario();
  const bindings = [
    {
      domain: "paper",
      items: [],
      metrics: [],
      breakdown: overview.summary.breakdown,
    },
  ];
  const blocks = [
    {
      type: "UI",
      node: {
        component: "DataTable",
        run: "r1",
        fields: ["publication_status", "record_count"],
      },
    },
  ];
  const stream = () =>
    emit("writing", "", {
      answer: { blocks },
      messages: surfaceMessages({ blocks }, ["r1"]),
      bindings,
    });
  await stream();
  const table = panel.locator(".runtime-progress table");
  await table.waitFor();
  const original = await table.elementHandle();
  blocks.push({ type: "UI", node: { component: "DonutChart", run: "r1" } });
  await stream();
  await panel.locator(".runtime-progress canvas").waitFor();
  assert.ok(await table.evaluate((el, prior) => el === prior, original));
  assert.equal(
    await panel.locator(".runtime-progress .answer-sources").count(),
    0,
  );
  await emit("verifying", "");
  await emit("revising", "");
  assert.ok(await table.isVisible());
  assert.doesNotMatch(await panel.innerText(), /正在修订回答/);
  await emit("querying", "");
  await table.waitFor({ state: "hidden" });
  await emit("writing", unsafeText);
  await panel.getByText(unsafeText, { exact: true }).waitFor();
  assert.equal(await panel.locator("[data-untrusted-markup]").count(), 0);
  assert.ok(
    await panel.evaluate((node) => node.scrollWidth <= node.clientWidth),
  );
  await page.evaluate(() => window.progressStream.onerror());
  await panel.getByText("正在重新连接…").waitFor();
  assert.equal(await panel.locator("summary").count(), 0);
  await panel
    .getByText(unsafeText, { exact: true })
    .waitFor({ state: "hidden" });
  await page.waitForFunction(() => window.progressStream);
  await emit("writing", "临时回答");
  await panel.getByText("临时回答").waitFor();
  pending.release();
  await resultCard(panel, firstRun).waitFor();
  assert.doesNotMatch(await panel.innerText(), /临时回答|生成中/);
  assert.deepEqual(errors, []);
});

test("完成、重载和撤权后均隐藏工具调用记录", async (t) => {
  const { page, panel, openAgent, sendQuestion, faults, errors } =
    await openWorkspace(t, "teacher", "/console.html", {
      turnResponse(reply) {
        reply.turn.steps =
          reply.turn.turn_index === 1
            ? [
                { tool: "summarize_papers", status: "completed" },
                { tool: "private_tool", status: "failed" },
              ]
            : [];
        return reply;
      },
    });
  await openAgent();
  await sendQuestion(firstQuestion);
  const checkHidden = async () => {
    assert.doesNotMatch(
      await panel.innerText(),
      /已调用|统计论文|private_tool/,
    );
    assert.equal(await panel.locator('[aria-label="执行步骤"]').count(), 0);
  };
  await resultCard(panel, firstRun).waitFor();
  await checkHidden();
  await sendQuestion(secondQuestion);
  await resultCard(panel, secondRun).waitFor();
  await page.reload();
  await openAgent();
  await resultCard(panel, secondRun).waitFor();
  await checkHidden();
  await captureVisual(page, "teacher-stream-history.png");
  faults.revoked = true;
  await page.reload();
  await openAgent();
  await panel
    .getByText(/本轮内容不可查看/)
    .first()
    .waitFor();
  await checkHidden();
  assert.deepEqual(errors, []);
});

test("进度失败或切换新对话后不再显示草稿", async (t) => {
  const run = {
    status: "running",
    preview: { phase: "writing", text: "未定稿的内容" },
  };
  const { panel, openAgent, sendQuestion, hold, errors } = await openWorkspace(
    t,
    "teacher",
    "/console.html",
    {
      runtime: (route) => route.fulfill({ json: run }),
    },
  );
  await openAgent();
  const pending = hold("holdTurn");
  await sendQuestion(firstQuestion);
  const draft = panel.getByText("未定稿的内容");
  await draft.waitFor();
  run.status = "failed";
  await panel.getByText("查询失败，请重新提问或缩小查询范围后再试。").waitFor();
  assert.ok(await draft.isHidden());
  pending.release();
  await resultCard(panel, firstRun).waitFor();
  run.status = "running";
  const next = hold("holdTurn");
  await sendQuestion(secondQuestion);
  await draft.waitFor();
  await panel.getByRole("button", { name: "新对话" }).click();
  await panel.getByText("有什么可以帮你？").waitFor();
  next.release();
  assert.ok(await draft.isHidden());
  assert.deepEqual(errors, []);
});

test("教师在手机上查看运行进度、保留下一问草稿、停止并重新提问", async (t) => {
  const calls = [];
  const state = { status: "waiting", tools: [], steering: [] };
  const { page, panel, openAgent, sendQuestion, hold, faults, writes, errors } =
    await openWorkspace(t, "teacher", "/console.html", {
      harness: { runtime: "dsh", can_steer: true, runs: [] },
      async runtime(route, endpoint) {
        const request = route.request();
        const body = request.postDataJSON();
        calls.push({ endpoint, body, csrf: request.headers()["x-csrf-token"] });
        if (calls.length === 1) {
          return route.fulfill({
            json: { status: "finished", tools: [], steering: [] },
          });
        }
        if (body?.action === "stop") state.status = "stopping";
        if (state.status === "running")
          state.preview = { phase: "writing", text: "停止前的草稿" };
        await route.fulfill({ json: state });
        state.status = state.status === "waiting" ? "running" : state.status;
        state.tools = [
          "query_papers",
          "list_competitions",
          "unknown_private_tool",
        ];
      },
    });
  await page.setViewportSize({ width: 360, height: 640 });
  await openAgent();
  await panel.getByRole("button", { name: "新对话" }).click();
  const pending = hold("holdTurn");
  faults.cancelTurn = true;
  await sendQuestion(firstQuestion);
  await pending.entered;
  await panel.getByText("正在等待查询…").waitFor();
  assert.ok(await panel.getByRole("button", { name: "停止查询" }).isEnabled());
  assert.equal(await panel.getByLabel("追加指令").count(), 0);
  await panel.getByText("停止前的草稿").waitFor();
  const input = panel.getByRole("textbox", { name: "你的问题" });
  await input.fill("只看今年");
  assert.doesNotMatch(
    await panel.innerText(),
    /查询论文|查询竞赛|查询成果|query_papers|list_competitions|unknown_private_tool|internal_error/,
  );
  assert.ok(
    await panel.evaluate((node) => node.scrollWidth <= node.clientWidth),
  );
  await panel.getByRole("button", { name: "停止查询" }).click();
  await panel.getByText("正在停止…").waitFor();
  assert.doesNotMatch(await panel.innerText(), /停止前的草稿/);
  const key = writes.at(-1).headers["idempotency-key"];
  assert.ok(
    calls.every(
      (call) =>
        call.endpoint === `${turnEndpoint}/${key}/runtime` &&
        call.csrf === csrfToken,
    ),
  );
  assert.deepEqual(calls.map((call) => call.body).filter(Boolean), [
    { action: "stop" },
  ]);
  pending.release();
  await panel.getByText("本轮已停止").waitFor();
  assert.equal(await panel.getByLabel("你的问题").inputValue(), "只看今年");
  await sendQuestion(firstQuestion);
  await resultCard(panel, firstRun).waitFor();
  assert.notEqual(writes.at(-1).headers["idempotency-key"], key);
  assert.deepEqual(errors, []);
});

test("进度读取失败后继续更新，结束后等待原查询结果", async (t) => {
  let polls = 0;
  const { panel, openAgent, sendQuestion, hold, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      async runtime(route) {
        polls += 1;
        if (polls === 1) return route.abort();
        return route.fulfill({
          json: {
            status: polls === 2 ? "running" : "finished",
            tools: ["summarize_papers"],
            steering: [],
          },
        });
      },
    });
  await openAgent();
  const pending = hold("holdTurn");
  await sendQuestion(firstQuestion);
  await panel.getByText("正在分析问题…", { exact: true }).waitFor();
  await panel.getByText("正在整理结果…").waitFor();
  assert.doesNotMatch(await panel.innerText(), /正在处理…/);
  assert.equal(
    await panel.getByRole("button", { name: "停止查询" }).count(),
    0,
  );
  pending.release();
  await resultCard(panel, firstRun).waitFor();
  assert.equal(
    writes.filter(({ endpoint }) => endpoint === turnEndpoint).length,
    1,
  );
  assert.deepEqual(errors, []);
});

async function assertTurnCount(panel, count) {
  const header = panel.locator(`.assistant-title[title$="· ${count} 轮"]`);
  await header.waitFor({ state: "visible" });
  const selected = await header.getAttribute("title");
  assert.match(selected, /成果查询/);
  assert.match(selected, new RegExp(`\\b${count}\\s*轮`));
}

function assertDrill(write, parent, action) {
  assert.equal(write.endpoint, runEndpoint(parent) + "/drilldown");
  assert.deepEqual(write.body, action);
  assert.equal(write.headers["x-csrf-token"], csrfToken);
}

function assertTurnRequest(write, expectedVersion, input) {
  assert.equal(write.endpoint, turnEndpoint);
  assert.deepEqual(write.body, {
    expected_lock_version: expectedVersion,
    input,
  });
  assert.equal(write.headers["x-csrf-token"], csrfToken);
  assert.ok(write.headers["idempotency-key"]);
}

test("teacher can open the assistant during identity loading at /", async (t) => {
  const { page, panel, hold } = await openWorkspace(
    t,
    "teacher",
    "/console.html",
  );
  const identity = hold("holdIdentity");
  await page.reload({ waitUntil: "commit" });
  await identity.entered;
  await page.getByRole("button", { name: "打开 Agent 助手" }).click();
  await panel.waitFor();
  identity.release();
  await panel.getByRole("textbox", { name: "你的问题" }).waitFor();
});

test("主站确认教师身份后显示助手并可打开教师会话", async (t) => {
  const { page, panel, hold, openAgent } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
  );
  const identity = hold("holdIdentity");
  await page.reload({ waitUntil: "commit" });
  await identity.entered;
  assert.equal(await page.locator("#innograd-agent").count(), 0);
  identity.release();
  await openAgent();
  await panel.getByRole("textbox", { name: "你的问题" }).waitFor();
});

test("teacher opens the floating popup without a redundant page", async (testContext) => {
  const { page, panel, openAgent, errors } = await openWorkspace(
    testContext,
    "teacher",
  );
  assert.equal(
    await page
      .getByRole("button", { name: "Agent 论文问答", exact: true })
      .count(),
    0,
  );
  await openAgent();
  await panel
    .getByRole("heading", { name: "有什么可以帮你？", exact: true })
    .waitFor();
  assert.equal(await panel.locator(".teacher-welcome button").count(), 0);
  assert.equal(new URL(page.url()).hash, "");
  await page.keyboard.press("Escape");
  await panel.waitFor({ state: "hidden" });
  assert.equal(
    await page
      .getByRole("button", { name: "打开 Agent 助手", exact: true })
      .evaluate((button) => button.getRootNode().activeElement === button),
    true,
  );
  assert.deepEqual(errors, []);
});

test("teacher renders Chinese results, citations, evidence, and material details", async (testContext) => {
  const { page, panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(testContext, "teacher", "/prototype/", {
      turnResponse: (reply) => withVisual(reply, [], [narrative]),
    });
  await openAgent();
  await sendQuestion(firstQuestion);
  const card = resultCard(panel, firstRun);
  await card.waitFor({ state: "attached" });
  assert.equal(await panel.locator(".agent-result").count(), 1);
  assert.equal(await userBubbles(panel).first().innerText(), firstQuestion);
  assert.deepEqual(writes[0].body, { domain: "paper" });
  assert.equal(writes[0].endpoint, "/teacher-agent/conversations");
  assert.ok(writes[0].headers["idempotency-key"]);
  assertTurnRequest(writes[1], 0, {
    mode: "natural_language",
    message: firstQuestion,
  });
  assert.equal(await currentConversation(panel), "c1");
  await assertTurnCount(panel, 1);
  const workspaceHash = new URL(page.url()).hash;
  const sources = panel.locator("details.visual-evidence-toggle");
  const summary = sources.locator(":scope > summary");
  assert.match(await summary.innerText(), /\[1\].*论文/s);
  assert.ok(await card.isHidden());
  await panel.getByRole("link", { name: "查看来源 1" }).click();
  assert.equal(new URL(page.url()).hash, workspaceHash);
  await card.getByText(/截至\s*2026-11-22/).waitFor();
  assert.equal(await card.locator(".kpi, .breakdown").count(), 0);
  await card.getByRole("link", { name: "发表证明.pdf" }).first().waitFor();
  assert.equal(
    await card.evaluate((node) => node.getRootNode().activeElement === node),
    true,
  );
  assert.ok(
    (await panel.locator("[data-block=Text]").innerText()).includes(unsafeText),
  );
  assert.equal(await panel.locator("[data-untrusted-markup]").count(), 0);
  assert.equal(
    await panel
      .getByRole("link", { name: `[${unrelatedRun}]`, exact: true })
      .count(),
    0,
  );
  await panel.getByText("外部资料").first().waitFor();
  assert.equal(await panel.getByRole("link", { name: "外部资料" }).count(), 0);
  await panel.getByRole("button", { name: "全屏", exact: true }).click();
  assert.equal(
    await panel.evaluate((node) => node.classList.contains("is-wide")),
    true,
  );
  const width = await panel.evaluate(
    (node) => node.getBoundingClientRect().width,
  );
  assert.ok(width >= 600);
  assert.equal(await card.locator(".paper-table-head").isVisible(), false);
  await panel.getByRole("button", { name: "退出全屏", exact: true }).click();
  assert.equal(await panel.evaluate((element) => element.offsetWidth), 420);
  assert.equal(await card.locator(".paper-table-head").isVisible(), false);
  const evidence = card.locator(".paper-item").first();
  await evidence.getByText("申报信息").click();
  assert.doesNotMatch(await evidence.innerText(), /提交编号|sub-1|提交版本/);
  await evidence.getByText("发表状态", { exact: true }).first().waitFor();
  await evidence
    .locator("details")
    .getByText("已发表", { exact: true })
    .first()
    .waitFor();
  assert.equal(
    await evidence
      .getByRole("link", { name: "发表证明.pdf", exact: true })
      .first()
      .getAttribute("href"),
    "/api/v1/files/file-1/download",
  );
  assert.equal(
    await evidence.getByText("无效地址", { exact: true }).count(),
    0,
  );
  assert.equal(await evidence.locator('a[href^="data:"]').count(), 0);
  await card.locator(".paper-title .record-link").first().click();
  await page
    .getByRole("heading", { name: "论文成果 · 材料详情", exact: true })
    .waitFor();
  assert.equal(page.url().includes("/api/v1/submissions/"), false);
  assert.deepEqual(errors, []);
});

for (const entry of ["/console.html", "/prototype/"]) {
  test(`answer names and titles open the matching student and submission after reload in ${entry}`, async (t) => {
    const { page, panel, openAgent, sendQuestion, errors } =
      await openWorkspace(t, "teacher", entry, {
        turnResponse(reply) {
          const item = reply.result.items[0];
          const result = {
            ...reply.result,
            items: [item],
            sources: [reply.result.sources[0]],
            pagination: { ...reply.result.pagination, total: 1 },
          };
          return {
            ...reply,
            result,
            results: [result],
            turn: {
              ...reply.turn,
              messages: nativeSurface("part-1", [
                {
                  id: "root",
                  component: "Text",
                  text: `${item.student_name}发表了《${item.title}》。`,
                },
              ]),
            },
          };
        },
      });
    await openAgent();
    await sendQuestion("联调学生甲发表了哪些论文？");
    const answer = panel.locator(".teacher-answer");
    const prose = answer.locator("[data-component=Text]");
    await prose.getByRole("button", { name: "联调学生甲" }).waitFor();
    await page.reload();
    await openAgent();
    await prose.getByRole("button", { name: "合成甲当年发表" }).click();
    await panel
      .getByRole("dialog", { name: "原始材料" })
      .getByText("负责实验与论文撰写")
      .waitFor();
    await panel.getByRole("button", { name: "打开材料页面" }).click();
    if (entry === "/console.html") {
      await page
        .locator("#detail h2")
        .filter({ hasText: "联调学生甲" })
        .waitFor();
    } else {
      await page
        .getByRole("heading", { name: "论文成果 · 材料详情" })
        .waitFor();
      await page.getByLabel("关闭").click();
    }
    await prose.getByRole("button", { name: "联调学生甲" }).click();
    await panel.getByRole("button", { name: "打开完整画像" }).click();
    await page.waitForURL(/#portraits$/);
    assert.equal(await page.getByLabel("选择画像学生").inputValue(), "stu-1");
    assert.deepEqual(errors, []);
  });
}

test("正文的原始材料入口可打开附件详情，重载后仍可使用", async (t) => {
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      turnResponse: (reply) => ({
        ...reply,
        turn: {
          ...reply.turn,
          messages: [
            ...nativeSurface("part-1", [
              { id: "root", component: "Text", text: "逐份核对论文申报。" },
            ]),
            ...nativeSurface(
              "part-2",
              [{ id: "root", component: "Evidence", run: "r1" }],
              reply.results,
            ),
          ],
        },
      }),
    },
  );
  await openAgent();
  await sendQuestion("列出原始申报材料。");
  const sources = panel.getByLabel("材料来源", { exact: true });
  const material = sources.getByRole("button", {
    name: /^\[1\] 合成甲当年发表/,
  });
  const detail = page.locator("#dialog");
  const showAttachment = async () => {
    await panel.getByText(/^材料来源（\d+）$/).click();
    await material.click();
    await panel.getByRole("button", { name: "打开材料页面" }).click();
    await detail
      .getByRole("heading", { name: "论文成果 · 材料详情" })
      .waitFor();
    const file = detail.locator(".file").filter({ hasText: "发表证明.pdf" });
    await file.waitFor();
    const download = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/v1/files/file-1/download",
    );
    await file.getByRole("button", { name: "下载原件" }).click();
    assert.equal((await download).status(), 200);
  };
  await panel.getByText("逐份核对论文申报。", { exact: true }).waitFor();
  await showAttachment();
  assert.equal(await sources.count(), 1);
  await detail.getByLabel("关闭", { exact: true }).click();
  await detail.waitFor({ state: "hidden" });
  await page.reload();
  await openAgent();
  await showAttachment();
  assert.deepEqual(errors, []);
});

test("同题申报在窄屏和全屏都能区分，来源只有一个且保留附件", async (t) => {
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      turnResponse(reply) {
        return withVisual(reply, [
          {
            component: "DataTable",
            run: "r1",
            fields: [
              "student_name",
              "title",
              "status_date",
              "degree",
              "major",
              "review_status",
            ],
          },
          { component: "Evidence", run: "r1" },
        ]);
      },
    },
  );
  await openAgent();
  await sendQuestion("列出论文申报和原始材料。");
  const table = panel.getByRole("table", { name: "查询明细" });
  await table.waitFor();
  assert.deepEqual(await table.locator(".submission-label").allTextContents(), [
    "同题申报 1",
    "同题申报 2",
  ]);
  for (const width of [320, 390, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 844 });
    if (width === 1024)
      await panel.getByRole("button", { name: "全屏", exact: true }).click();
    assert.ok(
      await table.evaluate(
        (el) => el.scrollWidth <= el.parentElement.clientWidth + 1,
      ),
    );
    const student = table.getByRole("button", { name: "联调学生甲" }).first();
    assert.ok(
      await student.evaluate(
        (el) =>
          el.offsetHeight < parseFloat(getComputedStyle(el).lineHeight) * 1.5,
      ),
    );
    await captureVisual(page, `records-${width}.png`);
  }
  assert.equal(await panel.getByText(/查看材料依据/).count(), 0);
  await panel
    .locator('[data-component="Evidence"] .visual-evidence-toggle[open]')
    .waitFor();
  const source = resultCard(panel, firstRun);
  await source.getByRole("link", { name: "发表证明.pdf" }).first().waitFor();
  assert.deepEqual(
    await source.locator(".submission-label").allTextContents(),
    ["同题申报 1", "同题申报 2"],
  );
  assert.deepEqual(errors, []);
});

test("回答服务出错保留原问题，重新发送后只出现一次", async (t) => {
  const { page, panel, openAgent, sendQuestion } = await openWorkspace(
    t,
    "teacher",
  );
  await openAgent();
  await page.route(
    "**/teacher-agent/conversations/*/turns",
    (route) =>
      route.fulfill({
        status: 502,
        json: { code: "INVALID_PLANNER_OUTPUT", detail: "内部格式错误" },
      }),
    { times: 1 },
  );
  await sendQuestion(firstQuestion);
  await panel.getByText(/缩小查询范围/).waitFor();
  assert.equal(await panel.getByLabel("你的问题").inputValue(), firstQuestion);
  assert.equal(await panel.getByText("内部格式错误").count(), 0);
  await panel.locator("button.send").click();
  await resultCard(panel, firstRun).waitFor();
  assert.deepEqual(await userBubbles(panel).allTextContents(), [firstQuestion]);
});

test("失败历史保留具体原因，缺少原因时给出重试方式", async (t) => {
  const { page, panel, openAgent, sendQuestion } = await openWorkspace(
    t,
    "teacher",
    "/console.html",
    {
      turnResponse(reply) {
        return {
          ...reply,
          result: null,
          results: [],
          turn: {
            ...reply.turn,
            run_ids: [],
            run_id: null,
            status: "failed",
            answer_error:
              reply.turn.turn_index === 1 ? "会话已失效，请新建对话。" : null,
          },
        };
      },
    },
  );
  await openAgent();
  await sendQuestion("查询今年的论文");
  await panel.getByText("会话已失效，请新建对话。").waitFor();
  await sendQuestion("只看硕士");
  await panel.getByText(/缩小查询范围/).waitFor();
  await page.reload();
  await openAgent();
  await panel.getByText("会话已失效，请新建对话。").waitFor();
  await panel.getByText(/缩小查询范围/).waitFor();
  assert.equal(await panel.locator(".answer-error").count(), 2);
});

test("ambiguous titles open the source and each row keeps its own destination", async (t) => {
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      turnResponse: (reply) =>
        withVisual(
          reply,
          [],
          [
            {
              type: "Text",
              text: "联调学生甲有两份《合成甲当年发表》申报。",
              runs: ["r1"],
            },
          ],
        ),
    },
  );
  await openAgent();
  await sendQuestion("查询同标题申报");
  await panel
    .locator(".teacher-answer")
    .getByRole("link", { name: "合成甲当年发表" })
    .click();
  const titles = resultCard(panel, firstRun)
    .locator(".paper-title")
    .getByRole("button", { name: "合成甲当年发表" });
  await titles.first().waitFor();
  assert.equal(await titles.count(), 2);
  assert.deepEqual(
    await titles.locator(".submission-label").allTextContents(),
    ["同题申报 1", "同题申报 2"],
  );
  await titles.first().click();
  await page.getByRole("heading", { name: "论文成果 · 材料详情" }).waitFor();
  assert.deepEqual(errors, []);
});

test("inline and table counts retain the original group and switch between students and records", async (t) => {
  const { page, panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse: (reply) =>
        reply.turn.turn_index === 1
          ? withVisual(
              reply,
              [
                {
                  component: "DataTable",
                  run: "r1",
                  fields: [
                    "publication_status",
                    "record_count",
                    "student_count",
                  ],
                },
              ],
              [
                { type: "Text", text: "已发表论文涉及" },
                {
                  type: "Fact",
                  run: "r1",
                  metric: "student_count",
                  group_key: { publication_status: "published" },
                },
                { type: "Text", text: "人。" },
              ],
            )
          : reply,
    });
  await openAgent();
  await sendQuestion("按状态统计论文和学生人数");
  const turn = panel.locator(".teacher-turn").first();
  const row = turn.getByRole("row").filter({ hasText: "已发表" });
  await row.waitFor();
  await captureVisual(page, "counts.png");
  await page.setViewportSize({ width: 390, height: 844 });
  const number = row.getByTitle("查看学生名单");
  assert.ok(
    await number.evaluate((button) => {
      const rect = button.getBoundingClientRect();
      return (
        rect.width >= 36 &&
        rect.height >= 36 &&
        button.getRootNode().elementFromPoint(rect.left + 30, rect.top + 16) ===
          button
      );
    }),
  );
  assert.ok(
    await turn.locator("p .count-link").evaluate((button) => {
      const rect = button.getBoundingClientRect();
      return (
        button.getRootNode().elementFromPoint(rect.left - 5, rect.top - 3) ===
        button
      );
    }),
  );
  const originalRow = await row.elementHandle();
  await turn.locator("p .count-link").click();
  const detail = turn.locator(".answer-detail");
  await detail.locator(".teacher-view").first().waitFor();
  assert.equal(await userBubbles(panel).count(), 1);
  assert.equal(await panel.locator(".teacher-turn").count(), 1);
  assert.equal(await turn.getByText("返回原回答", { exact: false }).count(), 0);
  assert.ok(await row.isVisible());
  await detail.locator(`[data-component=Filters]`).waitFor();
  await row.getByTitle("查看记录明细").click();
  await detail.locator(".teacher-view").first().waitFor();
  await turn.locator(`.answer-detail[data-run-id="${thirdRun}"]`).waitFor();
  assert.equal(await turn.locator(".teacher-answer").count(), 1);
  assert.ok(
    await row.evaluate((node, original) => node === original, originalRow),
  );
  assert.ok(await row.isVisible());
  await row.getByTitle("查看学生名单").press("Enter");
  await detail.locator(".teacher-view").first().waitFor();
  for (const [index, subject] of [
    "student_count",
    "record_count",
    "student_count",
  ].entries()) {
    assertDrill(writes[index + 2], firstRun, {
      ...publishedAction,
      measure: subject,
    });
  }
  await assertTurnCount(panel, 1);
  await detail.getByRole("button", { name: "上一步" }).click();
  await turn.locator(`.answer-detail[data-run-id="${thirdRun}"]`).waitFor();
  await row.getByTitle("查看记录明细").click();
  await turn.locator(`.answer-detail[data-run-id="${secondRun}"]`).waitFor();
  await number.click();
  await detail.waitFor({ state: "hidden" });
  assert.equal(writes.length, 5);
  await sendQuestion(secondQuestion);
  await assertTurnCount(panel, 2);
  assertTurnRequest(writes.at(-1), 1, {
    mode: "natural_language",
    message: secondQuestion,
  });
  assert.deepEqual(errors, []);
});

test("A2UI 1.0 preserves streamed surfaces and toggles metric details in one turn", async (t) => {
  const catalogId = "https://innograd.local/teacher/catalog.json";
  const messages = [
    {
      createSurface: {
        surfaceId: "intro",
        catalogId,
        components: [
          {
            id: "root",
            component: "Text",
            text: "博士生论文概况，联调学生甲[r1:1]",
          },
        ],
      },
    },
    { createSurface: { surfaceId: "stats", catalogId } },
    {
      updateDataModel: {
        surfaceId: "stats",
        path: "/results",
        value: { r1: { metrics: { paper_record_count: 3 } } },
      },
    },
    {
      updateComponents: {
        surfaceId: "stats",
        components: [
          {
            id: "root",
            component: "Column",
            children: ["count", "tabs", "proof"],
          },
          {
            id: "count",
            ...metricNode,
            value: { "@path": "/results/r1/metrics/paper_record_count" },
          },
          { id: "proof", component: "Evidence", run: "r1" },
          { id: "tabs", component: "Tabs", children: ["summary", "scope"] },
          {
            id: "summary",
            component: "Section",
            text: "概览",
            children: ["total"],
          },
          { id: "total", component: "Text", text: "论文汇总" },
          {
            id: "scope",
            component: "Section",
            text: "口径",
            children: ["note"],
          },
          { id: "note", component: "Text", text: "按申报记录统计" },
        ],
      },
    },
  ].map((message) => ({ version: "1.0", ...message }));
  const { doctor } = buildScenario();
  const bindings = [
    {
      domain: "paper",
      items: doctor.items,
      metrics: doctor.summary.metrics,
      breakdown: doctor.summary.breakdown,
    },
  ];
  const initial = structuredClone(messages);
  initial[0].createSurface.components[0].text = "博士生论文";
  initial[2].updateDataModel.value.r1.metrics.paper_record_count = 2;
  const snapshot = {
    seq: 1,
    status: "running",
    preview: {
      phase: "writing",
      text: "",
      surface: { messages: initial.slice(0, 1), bindings },
    },
  };
  const { page, panel, openAgent, sendQuestion, hold, writes, errors } =
    await openWorkspace(t, "teacher", "/console.html", {
      runtime: (route) => route.fulfill({ json: snapshot }),
      turnResponse(reply) {
        const result = {
          ...doctor,
          sources: [...doctor.sources, doctor.sources[0]],
          query_run_id: firstRun,
          turn_id: reply.turn.id,
        };
        return {
          ...reply,
          turn: {
            ...reply.turn,
            resolved_query: result.applied_query,
            messages,
          },
          result,
          results: [result],
        };
      },
    });
  await page.evaluate(() => {
    window.EventSource = class {
      constructor() {
        window.progressStream = this;
      }
      close() {}
    };
  });
  await openAgent();
  const pending = hold("holdTurn");
  await sendQuestion(firstQuestion);
  await page.waitForFunction(() => window.progressStream);
  const preview = panel.getByText("博士生论文");
  await preview.waitFor();
  const emit = (delta) =>
    page.evaluate(
      (next) => window.progressStream.onmessage({ data: JSON.stringify(next) }),
      { seq: 1, status: "running", preview: { phase: "writing", delta } },
    );
  await emit({ start: 1, appendText: "初稿", messages: initial.slice(1) });
  await panel.getByText("博士生论文初稿").waitFor();
  await panel.getByRole("tab", { name: "口径" }).waitFor();
  await emit({ start: 0, messages: initial.slice(0, 1) });
  await panel.getByRole("tab", { name: "口径" }).waitFor({ state: "hidden" });
  await page.evaluate(() => window.progressStream.onerror());
  await preview.waitFor({ state: "hidden" });
  await preview.waitFor();
  await emit({ start: 1, messages: initial.slice(1) });
  await panel.locator(".bound-metric strong").getByText("2").waitFor();
  await panel.getByRole("tab", { name: "口径" }).click();
  const original = await preview.elementHandle();
  await emit({ start: 2, messages: messages.slice(2) });
  await panel.locator(".bound-metric strong").getByText("3").waitFor();
  assert.ok(await preview.evaluate((node, prior) => node === prior, original));
  pending.release();

  const turn = panel.locator('.teacher-turn[data-turn-id="turn-1"]');
  await turn.getByText("博士生论文概况").waitFor();
  await turn.getByText("按申报记录统计").waitFor();
  await turn.getByRole("button", { name: "联调学生甲", exact: true }).waitFor();
  await turn.locator(".analysis-citation").getByText("[1]").waitFor();
  const metric = turn.getByRole("button", { name: /论文申报记录数 3/ });
  await metric.waitFor();
  assert.match(
    await turn.innerText(),
    /博士生论文概况[\s\S]*论文申报记录数\s*3/,
  );
  assert.equal(
    await turn.locator(".material-citations .record-link").count(),
    3,
  );
  const sources = turn.getByText("材料来源（3）", { exact: true });
  const firstSource = turn.locator(".material-citations .record-link").first();
  assert.ok(await firstSource.isHidden());
  await sources.click();
  assert.ok(await firstSource.isVisible());
  await sources.click();
  assert.ok(await firstSource.isHidden());
  assert.equal(await turn.locator(".agent-result, .answer-sources").count(), 0);
  const request = page.waitForRequest((request) =>
    request.url().endsWith(`${runEndpoint(firstRun)}/drilldown?region=inline`),
  );
  await metric.click();
  assert.equal((await request).method(), "POST");
  const detail = turn.locator(".answer-detail");
  await detail.locator(".paper-item").first().waitFor();
  assert.equal(writes.at(-1).body.metric, "paper_record_count");
  await metric.click();
  await detail.waitFor({ state: "hidden" });
  assert.equal(writes.length, 3);
  assert.equal(await userBubbles(panel).count(), 1);
  assert.equal(await turn.count(), 1);
  await page.reload();
  await openAgent();
  await turn.getByText("博士生论文概况").waitFor();
  await turn.getByRole("button", { name: /论文申报记录数 3/ }).waitFor();
  assert.doesNotMatch(await turn.innerText(), /初稿/);
  assert.deepEqual(errors, []);
});

test("A2UI 1.0 chart and table details stay local and search survives clicks", async (t) => {
  const surfaceId = "part-1";
  const messages = [
    {
      version: "1.0",
      createSurface: {
        surfaceId,
        catalogId: "https://innograd.local/teacher/catalog.json",
        components: [
          {
            id: "root",
            component: "Column",
            children: ["chart", "table", "search"],
          },
          { id: "chart", component: "BarChart", run: "r1" },
          {
            id: "table",
            component: "DataTable",
            run: "r1",
            fields: ["publication_status", "record_count"],
          },
          {
            id: "search",
            component: "RecordSearch",
            run: "r1",
            fields: ["title", "student_name"],
          },
        ],
      },
    },
    {
      version: "1.0",
      updateDataModel: {
        surfaceId,
        path: "/results",
        value: { r1: { metrics: { paper_record_count: 3 } } },
      },
    },
  ];
  const { doctor, overview } = buildScenario();
  doctor.summary.breakdown.push(
    overview.summary.breakdown.find((row) => row.label === "accepted"),
  );
  const { page, panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse(reply) {
        const result = {
          ...doctor,
          query_run_id: firstRun,
          turn_id: reply.turn.id,
        };
        return {
          ...reply,
          turn: { ...reply.turn, messages },
          result,
          results: [result],
        };
      },
    });
  await openAgent();
  await sendQuestion(firstQuestion);
  const search = panel.getByRole("searchbox");
  await search.fill("录用");
  const chart = panel.locator("[data-component=BarChart]");
  const table = panel.locator("[data-component=DataTable]");
  const published = chart.getByRole("button", { name: "已发表 2条" });
  const accepted = chart.getByRole("button", { name: /已录用/ });
  await published.click();
  await chart
    .locator('.bar-row[aria-expanded="true"] + .answer-detail')
    .waitFor();
  assert.deepEqual(writes.at(-1).body, {
    group_key: { publication_status: "published" },
    measure: "record_count",
  });
  await accepted.click();
  await chart
    .locator('.bar-row:last-of-type[aria-expanded="true"] + .answer-detail')
    .waitFor();
  assert.equal(await published.getAttribute("aria-expanded"), "false");
  assert.equal(await chart.locator(".answer-detail").count(), 1);
  await table.locator(".count-link").first().click();
  await table.locator(".answer-detail").waitFor();
  await accepted.click();
  await chart.locator(".answer-detail").waitFor({ state: "hidden" });
  assert.ok(await table.locator(".answer-detail").isVisible());
  assert.equal(await search.inputValue(), "录用");
  assert.equal(await panel.locator(".record-search article").count(), 1);
  assert.equal(await panel.locator(".view-back").count(), 0);
  assert.equal(await userBubbles(panel).count(), 1);
  await page.reload();
  await openAgent();
  await published.waitFor();
  assert.equal(await panel.locator(".answer-detail").count(), 0);
  await panel.getByText("材料来源（3）", { exact: true }).click();
  await panel.locator(".material-citations .record-link").first().click();
  await page
    .getByRole("heading", { name: "论文成果 · 材料详情", exact: true })
    .waitFor();
  assert.deepEqual(errors, []);
});

test("agent-composed tabs retain record filters, sorting and links in one answer", async (t) => {
  const { panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse: (reply) =>
        withVisual(reply, [
          {
            component: "Tabs",
            text: "论文",
            children: [
              {
                component: "Section",
                text: "分布",
                children: [metricNode, { component: "DonutChart", run: "r1" }],
              },
              {
                component: "Section",
                text: "查找",
                children: [
                  {
                    component: "RecordSearch",
                    run: "r1",
                    fields: [
                      "title",
                      "student_name",
                      "publication_status",
                      "status_date",
                    ],
                    filters: ["publication_status", "status_date"],
                  },
                ],
              },
            ],
          },
        ]),
    });
  await openAgent();
  await sendQuestion(firstQuestion);
  const tabs = panel.getByRole("tab");
  await tabs.first().waitFor();
  assert.equal(await panel.locator(".chart-total strong").innerText(), "5");
  await tabs.first().press("ArrowRight");
  const search = panel.getByRole("searchbox");
  await search.fill("当年");
  await panel.getByLabel("发表状态").selectOption({ label: "已发表" });
  await panel.getByLabel("排序").selectOption("status_date:asc");
  const records = panel.locator(".record-search article");
  assert.equal(await records.count(), 3);
  assert.match(await records.first().innerText(), /学生乙/);
  assert.equal(await records.first().locator(".record-link").count(), 2);
  await tabs.first().click();
  await tabs.last().click();
  assert.equal(await search.inputValue(), "当年");
  await panel.getByRole("button", { name: "重置" }).click();
  assert.equal(await records.count(), 5);
  assert.equal(writes.length, 2);
  assert.deepEqual(errors, []);
});

test("草稿失败时保留折叠来源，正文不铺开原始查询记录", async (t) => {
  const { panel, openAgent, sendQuestion } = await openWorkspace(
    t,
    "teacher",
    "/console.html",
    {
      turnResponse: (reply) => ({
        ...reply,
        turn: {
          ...reply.turn,
          answer: null,
          answer_error: "回答格式有误，以下是原始结果。",
        },
      }),
    },
  );
  await openAgent();
  await sendQuestion(firstQuestion);
  await panel.locator(".answer-error").waitFor();
  assert.doesNotMatch(
    await panel.innerText(),
    /以下是原始结果|当前有效归档中有/,
  );
  await panel.locator(".answer-sources summary").first().click();
  await resultCard(panel, firstRun).waitFor();
});

test("A2UI renders nested nodes in multiple surfaces and drills into the selected chart data", async (t) => {
  const { page, panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse: visualResponse,
    });
  await openAgent();
  await sendQuestion(firstQuestion);
  const views = panel.locator(".teacher-view");
  await views.locator("table").waitFor();
  assert.equal(await views.count(), 2);
  assert.ok(
    await views
      .locator("[data-component=Section] [data-component=Row] .bound-metric")
      .count(),
  );
  const charts = views.locator("canvas");
  assert.equal(await charts.count(), 2);
  await views.locator(".bar-row").first().waitFor();
  for (const canvas of await charts.all()) {
    assert.ok(
      await canvas.evaluate((c) =>
        c
          .getContext("2d")
          .getImageData(0, 0, c.width, c.height)
          .data.some((value) => value),
      ),
    );
  }
  const card = resultCard(panel, firstRun);
  assert.equal(await card.isVisible(), false);
  assert.equal(
    await panel.locator("[data-block=Fact]").getAttribute("data-run"),
    "r1",
  );
  await panel.getByRole("link", { name: "查看来源 1" }).first().click();
  await card.waitFor();
  await panel.locator("[data-component=Accordion] > summary").click();
  await card.waitFor({ state: "hidden" });
  await captureVisual(page, "01-visual-standard.png");
  await panel.getByRole("button", { name: "全屏", exact: true }).click();
  await views.locator("table .record-link").first().click();
  await page
    .getByRole("heading", { name: "论文成果 · 材料详情", exact: true })
    .waitFor();
  await page.getByLabel("关闭").click();
  await views.locator(".bar-row").filter({ hasText: "已发表" }).click();
  await panel.locator(".answer-detail .teacher-view").first().waitFor();
  assertDrill(writes.at(-1), firstRun, publishedAction);
  assert.deepEqual(errors, []);
});

test("A2UI fits a phone and direct bar labels support keyboard drilldown", async (t) => {
  const { page, panel, openAgent, sendQuestion, writes } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    { turnResponse: visualResponse },
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await openAgent();
  await sendQuestion(firstQuestion);
  const visual = panel.locator(".teacher-visual");
  await visual.locator(".teacher-view table").waitFor();
  assert.ok(
    await visual.evaluate(
      (el) =>
        el.scrollWidth <= el.clientWidth + 1 &&
        el.getBoundingClientRect().right <= innerWidth,
    ),
  );
  const bar = visual.locator("[data-component=BarChart]");
  const row = bar.getByRole("button", { name: /已发表 3条/ });
  const plot = await bar.locator(".bar-comparison").boundingBox();
  const label = await row.locator(":scope > span").boundingBox();
  const value = await bar
    .locator(".bar-row")
    .filter({ hasText: "已发表" })
    .locator("strong")
    .boundingBox();
  assert.ok(label.x >= plot.x - 1);
  assert.ok(label.x + label.width <= value.x);
  assert.ok(value.x + value.width <= plot.x + plot.width + 1);
  assert.ok(
    value.y >= plot.y && value.y + value.height <= plot.y + plot.height,
  );
  await bar.scrollIntoViewIfNeeded();
  await captureVisual(page, "mobile-bar.png");
  await row.press("Enter");
  await panel.locator(".answer-detail .teacher-view").first().waitFor();
  assertDrill(writes.at(-1), firstRun, publishedAction);
});

for (const [name, view] of [
  [
    "unknown component",
    { component: "<img src=x onerror=window.executed=true>", run: "r1" },
  ],
  [
    "injected properties",
    {
      component: "BarChart",
      run: "r1",
      html: "<script>window.executed=true</script>",
      onClick: "window.executed=true",
    },
  ],
  ["unavailable run", { component: "DonutChart", run: "r2" }],
  ["forged metric value", { ...metricNode, value: 999 }],
  [
    "drilldown without a patch",
    {
      component: "Drilldown",
      run: "r1",
      metric: "paper_accepted_record_count",
    },
  ],
  [
    "unknown dimension",
    { component: "BarChart", run: "r1", dimension: "degree" },
  ],
  [
    "nested action",
    {
      component: "Column",
      children: [
        {
          component: "Followup",
          text: "链接",
          href: "https://example.invalid",
        },
      ],
    },
  ],
  ["object columns", { component: "DataTable", run: "r1", fields: ["links"] }],
  [
    "internal IDs",
    { component: "DataTable", run: "r1", fields: ["student_id"] },
  ],
])
  test(`A2UI rejects ${name} and preserves the result card`, async (t) => {
    const { page, panel, openAgent, sendQuestion, errors } =
      await openWorkspace(t, "teacher", "/prototype/", {
        turnResponse: (reply) => withVisual(reply, [metricNode, view]),
      });
    await openAgent();
    await sendQuestion(firstQuestion);
    await panel.locator(".answer-error").waitFor();
    assert.equal(await resultCard(panel, firstRun).isVisible(), false);
    assert.equal(
      await panel.locator("iframe, .teacher-visual, img[src=x]").count(),
      0,
    );
    await panel.locator(".answer-error").waitFor();
    assert.equal(await page.evaluate(() => window.executed), undefined);
    assert.deepEqual(errors, []);
  });

test("group facts use the selected breakdown value and label instead of the total", async (t) => {
  const { panel, openAgent, sendQuestion } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      turnResponse: (reply) =>
        withVisual(
          reply,
          [],
          [
            { type: "Text", text: "已发表" },
            {
              type: "Fact",
              run: "r1",
              metric: "record_count",
              group_key: { publication_status: "published" },
            },
            { type: "Text", text: "篇。" },
          ],
        ),
    },
  );
  await openAgent();
  await sendQuestion("按状态统计");
  await panel.locator(".teacher-answer, .answer-error").first().waitFor();
  assert.equal(
    await panel
      .locator(".teacher-answer p")
      .first()
      .textContent({ timeout: 2000 }),
    "已发表3篇。",
  );
  assert.match(
    await panel.locator("strong[data-block=Fact]").getAttribute("title"),
    /已发表.*3/,
  );
});

test("a leading fact and its unit stay together without an inline citation", async (t) => {
  const { panel, openAgent, sendQuestion } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      turnResponse: (reply) =>
        withVisual(
          reply,
          [],
          [
            { type: "Fact", run: "r1", metric: "paper_published_record_count" },
            { type: "Text", text: "篇论文在 2026 年正式发表。" },
          ],
        ),
    },
  );
  await openAgent();
  await sendQuestion("今年有几篇论文？");
  await panel.locator(".teacher-answer p").first().waitFor();
  assert.equal(
    await panel.locator(".teacher-answer p").first().textContent(),
    "3篇论文在 2026 年正式发表。",
  );
});

test("native prose, a bound published count and its material source survive reload", async (t) => {
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      turnResponse: (reply) => ({
        ...reply,
        turn: {
          ...reply.turn,
          messages: [
            ...nativeSurface("part-1", [
              {
                id: "root",
                component: "Text",
                text: `**论文**：联调学生甲[r1:1]。\n${unsafeText}\n${externalMarkdown}`,
              },
            ]),
            ...nativeSurface(
              "part-2",
              [
                {
                  id: "root",
                  component: "Metric",
                  run: "r1",
                  metric: "paper_published_record_count",
                  value: {
                    "@path": "/results/r1/metrics/paper_published_record_count",
                  },
                },
              ],
              reply.results,
            ),
          ],
        },
      }),
    },
  );
  await page.setViewportSize({ width: 1440, height: 1000 });
  await openAgent();
  await sendQuestion("2026年正式发表的论文有几篇？只说总数。");
  const prose = panel.locator('[data-surface="part-1"]');
  const student = prose.getByRole("button", {
    name: "联调学生甲",
    exact: true,
  });
  const assertAnswer = async () => {
    await prose.waitFor();
    const text = (await prose.innerText()).replaceAll("\u2060", "");
    assert.match(text, /^论文：联调学生甲\[1\]。/);
    assert.ok(text.includes(unsafeText));
    assert.ok(text.includes("外部资料"));
    assert.equal(await prose.locator("[data-untrusted-markup]").count(), 0);
    assert.equal(
      await prose.getByRole("link", { name: "外部资料" }).count(),
      0,
    );
    const bold = prose.getByText("论文", { exact: true });
    assert.ok(
      await bold.evaluate(
        (node) => Number(getComputedStyle(node).fontWeight) >= 700,
      ),
    );
    await student.waitFor();
    const count = panel.getByRole("button", { name: /已发表论文记录数 3条/ });
    await count.waitFor();
    assert.equal(await count.innerText(), "3");
    const citation = prose.getByRole("button", { name: "[1]", exact: true });
    await citation.waitFor();
    assert.equal(await citation.count(), 1);
    const style = await citation.evaluate((node) => {
      const css = getComputedStyle(node);
      return {
        borderWidth: css.borderWidth,
        fontSize: parseFloat(css.fontSize),
        paddingBlock: css.paddingBlock,
        paddingInline: Math.max(
          parseFloat(css.paddingInlineStart),
          parseFloat(css.paddingInlineEnd),
        ),
      };
    });
    assert.equal(style.borderWidth, "0px");
    assert.equal(style.paddingBlock, "0px");
    assert.ok(style.paddingInline < style.fontSize / 4);
    const proseSize = await bold.evaluate((node) =>
      parseFloat(getComputedStyle(node).fontSize),
    );
    assert.ok(style.fontSize < proseSize);
    const marker = await citation.boundingBox();
    const name = await student.boundingBox();
    assert.ok(marker.y + marker.height < name.y + name.height);
    return citation;
  };
  await assertAnswer();
  await captureVisual(page, "04-inline.png");
  await page.reload();
  await openAgent();
  await (await assertAnswer()).click();
  await page.getByRole("heading", { name: "论文成果 · 材料详情" }).waitFor();
  await panel
    .getByRole("dialog", { name: "原始材料" })
    .getByLabel("关闭", { exact: true })
    .click();
  await student.click();
  await panel.getByRole("button", { name: "打开完整画像" }).click();
  await page.waitForURL(/#portraits$/);
  assert.equal(await page.getByLabel("选择画像学生").inputValue(), "stu-1");
  assert.deepEqual(errors, []);
});

test("native metrics and comparison bars bind by run order and preserve a zero after reload", async (t) => {
  const emptyRun = "run-no-matches";
  const { page, panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      resultMode: { 1: "duplicate" },
      turnResponse(reply) {
        const [overview, doctor] = reply.results;
        const empty = {
          ...result(
            emptyRun,
            "没有匹配的论文",
            query([], {
              time_range: {
                ...yearRange,
                from: "2025-01-01",
                to: "2025-12-31",
              },
            }),
            [],
            [{ label: "论文申报记录数", value: 0, unit: "条" }],
          ),
          turn_id: reply.turn.id,
        };
        return {
          ...reply,
          result: empty,
          results: [empty, doctor, overview],
          turn: {
            ...reply.turn,
            resolved_query: empty.applied_query,
            run_id: emptyRun,
            run_ids: [firstRun, secondRun, emptyRun],
            messages: nativeSurface(
              "part-1",
              [
                {
                  id: "root",
                  component: "Column",
                  children: ["all", "doctoral", "empty", "comparison"],
                },
                ...["all", "doctoral", "empty"].map((id, index) => ({
                  id,
                  component: "Metric",
                  run: `r${index + 1}`,
                  metric: "paper_record_count",
                  value: {
                    "@path": `/results/r${index + 1}/metrics/paper_record_count`,
                  },
                })),
                {
                  id: "comparison",
                  component: "CompareBars",
                  runs: ["r1", "r2", "r3"],
                  metric: "paper_record_count",
                  labels: ["全部", "博士", "无匹配"],
                },
              ],
              [overview, doctor, empty],
            ),
          },
        };
      },
    });
  await openAgent();
  await sendQuestion(firstQuestion);
  const metrics = panel.locator(".bound-metric strong");
  const comparison = panel.getByRole("group", { name: "论文申报记录数" });
  const bar = (label) =>
    comparison.getByRole("button", { name: label, exact: true });
  const assertValues = async () => {
    await metrics.nth(2).waitFor();
    assert.deepEqual(await metrics.allInnerTexts(), ["5", "3", "0"]);
    await bar("无匹配 0条").waitFor();
    assert.deepEqual(
      (await comparison.getByRole("button").allInnerTexts()).map((text) =>
        text.replace(/›/g, "").replace(/\s+/g, " ").trim(),
      ),
      ["全部 5 条", "博士 3 条", "无匹配 0 条"],
    );
    assert.equal(await bar("无匹配 0条").isDisabled(), true);
  };
  await assertValues();
  await page.reload();
  await openAgent();
  await assertValues();
  for (const [label, run] of [
    ["全部 5条", firstRun],
    ["博士 3条", secondRun],
  ]) {
    const request = page.waitForRequest((request) =>
      request.url().endsWith(`${runEndpoint(run)}/drilldown?region=inline`),
    );
    await bar(label).click();
    assert.equal((await request).method(), "POST");
    await comparison
      .locator(".answer-detail")
      .locator(".paper-item")
      .first()
      .waitFor();
    assert.equal(await bar(label).getAttribute("aria-expanded"), "true");
    assertDrill(writes.at(-1), run, { metric: "paper_record_count" });
  }
  assert.deepEqual(errors, []);
});

test("opening chart and table sources keeps follow-ups in the ordinary conversation", async (t) => {
  const { page, panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      resultMode: { 1: "duplicate" },
      turnResponse: (reply) =>
        reply.turn.turn_index === 1
          ? withVisual(reply, [
              { component: "Heading", text: "年度论文统计" },
              {
                component: "BarChart",
                run: "r1",
                dimension: "publication_status",
              },
              {
                component: "DataTable",
                run: "r2",
                fields: ["publication_status", "record_count", "student_count"],
              },
            ])
          : reply,
    });
  await openAgent();
  await panel.locator(".teacher-welcome").waitFor();
  await captureVisual(page, "02-empty.png");
  await sendQuestion(firstQuestion);
  const table = panel.locator("[data-component=DataTable]");
  await table.locator("table").waitFor();
  assert.deepEqual(await table.locator("tbody td").allTextContents(), [
    "已发表",
    "2",
    "1",
  ]);
  for (const width of [320, 390, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    if (width === 1024)
      await panel.getByRole("button", { name: "全屏", exact: true }).click();
    await panel.locator(".bar-comparison").waitFor();
    await page.waitForFunction(() => document.fonts.status === "loaded");
    assert.ok(
      await panel
        .locator(".teacher-content")
        .evaluate(
          (el) =>
            el.scrollWidth <= el.clientWidth + 1 &&
            el.getBoundingClientRect().right <= innerWidth,
        ),
    );
    await captureVisual(page, `03-results-${width}.png`);
  }
  await panel.locator("[data-component=BarChart] .bar-comparison").waitFor();
  assert.doesNotMatch(await panel.innerText(), /助手解读|加粗数值来自查询/);
  const sources = panel.locator(".answer-sources");
  assert.equal(await sources.count(), 1);
  const source = sources.locator(".visual-evidence-toggle > summary");
  assert.equal(await source.count(), 2);
  await source.first().press("Enter");
  await resultCard(panel, firstRun).waitFor();
  assert.ok(await resultCard(panel, secondRun).isHidden());
  await source.last().press("Enter");
  await resultCard(panel, secondRun).waitFor();
  assert.equal(
    await panel.locator(".teacher-answer .evidence-details").count(),
    0,
  );
  assert.equal(
    await panel.getByRole("button", { name: "引用追问" }).count(),
    0,
  );
  await sendQuestion("这些记录的明细");
  await assertTurnCount(panel, 2);
  assertTurnRequest(writes.at(-1), 1, {
    mode: "natural_language",
    message: "这些记录的明细",
  });
  assert.deepEqual(errors, []);
});

test("a text-only clarification can be followed without a result or a saved literal", async (t) => {
  const { page, panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse(reply) {
        if (reply.turn.turn_index !== 1) return reply;
        return {
          ...reply,
          result: null,
          results: [],
          turn: {
            ...reply.turn,
            run_ids: [],
            run_id: null,
            resolved_query: null,
            clarification: { message: "要查看哪个年份？" },
            answer: {
              kind: "clarification",
              blocks: [{ type: "Text", text: "要查看哪个年份？" }],
              surfaces: [{ component: "Followup", text: "查看本年度" }],
            },
          },
        };
      },
    });
  await openAgent();
  await sendQuestion("按年份查");
  await panel.getByText("要查看哪个年份？").waitFor();
  await panel.getByRole("button", { name: "查看本年度" }).click();
  await assertTurnCount(panel, 2);
  assertTurnRequest(writes.at(-1), 1, {
    mode: "natural_language",
    message: "查看本年度",
  });
  await page.reload();
  await openAgent();
  await assertTurnCount(panel, 2);
  assert.equal(await panel.getByText("要查看哪个年份？").count(), 0);
  assert.equal(
    await panel.getByRole("button", { name: "查看本年度" }).count(),
    0,
  );
  assert.deepEqual(errors, []);
});

test("A2UI keeps the requested run order and binds clicks to each source", async (t) => {
  const { panel, openAgent, sendQuestion, writes } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      resultMode: { 1: "duplicate" },
      turnResponse: (reply) =>
        reply.turn.turn_index === 1
          ? withVisual(
              reply,
              ["r2", "r1"].map((run) => ({
                component: "BarChart",
                run,
              })),
            )
          : reply,
    },
  );
  await openAgent();
  await sendQuestion(firstQuestion);
  const views = panel.locator(".teacher-view");
  await views
    .nth(1)
    .getByRole("button", { name: /已发表 3条/ })
    .waitFor();
  await views
    .first()
    .getByRole("button", { name: /已发表 2条/ })
    .click();
  await panel.locator(".answer-detail .teacher-view").first().waitFor();
  assertDrill(writes.at(-1), secondRun, publishedAction);
});

test("native A2UI reopens between paragraphs without a new query", async (t) => {
  const { panel, page, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse: (reply) => ({
        ...reply,
        turn: {
          ...reply.turn,
          steps: [{ tool: "summarize_papers", status: "completed" }],
          messages: [
            ...nativeSurface("part-1", [
              { id: "root", component: "Text", text: "按发表状态分组。" },
            ]),
            ...nativeSurface(
              "part-2",
              [{ id: "root", component: "BarChart", run: "r1" }],
              reply.results,
            ),
            ...nativeSurface("part-3", [
              { id: "root", component: "Text", text: "可以点选分组查看记录。" },
            ]),
          ],
        },
      }),
    });
  const first = panel.locator('.teacher-turn[data-turn-id="turn-1"]');
  const assertOrder = async () => {
    await first.getByText("可以点选分组查看记录。", { exact: true }).waitFor();
    await first.getByRole("button", { name: /已发表 3条/ }).waitFor();
    assert.match(
      await first.innerText(),
      /按发表状态分组。[\s\S]*已发表[\s\S]*可以点选分组查看记录。/,
    );
    assert.doesNotMatch(await first.innerText(), /已调用|统计论文/);
  };
  await openAgent();
  await sendQuestion(firstQuestion);
  await assertOrder();
  await sendQuestion("只看博士生");
  await panel
    .locator('.teacher-turn[data-turn-id="turn-2"] .bar-comparison')
    .waitFor();
  const count = writes.length;
  await page.reload();
  await openAgent();
  await assertOrder();
  await first.getByText(/^材料来源（\d+）$/).click();
  await first
    .getByLabel("材料来源", { exact: true })
    .getByRole("button")
    .first()
    .click();
  await page.getByRole("heading", { name: "论文成果 · 材料详情" }).waitFor();
  assert.equal(writes.length, count);
  assert.deepEqual(errors, []);
});

test("native A2UI replays authorized results and disappears after revocation", async (t) => {
  const { page, panel, openAgent, sendQuestion, reads, faults, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse: (reply) => ({
        ...reply,
        turn: {
          ...reply.turn,
          messages: nativeSurface(
            "part-1",
            [
              {
                id: "root",
                component: "Column",
                children: ["intro", "chart", "count", "sources"],
              },
              { id: "intro", component: "Heading", text: "年度论文统计" },
              { id: "chart", component: "BarChart", run: "r1" },
              {
                id: "count",
                ...metricNode,
                value: { "@path": "/results/r1/metrics/paper_record_count" },
              },
              { id: "sources", component: "Evidence", run: "r1" },
            ],
            reply.results,
          ),
        },
      }),
    });
  const first = panel.locator('.teacher-turn[data-turn-id="turn-1"]');
  const assertAuthorized = async () => {
    await first.getByRole("heading", { name: "年度论文统计" }).waitFor();
    await first.getByRole("button", { name: /已发表 3条/ }).waitFor();
    await first.getByRole("button", { name: /论文申报记录数 5条/ }).waitFor();
    await first.getByText(/^材料来源（\d+）$/).click();
    await first
      .getByLabel("材料来源", { exact: true })
      .getByRole("button")
      .first()
      .waitFor();
  };
  await openAgent();
  await sendQuestion(firstQuestion);
  await assertAuthorized();
  await page.reload();
  await openAgent();
  await assertAuthorized();
  await sendQuestion("查看博士生");
  const second = panel.locator('.teacher-turn[data-turn-id="turn-2"]');
  const secondMetric = second.getByRole("button", {
    name: /论文申报记录数 3条/,
  });
  await secondMetric.waitFor();
  await page.reload();
  await openAgent();
  await assertAuthorized();
  faults.revokedTurn = "turn-1";
  const previousReads = reads.length;
  await reopenConversation(panel);
  await first
    .getByText("查询范围已变更，本轮内容不可查看。", { exact: true })
    .waitFor();
  assert.equal(
    await first.locator(".teacher-answer, .agent-result, .bubble.user").count(),
    0,
  );
  assert.equal(await first.getByRole("button").count(), 0);
  assert.equal(await first.getByRole("link").count(), 0);
  await secondMetric.waitFor();
  assert.deepEqual(reads.slice(previousReads), [conversationEndpoint]);
  assert.deepEqual(errors, []);
});

test("result envelopes prefer explicit results and deduplicate by run ID", async (testContext) => {
  for (const [mode, expectedIds] of [
    ["fallback", [secondRun]],
    ["empty", []],
    ["duplicate", [firstRun, secondRun]],
  ]) {
    const { panel, openAgent, sendQuestion, errors } = await openWorkspace(
      testContext,
      "teacher",
      "/prototype/",
      { resultMode: { 1: mode } },
    );
    await openAgent();
    await sendQuestion("查询论文");
    await userBubbles(panel)
      .filter({ hasText: /^查询论文$/ })
      .waitFor();
    await panel.locator(".loading-indicator").waitFor({ state: "hidden" });
    assert.deepEqual(
      await panel
        .locator(".agent-result")
        .evaluateAll((cards) => cards.map((card) => card.id)),
      expectedIds.map((id) => `agent-run-${id}`),
    );
    assert.deepEqual(errors, []);
  }
});

test("card and turn clarifications survive reload and disappear after revocation", async (testContext) => {
  const turnPrompt = {
    message: "有两位同名学生，请明确选择。",
    suggestions: ["请补充年级或专业。"],
    student_candidates: [
      {
        student_id: "stu-1",
        student_name: "示例学生",
        year: "2024",
        degree: "master",
        major: "软件工程",
      },
      {
        student_id: "stu-2",
        student_name: "示例学生",
        year: "2025",
        degree: "doctoral",
        major: "计算机科学",
      },
    ],
  };
  const cardPrompt = { message: "论文统计需要补充发表状态。" };
  const { page, panel, openAgent, sendQuestion, reads, faults, errors } =
    await openWorkspace(testContext, "teacher", "/console.html", {
      resultMode: { 1: "duplicate" },
      turnResponse: (reply) => {
        const [overview, doctor] = reply.results;
        const result = { ...doctor, clarification: cardPrompt };
        return {
          ...reply,
          turn: { ...reply.turn, clarification: turnPrompt },
          results: [{ ...overview, clarification: turnPrompt }, result],
          result,
        };
      },
    });
  const choices = [
    panel.getByRole("button", { name: turnPrompt.suggestions[0], exact: true }),
    panel.getByRole("button", { name: /示例学生.*2024.*软件工程/ }),
    panel.getByRole("button", { name: /示例学生.*2025.*计算机科学/ }),
  ];
  const turnMessage = panel.getByText(turnPrompt.message, { exact: true });
  const cardMessage = panel.getByText(cardPrompt.message, { exact: true });
  const assertPrompts = async () => {
    await resultCard(panel, firstRun).waitFor();
    await resultCard(panel, secondRun)
      .getByText(cardPrompt.message, { exact: true })
      .waitFor();
    for (const prompt of [turnMessage, cardMessage, ...choices]) {
      await prompt.waitFor();
      assert.equal(await prompt.count(), 1);
    }
  };

  await openAgent();
  await sendQuestion("先统计已发表论文，再查示例学生");
  await assertPrompts();
  await page.reload();
  await openAgent();
  await assertPrompts();

  faults.revoked = true;
  await page.reload();
  await openAgent();
  await panel
    .getByText("查询范围已变更，本轮内容不可查看。", { exact: true })
    .waitFor();
  for (const prompt of [turnMessage, cardMessage, ...choices]) {
    assert.equal(await prompt.count(), 0);
  }
  assert.equal(await panel.locator(".agent-result").count(), 0);
  assert.equal(await userBubbles(panel).count(), 0);
  assert.equal(await panel.getByRole("link").count(), 0);
  assert.equal(
    await panel.getByRole("button", { name: "查看本轮结果" }).count(),
    0,
  );
  assert.deepEqual(
    reads.filter((endpoint) => endpoint.includes("/runs/")),
    [],
  );
  assert.deepEqual(errors, []);
});

test("a turn clarification shows one prompt with no cards or links across reload", async (testContext) => {
  const prompt = {
    message: "请明确查询范围或选择学生。",
    suggestions: [],
    student_candidates: [],
  };
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    testContext,
    "teacher",
    "/console.html",
    {
      turnResponse: (reply) => ({
        ...reply,
        turn: {
          ...reply.turn,
          resolved_query: null,
          run_id: null,
          run_ids: [],
          status: "clarification_needed",
          clarification: prompt,
          messages: [],
        },
        result: {
          schema_version: "teacher-agent-result-1",
          conversation_id: reply.conversation_id,
          turn_id: reply.turn.id,
          status: "clarification_needed",
          query_run_id: null,
          clarification: prompt,
        },
        results: [],
      }),
    },
  );
  const message = panel.getByText(prompt.message, { exact: true });
  const assertPromptOnly = async () => {
    await message.waitFor();
    assert.equal(await message.count(), 1);
    assert.equal(await panel.locator(".agent-result").count(), 0);
    assert.equal(await panel.getByRole("link").count(), 0);
    assert.equal(
      await panel.getByRole("button", { name: "查看本轮结果" }).count(),
      0,
    );
  };

  await openAgent();
  await sendQuestion("查询论文");
  await assertPromptOnly();
  await page.reload();
  await openAgent();
  await assertPromptOnly();
  assert.deepEqual(errors, []);
});

const applicationFilters = { period: "2026 秋", keyword: "学业", grade: null };
const applicationPatch = {
  ...patch,
  group_by: null,
  distinct_subject: "application",
  application_filters: applicationFilters,
};
const applicantPatch = { ...applicationPatch, distinct_subject: "applicant" };
const untitledPatch = {
  ...applicationPatch,
  application_filters: { ...applicationFilters, title: null },
};
const lateStamp = "2026-11-22T17:30:00+00:00";

function scholarshipResponse(reply) {
  const index = reply.turn.turn_index;
  const applicant = index === 2;
  const student = {
    student_id: "stu-1",
    student_name: "联调学生甲",
    student_number: "001",
    degree: "master",
    major: "软件工程",
    source_ids: ["v-1"],
    links: { portrait_url: "/api/v1/students/stu-1/portrait" },
    year: "",
  };
  const application = {
    ...student,
    item_kind: "scholarship_record",
    application_id: "sub-1",
    title: null,
    task_id: "task-1",
    task_title: "学业奖学金申请",
    total: 82,
    campaign_year: "2026 秋",
    application_status: "approved",
    submitted_at: lateStamp,
    links: {
      ...student.links,
      submission_url: "/api/v1/submissions/sub-1",
    },
  };
  const result = {
    query_run_id: reply.turn.run_id,
    turn_id: reply.turn.id,
    status: "ok",
    applied_query: {
      domain: "scholarship",
      source: "applications",
      operation: index === 1 ? "aggregate" : "list",
      basis: "submitted_latest",
      filters: [],
      application_filters:
        index === 3 ? untitledPatch.application_filters : applicationFilters,
      application_group: index === 1 ? "title" : null,
      distinct_subject: applicant ? "applicant" : "application",
    },
    summary: {
      headline: "共有 1 份符合条件的奖学金申请，涉及 1 名学生。",
      data_as_of: lateStamp,
      basis: "submitted_latest",
      scope_student_count: 1,
      metrics: [
        {
          key: "application_count",
          label: "申请记录总份数",
          value: 1,
          unit: "份",
          subject: "application",
          drilldown_patch: applicationPatch,
        },
        {
          key: "applicant_count",
          label: "申请学生人数",
          value: 1,
          unit: "人",
          subject: "applicant",
          drilldown_patch: applicantPatch,
        },
      ],
      breakdown:
        index === 1
          ? [
              {
                group_key: { title: null },
                label: "未填写",
                record_count: 1,
                student_count: 1,
                tasks: [
                  {
                    task_id: application.task_id,
                    task_title: application.task_title,
                    record_count: 1,
                  },
                ],
                drilldown_patch: untitledPatch,
              },
            ]
          : [],
    },
    items: [
      applicant
        ? {
            ...student,
            item_kind: "student_summary",
            direction: "",
            stage: "",
            matched_record_count: 1,
            status_counts: { approved: 1 },
            applications: [application],
          }
        : application,
    ],
    pagination: { page: 1, page_size: 50, total: 1, has_more: false },
    sources: [
      {
        source_id: "v-1",
        kind: "scholarship",
        student_id: "stu-1",
        submission_id: "sub-1",
        version_id: "v-1",
        version_number: 1,
        files: [],
        submission_url: "/api/v1/submissions/sub-1",
        portrait_url: student.links.portrait_url,
      },
    ],
  };
  return {
    ...reply,

    result,
    results: [result],
    turn: { ...reply.turn, resolved_query: result.applied_query },
  };
}

test("scholarship follow-ups paginate from the displayed run", async (t) => {
  const { panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse(reply) {
        const response = scholarshipResponse(reply);
        const page = reply.turn.turn_index === 2 ? 2 : 1;
        response.result.pagination = {
          page,
          page_size: 1,
          total: 2,
          has_more: page === 1,
        };
        return response;
      },
    });
  await openAgent();
  await sendQuestion("查看奖学金申请");
  await resultCard(panel, firstRun).waitFor();
  await panel.getByRole("button", { name: "下一页" }).click({ timeout: 3000 });
  await panel.getByRole("button", { name: "上一页" }).waitFor();
  assertDrill(writes[2], firstRun, { page: 2 });
  await panel.getByRole("button", { name: "上一页" }).click();
  await panel.getByRole("button", { name: "下一页" }).waitFor();
  await assertTurnCount(panel, 1);
  assertDrill(writes[3], secondRun, { page: 1 });
  assert.deepEqual(errors, []);
});

test("scholarship filters, scores, Shanghai dates and evidence survive history reload", async (t) => {
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    { turnResponse: scholarshipResponse },
  );
  await openAgent();
  await sendQuestion("按申请标题统计学业奖学金");
  const card = resultCard(panel, firstRun);
  await card.getByText("学业奖学金申请", { exact: true }).first().waitFor();
  await card.getByText("已通过", { exact: true }).waitFor();
  await card.locator(".paper-title .record-link").waitFor();
  await card.getByText("申报信息").click();
  await card.getByText("82", { exact: true }).waitFor();
  assert.doesNotMatch(await card.innerText(), /论文|task-1|任务编号/);
  assert.equal(
    await card.locator(".paper-date time").innerText(),
    "2026年11月23日",
  );
  assert.match(await card.locator(".data-as-of").innerText(), /2026-11-23/);
  await page.reload();
  await openAgent();
  await card.waitFor();
  assert.equal(await currentConversation(panel), "c1");
  const chips = await card.getByLabel("当前筛选条件").innerText();
  for (const text of [
    "申报批次：2026 秋",
    "关键词：学业",
    "年级：未填写",
    "分组：申请标题",
  ])
    assert.ok(chips.includes(text), chips);
  assert.deepEqual(errors, []);
});

test("原生对话只返回文字时仍能清除已归档筛选并查看名单", async (t) => {
  const { panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse(reply) {
        const response = scholarshipResponse(reply);
        response.result.applied_query.application_filters =
          reply.turn.turn_index === 1 ? { review_status: "archived" } : {};
        response.turn.messages = nativeSurface("answer", [
          { id: "root", component: "Text", text: "已归档的申请共一份。" },
        ]);
        return response;
      },
    });
  await openAgent();
  await sendQuestion("查看已归档的奖学金申请");
  const filters = panel.getByLabel("当前筛选条件");
  await filters.getByRole("button", { name: /归档/ }).click();
  await panel
    .locator(".answer-detail")
    .getByText("联调学生甲")
    .first()
    .waitFor();
  assertDrill(writes.at(-1), firstRun, { remove_filter: "review_status" });
  assert.equal(await filters.getByRole("button", { name: /归档/ }).count(), 0);
  await panel.getByRole("button", { name: "恢复原筛选" }).click();
  await filters.getByRole("button", { name: /归档/ }).waitFor();
  assert.equal(await panel.locator(".answer-detail").count(), 0);
  assert.deepEqual(errors, []);
});

test("移除奖学金申请筛选只发送本轮字段，保留分组", async (t) => {
  const { panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse: scholarshipResponse,
    });
  await openAgent();
  await sendQuestion("按申请标题统计学业奖学金");
  const chips = resultCard(panel, firstRun).getByLabel("当前筛选条件");
  await chips.getByRole("button", { name: "年级：未填写" }).click();
  await panel.locator(".answer-detail .teacher-view").first().waitFor();
  assertDrill(writes.at(-1), firstRun, { remove_filter: "grade" });
  assert.equal(await chips.getByRole("button", { name: /分组/ }).count(), 0);
  assert.deepEqual(errors, []);
});

test("奖学金人数和空标题分组转发对应的点击事件", async (t) => {
  const { panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse: scholarshipResponse,
    });
  await openAgent();
  await sendQuestion("按申请标题统计学业奖学金");
  const card = resultCard(panel, firstRun);
  await card.getByRole("button", { name: /申请学生人数/ }).click();
  const applicant = panel.locator(".answer-detail");
  await applicant.getByRole("button", { name: "联调学生甲" }).first().waitFor();
  assert.ok(await card.isVisible());
  assertDrill(writes[2], firstRun, { metric: "applicant_count" });
  await card.getByRole("button", { name: /未填写 1份/ }).click();
  await panel
    .locator(`.answer-detail[data-run-id="${thirdRun}"] .teacher-view`)
    .first()
    .waitFor();
  assertDrill(writes[3], firstRun, {
    group_key: { title: null },
    measure: "record_count",
  });
  assert.deepEqual(errors, []);
});

for (const [field, value, label] of [
  ["title", "学业奖学金", "学业奖学金"],
  ["review_status", "approved", "已通过"],
]) {
  test(`按${label}分组，区分两份申请和一名申请学生，姓名打开画像`, async (t) => {
    const { panel, openAgent, sendQuestion, writes, errors } =
      await openWorkspace(t, "teacher", "/prototype/", {
        turnResponse(reply) {
          const response = scholarshipResponse(reply);
          const { applied_query, summary, items } = response.result;
          if (reply.turn.turn_index === 1) {
            applied_query.application_group = field;
            summary.metrics[0].value = 2;
            summary.headline = "共有 2 份申请，涉及 1 名学生。";
            summary.breakdown = [
              {
                label,
                group_key: { [field]: value },
                record_count: 2,
                student_count: 1,
                drilldown_patch: {
                  ...applicationPatch,
                  application_filters: {
                    ...applicationFilters,
                    [field]: value,
                  },
                },
              },
            ];
          } else {
            items[0].matched_record_count = 2;
            applied_query.application_filters = {
              ...applicationFilters,
              [field]: value,
            };
          }
          return response;
        },
      });
    await openAgent();
    await sendQuestion("奖学金申请涉及多少人？");
    const group = resultCard(panel, firstRun).getByLabel("查询结果分布");
    await group.getByRole("button", { name: `${label} 2份` }).waitFor();
    await group
      .getByRole("button", { name: `${label} 1人，查看学生名单` })
      .click();
    const detail = panel.locator(".answer-detail");
    await detail.getByRole("button", { name: "联调学生甲" }).click();
    assertDrill(writes.at(-1), firstRun, {
      group_key: { [field]: value },
      measure: "student_count",
    });
    await panel
      .getByRole("dialog", { name: "学生画像" })
      .getByRole("heading", { name: "联调学生甲" })
      .waitFor();
    assert.deepEqual(errors, []);
  });
}

test("A2UI uses authorized scholarship applications and applicant metrics", async (t) => {
  const { panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse(reply) {
        const response = scholarshipResponse(reply);
        return withVisual(response, [
          { component: "Metric", run: "r1", metric: "applicant_count" },
          { component: "Drilldown", run: "r1", metric: "applicant_count" },
          {
            component: "DataTable",
            run: "r1",
            fields:
              reply.turn.turn_index === 1
                ? ["task_title", "total"]
                : ["student_name", "matched_record_count"],
          },
        ]);
      },
    });
  await openAgent();
  await sendQuestion("按申请标题统计学业奖学金");
  const first = panel.locator(".teacher-turn").first().locator(".teacher-view");
  await first.getByText("学业奖学金申请", { exact: true }).first().waitFor();
  await first
    .getByRole("button", { name: /申请学生人数.*查看学生名单/ })
    .click();
  await panel.locator(".answer-detail .teacher-view").first().waitFor();
  assertDrill(writes.at(-1), firstRun, { metric: "applicant_count" });
  assert.deepEqual(errors, []);
});

test("student choice submits the clarified query without showing internal IDs", async (t) => {
  const selection = {
    domain: "scholarship",
    source: "applications",
    operation: "aggregate",
    application_filters: { period: "2026", review_status: "approved" },
    filters: [
      { field: "student_id", operator: "eq", value: "selected-student" },
    ],
  };
  const choose = (value) => ({
    mode: "structured_spec",
    spec: {
      ...selection,
      filters: [{ field: "student_id", operator: "eq", value }],
    },
  });
  const { page, panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(t, "teacher", "/prototype/", {
      turnResponse(reply) {
        if (reply.turn.turn_index > 1) return scholarshipResponse(reply);
        return {
          ...reply,
          results: [],
          result: null,

          turn: {
            ...reply.turn,
            run_id: null,
            run_ids: [],
            resolved_query: null,
            status: "clarification_needed",
            user_message: "统计指定学生2026年已通过的奖学金申请",
            answer: {
              kind: "clarification",
              blocks: [{ type: "Text", text: "两位都是2023级，请选择学生。" }],
            },
            clarification: {
              message: "请选择同名学生。",
              selection_query: selection,
              student_candidates: [
                { student_id: "stu-1", student_name: "示例学生", year: "2024" },
                { student_id: "stu-2", student_name: "示例学生", year: "2025" },
              ],
            },
          },
        };
      },
    });
  await openAgent();
  await sendQuestion("统计示例学生2026年已通过的奖学金申请");
  await panel.getByText("请选择同名学生。").waitFor();
  assert.doesNotMatch(await panel.innerText(), /2023级/);
  await panel.getByRole("button", { name: /示例学生.*2025/ }).click();
  await resultCard(panel, secondRun).waitFor();
  assertTurnRequest(writes[2], 1, choose("stu-2"));
  const bubble = await panel.locator(".bubble.user").last().innerText();
  assert.match(bubble, /示例学生.*2025/);
  assert.doesNotMatch(bubble, /student_id|stu-2/);
  await page.reload();
  await openAgent();
  await panel.getByText("请选择同名学生。").waitFor();
  assert.doesNotMatch(await panel.innerText(), /2023级/);
  await panel.getByRole("button", { name: /示例学生.*2024/ }).click();
  await resultCard(panel, thirdRun).waitFor();
  assertTurnRequest(writes[3], 2, choose("stu-1"));
  assert.deepEqual(errors, []);
});

test("achievement keyword filters name the domain instead of papers", async (t) => {
  const { panel, openAgent, sendQuestion } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      turnResponse(reply) {
        const result = {
          ...reply.result,
          applied_query: {
            domain: "research_project",
            operation: "list",
            filters: [{ field: "title", operator: "contains", value: "计算" }],
          },
          summary: { headline: "没有匹配的科研项目。" },
          items: [],
          sources: [],
        };
        return {
          ...reply,
          result,
          results: [result],

          turn: { ...reply.turn, resolved_query: result.applied_query },
        };
      },
    },
  );
  await openAgent();
  await sendQuestion("查询名称包含计算的科研项目");
  const chip = resultCard(panel, firstRun).getByLabel("当前筛选条件");
  assert.match(await chip.innerText(), /项目或课题名称：计算/);
});

test("a legacy free-form reply renders as text and survives reload", async (testContext) => {
  const replyText = "你好！我可以帮你查论文。";
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    testContext,
    "teacher",
    "/console.html",
    {
      turnResponse: (reply) => ({
        ...reply,
        turn: {
          ...reply.turn,
          resolved_query: null,
          run_id: null,
          run_ids: [],
          assistant_message: replyText,
        },
        result: { status: "chat_reply", query_run_id: null },
        results: [],
      }),
    },
  );
  const message = panel.getByText(replyText, { exact: true });
  await openAgent();
  await sendQuestion("你好");
  await message.waitFor();
  assert.equal(await panel.locator(".agent-result").count(), 0);
  await page.reload();
  await openAgent();
  await message.waitFor();
  assert.equal(await message.count(), 1);
  assert.deepEqual(errors, []);
});

test("数字和日期筛选在原回答内更新，刷新后只保留真实提问", async (testContext) => {
  const { page, panel, openAgent, sendQuestion, writes, errors } =
    await openWorkspace(testContext, "teacher");
  await openAgent();
  await sendQuestion(firstQuestion);
  await resultCard(panel, firstRun).waitFor();
  await sendQuestion(secondQuestion);
  const doctor = resultCard(panel, secondRun);
  await doctor.waitFor();
  assertTurnRequest(writes[2], 1, {
    mode: "natural_language",
    message: secondQuestion,
  });
  await assertTurnCount(panel, 2);
  assert.equal(
    await doctor.getByText("已投稿论文记录数", { exact: true }).count(),
    0,
  );
  await doctor.getByRole("button", { name: /已发表\s*2\s*条/ }).click();
  const updated = panel.locator(".answer-detail");
  await updated.locator(".answer-table").waitFor();
  assertDrill(writes[3], secondRun, publishedAction);
  await assertTurnCount(panel, 2);
  assert.deepEqual(await userBubbles(panel).allInnerTexts(), [
    firstQuestion,
    secondQuestion,
  ]);
  assert.deepEqual(
    await updated.locator(".answer-table .submission-label").allTextContents(),
    ["同题申报 1", "同题申报 2"],
  );
  await updated
    .locator(".filter-chips")
    .getByRole("button", { name: /2026/ })
    .click();
  await updated
    .locator(".answer-table")
    .getByText("往年正式归档论文")
    .waitFor();
  assertDrill(writes[4], thirdRun, { clear_time_range: true });
  assert.equal(
    await updated
      .locator(".filter-chips")
      .getByRole("button", { name: /2026/ })
      .count(),
    0,
  );
  await updated
    .locator(".filter-chips")
    .getByRole("button", { name: /博士/ })
    .waitFor();
  await updated
    .locator(".filter-chips")
    .getByRole("button", { name: /已发表/ })
    .waitFor();
  await assertTurnCount(panel, 2);
  await updated.getByRole("button", { name: "上一步" }).click();
  await updated.getByRole("button", { name: /2026/ }).waitFor();
  assert.doesNotMatch(await updated.innerText(), /往年正式归档论文/);
  assert.equal(writes.length, 5);
  await page.reload();
  await openAgent();
  await doctor.waitFor();
  assert.equal(await currentConversation(panel), "c1");
  assert.equal(await userBubbles(panel).count(), 2);
  assert.equal(await panel.locator(".answer-detail").count(), 0);
  assert.equal(writes.length, 5);
  assert.deepEqual(errors, []);
});

test("移除博士筛选只发送对应字段和当前查询编号", async (testContext) => {
  const { panel, openAgent, sendQuestion, writes } = await openWorkspace(
    testContext,
    "teacher",
  );
  await openAgent();
  await sendQuestion(firstQuestion);
  await resultCard(panel, firstRun).waitFor();
  await sendQuestion(secondQuestion);
  const doctor = resultCard(panel, secondRun);
  await doctor
    .locator(".filter-chips")
    .getByRole("button", { name: "博士", exact: true })
    .click();
  await panel.locator(".answer-detail .teacher-view").first().waitFor();
  assertDrill(writes.at(-1), secondRun, { remove_filter: "degree" });
  await assertTurnCount(panel, 2);
  assert.equal(await userBubbles(panel).last().innerText(), secondQuestion);
});

test("material and portrait actions stay inside the app", async (testContext) => {
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    testContext,
    "teacher",
  );
  await openAgent();
  await sendQuestion(firstQuestion);
  const overview = resultCard(panel, firstRun);
  await overview
    .locator(".paper-item")
    .first()
    .getByText("第 1 次提交", { exact: true })
    .waitFor();
  await overview.locator(".paper-title .record-link").first().click();
  await page
    .getByRole("heading", { name: "论文成果 · 材料详情", exact: true })
    .waitFor();
  await page.getByLabel("关闭").click();
  const before = page.url();
  await overview.locator(".paper-student .record-link").first().click();
  const portrait = panel.getByRole("dialog", { name: "学生画像" });
  await portrait.getByRole("heading", { name: "联调学生甲" }).waitFor();
  await portrait.getByRole("button", { name: "查看原始材料" }).click();
  const drawer = panel.getByRole("dialog", { name: "原始材料" });
  await drawer.getByRole("link", { name: "发表证明.pdf" }).waitFor();
  await page.keyboard.press("Escape");
  await portrait.getByRole("heading", { name: "联调学生甲" }).waitFor();
  await page.keyboard.press("Escape");
  assert.equal(page.url(), before);
  assert.ok(await overview.isVisible());
  await overview.locator(".paper-student .record-link").first().click();
  await portrait.getByRole("button", { name: "打开完整画像" }).click();
  await page.waitForURL(/#portraits$/);
  await page.getByLabel("选择画像学生").waitFor();
  assert.equal(new URL(page.url()).pathname, "/prototype/");
  assert.equal(new URL(page.url()).hash, "#portraits");
  assert.equal(page.url().includes("/api/v1/students/"), false);
  assert.deepEqual(errors, []);
});

test("the console portrait button opens the student's workspace portrait", async (testContext) => {
  const { page, panel, openAgent, sendQuestion } = await openWorkspace(
    testContext,
    "teacher",
    "/console.html",
    {
      turnResponse: (reply) =>
        withVisual(reply, [
          { component: "Portrait", run: "r1" },
          { component: "Followup", text: "查看该生全部论文" },
        ]),
    },
  );
  await openAgent();
  await sendQuestion("查看学生画像");
  await panel
    .getByRole("button", { name: "查看该生全部论文", exact: true })
    .waitFor();
  await panel
    .locator("[data-component=Portrait]")
    .getByRole("button", { name: "联调学生甲", exact: true })
    .first()
    .click();
  await panel.getByRole("button", { name: "打开完整画像" }).click();
  await page.waitForURL("**/prototype/?student=stu-1#portraits");
  assert.equal(await page.getByLabel("选择画像学生").inputValue(), "stu-1");
});

test("a canonical portrait renders inline with paper records and verified facts", async (testContext) => {
  const { page, panel, openAgent, sendQuestion, reads, writes, errors } =
    await openWorkspace(testContext, "teacher");
  await openAgent();
  await sendQuestion("查看学生画像");
  const portrait = resultCard(panel, portraitRun);
  await portrait
    .getByRole("heading", { name: /联调学生甲.*成长画像/ })
    .waitFor();
  for (const fact of [
    "智能教育",
    "指导教师甲",
    "待评价",
    "合成甲当年发表",
    "画像只汇总可核实的归档材料。",
  ]) {
    await portrait
      .locator(".agent-portrait")
      .getByText(fact, { exact: false })
      .first()
      .waitFor();
  }
  assert.match(await portrait.innerText(), /论文[^\d]*2|2[^\d]*论文/);
  assert.match(await portrait.innerText(), /年度[^\d]*1|1[^\d]*年度/);
  assert.equal(new URL(page.url()).hash, "");
  assert.deepEqual(reads, ["/teacher-agent/conversations"]);
  assertTurnRequest(writes[1], 0, {
    mode: "natural_language",
    message: "查看学生画像",
  });
  assert.deepEqual(errors, []);
});

test(
  "historical replay authorizes the turn before loading its run",
  { timeout: 15000 },
  async (testContext) => {
    const { page, panel, openAgent, sendQuestion, reads, hold, errors } =
      await openWorkspace(testContext, "teacher");
    await openAgent();
    await sendQuestion(firstQuestion);
    await resultCard(panel, firstRun).waitFor();
    await sendQuestion(secondQuestion);
    await resultCard(panel, secondRun).waitFor();
    await page.reload();
    await openAgent();
    await resultCard(panel, secondRun).waitFor();
    const replay = panel.getByRole("button", {
      name: "查看本轮结果",
      exact: true,
    });
    const detail = hold("holdDetail");
    const run = hold("holdRun");
    const previousReads = reads.length;
    await replay.click();
    await detail.entered;
    await panel
      .getByRole("status")
      .filter({ hasText: /正在读取本轮结果/ })
      .waitFor();
    assert.deepEqual(reads.slice(previousReads), [conversationEndpoint]);
    assert.equal(await panel.getByLabel("你的问题").isDisabled(), true);
    if (await replay.count()) assert.equal(await replay.isDisabled(), true);
    assert.equal(
      await panel.locator(".agent-result, .teacher-answer, a").count(),
      0,
    );
    assert.equal(await userBubbles(panel).count(), 0);
    detail.release();
    await run.entered;
    assert.deepEqual(reads.slice(previousReads), [
      conversationEndpoint,
      runEndpoint(firstRun),
    ]);
    assert.equal(await resultCard(panel, firstRun).count(), 0);
    run.release();
    await resultCard(panel, firstRun).waitFor();
    assert.equal(await resultCard(panel, secondRun).count(), 1);
    assert.equal(await replay.count(), 0);
    assert.deepEqual(errors, []);
  },
);

test("replay suppresses revoked prompts and skips unauthorized run requests", async (testContext) => {
  const { page, panel, openAgent, sendQuestion, reads, faults, errors } =
    await openWorkspace(testContext, "teacher");
  await openAgent();
  await sendQuestion(namedQuestion);
  await resultCard(panel, firstRun).waitFor();
  assert.equal(await userBubbles(panel).first().innerText(), namedQuestion);
  await sendQuestion(secondQuestion);
  await resultCard(panel, secondRun).waitFor();
  await page.reload();
  await openAgent();
  const replay = panel.getByRole("button", {
    name: "查看本轮结果",
    exact: true,
  });
  await replay.waitFor();
  assert.equal(
    await userBubbles(panel).first().innerText(),
    savedNamedQuestion,
  );
  faults.revokedTurn = "turn-1";
  const previousReads = reads.length;
  await replay.click();
  await panel
    .getByText("查询范围已变更，本轮内容不可查看。", { exact: true })
    .first()
    .waitFor();
  assert.deepEqual(reads.slice(previousReads), [conversationEndpoint]);
  assert.deepEqual(await userBubbles(panel).allInnerTexts(), [secondQuestion]);
  assert.equal(await resultCard(panel, firstRun).count(), 0);
  assert.equal(await resultCard(panel, secondRun).count(), 1);
  assert.equal(await replay.count(), 0);
  assert.deepEqual(errors, []);
});

test("replay hides a turn when its run access changes after the detail check", async (testContext) => {
  const { page, panel, openAgent, sendQuestion, reads, faults, errors } =
    await openWorkspace(testContext, "teacher");
  await openAgent();
  await sendQuestion(firstQuestion);
  await resultCard(panel, firstRun).waitFor();
  await sendQuestion(secondQuestion);
  await resultCard(panel, secondRun).waitFor();
  await page.reload();
  await openAgent();
  const replay = panel.getByRole("button", {
    name: "查看本轮结果",
    exact: true,
  });
  await replay.waitFor();
  faults.runStatus = 404;
  const previousReads = reads.length;
  await replay.click();
  await panel
    .getByText("查询范围已变更，本轮内容不可查看。", { exact: true })
    .waitFor();
  assert.deepEqual(reads.slice(previousReads), [
    conversationEndpoint,
    runEndpoint(firstRun),
  ]);
  assert.deepEqual(await userBubbles(panel).allInnerTexts(), [secondQuestion]);
  assert.equal(await resultCard(panel, firstRun).count(), 0);
  assert.equal(await resultCard(panel, secondRun).count(), 1);
  assert.equal(await replay.count(), 0);
  assert.deepEqual(errors, []);
});

test(
  "reopening checks permissions and restores the original results without a new question",
  { timeout: 15000 },
  async (testContext) => {
    const { panel, openAgent, sendQuestion, faults, hold, errors } =
      await openWorkspace(testContext, "teacher");
    await openAgent();
    await sendQuestion(firstQuestion);
    const overview = resultCard(panel, firstRun);
    await overview.waitFor();
    const original = await overview.innerText();
    await panel.getByRole("button", { name: "收起对话", exact: true }).click();
    const detail = hold("holdDetail");
    faults.revoked = true;
    await openAgent();
    await detail.entered;
    await panel
      .getByRole("status")
      .filter({ hasText: /正在读取最近对话/ })
      .waitFor();
    assert.equal(await userBubbles(panel).count(), 0);
    assert.equal(
      await panel.locator(".agent-result, .teacher-answer, a").count(),
      0,
    );
    assert.equal(await panel.getByLabel("你的问题").isDisabled(), true);
    detail.release();
    await panel
      .getByText("查询范围已变更，本轮内容不可查看。", { exact: true })
      .waitFor();
    faults.revoked = false;
    await reopenConversation(panel);
    await overview.waitFor();
    assert.equal(await userBubbles(panel).innerText(), firstQuestion);
    assert.equal(await overview.innerText(), original);
    await panel.getByText("历史查询 · 提问时的结果").waitFor();

    faults.detailStatus = 404;
    await reopenConversation(panel);
    await panel
      .getByRole("status")
      .filter({ hasText: "对话不可访问" })
      .waitFor();
    assert.equal(await userBubbles(panel).count(), 0);
    assert.equal(
      await panel.locator(".agent-result, .teacher-answer, a").count(),
      0,
    );
    assert.equal(await panel.getByLabel("你的问题").isDisabled(), true);
    assert.deepEqual(errors, []);
  },
);

test(
  "pending prompt appears immediately and a lost receipt retries the same write once",
  { timeout: 15000 },
  async (testContext) => {
    const {
      panel,
      openAgent,
      sendQuestion,
      writes,
      turns,
      faults,
      hold,
      errors,
    } = await openWorkspace(testContext, "teacher");
    await openAgent();
    await sendQuestion(firstQuestion);
    await resultCard(panel, firstRun).waitFor();
    const pending = hold("holdTurn");
    faults.loseNextReceipt = true;
    await sendQuestion(secondQuestion);
    await pending.entered;
    const loading = panel
      .locator(".loading-indicator")
      .filter({ hasText: "正在处理…" });
    await loading.waitFor();
    assert.equal(await userBubbles(panel).last().innerText(), secondQuestion);
    assert.equal(await panel.locator("button.send").count(), 0);
    await panel.getByRole("button", { name: "停止查询" }).waitFor();
    assert.equal(await panel.getByLabel("你的问题").isEnabled(), true);
    await assertTurnCount(panel, 1);
    assert.equal(await resultCard(panel, secondRun).count(), 0);
    pending.release();
    await panel
      .getByText("网络连接中断。请刷新页面，确认操作是否成功。", {
        exact: true,
      })
      .waitFor();
    assert.equal(
      await panel.getByLabel("你的问题").inputValue(),
      secondQuestion,
    );
    assert.equal(turns.length, 2);
    assert.equal(
      await userBubbles(panel).filter({ hasText: secondQuestion }).count(),
      1,
    );
    await panel.getByRole("button", { name: "发送追问", exact: true }).click();
    await panel
      .getByRole("status")
      .filter({ hasText: "网络连接中断" })
      .waitFor({ state: "hidden" });
    await panel.locator(".loading-indicator").waitFor({ state: "hidden" });
    const turnWrites = writes.filter((item) => item.endpoint === turnEndpoint);
    assert.equal(turnWrites.length, 3);
    assert.deepEqual(turnWrites[1].body, turnWrites[2].body);
    assert.equal(
      turnWrites[1].headers["idempotency-key"],
      turnWrites[2].headers["idempotency-key"],
    );
    assert.equal(turns.length, 2);
    assert.equal(await userBubbles(panel).count(), 2);
    assert.equal(await resultCard(panel, secondRun).count(), 1);
    assert.equal(await panel.getByLabel("你的问题").inputValue(), "");
    await assertTurnCount(panel, 2);
    assert.deepEqual(errors, []);
  },
);

test("composer respects IME and Shift+Enter, then rotates the write key after a conflict", async (testContext) => {
  const { panel, openAgent, writes, faults } = await openWorkspace(
    testContext,
    "teacher",
  );
  await openAgent();
  const input = panel.getByLabel("你的问题");
  await input.fill("只看博士");
  await input.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  await input.press("Shift+Enter");
  await input.press("End");
  await input.press("A");
  assert.match(await input.inputValue(), /\n/);
  assert.equal(writes.length, 0);
  faults.rejectNextTurn = true;
  await input.press("Enter");
  await panel
    .getByText("对话已更新，请核对后重新发送。", { exact: true })
    .waitFor();
  const original = writes.at(-1);
  assert.equal(await input.inputValue(), original.body.input.message);
  await input.press("Enter");
  await resultCard(panel, firstRun).waitFor();
  assert.notEqual(
    writes.at(-1).headers["idempotency-key"],
    original.headers["idempotency-key"],
  );
  assert.deepEqual(writes.at(-1).body, original.body);
});

test("主站学生页面不挂载助手、侧栏或预设使用指引", async (t) => {
  const { page, reads, writes, errors } = await openWorkspace(
    t,
    "student",
    "/prototype/",
  );
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 850 });
    assert.equal(
      await page.locator("#innograd-agent, #agent-panel, .launcher").count(),
      0,
    );
    assert.equal(
      await page
        .getByText(/你的研究生成长助手|仅提供操作指引|如何提交论文材料/)
        .count(),
      0,
    );
  }
  assert.deepEqual(reads, []);
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
});

test("operator keeps preset guides without teacher-agent calls", async (testContext) => {
  const { page, panel, openAgent, sendQuestion, reads, writes, errors } =
    await openWorkspace(testContext, "operator", "/prototype/");
  await openAgent();
  assert.equal(
    await page
      .getByRole("button", { name: "Agent 论文问答", exact: true })
      .count(),
    0,
  );
  await panel
    .getByText("仅提供操作指引，无法查询个人数据或代办任务。", { exact: true })
    .waitFor();
  assert.equal(await panel.getByLabel("最近对话").count(), 0);
  assert.equal(await panel.getByLabel("你的问题").count(), 0);
  await sendQuestion("如何提交论文材料？");
  await panel.getByText(/新建论文工作稿/).waitFor();
  assert.deepEqual(reads, []);
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
});

test("manager starts a separate paper conversation in the root workspace", async (testContext) => {
  const { page, panel, openAgent, sendQuestion, reads, writes, errors } =
    await openWorkspace(testContext, "manager", "/console.html");
  await openAgent();
  await panel
    .getByRole("heading", { name: "有什么可以帮你？", exact: true })
    .waitFor();
  assert.equal(await currentConversation(panel), "");
  assert.deepEqual(reads, ["/teacher-agent/conversations"]);
  await sendQuestion("查看论文成果统计");
  await resultCard(panel, firstRun).waitFor();
  assertTurnRequest(writes[1], 0, {
    mode: "natural_language",
    message: "查看论文成果统计",
  });
  assert.equal(new URL(page.url()).pathname, "/console.html");
  assert.equal(
    await page
      .getByRole("button", { name: "Agent 论文问答", exact: true })
      .count(),
    0,
  );
  assert.deepEqual(errors, []);
});

test("floating popup fits a 390px viewport without horizontal overflow", async (testContext) => {
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    testContext,
    "teacher",
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await openAgent();
  await sendQuestion(firstQuestion);
  await resultCard(panel, firstRun).waitFor();
  const bounds = await panel.evaluate((node) => {
    const { left, right, top, bottom } = node.getBoundingClientRect();
    const content = node.querySelector(".teacher-content");
    return {
      left,
      right,
      top,
      bottom,
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
      panelWidth: node.clientWidth,
      panelScrollWidth: node.scrollWidth,
      contentWidth: content.clientWidth,
      contentScrollWidth: content.scrollWidth,
    };
  });
  assert.ok(bounds.left >= 0 && bounds.right <= bounds.viewportWidth);
  assert.ok(bounds.top >= 0 && bounds.bottom <= bounds.viewportHeight);
  assert.ok(bounds.panelScrollWidth <= bounds.panelWidth);
  assert.ok(bounds.contentScrollWidth <= bounds.contentWidth);
  const more = panel.getByRole("button", { name: "更多", exact: true });
  const full = panel.getByRole("button", { name: "全屏", exact: true });
  const create = panel.getByRole("button", { name: "新对话", exact: true });
  const close = panel.getByRole("button", { name: "收起对话" });
  const actions = await Promise.all(
    [create, full, more, close].map((button) => button.boundingBox()),
  );
  assert.ok(
    actions.every(
      (box, i) =>
        box.y === actions[0].y &&
        (!i || box.x >= actions[i - 1].x + actions[i - 1].width),
    ),
  );
  await more.click();
  assert.equal(
    await panel
      .locator("nav")
      .getByRole("button", { name: /新对话|全屏|刷新对话/ })
      .count(),
    0,
  );
  await page.keyboard.press("Escape");
  await full.click();
  assert.deepEqual(await panel.boundingBox(), {
    x: 0,
    y: 0,
    ...page.viewportSize(),
  });
  await page.keyboard.press("Escape");
  assert.equal((await panel.boundingBox()).width, bounds.panelWidth + 2);
  assert.equal(await panel.getByLabel("你的问题").isVisible(), true);
  await create.click();
  await panel.getByLabel("你的问题").and(panel.locator(":focus")).waitFor();
  assert.deepEqual(errors, []);
});

test("A2UI opens materials with the scholarship application ID", async (t) => {
  const { page, panel, openAgent, sendQuestion, errors } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      turnResponse: (reply) =>
        withVisual(scholarshipResponse(reply), [
          { component: "DataTable", run: "r1", fields: ["task_title"] },
        ]),
    },
  );
  await openAgent();
  await page.route("**/api/v1/submissions/sub-1", (route) =>
    route.fulfill({
      json: {
        id: "sub-1",
        kind: "scholarship",
        current_version_id: "v-2",
        versions: [
          {
            id: "v-1",
            number: 1,
            created_at: stamp,
            snapshot: {
              form: { title: "学业奖学金申请" },
              file_ids: ["proof"],
            },
          },
          {
            id: "v-2",
            number: 2,
            created_at: stamp,
            snapshot: { form: { title: "新版标题" }, file_ids: ["new-proof"] },
          },
        ],
        files: [
          { id: "proof", name: "获奖证书.pdf" },
          { id: "new-proof", name: "新版证书.pdf" },
        ],
        decisions: [
          {
            version_id: "v-1",
            actor_type: "human",
            outcome: "approved",
            opinion: "与原件相符",
          },
        ],
        ai_jobs: [{ id: "job-1", version_id: "v-1" }],
      },
    }),
  );
  await page.route("**/api/v1/ai-jobs/job-1", (route) =>
    route.fulfill({
      json: {
        id: "job-1",
        version_id: "v-1",
        result: {
          checks: [
            {
              rule_id: "title",
              evidence: [
                { file_id: "proof", quote: "学业一等奖学金", page_number: 2 },
                { file_id: "new-proof", quote: "其他版本的证据" },
              ],
            },
          ],
        },
      },
    }),
  );
  await page.route("**/api/v1/submissions/sub-1/assessment", (route) =>
    route.fulfill({
      json: {
        version_id: "v-1",
        publication_status: "published",
        history: [],
        result: { total: 82, scores: {} },
        current_review: { conclusion: "approved" },
        agent: { status: "succeeded" },
      },
    }),
  );
  await page.route("**/api/v1/assessments/schema", (route) =>
    route.fulfill({ json: { scholarship_fields: [] } }),
  );
  await page.route("**/api/v1/submissions/sub-1/assessment/appeal", (route) =>
    route.fulfill({ json: { version_id: "v-1", appeals: [] } }),
  );
  await sendQuestion("列出奖学金申请");
  const table = panel.locator(".teacher-view table");
  await table
    .getByRole("button", { name: "学业奖学金申请" })
    .first()
    .click({ timeout: 5000 });
  const drawer = panel.getByRole("dialog", { name: "原始材料" });
  await drawer.getByRole("heading", { name: "奖学金 · 材料详情" }).waitFor();
  await drawer.getByText("学业一等奖学金", { exact: true }).waitFor();
  await drawer.getByRole("link", { name: "获奖证书.pdf 第 2 页" }).waitFor();
  assert.match(await drawer.innerText(), /历史提交/);
  assert.match(await drawer.innerText(), /与原件相符/);
  assert.doesNotMatch(await drawer.innerText(), /新版|其他版本/);
  await drawer.getByRole("button", { name: "打开材料页面" }).click();
  const opened = page.locator("#dialog");
  await opened.waitFor();
  assert.match(await opened.innerText(), /学业奖学金申请|获奖证书/);
  assert.doesNotMatch(await opened.innerText(), /新版标题|新版证书/);
  assert.deepEqual(errors, []);
});

test("A2UI binds nested competition fields and preserves the record title", async (t) => {
  const { panel, openAgent, sendQuestion, errors } = await openWorkspace(
    t,
    "teacher",
    "/prototype/",
    {
      turnResponse(reply) {
        reply.result.applied_query = {
          domain: "competition",
          operation: "list",
          distinct_subject: "achievement_record",
          filters: [],
        };
        reply.result.items = [
          {
            item_kind: "achievement_record",
            student_id: "stu-1",
            student_name: "联调学生甲",
            title: "合成竞赛",
            fields: { award_level: "一等奖", title: "旧标题" },
          },
        ];
        return withVisual(reply, [
          {
            component: "DataTable",
            run: "r1",
            fields: ["title", "award_level"],
          },
        ]);
      },
    },
  );
  await openAgent();
  await sendQuestion("列出竞赛奖项");
  const table = panel.locator(".teacher-view table");
  await table.waitFor({ timeout: 5000 });
  assert.deepEqual(await table.locator("td").allTextContents(), [
    "合成竞赛",
    "一等奖",
  ]);
  assert.deepEqual(errors, []);
});
