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
    const who = snap.name
      ? `${snap.name}（${snap.number || snap.submission_id}）`
      : snap.submission_id;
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
                : "当前状态不可批量确认";
      invalidations.push(`${who}：${reason}，已取消勾选`);
      continue;
    }
    if (freshEligible.version_id !== snap.version_id) {
      invalidations.push(`${who}：提交版本已更新，已取消勾选，请重新核对`);
      continue;
    }
    if (freshEligible.suggestion_id !== snap.suggestion_id) {
      invalidations.push(`${who}：预评分作业已更新，已取消勾选，请重新核对`);
      continue;
    }
    if (freshEligible.expected_lock_version !== snap.expected_lock_version) {
      invalidations.push(
        `${who}：记录状态锁版本已变化，已取消勾选，请重新核对`,
      );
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
    if (!isCurrent) return `V${num} · 历史版本`;
    return showCurrentTag ? `V${num} · 当前版` : `V${num}`;
  }
  return isCurrent ? "" : "历史版本";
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
function renderEvidenceList(evidence) {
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
          ${item.source ? `<span class="badge gray">${e(item.source)}</span>` : ""}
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
function summarizeBatchResponse(res, submittedItems, rowById) {
  const failed = [];
  if (Array.isArray(res?.failed)) {
    for (const item of res.failed) {
      const subId = item?.submission_id || item?.id;
      const matched = subId ? rowById.get(subId) : null;
      const who = matched
        ? `${matched.name}（${matched.number}）`
        : subId || "部分条目";
      failed.push(
        `${who}：${item?.detail || item?.error || item?.reason || "未通过确认"}`,
      );
    }
  } else if (Array.isArray(res?.errors)) {
    for (const item of res.errors) {
      if (typeof item === "string") failed.push(item);
      else {
        const subId = item?.submission_id || item?.id;
        const matched = subId ? rowById.get(subId) : null;
        const who = matched
          ? `${matched.name}（${matched.number}）`
          : subId || "部分条目";
        failed.push(
          `${who}：${item?.detail || item?.error || item?.reason || "未通过确认"}`,
        );
      }
    }
  } else if (Array.isArray(res?.results)) {
    for (const item of res.results) {
      if (
        item &&
        (item.ok === false || item.status === "failed" || item.error)
      ) {
        const subId = item.submission_id || item.id;
        const matched = subId ? rowById.get(subId) : null;
        const who = matched
          ? `${matched.name}（${matched.number}）`
          : subId || "部分条目";
        failed.push(
          `${who}：${item.detail || item.error || item.reason || "未通过确认"}`,
        );
      }
    }
  }
  const confirmedCount = Array.isArray(res?.confirmed)
    ? res.confirmed.length
    : typeof res?.confirmed_count === "number"
      ? res.confirmed_count
      : Math.max(0, submittedItems.length - failed.length);
  return { confirmedCount, failed };
}

const PAGE_META = {
  scholarship: {
    title: "奖学金评审",
    subtitle:
      "学生按任务申报论文、专利、竞赛及科研/服务信息，教师核定 40/40/20 分项成绩并生成任务内排名。",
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

export async function showAssessmentResults(taskId, c, options = {}) {
  const data = await c.api("/assessment-tasks/" + taskId + "/results");
  const isScholarship = data.kind === "scholarship";
  const isStaff = c.role !== "student";
  const rows = Array.isArray(data.rows) ? data.rows : [];
  const eligibleRows = rows.filter((r) => isBatchSelectable(r, c.role));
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
  const attentionCount = rows.filter(
    (r) =>
      !r.batch_eligible &&
      getManualReasons(r.review_reasons, isRowInProgress(r)).length > 0 &&
      r.status === "pending_review",
  ).length;
  const appealCount = rows.filter((r) => Boolean(r.appeal_pending)).length;
  const showBatchCol = isStaff && eligibleRows.length > 0;
  const headers = [];
  const cellLabels = [];
  if (showBatchCol) {
    headers.push({
      html: `<label class="assessment-check-target"><input type="checkbox" data-batch-select-all aria-label="全选可批量确认项"></label>`,
    });
    cellLabels.push("批量选择");
  }
  if (isScholarship) {
    headers.push("排名");
    cellLabels.push("排名");
  }
  const scoreHeader = isStaff ? "总分 / 预评分" : "总分";
  headers.push("学号 / 姓名", "状态", "结论", scoreHeader);
  cellLabels.push("学号 / 姓名", "状态", "结论", scoreHeader);
  if (isStaff) {
    headers.push("复核提示");
    cellLabels.push("复核提示");
  }
  headers.push("操作");
  cellLabels.push("操作");
  const summaryParts = [];
  if (isStaff) {
    summaryParts.push(`共 ${rows.length} 人`);
    if (eligibleRows.length)
      summaryParts.push(`可批量确认 ${eligibleRows.length} 项`);
    if (inProgressCount) summaryParts.push(`自动评审中 ${inProgressCount} 项`);
    if (attentionCount) summaryParts.push(`需单独核定 ${attentionCount} 项`);
    if (appealCount) summaryParts.push(`申诉待处理 ${appealCount} 项`);
  }
  const batchToolbar = showBatchCol
    ? `<form id="assessment-batch-confirm" class="assessment-batch-bar">
        <div class="assessment-batch-head">
          <strong>批量确认正常项</strong>
          <span class="muted">仅勾选无异常且已生成预评分的条目；异常项请点击右侧“单独核定”。</span>
          <div class="assessment-batch-quick">
            <button type="button" class="btn" data-batch-pick="all">全选可批量项（${eligibleRows.length}）</button>
            <button type="button" class="btn" data-batch-pick="none">清空选择</button>
          </div>
        </div>
        <div class="assessment-batch-controls">
          ${input("批量确认意见", "note", initialNote, "text", 'required maxlength="500" placeholder="如：同意按当前预评分批量核定"')}
          <button type="submit" class="btn primary" data-batch-submit disabled><span>批量确认已选（<span data-batch-count>0</span> 项）</span></button>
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
      ? `${initialNote ? "已保留批量确认意见；" : ""}${invalidations.length} 条原勾选项因状态或版本变化已自动取消勾选：`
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
    `<div class="assessment-results-view"><p>${e(data.scope_note)}</p>
    ${summaryParts.length ? `<p class="muted assessment-results-summary">${e(summaryParts.join(" · "))}</p>` : ""}
    ${feedbackBanner}
    ${batchToolbar}
    ${table(
      headers,
      rows.map((r) => {
        const inProgress = isRowInProgress(r);
        const manualReasons = getManualReasons(r.review_reasons, inProgress);
        const selectable = isBatchSelectable(r, c.role);
        const checked = selectable && retainedIds.has(r.submission_id);
        const badges = [];
        if (r.appeal_pending) {
          badges.push(`<span class="badge red">申诉待处理</span>`);
        }
        if (isStaff) {
          if (selectable) {
            badges.push(`<span class="badge">可批量确认</span>`);
          } else {
            if (inProgress) {
              badges.push(
                `<span class="badge blue">${r.assessment_status === "queued" ? "排队评审中" : "自动评审中"}</span>`,
              );
            }
            if (manualReasons.length) {
              badges.push(`<span class="badge amber">需单独核定</span>`);
            }
          }
        }
        const statusCell = `<div>${e(statusNames[r.status] || "待确认")}</div>${
          badges.length
            ? `<div class="assessment-badges">${badges.join("")}</div>`
            : ""
        }`;
        const scoreCell =
          r.total != null
            ? `<strong>${e(r.total)}</strong>${
                isStaff &&
                r.suggested_total != null &&
                r.suggested_total !== r.total
                  ? `<div class="muted">预评 ${e(r.suggested_total)}</div>`
                  : ""
              }`
            : isStaff && r.suggested_total != null
              ? `<span class="muted">预评 ${e(r.suggested_total)}</span>`
              : "—";
        const actionLabel =
          c.role === "student"
            ? "查看"
            : r.appeal_pending
              ? "处理申诉"
              : !selectable &&
                  manualReasons.length &&
                  r.status === "pending_review"
                ? "单独核定"
                : "查看 / 评分";
        const cells = [];
        if (showBatchCol) {
          cells.push(
            selectable
              ? `<label class="assessment-check-target"><input type="checkbox" data-batch-item value="${e(r.submission_id)}" aria-label="选择 ${e(r.name)}"${checked ? " checked" : ""}></label>`
              : `<span class="muted">—</span>`,
          );
        }
        if (isScholarship) cells.push(e(r.rank ?? "—"));
        cells.push(
          `<span class="assessment-person-cell"><span class="assessment-person-no">${e(r.number)}</span><span class="assessment-person-name">${e(r.name)}</span></span>`,
          statusCell,
          e(conclusions[r.conclusion] || "未核定"),
          scoreCell,
        );
        if (isStaff) {
          cells.push(
            manualReasons.length
              ? `<ul class="assessment-reasons-list">${manualReasons.map((item) => `<li>${e(item)}</li>`).join("")}</ul>`
              : inProgress
                ? `<span class="muted">等待自动评审完成，完成后可刷新核对</span>`
                : selectable
                  ? `<span class="muted">无异常，可批量确认</span>`
                  : `<span class="muted">—</span>`,
          );
        }
        cells.push(
          r.submission_id
            ? button(actionLabel, "record:" + r.submission_id)
            : "等待学生提交",
        );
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
    focusDialogElement(dialog, recordBtn || null);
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
  if (!batchForm) return;
  const master = dialog.querySelector("[data-batch-select-all]");
  const countEl = batchForm.querySelector("[data-batch-count]");
  const submitBtn = batchForm.querySelector("[data-batch-submit]");
  const feedbackEl = batchForm.querySelector("#assessment-batch-feedback");
  let busy = false;
  const syncSelection = () => {
    const checked = itemBoxes.filter((box) => box.checked);
    if (countEl) countEl.textContent = String(checked.length);
    if (submitBtn) submitBtn.disabled = busy || checked.length === 0;
    if (master) {
      master.checked =
        itemBoxes.length > 0 && checked.length === itemBoxes.length;
      master.indeterminate =
        checked.length > 0 && checked.length < itemBoxes.length;
    }
  };
  const setBusy = (value) => {
    busy = value;
    batchForm
      .querySelectorAll("button, input")
      .forEach((el) => (el.disabled = value));
    itemBoxes.forEach((box) => (box.disabled = value));
    if (master) master.disabled = value;
    if (!value) syncSelection();
  };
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
    const selectedIds = preserve.selectedSnapshots.map((s) => s.submission_id);
    if (!selectedIds.length) {
      c.toast("请先勾选可批量确认的条目");
      return;
    }
    const note = String(preserve.note || "").trim();
    if (!note) {
      c.toast("请填写批量确认意见");
      return;
    }
    const items = preserve.selectedSnapshots.map((r) => ({
      submission_id: r.submission_id,
      version_id: r.version_id,
      expected_lock_version: r.expected_lock_version,
      suggestion_id: r.suggestion_id,
    }));
    if (!items.length) {
      c.toast("当前没有可提交的批量确认条目，请刷新名单后重试");
      return;
    }
    if (feedbackEl) feedbackEl.innerHTML = "";
    setBusy(true);
    try {
      const res = await c.post(
        "/assessment-tasks/" + encodeURIComponent(taskId) + "/confirm-batch",
        { items, note },
      );
      const { confirmedCount, failed } = summarizeBatchResponse(
        res,
        items,
        rowById,
      );
      await c.refresh();
      if (failed.length) {
        const summary = `已批量确认 ${confirmedCount} 项，${failed.length} 项未确认，请核对后单独处理或重试。`;
        c.toast(summary);
        await showAssessmentResults(taskId, c, {
          preserve: { note, selectedSnapshots: [] },
          batchFeedback: { summary, details: failed },
        });
      } else {
        c.toast(`已批量确认 ${confirmedCount} 项评审结果`);
        await showAssessmentResults(taskId, c);
      }
    } catch (err) {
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
  const task = c.state?.tasks?.find((t) => t.id === raw.task_id);
  const reqs = task?.requirements;
  const hasRefRule = Boolean(
    reqs &&
    (reqs.reference_kinds != null ||
      reqs.reference_start != null ||
      reqs.reference_end != null),
  );
  const scholarshipHint = hasRefRule
    ? "本批次已配置成果引用规则：论文与竞赛需同名申报并选中有效归档，软著按已登记归档计数，手填专利由教师核定；学生工作与社会服务按学生自报计分，无需另附证明。平均成绩不计入总分。"
    : task
      ? "旧批次按表单申报预评分；学生工作与社会服务按学生自报计分，无需另附证明。平均成绩不计入总分，未填项按 0 分计。"
      : "已配置引用规则的批次：论文与竞赛需同名申报并选中归档，软著按已登记归档计，手填专利由教师核定；学生工作与社会服务按学生自报计分，无需另附证明。平均成绩不计入总分。";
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
    ${area(scholarship ? "申报概述" : "年度 / 中期研究进展（可将报告要点填在这里）", "summary", f.summary, true)}
    ${
      scholarship
        ? `${area("科研应用价值与影响力（单独计分）", "research_application", f.research_application)}${area("学生工作与社会服务（按学生自报计分，无需证明）", "student_service", f.student_service)}
      ${input("初审通过或授权专利数", "patent_preliminary", f.patent_preliminary || 0, "number", "min=0 max=1000 step=1")}
      ${input("仅申请专利数（不含初审通过）", "patent_application_only", f.patent_application_only || 0, "number", "min=0 max=1000 step=1")}
      ${input("软件著作权数", "software_count", f.software_count || 0, "number", "min=0 max=1000 step=1")}`
        : area("下一阶段目标与计划", "plan", f.plan, true)
    }
    </div>${
      scholarship
        ? `<p class="muted">${e(scholarshipHint)}</p><div id="assessment-papers">${(f.papers || []).map(paperFields).join("")}</div><button type="button" class="btn" id="add-assessment-paper">＋添加论文</button>
    <div id="assessment-competitions">${(f.competitions || []).map(competitionFields).join("")}</div><button type="button" class="btn" id="add-assessment-competition">＋添加竞赛</button>`
        : warning(
            "沿用年度报告八项指标与权重模板，上传报告即可；AI 写作提示不计分。",
          )
    }
    <h3>报告与附件</h3><p id="assessment-upload-rules">PDF / DOCX / JPG / PNG，每份不超过50 MB。扫描件无法识别时须人工查看原件。</p>
    <button type="button" class="btn" id="assessment-upload-trigger" aria-describedby="assessment-upload-rules">上传评审附件</button><input type="file" id="assessment-upload" accept=".pdf,.docx,.jpg,.jpeg,.png" multiple hidden aria-label="上传评审附件"><div id="assessment-files"></div>
    <div id="assessment-references"></div>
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
  const refPanel = mountReferencePanel(
    root.querySelector("#assessment-references"),
    {
      submissionId: raw.id,
      kind: raw.kind,
      api: c.api,
      toast: c.toast,
      initialSelectedIds: raw.draft.reference_ids || [],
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
  const scoreHeaders = ["指标", "得分 / 子分", "满分 / 权重", "依据"];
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

export function assessmentStatus(agent, confirmed = false) {
  if (confirmed) return "教师已核定本版本评分。";
  if (!agent) return "尚未启动自动评审";
  if (agent.error || agent.assessment_error)
    return agent.error || agent.assessment_error;
  if (agent.status === "cancelled") return "自动评审已取消，可重新启动。";
  if (agent.status === "failed") return "自动评审失败，请重试或由教师核定。";
  if (agent.status === "queued")
    return "正在排队等待自动评审，结果将自动刷新。";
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
      error: err?.message || "无法加载申诉记录",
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
  const currentReview = (assessment) =>
    assessment.history.find(
      (review) => review.version_id === assessment.version_id,
    );
  const current = currentReview(data);
  const confirmed = (review) =>
    Boolean(review && review.conclusion !== "returned");
  const suggestion = data.suggestion;
  const display = confirmed(current) ? current.result : suggestion;
  const versionNumbers = new Map(
    (raw.versions || []).map((v) => [v.id, v.number]),
  );
  const versionLabels = new Map(
    (raw.versions || []).map((v) => [v.id, `第 ${v.number} 版`]),
  );
  const version = raw.versions?.find((v) => v.id === raw.current_version_id);
  const frozenRefs = version?.snapshot?.references || [];
  const form = (version?.snapshot || version)?.form || raw.draft?.form || {};
  const currentFileIds =
    version?.snapshot?.file_ids || raw.draft?.file_ids || [];
  const currentFiles = (raw.files || []).filter((f) =>
    currentFileIds.includes(f.id),
  );
  const editable =
    raw.student_id === c.me.id && ["draft", "returned"].includes(raw.status);
  const modelStatus = assessmentStatus(data.agent, confirmed(current));
  const scoring = renderScoringFields(
    raw.kind,
    schema,
    data.rules,
    suggestion,
    suggestion,
  );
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
  const hasCurrentResolvedAppeal = currentVersionAppeals.some(
    (appeal) => !isAppealPending(appeal),
  );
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
    pendingVersionNum != null ? `（V${pendingVersionNum}）` : "";
  const agentInProgress = ["queued", "running"].includes(data.agent?.status);
  const visibleReviewReasons = getManualReasons(
    data.review_reasons,
    agentInProgress,
  );
  const showAppealSection = Boolean(
    appealData.error ||
    appealData.appeals.length ||
    appealData.can_appeal ||
    (appealData.can_resolve && pendingAppeal),
  );
  const decisionJump = data.can_review
    ? { target: "#assessment-confirm", label: "前往教师核定", primary: true }
    : appealData.can_resolve && pendingAppeal
      ? {
          target: "#assessment-appeal-resolve",
          label: "前往处理申诉",
          primary: true,
        }
      : appealData.can_appeal
        ? {
            target: "#assessment-appeal-section",
            label: hasCurrentResolvedAppeal ? "查看申诉记录" : "前往成绩申诉",
            primary: false,
          }
        : appealData.appeals.length
          ? {
              target: "#assessment-appeal-section",
              label: "查看申诉记录",
              primary: false,
            }
          : null;
  const resolveScoring =
    appealData.can_resolve && pendingAppeal
      ? renderScoringFields(
          raw.kind,
          schema,
          data.rules,
          pendingAppeal.original_result || resolveReview?.result || display,
          suggestion,
        )
      : "";
  const appealFormHtml = appealData.can_appeal
    ? `<form id="assessment-appeal-form" class="assessment-appeal-form">
        <p class="muted">如对当前核定分数或分项依据有异议，请说明具体情况；涉及论文等可查证成果时可注明对应附件位置。</p>
        <div class="form-grid">${area("申诉理由", "reason", "", true)}</div>
        <div id="assessment-appeal-error" role="status" aria-live="polite"></div>
        <div class="actions"><button type="submit" class="btn primary">提交申诉</button></div>
      </form>`
    : "";
  const appealSectionHtml = showAppealSection
    ? `<section id="assessment-appeal-section" class="assessment-appeal-section">
        <h3>成绩申诉与复核</h3>
        ${
          appealData.error
            ? `<div class="callout amber">${e(appealData.error)} <button type="button" class="btn" data-retry-appeal>重试加载申诉</button></div>`
            : ""
        }
        ${renderAppealHistory(
          appealData.appeals,
          schema,
          versionNumbers,
          effectiveAppealVersionId,
        )}
        ${
          appealData.can_appeal
            ? hasCurrentResolvedAppeal
              ? `<details class="assessment-repeat-appeal"><summary class="btn">再次申诉</summary>${appealFormHtml}</details>`
              : appealFormHtml
            : ""
        }
        ${
          appealData.can_resolve && pendingAppeal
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
    `<div class="assessment-detail-view"><p>${e(form.title || ASSESSMENT_LABELS[raw.kind])} · ${e(statusNames[raw.status])}</p>
    <div id="assessment-progress" role="status" aria-live="polite">${warning(modelStatus)}</div>
    ${renderReviewReasons(visibleReviewReasons)}
    ${(data.agent?.parse_warnings || []).length ? warning("材料解析提示：" + data.agent.parse_warnings.join("；")) : ""}
    ${(data.agent?.ocr_pages || []).length ? `<details><summary>本机OCR识别了${e(data.agent.ocr_pages.length)}页，点击查看识别信息</summary><p>以下置信度是文字识别置信度，不是评分准确率；数字、姓名和论文标题请核对原件。</p>${data.agent.ocr_pages.map((p) => `<p>${e(currentFiles.find((f) => f.id === p.file_id)?.name || "附件")} · 第${e(p.page_number)}页 · ${e(p.characters)}字符 · 识别置信度${e(Math.round(p.confidence * 100))}%</p>`).join("")}</details>` : ""}
    <div class="actions">${raw.task_id && c.role !== "student" ? '<button type="button" class="btn" data-back-to-results>返回任务名单</button>' : ""}${decisionJump ? `<button type="button" class="btn${decisionJump.primary ? " primary" : ""}" data-jump-target="${e(decisionJump.target)}">${e(decisionJump.label)}</button>` : ""}${editable ? button("修改 / 补充材料", "edit:" + raw.id) : ""}${button("刷新结果", "record:" + raw.id)}${raw.current_version_id ? button("启动 / 重试模型辅助审核", "ai:" + raw.id) : ""}</div>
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
    ${frozenRefs.length ? `<h3>引用成果（已固定版本）</h3>${renderFrozenReferences(frozenRefs, { esc: e })}` : ""}
    ${scoreTable(display, schema)}${current ? warning(`${conclusions[current.conclusion]}：${current.note}`) : ""}
    ${renderEvidenceList(evidenceItems)}
    ${current?.result?.original_suggestion ? `<details><summary>查看核定前预评分与逐项计算依据</summary>${scoreTable(current.result.original_suggestion, schema)}</details>` : ""}
    <details><summary>模型审核与原文依据（${e(jobLabels[data.agent?.status] || "未启动")}）</summary>${data.agent?.error ? warning(data.agent.error) : ""}${data.agent?.assessment_error ? warning(data.agent.assessment_error) : ""}${(data.agent?.checks || []).map((x) => `<p><strong>${e(reviewName(x.rule_id))}</strong> · ${e(reviewConclusions[x.conclusion] || "待核对")}<br>${e(reviewText(x.explanation))}</p>${(x.evidence || []).map((v) => `<blockquote>${e(v.quote)}</blockquote>`).join("")}`).join("")}</details>
    ${
      data.can_review
        ? `<h3>教师核定</h3>${warning(
            raw.kind === "scholarship"
              ? "请确认分项分数；论文等可查证成果可对照附件或归档核对，学生工作与社会服务按学生自报计分。模型失败时可人工逐项评分，退回修改不要求填分。"
              : "请确认各项分数；模型失败时可人工逐项评分，退回修改不要求填分。中期考核核定后总分≥60为合格。",
          )}
      <form id="assessment-confirm"><div class="form-grid">${scoring}${area("复核意见 / 核定依据", "note", "", true)}</div><label class="assessment-confirm-check"><input type="checkbox" name="confirmed" required>确认本次核定分数</label><div class="actions"><button class="btn" type="submit" value="returned" formnovalidate>退回修改</button><button class="btn primary" type="submit" value="approved">核定分数并归档</button></div></form>`
        : ""
    }
    ${appealSectionHtml}
    <details><summary>历次评审（${data.history.length}）</summary>${data.history.map((h) => `<p>${e(versionLabels.get(h.version_id) || "历史版本")} · ${e(conclusions[h.conclusion])} · ${e(h.result.total ?? "—")}分<br>${e(h.note)}</p>`).join("")}</details></div>`,
  );
  const statusElement = document.querySelector("#assessment-progress");
  const dialog = document.querySelector("#dialog");
  focusDialogElement(dialog, null);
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
  const retry = dialog.querySelector(`[data-action="ai:${raw.id}"]`);
  const active = (agent) => ["queued", "running"].includes(agent?.status);
  if (retry) retry.disabled = active(data.agent);
  let timer;
  let stopped = false;
  let dirty = false;
  [
    "#assessment-confirm",
    "#assessment-appeal-form",
    "#assessment-appeal-resolve",
  ].forEach((sel) => {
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
      statusElement.textContent = assessmentStatus(
        latest.agent,
        confirmed(currentReview(latest)),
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
  if (active(data.agent)) timer = setTimeout(poll, 3000);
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
  const appealForm = dialog.querySelector("#assessment-appeal-form");
  if (appealForm) {
    const errBox = appealForm.querySelector("#assessment-appeal-error");
    let appealBusy = false;
    appealForm.onsubmit = async (ev) => {
      ev.preventDefault();
      if (appealBusy) return;
      const fd = new FormData(appealForm);
      const reason = String(fd.get("reason") || "").trim();
      if (!reason) return c.toast("请填写申诉理由");
      appealBusy = true;
      if (errBox) errBox.innerHTML = "";
      appealForm
        .querySelectorAll("button, textarea")
        .forEach((el) => (el.disabled = true));
      try {
        await c.post(
          "/submissions/" + encodeURIComponent(raw.id) + "/assessment/appeal",
          {
            version_id: effectiveAppealVersionId,
            expected_lock_version: raw.lock_version,
            reason,
          },
        );
        await c.refresh();
        await c.showRecord({ id: raw.id });
        c.toast("申诉已提交，请等待教师处理");
      } catch (err) {
        const hint =
          err?.status === 409
            ? "当前记录版本已更新，请点击“刷新结果”后再试。"
            : "";
        c.toast(err.message);
        if (errBox && errBox.isConnected) {
          errBox.innerHTML = warning(
            [err.message, hint].filter(Boolean).join(" "),
          );
        }
      } finally {
        appealBusy = false;
        if (appealForm.isConnected) {
          appealForm
            .querySelectorAll("button, textarea")
            .forEach((el) => (el.disabled = false));
        }
      }
    };
  }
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
          err?.status === 409
            ? "当前记录版本已更新，请点击“刷新结果”后再试。"
            : "";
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
}
