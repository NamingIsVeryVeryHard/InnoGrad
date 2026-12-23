const { test } = require("node:test");
const assert = require("node:assert/strict");
const { network, renderResearch } = require("../research-ui.js");
const project = {
  kind: "research_project",
  title: "研究<测试>",
  project_number: "001",
  approving_institution: "研究院",
  stage_deliverables: "阶段报告",
  artifacts: [{ name: "数据", type: "dataset" }],
  archived_at: "2026-11-30T18:00:00Z",
};
function row(id, extra = {}) {
  return {
    student_id: id,
    name: id,
    degree: "硕士",
    direction: id,
    dimensions: [],
    warnings: 0,
    progress: [{ ...project, submission_id: id, ...extra }],
  };
}
const rows = [
  row("A"),
  row("B"),
  row("C", { approving_institution: "另一机构" }),
  row("D", { project_number: "" }),
  row("E", { project_number: "" }),
];
function render(tab, items, focus = "", query = "") {
  return renderResearch({
    tab,
    overview: { items },
    state: { students: items.map((s) => ({ ...s, id: s.student_id })) },
    esc: (t) => String(t).replaceAll("<", "&lt;"),
    btn: () => "",
    focus,
    query,
  });
}
test("同名项目只有编号和批准机构均一致时连接，不合并缺失方向", () => {
  const { cols, edges } = network([
    ...rows,
    { ...row("F"), direction: "待补录", progress: [] },
  ]);
  assert.deepEqual(
    cols.map((c) => c.length),
    [5, 6, 4, 10],
  );
  assert.equal(edges.filter(([, n]) => n === cols[2][0]).length, 2);
  const html = render("graph", rows, cols[2][0].id);
  assert.match(html, /跨方向合作/);
  assert.match(html, /record:A/);
  assert.match(html, /record:B/);
  assert.doesNotMatch(html, /record:C/);
  assert.doesNotMatch(html, /<测试>/);
});
test("方向筛选与项目路径不跨无关分支", () => {
  const extra = {
    ...rows[1].progress[0],
    submission_id: "X",
    project_number: "002",
  };
  const students = [
    rows[0],
    { ...rows[1], progress: [...rows[1].progress, extra] },
  ];
  const { cols } = network(students);
  assert.doesNotMatch(render("graph", students, cols[2][0].id), /record:X/);
  assert.match(render("graph", students, cols[1][1].id), /record:X/);
  assert.doesNotMatch(render("graph", students, "", "A"), /growth-person:B/);
});
test("月份按上海时间显示，未关联的论文不生成项目或合作关系", () => {
  const paper = row("A", { kind: "paper" });
  assert.match(render("cohort", [paper]), /2026-12/);
  assert.match(render("graph", [paper]), /暂无已归档科研项目/);
  assert.match(
    render("cohort", [{ ...paper, progress: [] }]),
    /暂无已归档科研成果/,
  );
  assert.match(render("cohort", [paper], "", "不存在"), /未找到/);
});

test("共享项目按申报人区分同名材料，学生和方向只展示本人范围", () => {
  const { cols } = network(rows);
  for (const n of [cols[1][0], cols[0][0]]) {
    const html = render("graph", rows, n.id);
    assert.match(html, /record:A/);
    assert.doesNotMatch(html, /record:B|growth-person:B/);
    assert.equal(html.match(/col3 lit/g).length, 2);
    assert.equal(html.match(/rs-edge partner/g).length, 3);
    assert.equal(html.match(/rs-edge direct/g).length, 4);
  }
  const all = render("graph", rows);
  assert.doesNotMatch(all, /rs-edge partner|rs-edge direct|col3 lit/);
});
test("材料回溯只选中该申报及实际申报人，项目保留双方", () => {
  const { cols } = network(rows);
  const html = render("graph", rows, cols[3][3].id);
  assert.match(html, /实际申报人/);
  assert.match(html, /growth-person:B/);
  assert.match(html, /record:B/);
  assert.doesNotMatch(html, /record:A|growth-person:A/);
  assert.equal(html.match(/col3 lit/g).length, 1);
  assert.equal(html.match(/rs-edge partner/g).length, 3);
  const shared = render("graph", rows, cols[2][0].id);
  assert.equal(shared.match(/col3 lit/g).length, 4);
  assert.equal(shared.match(/rs-person/g).length, 2);
  assert.doesNotMatch(shared, /rs-edge partner/);
});
test("同一人多次申报同一项目，材料只回溯到对应申报", () => {
  const a = row("A");
  a.progress.push({ ...a.progress[0], submission_id: "second" });
  const items = [a, rows[1]];
  const { cols } = network(items);
  const detail = render("graph", items, cols[3][2].id);
  assert.match(detail, /record:second/);
  assert.doesNotMatch(detail, /record:A|record:B/);
  assert.equal(
    render("graph", items, cols[1][0].id).match(/col3 lit/g).length,
    4,
  );
});
