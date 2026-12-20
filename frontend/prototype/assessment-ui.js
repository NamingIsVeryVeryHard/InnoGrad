import {
  jobLabels,
  reviewName,
  reviewConclusions,
  reviewText,
} from "../teacher-chat/field-labels.js";
import {
  mountReferencePanel,
  renderFrozenReferences,
} from "./reference-options.js";
import { submissionLabel } from "./achievements-labels.js";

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
  rules: "按评分规则预评（未调用大模型）",
  pending: "等待自动评审或教师评分",
  model_facts_rules: "AI 提取材料信息，按年度报告量表计分",
  model_assisted_rules: "客观分按规则计算，主观分由 AI 辅助评定",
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
  `<label>${label}<select name="${name}"${value ? "" : " required"}>${value ? "" : '<option value="">请选择</option>'}${Object.entries(
    options,
  )
    .map(
      ([key, text]) =>
        `<option value="${e(key)}" ${key === value ? "selected" : ""}>${e(text)}</option>`,
    )
    .join("")}</select></label>`;
const table = (headers, rows, className = "") =>
  `<div class="table-wrap${className ? " " + className : ""}"><table><thead><tr>${headers
    .map((h) => `<th>${typeof h === "object" && h?.html ? h.html : e(h)}</th>`)
    .join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
const row = (cells, labels = null) =>
  `<tr>${cells
    .map(
      (v, i) =>
        `<td${labels?.[i] ? ` data-label="${e(labels[i])}"` : ""}>${v}</td>`,
    )
    .join("")}</tr>`;
const warning = (text) => `<div class="callout amber">${e(text)}</div>`;
const formatTime = (value) => {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? String(value)
    : date.toLocaleString("zh-CN");
};
// Task deadlines use Beijing time even when the browser is in another zone.
function beijingDateTime(value) {
  if (!value) return "";
  const local = new Date(Date.parse(value) + 8 * 60 * 60 * 1000);
  return local.toISOString().slice(0, 19);
}

export function reviewDeadlineField(value, required = false) {
  return input(
    `核对截止时间（北京时间 UTC+8${required ? "" : "，选填"}）`,
    "review_deadline",
    beijingDateTime(value),
    "datetime-local",
    required ? "required step=1" : "step=1",
  );
}

export function reviewDeadlinePayload(value, deadline) {
  if (!value) return {};
  const reviewDeadline = value + "+08:00";
  if (Date.parse(reviewDeadline) <= Date.now())
    throw Error("核对截止时间必须晚于当前时间");
  if (deadline && Date.parse(reviewDeadline) < Date.parse(deadline))
    throw Error("核对截止时间不能早于提交截止时间");
  return { review_deadline: reviewDeadline };
}

const normalizeReasons = (reasons) =>
  Array.isArray(reasons)
    ? reasons.map((item) => String(item ?? "").trim()).filter(Boolean)
    : [];
const IN_PROGRESS_REASON = "自动评审尚未完成";
const isRowInProgress = (r) =>
  r?.assessment_status === "queued" || r?.assessment_status === "running";
const getManualReasons = (reasons, inProgress = false) => {
  const list = normalizeReasons(reasons);
  return inProgress ? list.filter((item) => item !== IN_PROGRESS_REASON) : list;
};
const isBatchSelectable = (r, role) =>
  role !== "student" &&
  Boolean(r?.batch_eligible && r?.submission_id && r?.version_id);
function focusDialogElement(dialog, target) {
  if (!dialog) return;
  let el = null;
  if (typeof target === "string") {
    el = dialog.querySelector(target);
  } else if (target && typeof target.focus === "function") {
    el = target;
  }
  if (!el) {
    el = dialog.querySelector("#dialog-title");
    if (el && !el.hasAttribute("tabindex")) el.setAttribute("tabindex", "-1");
  }
  el?.focus?.({ preventScroll: true });
}
function revalidatePreservedSelection(preserve, rowById, eligibleById) {
  const retainedIds = new Set();
  const invalidations = [];
  const snapshots = Array.isArray(preserve?.selectedSnapshots)
    ? preserve.selectedSnapshots
    : [];
  for (const snap of snapshots) {
    if (!snap?.submission_id) continue;
    const who =
      snap.name && snap.number
        ? `${snap.name}（${snap.number}）`
        : snap.name || snap.number || "该学生";
    const fresh = rowById.get(snap.submission_id);
    const freshEligible = eligibleById.get(snap.submission_id);
    if (!fresh) {
      invalidations.push(`${who}：已不在当前名单中，已取消勾选`);
      continue;
    }
    if (!freshEligible) {
      const reason =
        fresh.status === "approved" || fresh.status === "archived"
          ? "已完成核定"
          : fresh.appeal_pending
            ? "存在待处理申诉"
            : isRowInProgress(fresh)
              ? "自动评审进行中"
              : getManualReasons(fresh.review_reasons, false).length
                ? "存在需单独核定项"
                : "当前状态不可发布";
      invalidations.push(`${who}：${reason}，已取消勾选`);
      continue;
    }
    if (freshEligible.version_id !== snap.version_id) {
      invalidations.push(`${who}：学生已重新提交，已取消勾选，请重新核对`);
      continue;
    }
    if (freshEligible.suggestion_id !== snap.suggestion_id) {
      invalidations.push(`${who}：预评分已更新，已取消勾选，请重新核对`);
      continue;
    }
    if (freshEligible.expected_lock_version !== snap.expected_lock_version) {
      invalidations.push(`${who}：记录已更新，已取消勾选，请重新核对`);
      continue;
    }
    retainedIds.add(snap.submission_id);
  }
  return { retainedIds, invalidations };
}
const isAppealPending = (appeal) => {
  if (!appeal) return false;
  if (appeal.status)
    return appeal.status === "pending" || appeal.status === "open";
  return !appeal.response && !appeal.updated_result;
};
const isCurrentVersionAppeal = (appeal, currentVersionId) => {
  if (!appeal) return false;
  if (typeof appeal.is_current_version === "boolean") {
    return appeal.is_current_version;
  }
  if (currentVersionId && appeal.version_id) {
    return appeal.version_id === currentVersionId;
  }
  return true;
};
function formatAppealVersionLabel(
  appeal,
  versionNumbers,
  currentVersionId,
  showCurrentTag = false,
) {
  const num =
    appeal?.version_number ??
    (appeal?.version_id ? versionNumbers?.get(appeal.version_id) : null);
  const isCurrent = isCurrentVersionAppeal(appeal, currentVersionId);
  if (num != null) {
    if (!isCurrent) return `${submissionLabel(num)} · 历史记录`;
    return showCurrentTag
      ? `${submissionLabel(num)} · 当前提交`
      : submissionLabel(num);
  }
  return isCurrent ? "" : "历史提交";
}
function didAppealChangeScore(appeal) {
  if (!appeal?.updated_result) return false;
  if (!appeal.original_result) return true;
  if (appeal.updated_result.total !== appeal.original_result.total) return true;
  if (appeal.updated_result.scores || appeal.original_result.scores) {
    return (
      JSON.stringify(appeal.updated_result.scores || {}) !==
      JSON.stringify(appeal.original_result.scores || {})
    );
  }
  if (appeal.updated_result.dimensions || appeal.original_result.dimensions) {
    return (
      JSON.stringify(appeal.updated_result.dimensions || []) !==
      JSON.stringify(appeal.original_result.dimensions || [])
    );
  }
  return false;
}
function evidenceSource(source, files) {
  const text = String(source);
  if (text.startsWith("表单·"))
    return text.replace(/^表单·/, "申报表 · ").replace(/（[RS]\d{4,}）$/, "");
  if (!text.startsWith("附件·")) return "申报材料";
  const location = text.slice(3).replace(/（B\d{4,}）$/, "");
  const file = /^([a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12})( 第\d+页)?$/i.exec(
    location,
  );
  if (!file) return `附件 · ${location}`;
  const name = files.find((item) => item.id === file[1])?.name;
  return (name || "附件原文") + (file[2] || "");
}

function renderEvidenceList(evidence, files) {
  const items = Array.isArray(evidence)
    ? evidence.filter(
        (item) => item && (item.label || item.quote || item.source),
      )
    : [];
  if (!items.length) return "";
  return `<section class="assessment-evidence"><h4>评分依据与原文摘录</h4>${items
    .map(
      (item) => `<article class="assessment-evidence-item">
        <div class="assessment-evidence-head">
          ${item.label ? `<strong>${e(item.label)}</strong>` : ""}
          ${item.source ? `<span class="badge gray">${e(evidenceSource(item.source, files))}</span>` : ""}
        </div>
        ${item.quote ? `<blockquote>${e(item.quote)}</blockquote>` : ""}
      </article>`,
    )
    .join("")}</section>`;
}
function renderReviewReasons(reasons, title = "需重点复核原因") {
  const list = normalizeReasons(reasons);
  if (!list.length) return "";
  return `<div class="callout amber assessment-review-reasons"><strong>${e(title)}</strong><ul>${list
    .map((item) => `<li>${e(item)}</li>`)
    .join("")}</ul></div>`;
}

const PAGE_META = {
  scholarship: {
    title: "奖学金评审",
    subtitle:
      "论文、专利、软著和竞赛共 40 分，有组织科研 40 分，学生工作、社会服务和科研应用价值共 20 分。",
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

function assessmentTaskAction(c, task) {
  if (c.role !== "student") return "";
  const published = task.publication_status === "published";
  if (
    published ||
    task.publication_status === "ready_to_publish" ||
    Date.parse(task.review_deadline) <= Date.now()
  ) {
    const record = c.state.records.find(
      (r) => r.task === task.id && r.student === c.me.id,
    );
    if (!published && record?.raw.status === "returned")
      return button("修改申报", "edit:" + record.id);
    if (record?.raw.current_version_id)
      return button("查看材料", "record:" + record.id);
    return published ? "已发布，未提交" : "核对期已结束，未提交";
  }
  return button("填写 / 查看材料", "start-task:" + task.id);
}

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
          ["任务", "评审类型", "提交截止日期", "操作"],
          tasks.map((t) =>
            row([
              e(t.title),
              `${e(ASSESSMENT_LABELS[t.requirements.kind])}`,
              e(t.deadline.slice(0, 10)),
              `${assessmentTaskAction(c, t)}${button(c.role === "student" ? "我的结果" : "评审名单 / 排名", "assessment-results:" + t.id)}`,
            ]),
          ),
        )
      : `<section class="panel"><p>${e(emptyText)}</p></section>`
  }`;
}

