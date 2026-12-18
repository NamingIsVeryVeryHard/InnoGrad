import { jobLabels, reviewName, reviewConclusions, reviewText } from "../teacher-chat/field-labels.js";
// Task-based assessments share authentication, uploads, frozen versions and review routing.
export const ASSESSMENT_LABELS = {
  scholarship: "奖学金评审",
  midterm: "中期考核",
};
export const isAssessment = (kind) => Object.hasOwn(ASSESSMENT_LABELS, kind);
const statusNames = {
  not_submitted: "尚未提交",
  draft: "草稿",
  pending_review: "待教师评审",
  returned: "退回修改",
  approved: "已核定，待归档",
  archived: "已归档",
};
const conclusions = {
  scored: "评分已核定",
  passed: "合格",
  failed: "不合格",
  returned: "退回修改",
};
const sources = {
  rules: "本地规则预评分（未调用大模型）",
  pending: "等待模型或教师评分",
  model_facts_rules: "模型提取事实＋年度报告量表计算",
  model_assisted_rules: "规则客观分＋模型辅助主观分",
  teacher: "教师核定分",
};
const e = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const button = (label, action) =>
  `<button type="button" class="btn" data-action="${action}">${label}</button>`;
const input = (label, name, value = "", type = "text", attrs = "") =>
  `<label>${label}<input name="${name}" type="${type}" value="${e(value)}" ${attrs}></label>`;
const area = (label, name, value = "", required = false) =>
  `<label class="full">${label}<textarea name="${name}" ${required ? "required" : ""} rows="4">${e(value)}</textarea></label>`;
const select = (label, name, options, value) =>
  `<label>${label}<select name="${name}">${Object.entries(options)
    .map(
      ([key, text]) =>
        `<option value="${e(key)}" ${key === value ? "selected" : ""}>${e(text)}</option>`,
    )
    .join("")}</select></label>`;
