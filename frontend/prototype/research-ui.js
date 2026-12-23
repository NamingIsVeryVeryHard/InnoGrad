export const kinds = {
  paper: ["论文", "#ac2847"],
  research_project: ["科研项目", "#4979bb"],
  exchange: ["学术交流", "#218979"],
  competition: ["竞赛获奖", "#cb822b"],
  software_copyright: ["软著", "#8771b4"],
  patent: ["专利", "#428aa5"],
};
const artifacts = {
  experiment_report: "实验报告",
  dataset: "数据集",
  code: "代码",
  prototype: "原型",
};
const key = (k) =>
  `<span class="rs-key"><i style="background:${kinds[k][1]}"></i>${kinds[k][0]}</span>`;
const dateFormat = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai",
});
const empty = (text) => `<div class="rs-empty">${text}</div>`;
const person = (s, e) =>
  `<button class="rs-person" data-action="growth-person:${e(s.student_id)}">${e(s.name)} ↗</button>`;
const record = (p, e) =>
  `<button class="rs-record" data-action="record:${e(p.submission_id)}">${e(p.title)} ↗</button>`;

export function renderResearch(c) {
  const { overview, esc: e, query = "", period, tab, state } = c;
  if (!overview) return empty("正在读取培养范围…");
  const profiles = new Map(state.students.map((s) => [s.id, s]));
  const all = overview.items.map((s) => {
    const profile = profiles.get(s.student_id);
    const progress = (s.progress || [])
      .map((p) => ({ ...p, date: dateFormat.format(new Date(p.archived_at)) }))
      .sort((a, b) => Date.parse(b.archived_at) - Date.parse(a.archived_at));
    return {
      ...s,
      progress,
      direction: profile?.direction?.trim() || "待补录",
      degree: profile?.degree,
    };
  });
  const rows = all.filter((s) =>
    [s.name, s.direction, ...s.progress.map((p) => p.title)].some((t) =>
      t.includes(query),
    ),
  );
  const periods = [
    ...new Set(
      all.flatMap((s) => s.periods || []).concat(period ? [period] : []),
    ),
  ]
    .sort()
    .reverse();
  const tools = `<div class="rs-tools"><h2>${tab === "graph" ? "研究方向知识图谱" : "学生科研进展"} <small>${rows.length} / ${all.length} 人</small></h2><select id="growth-period" aria-label="培养范围学年"><option value="">全部学年</option>${periods.map((p) => `<option ${p === period ? "selected" : ""}>${e(p)}</option>`).join("")}</select><input id="list-query" aria-label="检索学生、方向或成果" placeholder="学生、方向或成果" value="${e(query)}">${c.btn("查询", "search-list", false, "search")}</div>`;
  return `<div class="rs">${tools}${!rows.length ? empty("未找到匹配的学生，请调整查询条件。") : !all.every((s) => Array.isArray(s.progress)) ? empty("当前服务尚未提供归档明细，请更新后端服务。") : tab === "graph" ? graph(rows, c) : cohort(rows, c)}</div>`;
}