export async function showAssessmentResults(taskId, c, options = {}) {
  const data = await c.api("/assessment-tasks/" + taskId + "/results");
  const isScholarship = data.kind === "scholarship";
  const isStaff = c.role !== "student";
  const rows = Array.isArray(data.rows) ? data.rows : [];
  const published =
    data.publication_status === "published" || Boolean(data.published_at);
  const eligibleRows = published
    ? []
    : rows.filter((r) => isBatchSelectable(r, c.role));
  const exceptions = new Set(
    rows.filter(
      (r) =>
        !published &&
        (r.appeal_pending ||
          (r.status === "pending_review" &&
            !r.batch_eligible &&
            getManualReasons(r.review_reasons, isRowInProgress(r)).length > 0)),
    ),
  );
  const corrections = rows.filter((r) => !published && r.status === "returned");
  const automatic = rows.filter(
    (r) => r.suggestion_id && !exceptions.has(r) && r.status !== "returned",
  );
  const ready = new Set(
    rows.filter(
      (r) =>
        !published &&
        !exceptions.has(r) &&
        (r.batch_eligible ||
          (["approved", "archived"].includes(r.status) && r.total != null)),
    ),
  );
  const displayRows =
    isStaff && exceptions.size
      ? [...exceptions, ...rows.filter((r) => !exceptions.has(r))]
      : rows;
  const rowById = new Map(
    rows.filter((r) => r.submission_id).map((r) => [r.submission_id, r]),
  );
  const eligibleById = new Map(eligibleRows.map((r) => [r.submission_id, r]));
  const { retainedIds, invalidations } = revalidatePreservedSelection(
    options.preserve,
    rowById,
    eligibleById,
  );
  const initialNote =
    typeof options.preserve?.note === "string" ? options.preserve.note : "";
  const inProgressCount = rows.filter(
    (r) => isRowInProgress(r) && r.status === "pending_review",
  ).length;
  const canPublish = isStaff && !published && data.can_publish;
  const showRank = isScholarship && published;
  const showBatchCol = isStaff && eligibleRows.length > 0;
  const headers = [];
  const cellLabels = [];
  if (showBatchCol) {
    headers.push({
      html: `<label class="assessment-check-target"><input type="checkbox" data-batch-select-all aria-label="全选待发布正常项"></label>`,
    });
    cellLabels.push("批量选择");
  }
  if (showRank) {
    headers.push("排名");
    cellLabels.push("排名");
  }
  const scoreHeader = published ? "总分" : "总分 / 预评分";
  const columns = [
    "学号 / 姓名",
    "状态",
    "结论",
    scoreHeader,
    isStaff ? (published ? "计分依据" : "计分依据与处理") : "操作",
  ];
  headers.push(...columns);
  cellLabels.push(...columns);
  const summary =
    isStaff && !published
      ? `<div class="assessment-results-summary" aria-label="评审概况">
    <span>自动完成 <strong>${automatic.length}</strong></span>
    <span>未提交 <strong>${data.unsubmitted_count}</strong></span>
    <span>待学生更正 <strong>${corrections.length}</strong></span>
    <span>需人工裁定 <strong>${exceptions.size}</strong></span>
    <span>待批次发布 <strong>${ready.size}</strong></span>
  </div>`
      : "";
  const batchStatus = published
    ? `本批次已发布 ${rows.filter((r) => r.total != null).length} 人，${isScholarship ? "成绩和排名" : "成绩"}已确定，不可修改。${formatTime(data.published_at)} ${data.publish_note || ""}`
    : [
        `共 ${rows.length} 人`,
        inProgressCount ? `自动评审中 ${inProgressCount} 人` : "",
        isScholarship ? "学生工作与社会服务按学生自报计分，无需另附证明。" : "",
      ]
        .filter(Boolean)
        .join(" · ");
  const deadlineText = data.review_deadline
    ? `核对截止时间 ${beijingDateTime(data.review_deadline).replace("T", " ")}（北京时间 UTC+8）`
    : "";
  const deadlineControl =
    !published && ["manager", "teacher"].includes(c.role)
      ? `<form id="assessment-review-deadline" class="assessment-batch-controls">
        ${reviewDeadlineField(data.review_deadline, true)}
        <button class="btn" type="submit">保存核对时间</button>
        <span role="status" aria-live="polite"></span>
      </form>`
      : deadlineText
        ? `<p class="assessment-batch-status">${e(deadlineText)}</p>`
        : "";
  const batchToolbar =
    showBatchCol || canPublish
      ? `<form id="assessment-batch-confirm" class="assessment-batch-bar">
        <div class="assessment-batch-head">
          <strong>批次发布</strong>
          ${
            showBatchCol
              ? `<div class="assessment-batch-quick">
            <button type="button" class="btn" data-batch-pick="all">全选正常项（${eligibleRows.length}）</button>
            <button type="button" class="btn" data-batch-pick="none">清空选择</button>
          </div>`
              : ""
          }
        </div>
        <p id="assessment-freeze-risk">发布后，全批次的${isScholarship ? "成绩和排名" : "成绩"}不可修改，学生将无法再更正。未提交者不计入。</p>
        <div class="assessment-batch-controls">
          ${input("发布说明", "note", initialNote, "text", 'maxlength="5000" placeholder="选填"')}
          ${showBatchCol ? `<span>需全选正常项，已选 <span data-batch-count>0</span> / ${eligibleRows.length} 项</span>` : ""}
          <button type="submit" class="btn primary" data-batch-submit disabled aria-describedby="assessment-freeze-risk">确认发布成绩（${ready.size} 人）</button>
        </div>
        <div id="assessment-batch-feedback" role="status" aria-live="polite"></div>
      </form>`
      : "";
  const combinedDetails = [
    ...(options.batchFeedback?.details || []),
    ...invalidations,
  ];
  const feedbackSummary =
    options.batchFeedback?.summary ||
    (invalidations.length
      ? `${initialNote ? "已保留发布说明；" : ""}${invalidations.length} 条原勾选项因记录更新已自动取消勾选：`
      : "");
  const feedbackBanner = feedbackSummary
    ? `<div class="callout amber assessment-batch-notice" role="status" aria-live="polite">${e(feedbackSummary)}${
        combinedDetails.length
          ? `<ul>${combinedDetails.map((d) => `<li>${e(d)}</li>`).join("")}</ul>`
          : ""
      }</div>`
    : "";
  c.modal(
    data.title,
    `<div class="assessment-results-view">${isStaff && !published ? "" : `<p>${e(data.scope_note)}</p>`}
    ${summary}
    ${isStaff && !published && data.publication_block_reason ? warning(data.publication_block_reason) : ""}
    ${isStaff ? `<p class="assessment-batch-status">${e(batchStatus)}</p>` : ""}
    ${deadlineControl}
    ${feedbackBanner}
    ${batchToolbar}
    ${table(
      headers,
      displayRows.map((r) => {
        const inProgress = isRowInProgress(r);
        const manualReasons = getManualReasons(r.review_reasons, inProgress);
        const selectable = eligibleById.has(r.submission_id);
        const checked = selectable && retainedIds.has(r.submission_id);
        let statusCell = e(statusNames[r.status] || "待确认");
        if (isStaff) {
          if (published && r.total != null) statusCell = "已发布";
          else if (exceptions.has(r))
            statusCell = '<span class="badge amber">需单独核定</span>';
          else if (r.status === "returned") statusCell = "待学生更正";
          else if (inProgress)
            statusCell = '<span class="badge blue">自动评审中</span>';
          else if (ready.has(r))
            statusCell = '<span class="badge">待批次发布</span>';
        } else if (published) {
          statusCell = "已发布 · 不可修改";
        } else if (r.status === "returned") {
          statusCell = "待修改申报";
        } else if (
          data.publication_status === "reviewing" &&
          r.submission_id &&
          r.status !== "draft"
        ) {
          statusCell = "核对中";
        }
        const scoreCell =
          r.total != null
            ? `<strong>${e(r.total)}</strong>${
                isStaff &&
                !published &&
                r.suggested_total != null &&
                r.suggested_total !== r.total
                  ? `<div class="muted">预评 ${e(r.suggested_total)}</div>`
                  : ""
              }`
            : !published && r.suggested_total != null
              ? `<span class="muted">预评 ${e(r.suggested_total)}</span>`
              : "—";
        const cells = [];
        if (showBatchCol) {
          cells.push(
            selectable
              ? `<label class="assessment-check-target"><input type="checkbox" data-batch-item value="${e(r.submission_id)}" aria-label="选择 ${e(r.name)}"${checked ? " checked" : ""}></label>`
              : `<span class="muted">—</span>`,
          );
        }
        if (showRank) cells.push(e(r.rank ?? "—"));
        cells.push(
          `<span class="assessment-person-cell"><span class="assessment-person-no">${e(r.number)}</span><span class="assessment-person-name">${e(r.name)}</span></span>`,
          statusCell,
          e(conclusions[r.conclusion] || "未核定"),
          scoreCell,
        );
        if (!r.submission_id) {
          cells.push(
            published || data.publication_status === "ready_to_publish"
              ? "未提交"
              : "等待学生提交",
          );
        } else if (!isStaff) {
          cells.push(button("查看成绩", "record:" + r.submission_id));
        } else if (exceptions.has(r)) {
          if (r.appeal_pending) manualReasons.unshift("已有申诉待处理");
          cells.push(`<ul class="assessment-reasons-list">${manualReasons.map((item) => `<li>${e(item)}</li>`).join("")}</ul>
            ${button("单独核定", "record:" + r.submission_id)}`);
        } else if (r.total != null || r.suggested_total != null) {
          cells.push(
            `<button type="button" class="btn" data-score-basis="${e(r.submission_id)}">查看依据</button>`,
          );
        } else {
          cells.push(inProgress ? "自动评审完成后请刷新名单" : "—");
        }
        return row(cells, cellLabels);
      }),
      "assessment-results-table",
    )}<div class="actions"><a class="btn" href="/api/v1/assessment-tasks/${encodeURIComponent(taskId)}/export">导出本任务分项成绩（Excel可打开的CSV）</a><button type="button" class="btn" data-refresh-results>刷新名单</button></div></div>`,
  );
  const dialog = document.querySelector("#dialog");
  const batchForm = dialog?.querySelector("#assessment-batch-confirm");
  const itemBoxes = dialog
    ? [...dialog.querySelectorAll("[data-batch-item]")]
    : [];
  const captureSelectionState = () => {
    const note =
      batchForm?.querySelector('[name="note"]')?.value ?? initialNote;
    const selectedSnapshots = itemBoxes
      .filter((box) => box.checked)
      .map((box) => eligibleById.get(box.value))
      .filter(Boolean)
      .map((r) => ({
        submission_id: r.submission_id,
        name: r.name,
        number: r.number,
        version_id: r.version_id,
        expected_lock_version: r.expected_lock_version,
        suggestion_id: r.suggestion_id,
      }));
    return { note, selectedSnapshots };
  };
  if (options.focusSubmissionId && dialog) {
    const recordBtn = [...dialog.querySelectorAll("[data-action]")].find(
      (el) => el.dataset.action === "record:" + options.focusSubmissionId,
    );
    const basisBtn = [...dialog.querySelectorAll("[data-score-basis]")].find(
      (el) => el.dataset.scoreBasis === options.focusSubmissionId,
    );
    focusDialogElement(
      dialog,
      recordBtn ||
        basisBtn ||
        itemBoxes.find((box) => box.value === options.focusSubmissionId),
    );
  } else if (options.focusSelector) {
    focusDialogElement(dialog, options.focusSelector);
  } else {
    focusDialogElement(dialog, null);
  }
  const refreshBtn = dialog?.querySelector("[data-refresh-results]");
  if (refreshBtn) {
    refreshBtn.onclick = async () => {
      if (refreshBtn.disabled) return;
      refreshBtn.disabled = true;
      const preserve = captureSelectionState();
      try {
        await showAssessmentResults(taskId, c, {
          preserve,
          focusSelector: "[data-refresh-results]",
        });
      } catch (err) {
        c.toast(err.message);
        if (refreshBtn.isConnected) refreshBtn.disabled = false;
      }
    };
  }
  dialog?.querySelectorAll("[data-score-basis]").forEach((btn) => {
    btn.onclick = async () => {
      const r = rowById.get(btn.dataset.scoreBasis);
      btn.disabled = true;
      try {
        const [schema, assessment] = await Promise.all([
          c.api("/assessments/schema"),
          r.result
            ? null
            : c.api("/submissions/" + r.submission_id + "/assessment"),
        ]);
        if (!btn.isConnected || !dialog.open) return;
        if (assessment && assessment.version_id !== r.version_id) {
          c.toast("提交内容已更新，请刷新名单后查看依据");
          return;
        }
        const preserve = captureSelectionState();
        c.modal(
          `${r.name} · 计分依据`,
          `<div class="assessment-detail-view">
          <button type="button" class="btn" data-back-to-results>返回名单</button>
          ${scoreTable(r.result || assessment.result || assessment.suggestion, schema)}</div>`,
        );
        focusDialogElement(dialog, "[data-back-to-results]");
        dialog.querySelector("[data-back-to-results]").onclick = () =>
          showAssessmentResults(taskId, c, {
            preserve,
            focusSubmissionId: r.submission_id,
          }).catch((err) => c.toast(err.message));
      } catch (err) {
        c.toast(err.message);
      } finally {
        btn.disabled = false;
      }
    };
  });
  const deadlineForm = dialog?.querySelector("#assessment-review-deadline");
  const deadlineField = deadlineForm?.elements.review_deadline;
  const savedDeadline = deadlineField?.value;
  const master = dialog.querySelector("[data-batch-select-all]");
  const countEl = batchForm?.querySelector("[data-batch-count]");
  const submitBtn = batchForm?.querySelector("[data-batch-submit]");
  const feedbackEl = batchForm?.querySelector("#assessment-batch-feedback");
  let busy = false;
  const syncSelection = () => {
    const checked = itemBoxes.filter((box) => box.checked);
    if (countEl) countEl.textContent = String(checked.length);
    if (submitBtn)
      submitBtn.disabled =
        busy ||
        !canPublish ||
        deadlineField?.value !== savedDeadline ||
        checked.length !== itemBoxes.length;
    if (master) {
      master.checked =
        itemBoxes.length > 0 && checked.length === itemBoxes.length;
      master.indeterminate =
        checked.length > 0 && checked.length < itemBoxes.length;
    }
  };
  const setBusy = (value) => {
    busy = value;
    dialog
      .querySelectorAll(
        "#assessment-batch-confirm :is(button, input), #assessment-review-deadline :is(button, input)",
      )
      .forEach((el) => (el.disabled = value));
    itemBoxes.forEach((box) => (box.disabled = value));
    if (master) master.disabled = value;
    if (refreshBtn) refreshBtn.disabled = value;
    dialog
      .querySelectorAll("[data-score-basis], [data-action]")
      .forEach((btn) => (btn.disabled = value));
    if (!value) syncSelection();
  };
  if (deadlineForm) {
    const message = deadlineForm.querySelector('[role="status"]');
    deadlineField.oninput = () => {
      message.textContent =
        deadlineField.value === savedDeadline ? "" : "核对时间尚未保存。";
      syncSelection();
    };
    deadlineForm.onsubmit = async (event) => {
      event.preventDefault();
      if (busy) return;
      const task = c.state.tasks.find((item) => item.id === taskId);
      const preserve = captureSelectionState();
      message.textContent = "";
      setBusy(true);
      let saved = false;
      try {
        const payload = reviewDeadlinePayload(
          deadlineField.value,
          task?.deadline,
        );
        await c.patch(
          "/assessment-tasks/" + encodeURIComponent(taskId),
          payload,
        );
        saved = true;
        if (dialog.open && deadlineForm.isConnected) {
          await showAssessmentResults(taskId, c, {
            preserve,
            focusSelector: "[name=review_deadline]",
          });
          c.toast("核对截止时间已保存");
        }
      } catch (err) {
        if (!deadlineForm.isConnected || !dialog.open) return;
        if (err.status === 409 && !saved) {
          c.toast(err.message);
          await showAssessmentResults(taskId, c, { preserve }).catch(
            (error) => {
              message.textContent = error.message;
            },
          );
          return;
        }
        message.textContent = saved
          ? "核对时间已保存，请刷新名单查看最新状态。"
          : err.message;
      } finally {
        if (deadlineForm.isConnected) setBusy(false);
      }
    };
  }
  if (!batchForm) return;
  if (master) {
    master.onchange = () => {
      if (busy) return;
      itemBoxes.forEach((box) => (box.checked = master.checked));
      syncSelection();
    };
  }
  itemBoxes.forEach((box) => {
    box.onchange = () => {
      if (!busy) syncSelection();
    };
  });
  batchForm.querySelectorAll("[data-batch-pick]").forEach((btn) => {
    btn.onclick = () => {
      if (busy) return;
      const pickAll = btn.dataset.batchPick === "all";
      itemBoxes.forEach((box) => (box.checked = pickAll));
      syncSelection();
    };
  });
  syncSelection();
  batchForm.onsubmit = async (ev) => {
    ev.preventDefault();
    if (busy) return;
    const preserve = captureSelectionState();
    if (
      !canPublish ||
      deadlineField?.value !== savedDeadline ||
      preserve.selectedSnapshots.length !== eligibleRows.length
    )
      return;
    if (feedbackEl) feedbackEl.innerHTML = "";
    setBusy(true);
    let publicationSucceeded = false;
    try {
      await c.post(
        "/assessment-tasks/" + encodeURIComponent(taskId) + "/publish",
        {
          publish_note: preserve.note.trim(),
          publication_snapshot: data.publication_snapshot,
        },
      );
      publicationSucceeded = true;
      c.toast("本批次已发布，成绩不可修改");
      await c.refresh();
      if (batchForm.isConnected && dialog.open)
        await showAssessmentResults(taskId, c);
    } catch (err) {
      if (!batchForm.isConnected || !dialog.open) return;
      if (publicationSucceeded) {
        feedbackEl.innerHTML = warning(
          "已发布，名单刷新失败。请点击“刷新名单”查看发布结果。",
        );
        refreshBtn.disabled = false;
        return;
      }
      c.toast(err.message);
      if (err?.status === 409) {
        try {
          await showAssessmentResults(taskId, c, {
            preserve,
            batchFeedback: {
              summary: `${err.message || "部分记录状态已变化"}，已自动刷新名单并重新校验已选项。`,
              details: [],
            },
            focusSelector: "#assessment-batch-confirm [name=note]",
          });
          return;
        } catch {
          // Fall through to inline feedback if auto-refresh fails.
        }
      }
      const hint =
        err?.status === 409
          ? "部分记录状态已变化，请点击下方“刷新名单”获取最新状态后再试。"
          : "";
      if (feedbackEl && feedbackEl.isConnected) {
        feedbackEl.innerHTML = warning(
          [err.message, hint].filter(Boolean).join(" "),
        );
      }
      if (batchForm.isConnected) setBusy(false);
    }
  };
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
const paperStatuses = {
  unknown: "未明确（待核定）",
  published: "已发表",
  accepted: "已录用",
  submitted: "在投",
  revision: "返修",
  preprint: "仅预印本",
};
const competitionLevels = {
  unknown: "未说明",
  national: "国家 / 国际",
  provincial: "省市级",
  school: "校级",
  institute: "院级",
};
const competitionAwards = {
  unknown: "未说明",
  first: "特等 / 一等 / 金奖",
  second: "二等 / 银奖",
  third: "三等 / 铜奖",
  other: "其他奖项",
};
const competitionRoles = {
  unknown: "未说明",
  individual: "个人赛",
  leader: "第一负责人 / 队长",
  core: "核心成员",
  member: "团队普通成员",
};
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
function paperFields(
  p = { grade: "其他正式论文", paper_type: "long", role: "other" },
) {
  return `<fieldset data-paper class="assessment-item"><legend>论文成果（申报信息）</legend><div class="form-grid">
    ${input("论文标题", "title", p.title, "text", "required maxlength=500")}${input("会议 / 期刊", "venue", p.venue)}
    ${select("级别", "grade", grades, p.grade)}
    ${select("发表状态", "status", paperStatuses, p.status || "unknown")}
    ${select("论文类型", "paper_type", { long: "长文", short: "短文", findings: "Findings（降档）" }, p.paper_type)}
    ${select("本人署名", "role", paperRoles, p.role)}${input("共同第一作者人数（仅共同一作填写）", "cofirst_count", p.cofirst_count ?? "", "number", `min=2 max=30 step=1 ${p.role === "cofirst" ? "required" : ""}`)}
    ${input("第一作者完整单位", "first_author_affiliation", p.first_author_affiliation)}
    ${select("第一作者单位是否标注华东师范大学（本人申报）", "affiliation", { unknown: "尚未明确", ecnu: "标注华师大", other: "明确未标注华师大" }, p.affiliation || "unknown")}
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
  const values = Object.fromEntries(
    [...el.querySelectorAll("[name]")].map((x) => [
      x.name,
      x.type === "number"
        ? x.value === ""
          ? null
          : Number(x.value)
        : x.value.trim(),
    ]),
  );
  if (values.cofirst_count === null) delete values.cofirst_count;
  return values;
}

function archiveCounts(rows) {
  const counts = {
    patent_preliminary: 0,
    patent_application_only: 0,
    software_count: 0,
  };
  for (const { kind, prefill } of rows) {
    if (kind === "software_copyright" && prefill?.registered)
      counts.software_count++;
    if (kind !== "patent") continue;
    if (prefill?.patent_status === "applied") counts.patent_application_only++;
    if (
      ["preliminary", "published", "granted"].includes(prefill?.patent_status)
    )
      counts.patent_preliminary++;
  }
  return counts;
}

const achievementKey = (name) =>
  (name || "")
    .normalize("NFKC")
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]/gu, "");

function scholarshipSelection(root, draft) {
  const savedIds = new Set(draft.reference_ids || []);
  const linked = new Map();
  const editedCounts = new Set();
  const notice = root.querySelector("#assessment-prefill");
  let initial = true;

  root.querySelector("#assessment-base").addEventListener("input", (event) => {
    if (event.target.type === "number") editedCounts.add(event.target.name);
  });

  function unlink(item) {
    const link = linked.get(item);
    if (!link) return;
    linked.delete(item);
    for (const box of root.querySelectorAll("[name=reference_ids]:checked")) {
      if (link.ids.has(box.value)) box.click();
    }
  }
  root.addEventListener("change", ({ target }) => {
    const item = target.closest("[data-paper], [data-competition]");
    if (!item) return;
    if (target.name === "role" && item.hasAttribute("data-paper"))
      item.querySelector("[name=cofirst_count]").required =
        target.value === "cofirst";
    if (
      ["title", "name"].includes(target.name) &&
      linked.has(item) &&
      achievementKey(target.value) !== linked.get(item).key
    )
      unlink(item);
  });

  function syncCounts(rows) {
    if (initial) {
      const saved = archiveCounts(
        rows.filter((r) => savedIds.has(r.submission_id)),
      );
      for (const [name, count] of Object.entries(saved)) {
        const value = draft.form?.[name];
        if (value != null && value !== count) editedCounts.add(name);
      }
    }
    for (const [name, count] of Object.entries(archiveCounts(rows))) {
      if (!editedCounts.has(name)) root.elements.namedItem(name).value = count;
    }
  }

  function sync(rows) {
    syncCounts(rows);
    const notes = new Set();
    for (const [kind, name, render, label] of [
      ["paper", "title", paperFields, "论文"],
      ["competition", "name", competitionFields, "竞赛"],
    ]) {
      const container = root.querySelector(`#assessment-${kind}s`);
      const selected = new Map();
      for (const row of rows) {
        if (row.kind !== kind) continue;
        const key = achievementKey(row.prefill?.[name]);
        if (!key) {
          notes.add(`有${label}信息无法自动填写，请核对归档并手动添加。`);
          continue;
        }
        if (!selected.has(key)) selected.set(key, { key, ids: new Set(), row });
        selected.get(key).ids.add(row.submission_id);
      }

      const existing = new Map();
      for (const item of [...container.children]) {
        const key = achievementKey(item.querySelector(`[name=${name}]`).value);
        const link = linked.get(item);
        const next = selected.get(key);
        if (link && next && link.row.version_id === next.row.version_id) {
          link.ids = next.ids;
          selected.delete(key);
          continue;
        }
        if (link) {
          linked.delete(item);
          if (JSON.stringify(readGroup(item)) === link.archivedValues) {
            item.remove();
            continue;
          }
          notes.add(`已保留你修改过的${label}，如无需申报可移除。`);
        }
        existing.set(key, item);
      }
      for (const [key, link] of selected) {
        let item = existing.get(key);
        if (!item && container.children.length >= 50) {
          notes.add(`${label}已达 50 项上限，请减少勾选或移除多余的申报项。`);
          continue;
        }
        if (!item) {
          container.insertAdjacentHTML("beforeend", render(link.row.prefill));
          item = container.lastElementChild;
          link.archivedValues = JSON.stringify(readGroup(item));
        } else if (initial && savedIds.has(link.row.submission_id)) {
          const template = document.createElement("template");
          template.innerHTML = render(link.row.prefill);
          link.archivedValues = JSON.stringify(
            readGroup(template.content.firstElementChild),
          );
        }
        linked.set(item, link);
      }
    }
    initial = false;
    notice.textContent = [...notes].join(" ");
  }
  return { sync, unlink };
}