const table = (headers, rows) =>
  `<div class="table-wrap"><table><thead><tr>${headers.map((h) => `<th>${e(h)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
const row = (cells) => `<tr>${cells.map((v) => `<td>${v}</td>`).join("")}</tr>`;
const warning = (text) => `<div class="callout amber">${e(text)}</div>`;

const PAGE_META = {
  scholarship: {
    title: "奖学金评审",
    subtitle:
      "学生按任务提交论文、专利、竞赛及科研/服务材料，教师核定 40/40/20 分项成绩并生成任务内排名。",
    notice:
      "奖学金排名仅统计同一任务中经教师核定的成绩。同分并列，排名不直接决定获奖结果。",
    buttonLabel: "发布奖学金任务",
    empty:
      "暂无奖学金评审任务。请管理教师点击“发布奖学金任务”或在“培养任务”中选择奖学金规则。",
  },
  midterm: {
    title: "中期考核",
    subtitle:
      "沿用年度报告的八项指标（信息完整度 40 分，目标达成度 60 分），提供四套权重模板，合格线为 60 分。",
    notice:
      "教师核定的中期考核总分达到 60 分即为合格。中期考核成绩不计入奖学金排名。",
    buttonLabel: "发布中期考核任务",
    empty:
      "暂无中期考核任务。请管理教师点击“发布中期考核任务”或在“培养任务”中选择中期考核规则。",
  },
};

export function assessmentPage(c, kind) {
  const meta = PAGE_META[kind];
  const tasks = c.state.tasks.filter((t) =>
    meta ? t.requirements.kind === kind : isAssessment(t.requirements.kind),
  );
  const title = meta ? meta.title : "奖学金与中期考核";
  const subtitle = meta
    ? meta.subtitle
    : "学生按任务提交材料，教师查看依据、核定分项成绩。中期考核沿用年度报告的八项指标。";
  const notice = meta
    ? meta.notice
    : "奖学金排名只包含同一任务内教师已核定的成绩，不自动决定获奖。中期考核不与奖学金混合排名。";
  const actionName = meta ? `new-task:${kind}` : "new-task";
  const buttonLabel = meta ? meta.buttonLabel : "发布评审任务";
  const emptyText = meta
    ? meta.empty
    : "暂无评审任务。请管理教师在“发布培养任务”中选择奖学金或中期考核规则，并分配学生与复核教师。";
  return `<div class="page-heading"><h1>${e(title)}</h1><p>${e(subtitle)}</p>${c.role === "manager" ? button(buttonLabel, actionName) : ""}</div>
  ${warning(notice)}
  ${
    tasks.length
      ? table(
          ["任务", "类型 / 规则", "截止日期", "操作"],
          tasks.map((t) =>
            row([
              e(t.title),
              `${e(ASSESSMENT_LABELS[t.requirements.kind])}`,
              e(t.deadline.slice(0, 10)),
              `${c.role === "student" ? button("填写 / 查看材料", "start-task:" + t.id) : ""}${button(c.role === "student" ? "我的结果" : "评审名单 / 排名", "assessment-results:" + t.id)}`,
            ]),
          ),
        )
      : `<section class="panel"><p>${e(emptyText)}</p></section>`
  }`;
}

export async function showAssessmentResults(taskId, c) {
  const data = await c.api("/assessment-tasks/" + taskId + "/results");
  const isScholarship = data.kind === "scholarship";
  const headers = isScholarship
    ? ["排名", "学号 / 姓名", "状态", "结论", "总分", "操作"]
    : ["学号 / 姓名", "状态", "结论", "总分", "操作"];
  c.modal(
    data.title,
    `<p>${e(data.scope_note)}</p>${table(
      headers,
      data.rows.map((r) => {
        const baseCells = [
          `${e(r.number)}<br>${e(r.name)}`,
          e(statusNames[r.status] || "待确认"),
          e(conclusions[r.conclusion] || "未核定"),
          e(r.total ?? "—"),
          r.submission_id
            ? button(
                c.role === "student" ? "查看" : "查看 / 评分",
                "record:" + r.submission_id,
              )
            : "等待学生提交",
        ];
        return row(isScholarship ? [e(r.rank ?? "—"), ...baseCells] : baseCells);
      }),
    )}<p><a class="btn" href="/api/v1/assessment-tasks/${encodeURIComponent(taskId)}/export">导出本任务分项成绩（Excel可打开的CSV）</a></p>`,
  );
}

const grades = Object.fromEntries(
  [
    "Nature/Science/Cell",
    "Nature子刊",
    "CCF-A",
    "SCI/SSCI一区",
    "CCF-B",
    "SCI/SSCI二区",
    "CCF-C",
    "SCI/SSCI三区",
    "其他SCI/EI/核心",
    "其他正式论文",
  ].map((x) => [x, x]),
);
const paperStatuses = { unknown: "未明确（待核定）", published: "已发表", accepted: "已录用", submitted: "在投", revision: "返修", preprint: "仅预印本" };
const competitionLevels = { unknown: "未说明", national: "国家 / 国际", provincial: "省市级", school: "校级", institute: "院级" };
const competitionAwards = { unknown: "未说明", first: "特等 / 一等 / 金奖", second: "二等 / 银奖", third: "三等 / 铜奖", other: "其他奖项" };
const competitionRoles = { unknown: "未说明", individual: "个人赛", leader: "第一负责人 / 队长", core: "核心成员", member: "团队普通成员" };
const paperRoles = {
  first: "独立第一作者",
  advisor_first: "导师第一、学生第二",
  cofirst: "共同第一作者",
  corresponding: "独立通讯",
  co_corresponding: "共同通讯",
  second: "第二作者",
  third: "第三作者",
  other: "其他作者",
};
function paperFields(p = {}) {
  return `<fieldset data-paper class="assessment-item"><legend>论文成果（申报信息）</legend><div class="form-grid">
    ${input("论文标题", "title", p.title, "text", "required maxlength=500")}${input("会议 / 期刊", "venue", p.venue)}
    ${select("级别", "grade", grades, p.grade || "其他正式论文")}
    ${select("发表状态", "status", paperStatuses, p.status || "unknown")}
    ${select("论文类型", "paper_type", { long: "长文", short: "短文", findings: "Findings（降档）" }, p.paper_type || "long")}
    ${select("本人署名", "role", paperRoles, p.role || "other")}${input("共同一作总人数（共一时使用）", "cofirst_count", p.cofirst_count || 2, "number", "min=2 max=30 step=1")}
    ${input("第一作者完整单位", "first_author_affiliation", p.first_author_affiliation)}
    ${select("第一作者是否标注华师大（本人申报，非官网核验）", "affiliation", { unknown: "尚未明确", ecnu: "标注华师大", other: "明确未标注华师大" }, p.affiliation || "unknown")}
    ${input("官网来源链接（如有）", "source_url", p.source_url, "url")}
    </div><button type="button" class="btn" data-remove-item>移除此论文</button></fieldset>`;
}
function competitionFields(p = {}) {
  return `<fieldset data-competition class="assessment-item"><legend>竞赛成果</legend><div class="form-grid">
    ${input("赛事 / 年份 / 作品名称", "name", p.name, "text", "required")}
    ${select("赛事层次", "level", competitionLevels, p.level || "unknown")}
    ${select("获奖等级", "award", competitionAwards, p.award || "unknown")}
    ${select("本人角色", "role", competitionRoles, p.role || "unknown")}
    ${input("团队总人数（不清楚可留空）", "team_size", p.team_size ?? "", "number", "min=1 max=1000 step=1")}
    </div><button type="button" class="btn" data-remove-item>移除此竞赛</button></fieldset>`;
}
function readGroup(el) {
  return Object.fromEntries(
    [...el.querySelectorAll("[name]")].map((x) => [
      x.name,
      x.type === "number"
        ? x.value === ""
          ? null
          : Number(x.value)
        : x.value.trim(),
    ]),
  );
}

export async function editAssessment(raw, c) {
  if (raw.student_id !== c.me.id || !["draft", "returned"].includes(raw.status))
    throw Error("当前版本不可编辑");
  const scholarship = raw.kind === "scholarship",
    f = raw.draft.form || {};
  let lock = raw.lock_version,
    busy = false;
  let files = (raw.files || []).filter((x) =>
    raw.draft.file_ids.includes(x.id),
  );
  const refs = c.state.records.filter(
    (r) =>
      !["annual", "midterm", "scholarship"].includes(r.kind) &&
      r.raw.current_version_id,
  );
  c.modal(
    "填写" + ASSESSMENT_LABELS[raw.kind],
    `<form id="assessment-edit"><div class="form-grid" id="assessment-base">
    ${input("材料标题", "title", f.title || ASSESSMENT_LABELS[raw.kind], "text", "required maxlength=200")}
    ${scholarship ? "" : input("年级 / 培养阶段", "grade_stage", f.grade_stage)}
    ${area(scholarship ? "申报概述" : "年度 / 中期研究进展（可将报告要点填在这里）", "summary", f.summary, true)}
    ${
      scholarship
        ? `${area("科研应用价值与影响力（单独计分）", "research_application", f.research_application)}${area("学生工作与社会服务（单独计分）", "student_service", f.student_service)}
      ${input("初审通过或授权专利数", "patent_preliminary", f.patent_preliminary || 0, "number", "min=0 max=1000 step=1")}
      ${input("仅申请专利数（不含初审通过）", "patent_application_only", f.patent_application_only || 0, "number", "min=0 max=1000 step=1")}
      ${input("软件著作权数", "software_count", f.software_count || 0, "number", "min=0 max=1000 step=1")}`
        : area("下一阶段目标与计划", "plan", f.plan, true)
    }
    </div>${
      scholarship
        ? `<p class="muted">平均成绩不计入总分。未填写的成果按 0 分计。请如实填写成果状态和署名，申报信息不代表官网已确认。</p><div id="assessment-papers">${(f.papers || []).map(paperFields).join("")}</div><button type="button" class="btn" id="add-assessment-paper">＋添加论文</button>
    <div id="assessment-competitions">${(f.competitions || []).map(competitionFields).join("")}</div><button type="button" class="btn" id="add-assessment-competition">＋添加竞赛</button>`
        : warning(
            "沿用年度报告八项指标和四套权重模板。上传年度报告内容即可；AI写作只做风险提示，不计分。",
          )
    }
    <h3>报告与附件</h3><p id="assessment-upload-rules">PDF / DOCX / JPG / PNG，每份不超过50 MB。扫描件无法识别时须人工查看原件。</p>
    <button type="button" class="btn" id="assessment-upload-trigger" aria-describedby="assessment-upload-rules">上传评审附件</button><input type="file" id="assessment-upload" accept=".pdf,.docx,.jpg,.jpeg,.png" multiple hidden aria-label="上传评审附件"><div id="assessment-files"></div>
    <h3>关联本人已有成果（可选）</h3><div class="checklist">${refs.map((r) => `<label><input name="reference_ids" type="checkbox" value="${e(r.id)}" ${(raw.draft.reference_ids || []).includes(r.id) ? "checked" : ""}>${e(r.title)}</label>`).join("") || "暂无可引用成果"}</div>
    <p class="muted">关联成果仅供核对来源，系统不会将其重复计入奖学金论文列表。</p>
    <div class="actions"><button class="btn" type="submit" value="save" formnovalidate>保存草稿</button><button class="btn primary" type="submit" value="submit">正式提交</button></div></form>`,
  );
  const root = document.querySelector("#assessment-edit");
  const showFiles = () => {
    document.querySelector("#assessment-files").innerHTML = files
      .map(
        (x) =>
          `<p>${e(x.name)} <button type="button" class="linkbtn" data-remove-file="${e(x.id)}">移除引用</button></p>`,
      )
      .join("");
  };
  showFiles();
  root.addEventListener("click", (event) => {
    const remove = event.target.closest("[data-remove-item]");
    if (remove && !busy) remove.closest("fieldset").remove();
    const file = event.target.closest("[data-remove-file]");
    if (file && !busy) {
      files = files.filter((x) => x.id !== file.dataset.removeFile);
      showFiles();
    }
    if (event.target.closest("#assessment-upload-trigger") && !busy) {
      const uploadInput = root.querySelector("#assessment-upload");
      if (uploadInput && !uploadInput.disabled) uploadInput.click();
    }
    if (event.target.id === "add-assessment-paper" && !busy) {
      if (root.querySelectorAll("[data-paper]").length >= 50)
        return c.toast("最多50篇论文");
      document
        .querySelector("#assessment-papers")
        .insertAdjacentHTML("beforeend", paperFields());
    }
    if (event.target.id === "add-assessment-competition" && !busy)
      document
        .querySelector("#assessment-competitions")
        .insertAdjacentHTML("beforeend", competitionFields());
  });
  const toggle = (value) => {
    busy = value;
    root
      .querySelectorAll("button, input[type=file]")
      .forEach((b) => (b.disabled = value));
  };
  root.querySelector("#assessment-upload").onchange = async (ev) => {
    const selected = [...ev.target.files];
    if (selected.length + files.length > 30) {
      c.toast("最多30份附件");
      return;
    }
    toggle(true);
    try {
      for (const f of selected) {
        const data = new FormData();
        data.append("file", f);
        files.push(
          await c.api("/submissions/" + raw.id + "/files", {
            method: "POST",
            body: data,
          }),
        );
      }
      c.toast("附件上传完成，请保存草稿或正式提交");
    } catch (err) {
      c.toast(err.message);
    } finally {
      showFiles();
      toggle(false);
      ev.target.value = "";
    }
  };
  root.onsubmit = async (ev) => {
    ev.preventDefault();
    if (busy) return;
    const formal = ev.submitter.value === "submit";
    const form = readGroup(root.querySelector("#assessment-base"));
    if (scholarship) {
      form.papers = [...root.querySelectorAll("[data-paper]")].map(readGroup);
      form.competitions = [...root.querySelectorAll("[data-competition]")].map(
        readGroup,
      );
    }
    if (formal && !files.length) {
      c.toast("请先上传申报表或报告附件");
      return;
    }
    toggle(true);
    try {
      const saved = await c.patch("/submissions/" + raw.id + "/draft", {
        expected_lock_version: lock,
        form,
        file_ids: files.map((x) => x.id),
        file_roles: Object.fromEntries(files.map((x) => [x.id, "other_proof"])),
        reference_ids: [
          ...root.querySelectorAll("[name=reference_ids]:checked"),
        ].map((x) => x.value),
      });
      lock = saved.lock_version;
      if (formal)
        await c.post("/submissions/" + raw.id + "/submit", {
          expected_lock_version: lock,
        });
      c.toast(formal ? "已提交，等待模型辅助审核和教师核定" : "草稿已保存");
      document.querySelector("#dialog").close();
      await c.refresh();
    } catch (err) {
      c.toast(err.message);
    } finally {
      toggle(false);
    }
  };
}

export function scoreTable(result, schema) {
  if (!result) return "<p>尚未生成评分。请先正式提交材料。</p>";
  const scores = result.scores;
  const rows = scores
    ? schema.scholarship_fields.map((f) =>
        row([
          e(f.label),
          e(scores[f.key]),
          e(f.max),
          e(result.reasons?.[f.key] || "教师核定，详见复核意见"),
        ]),
      )
    : (result.dimensions || []).map((d) =>
        row([
          e(d.name),
          `${e(d.information ?? "—")} / 40 + ${e(d.target ?? "—")} / 60`,
          `${e(d.score ?? "—")} / 100 · ${e(d.weight)}%`,
          `${e(d.basis)}${d.suggestion ? "<br>建议：" + e(d.suggestion) : ""}${d.cap < 100 ? "<br>封顶：" + e(d.cap) : ""}`,
        ]),
      );
  return `<h3>${e(sources[result.source] || "评审结果")} · ${e(result.total ?? "待评分")}${result.total == null ? "" : " / 100"}</h3>${table(["指标", "得分 / 子分", "满分 / 权重", "依据"], rows)}
    ${(result.warnings || []).map(warning).join("")}${result.ai_writing_note ? warning("AI辅助写作风险提示（不计分）：" + result.ai_writing_note) : ""}
    ${
      (result.papers || []).length
        ? `<h4>论文计分明细</h4>${table(
            ["标题", "单篇分", "计算过程"],
            result.papers.map((p) =>
              row([e(p.title), e(p.score), e(p.reason)]),
            ),
          )}`
        : ""
    }`;
}

export function assessmentStatus(agent, confirmed = false) {
  if (confirmed) return "教师已核定本版本评分。";
  if (!agent) return "尚未启动自动评审";
  if (agent.error || agent.assessment_error)
    return agent.error || agent.assessment_error;
  if (agent.status === "cancelled") return "自动评审已取消，可重新启动。";
  if (agent.status === "failed") return "自动评审失败，请重试或由教师核定。";
  if (agent.status === "queued") return "正在排队等待自动评审，结果将自动刷新。";
  if (agent.status === "running") {
    const stages = {
      parsing: "正在提取附件文字 / 识别扫描件",
      ocr: "正在识别扫描件图片文字",
      model_analysis: "正在准备模型评审",
      connecting: "正在连接模型服务",
      waiting_output: "正在等待模型输出",
      generating: "正在接收模型分析结果",
      validating: "正在校验评分事实和原文引用",
      repairing: "正在修复模型结果格式",
      network_retry: "模型连接中断，正在进行一次重试",
      model_timeout: "模型等待超时，正在保存失败原因",
    };
    return (
      (stages[agent.progress?.stage] || "正在处理评审材料") +
      "，结果将自动刷新。"
    );
  }
  if (agent.mode === "rules") return "本地规则模式，教师可逐项核定评分。";
  return `${agent.model || "模型"}辅助评审已完成，以下为预评分，仍需教师核定。`;
}

export async function openAssessment(raw, c) {
  const [data, schema] = await Promise.all([
    c.api("/submissions/" + raw.id + "/assessment"),
    c.api("/assessments/schema"),
  ]);
  const currentReview = (assessment) => assessment.history.find(
    (review) => review.version_id === assessment.version_id,
  );
  const current = currentReview(data);
  const confirmed = (review) => Boolean(review && review.conclusion !== "returned");
  const suggestion = data.suggestion;
  const display = confirmed(current) ? current.result : suggestion;
  const versionLabels = new Map(
    (raw.versions || []).map((v) => [v.id, `第 ${v.number} 版`]),
  );
  const version = raw.versions?.find((v) => v.id === raw.current_version_id);
  const form = (version?.snapshot || version)?.form || raw.draft?.form || {};
  const currentFileIds =
    version?.snapshot?.file_ids || raw.draft?.file_ids || [];
  const currentFiles = (raw.files || []).filter((f) =>
    currentFileIds.includes(f.id),
  );
  const editable =
    raw.student_id === c.me.id && ["draft", "returned"].includes(raw.status);
  const modelStatus = assessmentStatus(data.agent, confirmed(current));
  const scoring =
    raw.kind === "scholarship"
      ? schema.scholarship_fields
          .map((f) =>
            input(
              `${f.label}（0–${f.max}）`,
              f.key,
              suggestion?.scores?.[f.key] ?? "",
              "number",
              `required min=0 max=${f.max} step=0.1`,
            ),
          )
          .join("")
      : schema.annual_dimensions
          .map((name) => {
            const d =
              suggestion?.dimensions?.find((x) => x.name === name) || {};
            return `<fieldset data-score-dimension="${e(name)}" class="full assessment-item"><legend>${e(name)} · 权重${e(data.rules.weights[name])}%</legend><div class="form-grid">
        ${input("信息完整度（0–40）", "information", d.information ?? "", "number", "required min=0 max=40 step=0.1")}${input("目标达成度（0–60）", "target", d.target ?? "", "number", "required min=0 max=60 step=0.1")}
        ${select("目标核验状态", "target_status", Object.fromEntries(["达标", "部分达标", "未达标", "待核验", "未体现", "信息不足"].map((x) => [x, x])), suggestion?.facts?.find((f) => f.name === name)?.target_status || "待核验")}
        ${area("评分依据", "basis", d.basis || "", true)}${area("修改建议", "suggestion", d.suggestion || "")}</div></fieldset>`;
          })
          .join("");
  c.modal(
    ASSESSMENT_LABELS[raw.kind] + " · 材料与结果",
    `<p>${e(form.title || ASSESSMENT_LABELS[raw.kind])} · ${e(statusNames[raw.status])}</p>
    <div id="assessment-progress" role="status" aria-live="polite">${warning(modelStatus)}</div>
    ${(data.agent?.parse_warnings || []).length ? warning("材料解析提示：" + data.agent.parse_warnings.join("；")) : ""}
    ${(data.agent?.ocr_pages || []).length ? `<details><summary>本机OCR识别了${e(data.agent.ocr_pages.length)}页，点击查看识别信息</summary><p>以下置信度是文字识别置信度，不是评分准确率；数字、姓名和论文标题请核对原件。</p>${data.agent.ocr_pages.map((p) => `<p>${e(currentFiles.find((f) => f.id === p.file_id)?.name || "附件")} · 第${e(p.page_number)}页 · ${e(p.characters)}字符 · 识别置信度${e(Math.round(p.confidence * 100))}%</p>`).join("")}</details>` : ""}
    <div class="actions">${editable ? button("修改 / 补充材料", "edit:" + raw.id) : ""}${button("刷新结果", "record:" + raw.id)}${raw.current_version_id ? button("启动 / 重试模型辅助审核", "ai:" + raw.id) : ""}</div>
    <details><summary>查看本次提交内容</summary>${Object.entries(form)
      .filter(([, v]) => typeof v !== "object")
      .map(
        ([k, v]) =>
          `<p><strong>${e({ title: "标题", summary: "研究进展 / 申报概述", plan: "下一阶段计划", grade_stage: "培养阶段", research_application: "科研应用价值", student_service: "学生工作及社会服务", patent_preliminary: "初审专利", patent_application_only: "仅申请专利", software_count: "软著数量" }[k] || "其他信息")}</strong><br>${e(v)}</p>`,
      )
      .join("")}
    ${(form.papers || []).map((p) => `<p>${e(p.title)} · ${e(p.venue)} · ${e(p.grade)} · ${e(paperStatuses[p.status] || "未说明")} · ${e(paperRoles[p.role])} · 共一人数${e(p.cofirst_count)} · ${e(p.first_author_affiliation || "单位未填写")}<br>申报来源：${e(p.source_url)}</p>`).join("")}
    ${(form.competitions || []).map((p) => `<p>竞赛：${e(p.name)} · ${e(competitionLevels[p.level] || "未说明")} / ${e(competitionAwards[p.award] || "未说明")} · ${e(competitionRoles[p.role] || "未说明")} · 团队${e(p.team_size ?? "未知")}人</p>`).join("")}</details>
    <h3>本次版本附件原件</h3>${currentFiles.map((f) => `<p><a href="/api/v1/files/${encodeURIComponent(f.id)}/download">${e(f.name)}</a></p>`).join("")}
    ${scoreTable(display, schema)}${current ? warning(`${conclusions[current.conclusion]}：${current.note}`) : ""}
    ${current?.result?.original_suggestion ? `<details><summary>查看核定前预评分与逐项计算依据</summary>${scoreTable(current.result.original_suggestion, schema)}</details>` : ""}
    <details><summary>模型审核与原文依据（${e(jobLabels[data.agent?.status] || "未启动")}）</summary>${data.agent?.error ? warning(data.agent.error) : ""}${data.agent?.assessment_error ? warning(data.agent.assessment_error) : ""}${(data.agent?.checks || []).map((x) => `<p><strong>${e(reviewName(x.rule_id))}</strong> · ${e(reviewConclusions[x.conclusion] || "待核对")}<br>${e(reviewText(x.explanation))}</p>${(x.evidence || []).map((v) => `<blockquote>${e(v.quote)}</blockquote>`).join("")}`).join("")}</details>
    ${
      data.can_review
        ? `<h3>教师核定</h3>${warning("请核对附件、署名及分项依据后确认；模型失败时可人工逐项评分。退回修改不要求填分。中期考核核定后总分≥60为合格。")}
      <form id="assessment-confirm"><div class="form-grid">${scoring}${area("复核意见 / 调分依据", "note", "", true)}</div><label><input type="checkbox" name="confirmed" required>我已核对材料与评分依据</label><div class="actions"><button class="btn" type="submit" value="returned" formnovalidate>退回修改</button><button class="btn primary" type="submit" value="approved">核定分数并归档</button></div></form>`
        : ""
    }
    <details><summary>历次评审（${data.history.length}）</summary>${data.history.map((h) => `<p>${e(versionLabels.get(h.version_id) || "历史版本")} · ${e(conclusions[h.conclusion])} · ${e(h.result.total ?? "—")}分<br>${e(h.note)}</p>`).join("")}</details>`,
  );
  const statusElement = document.querySelector("#assessment-progress");
  const dialog = document.querySelector("#dialog");
  const retry = dialog.querySelector(`[data-action="ai:${raw.id}"]`);
  const active = (agent) => ["queued", "running"].includes(agent?.status);
  if (retry) retry.disabled = active(data.agent);
  let timer;
  let stopped = false;
  let dirty = false;
  dialog.querySelector("#assessment-confirm")?.addEventListener("input", () => {
    dirty = true;
  });
  dialog.addEventListener(
    "close",
    () => {
      stopped = true;
      clearTimeout(timer);
    },
    { once: true },
  );
  async function poll() {
    if (stopped || !dialog.open || !statusElement.isConnected) return;
    try {
      const latest = await c.api("/submissions/" + raw.id + "/assessment");
      if (stopped || !dialog.open || !statusElement.isConnected) return;
      statusElement.textContent = assessmentStatus(latest.agent, confirmed(currentReview(latest)));
      if (retry) retry.disabled = active(latest.agent);
      if (!active(latest.agent)) {
        if (!dirty) await c.showRecord({ id: raw.id });
        else
          statusElement.textContent +=
            " 当前核定表单已保留，可点击刷新结果查看最新评分。";
        return;
      }
    } catch {
      if (!stopped && statusElement.isConnected)
        statusElement.textContent = "暂时无法刷新评审进度，正在重连。";
    }
    if (!stopped && statusElement.isConnected) timer = setTimeout(poll, 3000);
  }
  if (active(data.agent)) timer = setTimeout(poll, 3000);
  const root = document.querySelector("#assessment-confirm");
  if (root)
    root.onsubmit = async (ev) => {
      ev.preventDefault();
      const outcome = ev.submitter.value,
        fd = new FormData(root);
      if (!String(fd.get("note") || "").trim())
        return c.toast("请填写复核意见");
      if (!fd.get("confirmed")) return c.toast("请确认已核对材料");
      const body = {
        version_id: raw.current_version_id,
        expected_lock_version: raw.lock_version,
        outcome,
        note: fd.get("note"),
        scores: {},
        dimensions: [],
      };
      if (outcome === "approved") {
        if (raw.kind === "scholarship")
          body.scores = Object.fromEntries(
            schema.scholarship_fields.map((f) => [
              f.key,
              Number(fd.get(f.key)),
            ]),
          );
        else
          body.dimensions = [
            ...root.querySelectorAll("[data-score-dimension]"),
          ].map((el) => ({
            name: el.dataset.scoreDimension,
            ...readGroup(el),
          }));
      }
      root.querySelectorAll("button").forEach((b) => (b.disabled = true));
      try {
        await c.post("/submissions/" + raw.id + "/assessment", body);
        await c.refresh();
        await c.showRecord({ id: raw.id });
        c.toast("评审结果已保存");
      } catch (err) {
        c.toast(err.message);
      } finally {
        root.querySelectorAll("button").forEach((b) => (b.disabled = false));
      }
    };
}
