import { kinds, outcomeRing } from "./research-ui.js";
import { achievementStatusSummary } from "./achievements-ui.js";
import { submissionLabel } from "./achievements-labels.js";

const calendar = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai",
});
const day = (value) => (value ? calendar.format(new Date(value)) : "");
const days = (iso) => Date.parse(iso) / 86400000;
const label = { done: "已完成", late: "已逾期", planned: "计划中" };
export function timeline(goals, today = calendar.format(new Date())) {
  const rows = goals
    .map((g) => {
      const from = day(g.created_at),
        to = g.due_date || "";
      const status =
        g.status === "done" ? "done" : to && to < today ? "late" : "planned";
      return { ...g, from, to, state: status };
    })
    .sort((a, b) => (a.to || "9999").localeCompare(b.to || "9999"));
  const dates = rows
    .flatMap((r) => [r.from, r.to])
    .filter(Boolean)
    .sort();
  const first = dates[0] || today,
    last = dates.at(-1) || today;
  const start = days(first.slice(0, 7) + "-01");
  const endDate = new Date(last.slice(0, 7) + "-01");
  endDate.setUTCMonth(endDate.getUTCMonth() + 1);
  const end = endDate.getTime() / 86400000;
  const pos = (d) => (100 * (days(d) - start)) / (end - start);
  const months = [];
  const span =
    (endDate.getUTCFullYear() - Number(first.slice(0, 4))) * 12 +
    endDate.getUTCMonth() +
    1 -
    Number(first.slice(5, 7));
  for (let i = 0; i < span; i += Math.ceil(span / 6)) {
    const d = new Date(start * 86400000);
    d.setUTCMonth(d.getUTCMonth() + i);
    const iso = d.toISOString().slice(0, 10);
    months.push({
      left: pos(iso),
      title: span > 12 ? iso.slice(0, 7) : d.getUTCMonth() + 1 + "月",
    });
  }
  return {
    rows,
    months,
    pos,
    today,
    hasToday: pos(today) >= 0 && pos(today) < 100,
  };
}

function schedule(t, selected, e) {
  const { rows, months, today, pos, hasToday } = t;
  if (!rows.length)
    return '<div class="rs-empty">暂无研究节点。添加研究目标或里程碑后，可在这里查看进度。</div>';
  const axis = months
    .map((m) => `<span style="left:${m.left}%">${m.title}</span>`)
    .join("");
  const markers =
    months.map((m) => `<i style="left:${m.left}%"></i>`).join("") +
    (hasToday ? `<i class="pa-today" style="left:${pos(today)}%"></i>` : "");
  const bars = rows
    .map((r) => {
      const to = r.to ? pos(r.to) : null;
      const from = r.from ? pos(r.from) : null;
      const range = to !== null && from !== null && from < to;
      const title = `${r.title} · ${r.from || "未知日期"} 登记 · ${r.to || "未设截止日"}${r.to ? " 截止" : ""}`;
      return `<button class="pa-row ${r.state}" aria-pressed="${selected.id === r.id}" data-action="growth-node:${e(r.id)}" title="${e(title)}"><b>${e(r.title)}</b><small>${r.to ? r.to.slice(5).replace("-", "/") : "未设置"}</small><span class="pa-track">${markers}${range ? `<em style="left:${from}%;width:${to - from}%"></em>` : ""}${to !== null ? `<u style="left:${to}%"></u>` : ""}</span><strong>${label[r.state]}</strong></button>`;
    })
    .join("");
  return `<div class="pa-scroll"><div class="pa-axis pa-row"><span>研究节点</span><span>截止日</span><div>${axis}</div><span>状态</span></div>${bars}</div>
 <div class="pa-summary">${Object.entries(label)
   .map(
     ([k, v]) =>
       `<b class="${k}">${rows.filter((r) => r.state === k).length} 项${v}</b>`,
   )
   .join("")}
 <small>条形表示登记至截止，圆点为截止日${hasToday ? "，红线为今天" : ""}</small></div>`;
}

function outcome(c) {
  const { data: g, esc: e } = c;
  const items = [...(g.progress || [])].sort(
    (a, b) => Date.parse(b.archived_at) - Date.parse(a.archived_at),
  );
  if (!items.length)
    return '<div class="rs-empty">暂无已归档科研成果。<br>培养报告和考核材料另行统计。</div>';
  const recent = items[0],
    source = g.sources.find((s) => s.submission_id === recent.submission_id);
  const status = source
    ? achievementStatusSummary(recent.kind, source.form)
    : "";
  return `${outcomeRing(items)}<div class="pa-recent"><small>最近归档 · ${day(recent.archived_at)} · ${kinds[recent.kind][0]} ${status && status !== "—" ? " · " + e(status) : ""}</small><button class="rs-record" data-action="record:${e(recent.submission_id)}">${e(recent.title)} ↗</button></div>`;
}