export async function editAssessment(raw, c) {
  if (raw.student_id !== c.me.id || !["draft", "returned"].includes(raw.status))
    throw Error("当前申报不可修改");
  if (raw.status === "draft") {
    const data = await c.api("/submissions/" + raw.id + "/assessment");
    if (data.publication_status === "published") throw Error("成绩已发布");
    if (data.publication_status === "ready_to_publish")
      throw Error("核对期已结束，无法首次填写申报。");
  }
  const scholarship = raw.kind === "scholarship",
    f = raw.draft.form || {};
  const task = c.state?.tasks?.find((t) => t.id === raw.task_id);
  const reqs = task?.requirements;
  const hasRefRule = Boolean(
    reqs &&
    (reqs.reference_kinds != null ||
      reqs.reference_start != null ||
      reqs.reference_end != null),
  );
  const scholarshipHint =
    task && !hasRefRule
      ? "本批次按申报表预评分，未填项按 0 分计。平均成绩不计入总分。"
      : "勾选归档后，系统会填入论文和竞赛信息，统计专利和已登记软著。手动修改的数量会保留。平均成绩不计入总分。";
  let lock = raw.lock_version,
    busy = false;
  let files = (raw.files || []).filter((x) =>
    raw.draft.file_ids.includes(x.id),
  );
  c.modal(
    "填写" + ASSESSMENT_LABELS[raw.kind],
    `<form id="assessment-edit"><div class="form-grid" id="assessment-base">
    ${input("材料标题", "title", f.title || ASSESSMENT_LABELS[raw.kind], "text", "required maxlength=200")}
    ${scholarship ? "" : input("年级 / 培养阶段", "grade_stage", f.grade_stage)}
    ${area(scholarship ? "申报概述" : "中期研究进展（可填写报告要点）", "summary", f.summary, true)}
    ${
      scholarship
        ? `${area("科研应用价值与影响力（单独计分）", "research_application", f.research_application)}${area("学生工作与社会服务（按学生自报计分，无需证明）", "student_service", f.student_service)}
      ${input("初审通过、公开或授权专利数", "patent_preliminary", f.patent_preliminary || 0, "number", "min=0 max=1000 step=1")}
      ${input("仅申请专利数（不含初审通过）", "patent_application_only", f.patent_application_only || 0, "number", "min=0 max=1000 step=1")}
      ${input("软件著作权数", "software_count", f.software_count || 0, "number", "min=0 max=1000 step=1")}`
        : area("下一阶段目标与计划", "plan", f.plan, true)
    }
    </div>
    <div id="assessment-references"></div>${
      scholarship
        ? `<p class="muted">${e(scholarshipHint)}归档中缺少的信息，请在下方补填。修改论文标题或赛事名称会取消原关联。</p><div role="status" id="assessment-prefill"></div><div id="assessment-papers">${(f.papers || []).map(paperFields).join("")}</div><button type="button" class="btn" id="add-assessment-paper">＋添加论文</button>
    <div id="assessment-competitions">${(f.competitions || []).map(competitionFields).join("")}</div><button type="button" class="btn" id="add-assessment-competition">＋添加竞赛</button>`
        : warning(
            "勾选的成果会随报告提交，无需在研究进展中逐项重填。请填写进展和计划，并上传报告。评分沿用年度报告的八项指标和权重，AI 写作提示不计分。",
          )
    }
    <h3>报告与附件</h3><p id="assessment-upload-rules">PDF / DOCX / JPG / PNG，每份不超过50 MB。扫描件无法识别时须人工查看原件。</p>
    <button type="button" class="btn" id="assessment-upload-trigger" aria-describedby="assessment-upload-rules">上传评审附件</button><input type="file" id="assessment-upload" accept=".pdf,.docx,.jpg,.jpeg,.png" multiple hidden aria-label="上传评审附件"><div id="assessment-files"></div>
    <div class="actions"><button class="btn" type="submit" value="save" formnovalidate>保存草稿</button><button class="btn primary" type="submit" value="submit">正式提交</button></div></form>`,
  );
  const root = document.querySelector("#assessment-edit");
  const dialog = document.querySelector("#dialog");
  const buildDraftPayload = () => {
    const form = readGroup(root.querySelector("#assessment-base"));
    if (scholarship) {
      form.papers = [...root.querySelectorAll("[data-paper]")].map(readGroup);
      form.competitions = [...root.querySelectorAll("[data-competition]")].map(
        readGroup,
      );
    }
    const referenceIds = refPanel.getSelectedIds();
    const payload = {
      expected_lock_version: lock,
      form,
      file_ids: files.map((x) => x.id),
      file_roles: Object.fromEntries(files.map((x) => [x.id, "other_proof"])),
    };
    if (referenceIds !== undefined) {
      payload.reference_ids = referenceIds;
    }
    return payload;
  };
  const selection = scholarship ? scholarshipSelection(root, raw.draft) : null;
  const refPanel = mountReferencePanel(
    root.querySelector("#assessment-references"),
    {
      submissionId: raw.id,
      kind: raw.kind,
      api: c.api,
      toast: c.toast,
      initialSelectedIds: raw.draft.reference_ids || [],
      onSelectionChange: selection?.sync,
      esc: e,
      saveDraft: async () => {
        if (busy) return false;
        toggle(true);
        try {
          const saved = await c.patch(
            "/submissions/" + raw.id + "/draft",
            buildDraftPayload(),
          );
          lock = saved.lock_version;
          return true;
        } finally {
          toggle(false);
        }
      },
      openCorrection: async (targetId) => {
        if (c.editRecord) await c.editRecord({ id: targetId });
        else await c.showRecord({ id: targetId });
      },
    },
  );
  dialog?.addEventListener("close", () => refPanel.destroy(), { once: true });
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
    if (remove && !busy) {
      const item = remove.closest("fieldset");
      item.remove();
      selection?.unlink(item);
    }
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
    if (event.target.id === "add-assessment-competition" && !busy) {
      if (root.querySelectorAll("[data-competition]").length >= 50)
        return c.toast("最多50项竞赛");
      document
        .querySelector("#assessment-competitions")
        .insertAdjacentHTML("beforeend", competitionFields());
    }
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
    if (formal && !files.length) {
      c.toast("请先上传申报表或报告附件");
      return;
    }
    if (formal && (!refPanel.isLoaded() || refPanel.isLoading())) {
      c.toast(
        refPanel.isLoading()
          ? "可引用成果正在加载，请等待加载完成后再正式提交（可先保存草稿）"
          : "可引用成果加载失败，为避免漏计分请先点击“刷新匹配”重试后再正式提交（可先保存草稿）",
      );
      return;
    }
    toggle(true);
    try {
      const saved = await c.patch(
        "/submissions/" + raw.id + "/draft",
        buildDraftPayload(),
      );
      lock = saved.lock_version;
      if (formal)
        await c.post("/submissions/" + raw.id + "/submit", {
          expected_lock_version: lock,
        });
      c.toast(formal ? "已提交，系统将自动计算预评分" : "草稿已保存");
      document.querySelector("#dialog").close();
      await c.refresh();
    } catch (err) {
      c.toast(err.message);
    } finally {
      toggle(false);
    }
  };
}