export function outcomeRing(
  entries,
  cats = Object.keys(kinds).filter((k) => entries.some((p) => p.kind === k)),
) {
  let offset = 0;
  const dist = cats.map((k) => {
    const n = entries.filter((p) => p.kind === k).length;
    const start = offset;
    offset += n;
    return {
      k,
      n,
      stop: `${kinds[k][1]} ${(start / entries.length) * 100}% ${(offset / entries.length) * 100}%`,
    };
  });
  return `<div class="rs-mix"><div class="rs-ring" style="background:conic-gradient(${dist.map((d) => d.stop).join(",")})"><b>${entries.length}<small>归档成果</small></b></div><div>${dist.map((d) => `<div>${key(d.k)} <b>${d.n} 项</b></div>`).join("")}</div></div>`;
}
function cohort(rows, { esc: e }) {
  const entries = rows.flatMap((s) => s.progress);
  const months = [...new Set(entries.map((p) => p.date.slice(0, 7)))]
    .sort()
    .slice(-6);
  const cats = Object.keys(kinds).filter((k) =>
    entries.some((p) => p.kind === k),
  );
  const legend = cats.map(key).join("");
  const recent = Date.now() - 30 * 86400000;
  const stats = [
    ["培养学生", rows.length, "人"],
    ["已归档成果", entries.length, "项"],
    [
      "近 30 天有归档",
      rows.filter((s) =>
        s.progress.some(
          (p) =>
            Date.parse(p.archived_at) >= recent &&
            Date.parse(p.archived_at) <= Date.now(),
        ),
      ).length,
      "人",
    ],
    ["当前待跟进", rows.filter((s) => s.warnings).length, "人"],
  ];
  const counts = months.map((m) => entries.filter((p) => p.date.startsWith(m)));
  const peak = Math.max(1, ...counts.map((a) => a.length));
  const bars = counts
    .map(
      (a, i) =>
        `<div class="rs-month"><b>${a.length}</b>${cats
          .map((k) => {
            const n = a.filter((p) => p.kind === k).length;
            return n
              ? `<span title="${months[i]} · ${kinds[k][0]} ${n} 项" style="height:${(125 * n) / peak}px;background:${kinds[k][1]}"></span>`
              : "";
          })
          .join("")}<small>${months[i]}</small></div>`,
    )
    .join("");
  const charts = entries.length
    ? `<div class="rs-charts"><section class="card"><h3>月度归档分布</h3><div class="rs-legend">${legend}</div><div class="rs-bars">${bars}</div></section><section class="card"><h3>成果构成</h3>${outcomeRing(entries, cats)}</section></div>`
    : empty("当前范围暂无已归档科研成果。年度报告、考核材料不计入成果。");
  return `<div class="rs-stats card">${stats.map(([label, n, unit]) => `<div><small>${label}</small><strong>${n}</strong> ${unit}</div>`).join("")}</div>${charts}
 <section class="card"><h3>学生研究进展</h3><div class="rs-scroll"><table><thead><tr><th>学生 / 方向</th>${months.map((m) => `<th>${m}</th>`).join("")}<th>最近归档</th><th>当前待跟进</th></tr></thead><tbody>${rows
   .map((s) => {
     const latest = s.progress[0];
     return `<tr><td>${person(s, e)}<small>${e(s.degree)} · ${e(s.direction)}</small></td>${months
       .map((m) => {
         const items = s.progress.filter((p) => p.date.startsWith(m));
         return `<td><div class="rs-points">${cats
           .map((k) => {
             const group = items.filter((p) => p.kind === k);
             return group.length
               ? `<span title="${e(group.map((p) => p.title).join("、"))}" aria-label="${kinds[k][0]} ${group.length} 项" style="background:${kinds[k][1]}">${group.length}</span>`
               : "";
           })
           .join("")}</div></td>`;
       })
       .join(
         "",
       )}<td>${latest ? record(latest, e) + `<small>${latest.date} · ${kinds[latest.kind][0]}</small>` : "暂无归档"}</td><td>${s.warnings ? `<button class="rs-warn" data-action="growth-person:${e(s.student_id)}">${e(s.followups[0].title)}${s.warnings > 1 ? ` 等 ${s.warnings} 项` : ""}</button>` : "暂无"}</td></tr>`;
   })
   .join(
     "",
   )}</tbody></table></div><p>按学生和成果标识去重，展示最近 6 个有归档的月份。圆点内为各类归档数，空白表示暂无记录。待跟进含跨学年未结事项。</p>
 <details><summary>六维材料依据 · 查看覆盖情况</summary><div class="rs-scroll"><table><thead><tr><th>学生</th>${rows[0].dimensions.map((d) => `<th>${e(d.label)}</th>`).join("")}</tr></thead><tbody>${rows.map((s) => `<tr><td>${person(s, e)}</td>${s.dimensions.map((d) => `<td>${d.count ? d.count + " 条" : "—"}</td>`).join("")}</tr>`).join("")}</tbody></table></div><p>同一材料可支持多个维度。“—”表示暂无关联依据，不计为零分。</p></details></section>`;
}

export function network(rows) {
  const cols = [[], [], [], []],
    nodes = [],
    edges = [],
    submissions = [];
  const byKey = new Map();
  function add(col, id, label, sub, source) {
    const key = JSON.stringify([col, id]);
    if (!byKey.has(key)) {
      const node = { col, id: encodeURIComponent(key), label, sub, source };
      cols[col].push(node);
      nodes.push(node);
      byKey.set(key, node);
    }
    return byKey.get(key);
  }
  function link(a, b) {
    if (!edges.some(([x, y]) => x === a && y === b)) edges.push([a, b]);
  }
  for (const s of rows) {
    const student = add(1, s.student_id, s.name, s.degree, s);
    const direction = ["待补录", "未标注", ""].includes(s.direction)
      ? null
      : add(0, s.direction, s.direction, "研究方向");
    if (direction) link(direction, student);
    for (const p of s.progress.filter((p) => p.kind === "research_project")) {
      const id =
        p.project_number?.trim() && p.approving_institution?.trim()
          ? [p.approving_institution, p.project_number]
          : p.submission_id;
      const project = add(2, id, p.title, p.project_number || "独立申报");
      link(student, project);
      const outputs = [...(p.artifacts || [])];
      if (p.stage_deliverables)
        outputs.unshift({ name: p.stage_deliverables, type: "stage" });
      const materials = outputs.map((a, i) => {
        const node = add(
          3,
          [p.submission_id, i],
          a.name,
          artifacts[a.type] || "阶段成果",
          { student },
        );
        link(project, node);
        return node;
      });
      submissions.push({ direction, student, project, materials, record: p });
    }
  }
  return { cols, nodes, edges, submissions };
}