function detail(c, node, t) {
  const { esc: e, me, role, data: g, btn } = c;
  const student = role === "student";
  const warn =
    node &&
    g.warnings.find(
      (w) => w.source_type === "growth" && w.source_id === node.id && w.active,
    );
  const canEdit =
    node && (me.id === node.created_by || me.id === node.student_id);
  const notes = node ? g.entries.filter((x) => x.plan_id === node.id) : [];
  const source = (x) => {
    if (!x?.source) return "";
    const ref = x.source;
    const archive = g.sources.find((a) => a.version_id === ref.version_id);
    const f = archive?.form;
    const contribution =
      f?.contribution ||
      f?.development_work ||
      f?.my_role ||
      f?.role_description;
    return `<div class="pa-source">${contribution ? `<p>个人贡献 · ${e(contribution)}</p>` : ""}<small>${ref.current ? "材料依据" : "历史依据"} · ${e(submissionLabel(ref.number))}</small><p>${e(ref.quote)}</p><button class="rs-record" data-action="record:${e(ref.submission_id)}">${e(archive?.title || "查看关联申报")} ↗</button></div>`;
  };
  const late = node?.state === "late";
  const due = late
    ? `逾期 ${days(t.today) - days(node.to)} 天`
    : label[node?.state];
  const note = (x) =>
    `<div class="pa-note"><small>${x.kind === "feedback" ? "导师反馈" : "研究反思"} · ${e(x.author)} · ${day(x.created_at)}</small><b>${e(x.title)}</b><p>${e(x.body)}</p>${source(x)}</div>`;
  const action = btn(
    student ? "写研究反思" : "记录阶段反馈",
    "growth-new:" +
      (student ? "reflection" : "feedback") +
      (node ? ":" + node.id : ""),
    false,
    "plus",
  );
  return `<section class="card"><div class="rs-top"><h3>阶段进展与个人贡献</h3>${canEdit ? `<div class="pa-controls"><button class="linkbtn" data-action="growth-edit:${e(node.id)}">调整计划</button><button class="linkbtn" data-action="growth-complete:${e(node.id)}:${node.state === "done" ? "planned" : "done"}">${node.state === "done" ? "重新计划" : "记录完成"}</button></div>` : ""}</div>
 ${node ? `<h4>${e(node.title)}</h4><small>${node.kind === "goal" ? "阶段目标" : "里程碑"} · ${e(node.period)} · ${node.from} 登记 · ${node.to ? node.to + " 截止" : "未设截止日"}</small><p>${e(node.body)}</p>${source(node) || "<small>该节点尚未关联材料，可在反馈或反思中补充依据。</small>"}` : "<p>添加研究节点后可查看具体内容和关联依据。</p>"}</section>
 <section class="card"><div class="rs-top"><h3>导师跟进</h3>${action}</div>
 ${node ? `<div class="pa-status ${node.state}">${due}${warn ? `<button class="linkbtn" data-action="warning:${e(warn.id)}">查看跟进记录 ↗</button>` : ""}</div>${warn?.note ? `<p>${e(warn.note)}</p>` : ""}${notes.map(note).join("") || "<p>暂无直接关联此节点的反馈或反思。</p>"}` : ""}
 <button class="linkbtn" data-action="growth-history">全部成长记录 →</button></section>`;
}
export function personal(c, s, goals, goal) {
  const { esc: e, btn, focus } = c,
    t = timeline(goals);
  const node =
    t.rows.find((r) => r.id === focus) ||
    t.rows.find((r) => r.state === "late") ||
    t.rows.find((r) => r.state === "planned") ||
    t.rows.at(-1);
  return `<div class="rs pa">
 <section class="card pa-id"><span class="pa-avatar">${e(s.name.slice(0, 1))}</span><div><h2>${e(s.name)} <small>${e([s.year, s.degree].filter(Boolean).join(" · "))}</small></h2><p>${e([s.number, s.major, s.direction].filter(Boolean).join(" · "))}</p><div>${goal ? (goal.status === "done" ? "已完成目标" : "研究目标") : "研究目标"}　<b>${e(goal?.title || "待记录")}</b></div></div><div class="pa-stage"><small>当前培养阶段</small><strong>${e(s.stage || "待补录")}</strong><small>导师 · ${e(s.teacher || "待分配")}</small></div></section>
 <div class="pa-grid"><section class="card"><div class="rs-top"><h3>研究进度</h3><div class="pa-controls">${btn("记录目标", "growth-new:goal", false, "plus")}${btn("添加里程碑", "growth-new:milestone", false, "plus")}</div></div>${schedule(t, node, e)}</section>
 <section class="card"><div class="rs-top"><h3>个人成果构成</h3><small>${e(c.period || "全部学年")}</small></div>${outcome(c)}</section></div>
 <div class="pa-grid" aria-live="polite">${detail(c, node, t)}</div></div>`;
}