const SELF_REPORTED_FIELDS = new Set(["student_work", "social_service"]);
function formatScholarshipBasis(key, reason) {
  if (!SELF_REPORTED_FIELDS.has(key)) {
    return reason || "教师核定，详见复核意见";
  }
  const text = String(reason || "").trim();
  if (!text) return "按学生自报计分";
  if (text.includes("未填写")) {
    return text.includes("按学生自报计分") ? text : `按学生自报计分；${text}`;
  }
  const cleaned = text.replace(/[，,]?\s*需教师复核投入与角色。?$/, "");
  if (cleaned === "仅根据学生工作及社会服务栏计算") {
    return "按学生自报计分，无需证明";
  }
  if (cleaned.includes("按学生自报计分")) {
    return cleaned;
  }
  return `按学生自报计分；${cleaned}`;
}

export function scoreTable(result, schema) {
  if (!result) return "<p>尚未生成评分。请先正式提交材料。</p>";
  const scores = result.scores;
  const scoreHeaders = scores
    ? ["指标", "得分", "满分", "评分依据"]
    : ["指标", "信息完整度 + 目标达成度", "得分 / 满分 · 权重", "评分依据"];
  const rows = scores
    ? schema.scholarship_fields.map((f) =>
        row(
          [
            e(f.label),
            e(scores[f.key]),
            e(f.max),
            e(formatScholarshipBasis(f.key, result.reasons?.[f.key])),
          ],
          scoreHeaders,
        ),
      )
    : (result.dimensions || []).map((d) =>
        row(
          [
            e(d.name),
            `${e(d.information ?? "—")} / 40 + ${e(d.target ?? "—")} / 60`,
            `${e(d.score ?? "—")} / 100 · ${e(d.weight)}%`,
            `${e(d.basis)}${d.suggestion ? "<br>建议：" + e(d.suggestion) : ""}${d.cap < 100 ? "<br>封顶：" + e(d.cap) : ""}`,
          ],
          scoreHeaders,
        ),
      );
  const paperHeaders = ["标题", "单篇分", "计算过程"];
  return `<h3>${e(sources[result.source] || "评审结果")} · ${e(result.total ?? "待评分")}${result.total == null ? "" : " / 100"}</h3>${table(scoreHeaders, rows, "assessment-score-table")}
    ${(result.warnings || []).map(warning).join("")}${result.ai_writing_note ? warning("AI辅助写作风险提示（不计分）：" + result.ai_writing_note) : ""}
    ${
      (result.papers || []).length
        ? `<h4>论文计分明细</h4>${table(
            paperHeaders,
            result.papers.map((p) =>
              row([e(p.title), e(p.score), e(p.reason)], paperHeaders),
            ),
            "assessment-score-table",
          )}`
        : ""
    }`;
}