// Keep the original submission as the ownership boundary across merged projects.
function selection(submissions, selected) {
  const active = new Set(),
    sources = new Map();
  if (selected) {
    for (const {
      direction,
      student,
      project,
      materials,
      record,
    } of submissions) {
      if (
        selected !== direction &&
        selected !== student &&
        selected !== project &&
        !materials.includes(selected)
      )
        continue;
      if (direction) active.add(direction);
      active.add(student);
      active.add(project);
      if (selected.col === 3) active.add(selected);
      else for (const node of materials) active.add(node);
      sources.set(record, student.source);
    }
  }
  return { active, sources };
}
function edgeStyle(a, b, active) {
  if (active.has(a) && active.has(b)) return "direct";
  if (a.col === 1 && active.has(b)) return "partner";
  if (a.col === 2 && active.has(a) && !active.has(b.source.student))
    return "partner";
  return "neutral";
}
function graph(rows, { esc: e, focus }) {
  const linked = rows.filter((s) =>
    s.progress.some((p) => p.kind === "research_project"),
  );
  const rest = rows.filter(
    (s) => !s.progress.some((p) => p.kind === "research_project"),
  );
  const unlinked = rest.length
    ? `<details class="card" ${linked.length ? "" : "open"}><summary>未关联归档项目的学生 · ${rest.length} 人</summary><div class="rs-legend">${rest.map((s) => person(s, e)).join("")}</div></details>`
    : "";
  if (!linked.length)
    return (
      empty("当前范围暂无已归档科研项目，可在培养范围总览查看独立成果。") +
      unlinked
    );
  linked.sort((a, b) => a.direction.localeCompare(b.direction, "zh-CN"));
  const { cols, nodes, edges, submissions } = network(linked);
  const selected = nodes.find((n) => n.id === focus);
  const { active, sources } = selection(submissions, selected);
  const height = Math.max(...cols.map((col) => col.length), 3) * 84;
  const labels = ["研究方向", "学生", "科研项目", "阶段成果与材料"];
  const headings = labels
    .map((v, i) => `<b>${v} · ${cols[i].length}</b>`)
    .join("");
  const boxes = cols
    .map(
      (col, i) =>
        col
          .map((n, j) => {
            n.y = ((j + 0.5) * height) / col.length;
            return `<button data-action="growth-focus:${e(n.id)}" aria-pressed="${n === selected}" title="${e(n.label)}" class="rs-node col${i} ${active.has(n) ? "lit" : ""}" style="left:${25 * i + 2}%;top:${n.y - 32}px"><small>${e(n.sub)}</small><b>${e(n.label)}</b></button>`;
          })
          .join("") ||
        `<div class="rs-none" style="left:${25 * i + 2}%">暂无${labels[i]}</div>`,
    )
    .join("");
  const paths = { neutral: [], partner: [], direct: [] };
  for (const [a, b] of edges) {
    const x = 250 * a.col + 230;
    const style = edgeStyle(a, b, active);
    paths[style].push(
      `<path class="rs-edge ${style}" d="M${x} ${a.y}C${x + 20} ${a.y} ${x + 20} ${b.y} ${x + 40} ${b.y}"/>`,
    );
  }
  const lines = [...paths.neutral, ...paths.partner, ...paths.direct].join("");
  const legend = selected
    ? `<div class="rs-relations"><span>选中路径</span>${paths.partner.length ? '<span class="partner">合作伙伴及其材料</span>' : ""}</div>`
    : "";
  const members = cols[1].filter((n) => active.has(n));
  const collaboration =
    selected?.col === 2 && members.length > 1
      ? new Set(
          members
            .map((n) => n.source.direction)
            .filter((d) => d && d !== "待补录" && d !== "未标注"),
        ).size > 1
        ? "跨方向合作 · "
        : "共同项目 · "
      : "";
  const info = selected
    ? `<b>${collaboration}${e(selected.label)}</b><div>${selected.col === 3 ? "实际申报人 · " : selected.col === 2 ? "参与学生 · " : ""}${members.map((n) => person(n.source, e)).join("　")}</div>${[...sources].map(([p, s]) => `<p>${record(p, e)} · ${e(s.name)} 申报</p>`).join("")}`
    : "点击学生查看本人申报，点击项目查看全部参与者，点击材料追溯实际申报人。";
  return `<section class="card"><div class="rs-top"><h3>${cols[1].length} 位学生 · ${cols[2].length} 个项目</h3><button class="btn" data-action="growth-focus:">查看全部关系</button></div><p>仅按批准机构与项目编号共同识别共享项目。缺少标识的申报独立展示，项目参与不代表成果署名。</p>${legend}<div class="rs-scroll"><div class="rs-board"><div class="rs-head">${headings}</div><div class="rs-net" style="height:${height}px"><svg aria-hidden="true" width="100%" height="100%" viewBox="0 0 1000 ${height}" preserveAspectRatio="none">${lines}</svg>${boxes}</div></div></div><div class="rs-detail" aria-live="polite">${info}</div></section>${unlinked}`;
}
