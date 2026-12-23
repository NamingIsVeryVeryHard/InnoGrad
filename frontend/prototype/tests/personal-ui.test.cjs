const { test } = require("node:test");
const assert = require("node:assert/strict");
const { timeline, personal } = require("../personal-ui.js");
const student = { name: "测试学生", id: "s", stage: "开题" };
const goal = {
  id: "p",
  kind: "milestone",
  student_id: "s",
  title: "验证",
  body: "实验",
  status: "planned",
  period: "2026",
  created_at: "2026-10-31T18:00:00Z",
  due_date: "2026-12-18",
};
test("进度按上海日期计算，截止当天未逾期，无日期不补截止日", () => {
  const t = timeline(
    [
      goal,
      { ...goal, id: "done", status: "done" },
      { ...goal, id: "open", due_date: null },
    ],
    "2026-12-19",
  );
  assert.equal(t.rows[0].from, "2026-11-01");
  assert.deepEqual(
    t.rows.map((r) => r.state),
    ["late", "done", "planned"],
  );
  assert.equal(t.rows[2].to, "");
  assert.equal(timeline([goal], goal.due_date).rows[0].state, "planned");
  assert.equal(timeline([goal], "2027-01-01").hasToday, false);
  assert.equal(timeline([]).rows.length, 0);
});
function render(role, focus) {
  const entries = [
    goal,
    { ...goal, id: "b", title: "另一节点" },
    { kind: "feedback", plan_id: "p", title: "<测试反馈>", body: "具体指导" },
    { kind: "reflection", title: "未关联反思" },
  ];
  return personal(
    {
      role,
      focus,
      me: { id: role === "student" ? "s" : "t" },
      esc: (v) => String(v ?? "").replaceAll("<", "&lt;"),
      btn: (_, a) => a,
      data: { entries, progress: [], sources: [], warnings: [] },
    },
    student,
    entries.slice(0, 2),
  );
}
test("仅显示当前节点的反馈，按身份展示计划操作", () => {
  const html = render("teacher", "p");
  assert.match(html, /具体指导/);
  assert.match(html, /growth-new:feedback:p/);
  assert.doesNotMatch(html, /未关联反思|<测试反馈>|growth-edit:p/);
  assert.doesNotMatch(render("teacher", "b"), /具体指导/);
  const own = render("student", "b");
  assert.match(own, /growth-edit:b/);
  assert.match(own, /growth-new:reflection:b/);
});