function assessmentError(message) {
  if (/JSON|返回字段|评分结构/.test(message))
    return "自动评分结果不完整，请重试或由教师核定。";
  if (/HTTP|网络连接中断/.test(message))
    return "评审服务暂时不可用，请稍后重试或由教师核定。";
  if (/^模型响应超时/.test(message))
    return "自动评审超时，请重试或由教师核定。";
  return /[\u4e00-\u9fff]/.test(message)
    ? message
    : "自动评审失败，请重试或由教师核定。";
}

export function assessmentStatus(agent, confirmed = false) {
  if (confirmed) return "教师已核定本次提交的评分。";
  if (!agent) return "尚未启动自动评审";
  if (agent.error || agent.assessment_error)
    return assessmentError(agent.error || agent.assessment_error);
  if (agent.status === "cancelled") return "自动评审已取消，可重新启动。";
  if (agent.status === "failed") return "自动评审失败，请重试或由教师核定。";
  if (agent.status === "queued")
    return "正在排队等待自动评审，结果将自动刷新。";
  if (agent.status === "running") {
    const stages = {
      parsing: "正在提取附件文字 / 识别扫描件",
      ocr: "正在识别扫描件图片文字",
      model_analysis: "正在准备自动评审",
      connecting: "正在连接评审服务",
      waiting_output: "正在等待评审结果",
      generating: "正在接收评审结果",
      validating: "正在校验评分事实和原文引用",
      repairing: "正在重新核对评审结果",
      network_retry: "评审服务连接中断，正在重试",
      model_timeout: "自动评审超时，正在更新状态",
    };
    return (
      (stages[agent.progress?.stage] || "正在处理评审材料") +
      "，结果将自动刷新。"
    );
  }
  if (agent.status !== "succeeded") return "评审状态待确认，请刷新结果。";
  if (agent.mode === "rules") return "已按评分规则预评，教师可逐项核定。";
  return "自动评审已完成，预评分仍需教师核定。";
}

function renderScoringFields(kind, schema, rules, baseResult, suggestion) {
  if (kind === "scholarship") {
    return schema.scholarship_fields
      .map((f) =>
        input(
          `${f.label}（0–${f.max}）`,
          f.key,
          baseResult?.scores?.[f.key] ?? suggestion?.scores?.[f.key] ?? "",
          "number",
          `required min=0 max=${f.max} step=0.1`,
        ),
      )
      .join("");
  }
  return schema.annual_dimensions
    .map((name) => {
      const d =
        baseResult?.dimensions?.find((x) => x.name === name) ||
        suggestion?.dimensions?.find((x) => x.name === name) ||
        {};
      const targetStatus =
        d.target_status ||
        suggestion?.facts?.find((f) => f.name === name)?.target_status ||
        "待核验";
      return `<fieldset data-score-dimension="${e(name)}" class="full assessment-item"><legend>${e(name)} · 权重${e(rules.weights[name])}%</legend><div class="form-grid">
        ${input("信息完整度（0–40）", "information", d.information ?? "", "number", "required min=0 max=40 step=0.1")}${input("目标达成度（0–60）", "target", d.target ?? "", "number", "required min=0 max=60 step=0.1")}
        ${select("目标核验状态", "target_status", Object.fromEntries(["达标", "部分达标", "未达标", "待核验", "未体现", "信息不足"].map((x) => [x, x])), targetStatus)}
        ${area("评分依据", "basis", d.basis || "", true)}${area("修改建议", "suggestion", d.suggestion || "")}</div></fieldset>`;
    })
    .join("");
}

function readScoringPayload(formEl, kind, schema) {
  const fd = new FormData(formEl);
  if (kind === "scholarship") {
    return {
      scores: Object.fromEntries(
        schema.scholarship_fields.map((f) => [f.key, Number(fd.get(f.key))]),
      ),
    };
  }
  return {
    dimensions: [...formEl.querySelectorAll("[data-score-dimension]")].map(
      (el) => ({
        name: el.dataset.scoreDimension,
        ...readGroup(el),
      }),
    ),
  };
}

async function loadAppeals(submissionId, c) {
  try {
    const res = await c.api(
      "/submissions/" + encodeURIComponent(submissionId) + "/assessment/appeal",
    );
    return {
      ok: true,
      version_id: res?.version_id || null,
      can_appeal: Boolean(res?.can_appeal),
      can_resolve: Boolean(res?.can_resolve),
      appeals: Array.isArray(res?.appeals) ? res.appeals : [],
      error: null,
    };
  } catch (err) {
    if (err?.status === 404) {
      return {
        ok: true,
        version_id: null,
        can_appeal: false,
        can_resolve: false,
        appeals: [],
        error: null,
      };
    }
    return {
      ok: false,
      version_id: null,
      can_appeal: false,
      can_resolve: false,
      appeals: [],
      error: err?.message || "无法加载历史复核记录",
    };
  }
}

function renderAppealHistory(
  appeals,
  schema,
  versionNumbers,
  currentVersionId,
) {
  if (!appeals.length) return "";
  const hasHistoricalAppeal = appeals.some(
    (appeal) => !isCurrentVersionAppeal(appeal, currentVersionId),
  );
  return `<div class="assessment-appeal-list">${appeals
    .map((appeal) => {
      const isCurrent = isCurrentVersionAppeal(appeal, currentVersionId);
      const pending = isAppealPending(appeal);
      const changed = !pending && didAppealChangeScore(appeal);
      const versionLabel = formatAppealVersionLabel(
        appeal,
        versionNumbers,
        currentVersionId,
        hasHistoricalAppeal,
      );
      const versionBadge = versionLabel
        ? `<span class="badge gray">${e(versionLabel)}</span>`
        : "";
      const badge = pending
        ? `<span class="badge ${isCurrent ? "red" : "gray"}">${isCurrent ? "待教师处理" : "历史未处理"}</span>`
        : changed
          ? `<span class="badge blue">已改分</span>`
          : `<span class="badge gray">维持原判</span>`;
      const originalTotal = appeal.original_result?.total;
      const updatedTotal = appeal.updated_result?.total;
      const scoreSummary =
        originalTotal != null || updatedTotal != null
          ? `<p class="muted">原核定总分：${e(originalTotal ?? "—")}${
              pending
                ? ""
                : changed
                  ? ` → 改分后总分：<strong>${e(updatedTotal ?? "—")}</strong>`
                  : " · 结论：维持原核定分数"
            }</p>`
          : "";
      const detailCompare =
        appeal.original_result || appeal.updated_result
          ? `<details><summary>查看申诉前后分项明细</summary>${
              appeal.original_result
                ? `<h4>原核定结果</h4>${scoreTable(appeal.original_result, schema)}`
                : ""
            }${
              appeal.updated_result
                ? `<h4>申诉处理后结果</h4>${scoreTable(appeal.updated_result, schema)}`
                : ""
            }</details>`
          : "";
      return `<article class="assessment-appeal-card${pending && isCurrent ? " is-pending" : ""}">
        <div class="assessment-appeal-head">
          <span class="assessment-appeal-badges" style="display:inline-flex;flex-wrap:wrap;align-items:center;gap:6px">${versionBadge}${badge}</span>
          ${appeal.created_at ? `<span class="muted">${e(formatTime(appeal.created_at))}</span>` : ""}
        </div>
        <p><strong>申诉理由：</strong>${e(appeal.reason)}</p>
        ${scoreSummary}
        ${appeal.response ? `<p><strong>教师处理意见：</strong>${e(appeal.response)}</p>` : ""}
        ${detailCompare}
      </article>`;
    })
    .join("")}</div>`;
}

export async function openAssessment(raw, c) {
  const [data, schema, appealData] = await Promise.all([
    c.api("/submissions/" + raw.id + "/assessment"),
    c.api("/assessments/schema"),
    loadAppeals(raw.id, c),
  ]);
  const current = data.current_review;
  const confirmed = (review) =>
    Boolean(review && review.conclusion !== "returned");
  const suggestion = data.suggestion;
  const display = data.result;
  const versionNumbers = new Map(
    (raw.versions || []).map((v) => [v.id, v.number]),
  );
  const versionLabels = new Map(
    (raw.versions || []).map((v) => [v.id, submissionLabel(v.number)]),
  );
  const version = raw.versions?.find((v) => v.id === data.version_id);
  const frozenRefs = version?.snapshot?.references || [];
  const form = (version?.snapshot || version)?.form || raw.draft?.form || {};
  const currentFileIds =
    version?.snapshot?.file_ids || raw.draft?.file_ids || [];
  const currentFiles = (raw.files || []).filter((f) =>
    currentFileIds.includes(f.id),
  );
  const owner = c.role === "student" && raw.student_id === c.me.id;
  const published = data.publication_status === "published";
  const editable =
    owner &&
    !published &&
    (raw.status === "returned" ||
      (raw.status === "draft" &&
        data.publication_status !== "ready_to_publish"));
  const canCorrect = owner && !published && data.can_correct && !editable;
  const title = form.title || ASSESSMENT_LABELS[raw.kind];
  const formLabels = {
    title: "材料标题",
    summary: raw.kind === "scholarship" ? "申报概述" : "中期研究进展",
    plan: "下一阶段目标与计划",
    grade_stage: "年级 / 培养阶段",
    research_application: "科研应用价值与影响力",
    student_service: "学生工作与社会服务",
    patent_preliminary: "初审通过、公开或授权专利数",
    patent_application_only: "仅申请专利数",
    software_count: "软件著作权数",
  };
  const statusLabel =
    owner && raw.status === "returned"
      ? "待修改申报"
      : owner && canCorrect
        ? "核对中"
        : statusNames[raw.status] || "状态待确认";
  const modelStatus =
    owner && published
      ? "成绩已发布，申报材料和评分不可修改。"
      : owner && raw.status === "returned"
        ? "请修改申报并重新提交，教师才能发布本批次成绩。"
        : owner && data.publication_status === "ready_to_publish"
          ? "核对期已结束，等待教师发布成绩。"
          : owner &&
              canCorrect &&
              display?.total != null &&
              data.agent?.status === "succeeded" &&
              !data.agent.assessment_error
            ? "请在核对期内确认评分依据和申报材料。"
            : assessmentStatus(data.agent, confirmed(current));
  const canRetry =
    raw.current_version_id &&
    !published &&
    (!owner ||
      data.agent?.error ||
      data.agent?.assessment_error ||
      ["failed", "cancelled"].includes(data.agent?.status));
  const canReview = !published && data.can_review;
  const canResolve = !published && appealData.can_resolve;
  const scoring = canReview
    ? renderScoringFields(raw.kind, schema, data.rules, suggestion, suggestion)
    : "";
  const evidenceItems = suggestion?.evidence?.length
    ? suggestion.evidence
    : display?.evidence?.length
      ? display.evidence
      : current?.result?.original_suggestion?.evidence || [];
  const effectiveAppealVersionId =
    appealData.version_id || data.version_id || raw.current_version_id;
  const currentVersionAppeals = appealData.appeals.filter((appeal) =>
    isCurrentVersionAppeal(appeal, effectiveAppealVersionId),
  );
  const pendingAppeal = currentVersionAppeals.find(isAppealPending) || null;
  const resolveReview =
    data.history.find(
      (review) => review.version_id === effectiveAppealVersionId,
    ) || current;
  const pendingVersionNum =
    pendingAppeal?.version_number ??
    (pendingAppeal?.version_id
      ? versionNumbers.get(pendingAppeal.version_id)
      : null);
  const pendingVersionTag =
    pendingVersionNum != null
      ? `（${submissionLabel(pendingVersionNum)}）`
      : "";
  const agentInProgress = ["queued", "running"].includes(data.agent?.status);
  const visibleReviewReasons = getManualReasons(
    data.review_reasons,
    agentInProgress,
  );
  const showAppealSection =
    appealData.error || appealData.appeals.length || appealData.can_appeal;
  const decisionJump = canReview
    ? { target: "#assessment-confirm", label: "前往教师核定", primary: true }
    : canResolve && pendingAppeal
      ? {
          target: "#assessment-appeal-resolve",
          label: "前往处理申诉",
          primary: true,
        }
      : appealData.appeals.length
        ? {
            target: "#assessment-appeal-section",
            label: "查看历史复核记录",
            primary: false,
          }
        : null;
  const resolveScoring =
    canResolve && pendingAppeal
      ? renderScoringFields(
          raw.kind,
          schema,
          data.rules,
          pendingAppeal.original_result || resolveReview?.result || display,
          suggestion,
        )
      : "";
  const appealSectionHtml = showAppealSection
    ? `<section id="assessment-appeal-section" class="assessment-appeal-section">
        <h3>历史复核记录</h3>
        ${
          appealData.error
            ? `<div class="callout amber">${e(appealData.error)} <button type="button" class="btn" data-retry-appeal>重试加载记录</button></div>`
            : ""
        }
        ${renderAppealHistory(
          appealData.appeals,
          schema,
          versionNumbers,
          effectiveAppealVersionId,
        )}
        ${
          owner && appealData.can_appeal
            ? '<form id="assessment-appeal-form" class="assessment-appeal-form"><h4>提交成绩申诉</h4><p class="muted">请说明需要复核的评分或材料依据，教师会在发布前处理申诉。</p><div class="form-grid">' +
              area("申诉理由", "reason", "", true) +
              '</div><div class="actions"><button type="submit" class="btn primary">提交申诉</button></div></form>'
            : ""
        }
        ${
          canResolve && pendingAppeal
            ? `<form id="assessment-appeal-resolve" class="assessment-appeal-form">
                <h4>处理待审申诉${e(pendingVersionTag)}</h4>
                <div class="callout amber">学生申诉理由：${e(pendingAppeal.reason)}</div>
                <div class="assessment-resolve-modes" role="radiogroup" aria-label="申诉处理方式">
                  <label><input type="radio" name="resolution_mode" value="uphold" checked> 维持原核定分数</label>
                  <label><input type="radio" name="resolution_mode" value="adjust"> 改分并重新核定</label>
                </div>
                <div class="form-grid" data-appeal-score-fields hidden>${resolveScoring}</div>
                <div class="form-grid">${area("申诉处理意见 / 裁定依据", "note", "", true)}</div>
                <label class="assessment-confirm-check"><input type="checkbox" name="confirmed" required>确认本次申诉处理结果</label>
                <div id="assessment-appeal-resolve-error" role="status" aria-live="polite"></div>
                <div class="actions"><button type="submit" class="btn primary" data-appeal-resolve-submit>确认维持原判</button></div>
              </form>`
            : ""
        }
      </section>`
    : "";
  c.modal(
    ASSESSMENT_LABELS[raw.kind] + " · 材料与结果",
    `<div class="assessment-detail-view"><p>${e(title)} · ${e(statusLabel)}</p>
    ${
      owner && display?.total != null
        ? `<div class="assessment-student-score"><strong>${published ? "发布成绩" : confirmed(current) ? "核定分" : "预评分"} ${e(display.total)} / 100</strong>
      ${data.publication_status === "reviewing" && data.review_deadline ? `<span>核对截止 ${e(beijingDateTime(data.review_deadline).replace("T", " "))}（北京时间 UTC+8）</span>` : ""}
      ${published && data.publish_note ? `<p>${e(data.publish_note)}</p>` : ""}
    </div>`
        : ""
    }
    <div id="assessment-progress" role="status" aria-live="polite">${owner ? e(modelStatus) : warning(modelStatus)}</div>
    ${owner ? "" : renderReviewReasons(visibleReviewReasons)}
    ${(data.agent?.parse_warnings || []).length ? warning("材料解析提示：" + data.agent.parse_warnings.join("；")) : ""}
    ${(data.agent?.ocr_pages || []).length ? `<details><summary>本机OCR识别了${e(data.agent.ocr_pages.length)}页，点击查看识别信息</summary><p>以下置信度是文字识别置信度，不是评分准确率；数字、姓名和论文标题请核对原件。</p>${data.agent.ocr_pages.map((p) => `<p>${e(currentFiles.find((f) => f.id === p.file_id)?.name || "附件")} · 第${e(p.page_number)}页 · ${e(p.characters)}字符 · 识别置信度${e(Math.round(p.confidence * 100))}%</p>`).join("")}</details>` : ""}
    <div class="actions">
      ${raw.task_id && !owner ? '<button type="button" class="btn" data-back-to-results>返回任务名单</button>' : ""}
      ${decisionJump ? `<button type="button" class="btn${decisionJump.primary ? " primary" : ""}" data-jump-target="${e(decisionJump.target)}">${e(decisionJump.label)}</button>` : ""}
      ${editable ? button("修改申报", "edit:" + raw.id) : ""}
      ${canCorrect ? '<button type="button" class="btn" data-assessment-correct>修改申报</button>' : ""}
      ${button("刷新结果", "record:" + raw.id)}
      ${canRetry ? button("启动 / 重试模型辅助审核", `assessment-retry:${raw.id}:${raw.current_version_id}`) : ""}
    </div>
    ${canCorrect || (editable && raw.current_version_id) ? '<p class="muted">修改申报后重新提交，系统会自动重算预评分。</p>' : ""}
    ${owner && display ? `<details class="assessment-basis"${confirmed(current) ? " open" : ""}><summary>查看评分依据、计算过程和材料来源</summary>` : ""}
    ${scoreTable(display, schema)}${current ? warning(`${conclusions[current.conclusion] || "结论待确认"}：${current.note}`) : ""}
    ${renderEvidenceList(evidenceItems, currentFiles)}
    <details><summary>查看本次提交内容</summary>${Object.entries(form)
      .filter(
        ([key, value]) =>
          Object.hasOwn(formLabels, key) && typeof value !== "object",
      )
      .map(([k, v]) => `<p><strong>${e(formLabels[k])}</strong><br>${e(v)}</p>`)
      .join("")}
    ${(form.papers || []).map((p) => `<p>${e(p.title)} · ${e(p.venue)} · ${e(grades[p.grade] || "级别待确认")} · ${e(paperStatuses[p.status] || "未说明")} · ${e(paperRoles[p.role] || "署名待确认")}${p.role === "cofirst" ? ` · 共同第一作者 ${e(p.cofirst_count ?? "待确认")} 人` : ""} · ${e(p.first_author_affiliation || "单位未填写")}<br>申报来源：${e(p.source_url || "未填写")}</p>`).join("")}
    ${(form.competitions || []).map((p) => `<p>竞赛：${e(p.name)} · ${e(competitionLevels[p.level] || "未说明")} / ${e(competitionAwards[p.award] || "未说明")} · ${e(competitionRoles[p.role] || "未说明")} · ${p.team_size == null ? "团队人数未填写" : `团队 ${e(p.team_size)} 人`}</p>`).join("")}</details>
    <h3>本次提交的附件原件</h3>${currentFiles.map((f) => `<p><a href="/api/v1/files/${encodeURIComponent(f.id)}/download">${e(f.name)}</a></p>`).join("")}
    ${frozenRefs.length ? `<h3>本次引用的成果</h3>${renderFrozenReferences(frozenRefs, { esc: e })}` : ""}
    ${current?.result?.original_suggestion ? `<details><summary>查看核定前预评分与逐项计算依据</summary>${scoreTable(current.result.original_suggestion, schema)}</details>` : ""}
    <details><summary>模型审核与原文依据（${e(jobLabels[data.agent?.status] || (data.agent ? "状态待确认" : "未启动"))}）</summary>${data.agent?.error ? warning(assessmentError(data.agent.error)) : ""}${data.agent?.assessment_error ? warning(assessmentError(data.agent.assessment_error)) : ""}${(data.agent?.checks || []).map((x) => `<p><strong>${e(reviewName(x.rule_id))}</strong> · ${e(reviewConclusions[x.conclusion] || "待核对")}<br>${e(reviewText(x.explanation))}</p>${(x.evidence || []).map((v) => `<blockquote>${e(v.quote)}</blockquote>`).join("")}`).join("")}</details>
    ${owner && display ? "</details>" : ""}
    ${
      canReview
        ? `<h3>教师核定</h3>${warning(
            raw.kind === "scholarship"
              ? "请确认分项分数；论文等可查证成果可对照附件或归档核对，学生工作与社会服务按学生自报计分。模型失败时可人工逐项评分，退回修改不要求填分。"
              : "请确认各项分数；模型失败时可人工逐项评分，退回修改不要求填分。中期考核核定后总分≥60为合格。",
          )}
      <form id="assessment-confirm"><div class="form-grid">${scoring}${area("复核意见 / 核定依据", "note", "", true)}</div><label class="assessment-confirm-check"><input type="checkbox" name="confirmed" required>确认本次核定分数</label><div class="actions"><button class="btn" type="submit" value="returned" formnovalidate>退回修改</button><button class="btn primary" type="submit" value="approved">核定分数并归档</button></div></form>`
        : ""
    }
    ${appealSectionHtml}
    <details><summary>历次评审（${data.history.length}）</summary>${data.history.map((h) => `<p>${e(versionLabels.get(h.version_id) || "历史提交")} · ${e(conclusions[h.conclusion] || "结论待确认")} · ${e(h.result.total ?? "—")}分<br>${e(h.note)}</p>`).join("")}</details></div>`,
  );
  const statusElement = document.querySelector("#assessment-progress");
  const dialog = document.querySelector("#dialog");
  focusDialogElement(dialog, null);
  const correctButton = dialog.querySelector("[data-assessment-correct]");
  if (correctButton) {
    let reopened = false;
    correctButton.onclick = async () => {
      if (
        !reopened &&
        !window.confirm(
          "确认开始更正申报？开始后，即使关闭页面，本批次成绩也将暂停发布。你需要重新提交材料，系统会重新评分。取消将保留当前申报和评分。",
        )
      )
        return;
      correctButton.disabled = true;
      try {
        if (!reopened) {
          await c.post("/submissions/" + raw.id + "/assessment/correct", {
            version_id: data.version_id,
            expected_lock_version: data.expected_lock_version,
          });
          reopened = true;
        }
        if (dialog.open && correctButton.isConnected) await c.editRecord(raw);
      } catch (err) {
        c.toast(err.message);
        correctButton.disabled = false;
      }
    };
  }
  const jumpBtn = dialog?.querySelector("[data-jump-target]");
  if (jumpBtn) {
    jumpBtn.onclick = () => {
      const target = dialog.querySelector(jumpBtn.dataset.jumpTarget);
      if (!target) return;
      target.scrollIntoView({ behavior: "smooth", block: "start" });
      const firstControl = target.querySelector(
        "input:not([disabled]):not([type=hidden]), textarea:not([disabled]), select:not([disabled]), button:not([disabled]), summary",
      );
      if (firstControl) {
        firstControl.focus({ preventScroll: true });
      } else {
        if (!target.hasAttribute("tabindex"))
          target.setAttribute("tabindex", "-1");
        target.focus({ preventScroll: true });
      }
    };
  }
  const backBtn = dialog.querySelector("[data-back-to-results]");
  if (backBtn && raw.task_id) {
    backBtn.onclick = async () => {
      if (backBtn.disabled) return;
      backBtn.disabled = true;
      try {
        await showAssessmentResults(raw.task_id, c, {
          focusSubmissionId: raw.id,
        });
      } catch (err) {
        c.toast(err.message);
        if (backBtn.isConnected) backBtn.disabled = false;
      }
    };
  }
  const retryAppealBtn = dialog.querySelector("[data-retry-appeal]");
  if (retryAppealBtn) {
    retryAppealBtn.onclick = async () => {
      if (retryAppealBtn.disabled) return;
      retryAppealBtn.disabled = true;
      try {
        await c.showRecord({ id: raw.id });
      } catch (err) {
        c.toast(err.message);
        if (retryAppealBtn.isConnected) retryAppealBtn.disabled = false;
      }
    };
  }
  const retry = dialog.querySelector('[data-action^="assessment-retry:"]');
  const active = (agent) => ["queued", "running"].includes(agent?.status);
  if (retry) retry.disabled = active(data.agent);
  let timer;
  let stopped = false;
  let dirty = false;
  ["#assessment-confirm", "#assessment-appeal-resolve"].forEach((sel) => {
    dialog.querySelector(sel)?.addEventListener("input", () => {
      dirty = true;
    });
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
      if (correctButton?.disabled) {
        timer = setTimeout(poll, 3000);
        return;
      }
      statusElement.textContent = assessmentStatus(
        latest.agent,
        confirmed(latest.current_review),
      );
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
  if (!published && active(data.agent)) timer = setTimeout(poll, 3000);
  const root = document.querySelector("#assessment-confirm");
  if (root)
    root.onsubmit = async (ev) => {
      ev.preventDefault();
      const outcome = ev.submitter.value,
        fd = new FormData(root);
      if (!String(fd.get("note") || "").trim())
        return c.toast("请填写复核意见");
      if (!fd.get("confirmed")) return c.toast("请确认本次核定分数");
      const body = {
        version_id: data.version_id || raw.current_version_id,
        expected_lock_version: raw.lock_version,
        outcome,
        note: fd.get("note"),
        scores: {},
        dimensions: [],
      };
      if (outcome === "approved") {
        Object.assign(body, readScoringPayload(root, raw.kind, schema));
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
  const resolveForm = dialog.querySelector("#assessment-appeal-resolve");
  if (resolveForm && pendingAppeal) {
    const scoreWrap = resolveForm.querySelector("[data-appeal-score-fields]");
    const submitBtn = resolveForm.querySelector("[data-appeal-resolve-submit]");
    const errBox = resolveForm.querySelector(
      "#assessment-appeal-resolve-error",
    );
    const modeRadios = [
      ...resolveForm.querySelectorAll('input[name="resolution_mode"]'),
    ];
    let resolveBusy = false;
    const syncResolveMode = () => {
      const mode =
        modeRadios.find((r) => r.checked)?.value === "adjust"
          ? "adjust"
          : "uphold";
      const adjust = mode === "adjust";
      if (scoreWrap) {
        scoreWrap.hidden = !adjust;
        scoreWrap
          .querySelectorAll("input, select, textarea")
          .forEach((el) => (el.disabled = !adjust || resolveBusy));
      }
      if (submitBtn) {
        submitBtn.textContent = adjust ? "确认改分并更新成绩" : "确认维持原判";
      }
    };
    modeRadios.forEach((radio) => {
      radio.onchange = () => {
        dirty = true;
        syncResolveMode();
      };
    });
    syncResolveMode();
    resolveForm.onsubmit = async (ev) => {
      ev.preventDefault();
      if (resolveBusy) return;
      const fd = new FormData(resolveForm);
      const mode = fd.get("resolution_mode") === "adjust" ? "adjust" : "uphold";
      const note = String(fd.get("note") || "").trim();
      if (!note) return c.toast("请填写申诉处理意见");
      if (!fd.get("confirmed")) return c.toast("请确认本次申诉处理结果");
      const body = {
        version_id: pendingAppeal.version_id || effectiveAppealVersionId,
        expected_lock_version: raw.lock_version,
        appeal_id: pendingAppeal.id,
        note,
      };
      if (mode === "adjust") {
        Object.assign(body, readScoringPayload(resolveForm, raw.kind, schema));
      }
      resolveBusy = true;
      if (errBox) errBox.innerHTML = "";
      resolveForm
        .querySelectorAll("button")
        .forEach((b) => (b.disabled = true));
      try {
        await c.post(
          "/submissions/" +
            encodeURIComponent(raw.id) +
            "/assessment/appeal/resolve",
          body,
        );
        await c.refresh();
        await c.showRecord({ id: raw.id });
        c.toast(
          mode === "adjust" ? "已改分并完成申诉处理" : "已维持原核定分数",
        );
      } catch (err) {
        const hint =
          err?.status === 409 ? "当前记录已更新，请点击“刷新结果”后再试。" : "";
        c.toast(err.message);
        if (errBox && errBox.isConnected) {
          errBox.innerHTML = warning(
            [err.message, hint].filter(Boolean).join(" "),
          );
        }
      } finally {
        resolveBusy = false;
        if (resolveForm.isConnected) {
          resolveForm
            .querySelectorAll("button")
            .forEach((b) => (b.disabled = false));
          syncResolveMode();
        }
      }
    };
  }
  const appealForm = dialog.querySelector("#assessment-appeal-form");
  if (appealForm) {
    appealForm.onsubmit = async (ev) => {
      ev.preventDefault();
      const submitButton = appealForm.querySelector("button[type=submit]");
      const reason = String(
        new FormData(appealForm).get("reason") || "",
      ).trim();
      if (!reason) return c.toast("请填写申诉理由");
      submitButton.disabled = true;
      try {
        await c.post(
          "/submissions/" + encodeURIComponent(raw.id) + "/assessment/appeal",
          {
            version_id:
              appealData.version_id ||
              data.version_id ||
              raw.current_version_id,
            expected_lock_version: raw.lock_version,
            reason,
          },
        );
        await c.refresh();
        await c.showRecord({ id: raw.id });
        c.toast("申诉已提交");
      } catch (err) {
        c.toast(err.message);
        if (submitButton.isConnected) submitButton.disabled = false;
      }
    };
  }
}
