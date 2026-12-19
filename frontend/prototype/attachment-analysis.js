import { KIND_LABELS, PATENT_FIELDS } from "./achievements-labels.js";

const POLL_INTERVAL_MS = 1200;

const FIELD_LABELS = {
  patent: Object.fromEntries(
    Object.entries(PATENT_FIELDS).filter(
      ([key]) => key !== "inventor_order" && key !== "patent_status",
    ),
  ),
  paper: {
    title: "论文题目",
    journal: "期刊 / 会议",
    publication_date: "发表日期",
    authors: "作者列表",
    author_order: "本人作者顺序",
    doi: "DOI",
  },
  competition: {
    competition_name: "竞赛名称",
    organizer: "主办方",
    award_level: "奖项",
    award_date: "获奖日期",
    team_members: "团队成员",
  },
  exchange: {
    activity_name: "活动名称",
    location_or_organizer: "主办单位 / 地点",
    activity_date: "活动 / 开始日期",
    end_date: "结束日期",
    presentation_title: "报告或海报题目",
  },
  software_copyright: {
    software_name: "软件全称",
    version: "软件版本号",
    copyright_holders: "著作权人",
    registration_number: "登记号",
    registration_date: "登记日期",
  },
  research_project: {
    project_name: "项目或课题名称",
    completion_date: "完成时间",
    period: "所属学年 / 周期",
    project_number: "项目编号",
    approving_institution: "批准机构",
    project_start_date: "项目开始日期",
    project_end_date: "项目结束日期",
  },
};

export const ACHIEVEMENT_KINDS = new Set(Object.keys(FIELD_LABELS));

const nameLists = new Set([
  "authors",
  "copyright_holders",
  "inventors",
  "team_members",
]);

function normalizeFieldValue(field, value) {
  if (nameLists.has(field)) {
    return String(value ?? "")
      .split(/[\r\n,，、;；]+/)
      .map((part) => part.trim())
      .filter(Boolean)
      .join("\n");
  }
  const raw = String(value ?? "").trim();
  if (field.endsWith("_date")) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(raw) || raw.startsWith("0000")) return "";
    const date = new Date(raw);
    return !Number.isNaN(date.getTime()) && date.toISOString().startsWith(raw)
      ? raw
      : "";
  }
  if (field === "author_order") {
    return /^[1-9]\d*$/.test(raw) ? raw : "";
  }
  return raw;
}

function normalizeComparable(field, value) {
  const normalized = normalizeFieldValue(field, value);
  if (field === "doi") {
    return normalized.replace(/^https?:\/\/doi\.org\//i, "").toLowerCase();
  }
  return normalized;
}

function valuesMatch(field, currentValue, candidateValue) {
  const current = normalizeComparable(field, currentValue);
  const candidate = normalizeComparable(field, candidateValue);
  return current !== "" && current === candidate;
}

function distinctValueCount(field, items) {
  return new Set(items.map((item) => normalizeComparable(field, item.value)))
    .size;
}

function distinctCandidates(field, items) {
  const seen = new Set();
  const unique = [];
  for (const item of items) {
    const key = normalizeComparable(field, item.value);
    if (seen.has(key)) continue;
    seen.add(key);
    unique.push(item);
  }
  return unique;
}

function formatCompactValue(value) {
  return String(value ?? "")
    .split(/\r?\n+/)
    .map((part) => part.trim())
    .filter(Boolean)
    .join("、");
}

function formatLocation(candidate) {
  if (/^[1-9]\d*$/.test(candidate.page_number))
    return `第 ${candidate.page_number} 页`;
  const paragraph = /^p-([1-9]\d*)$/.exec(candidate.paragraph_id);
  if (paragraph) return `第 ${paragraph[1]} 段`;
  return "附件原文";
}

function missingProofMessage(kind, form, files) {
  if (files.length > 0) return "";
  if (kind === "patent") return "提交前请上传至少一份专利证明材料。";
  if (kind === "paper") {
    return "尚未上传证明附件，提交前至少需上传一份证明或论文附件。";
  }
  if (kind === "software_copyright") {
    const status = form.querySelector('[name="registration_status"]')?.value;
    if (status === "registered") {
      return "已登记的软件著作权尚未上传证明附件，提交前至少需上传一份登记证书或证明附件。";
    }
    return "";
  }
  if (kind === "competition") {
    const url = form.querySelector('[name="publicity_url"]')?.value.trim();
    if (!url) {
      return "尚未上传证明附件，提交前需上传获奖证书等证明附件，或填写有效的公示链接。";
    }
    return "";
  }
  if (kind === "exchange") {
    return "尚未上传证明附件，提交前至少需上传一份参与证明附件。";
  }
  return "";
}

function fieldInput(form, field) {
  return form.querySelector(`[name="${CSS.escape(field)}"]`);
}

function isFieldEditable(el) {
  if (!el || el.disabled) return false;
  const wrap = el.closest("label");
  return !(wrap && (wrap.hidden || wrap.style.display === "none"));
}

export function createAttachmentAnalysis({
  form,
  panel,
  fileInput,
  kind,
  api,
  esc,
  getFiles,
  onStateChange,
}) {
  if (!form || !panel || !ACHIEVEMENT_KINDS.has(kind)) {
    return { syncFiles() {}, destroy() {} };
  }

  const fieldLabels = FIELD_LABELS[kind];
  const fieldOrder = Object.keys(fieldLabels);

  let destroyed = false;
  let isProgrammaticUpdate = false;
  let focusedEvidenceField = null;
  const results = new Map();
  const controllers = new Map();
  const timers = new Map();
  const ignored = new Set();
  const itemLookup = new Map();
  const initialFileIds = new Set(getFiles().map((f) => f.id));
  const uploadedFileIds = new Set();
  const userTouched = new Set();
  const confirmedFields = new Map();
  const autoFilled = new Map();
  const dismissedKinds = new Set();
  const expandedFields = new Set();
  const dialog = form.closest("dialog");

  const isActive = () =>
    !destroyed &&
    form.isConnected &&
    panel.isConnected &&
    (!dialog || dialog.open);

  const activeFileMap = () => new Map(getFiles().map((f) => [f.id, f]));

  const getFieldValue = (field) => fieldInput(form, field)?.value || "";

  const evidenceKey = (field, items) =>
    JSON.stringify([
      normalizeComparable(field, getFieldValue(field)),
      ...items.map((item) => item.key),
    ]);

  const syncFieldHighlight = (field) => {
    fieldInput(form, field)?.classList.toggle(
      "analysis-autofilled",
      autoFilled.has(field),
    );
  };

  const confirmField = (field) => {
    autoFilled.delete(field);
    userTouched.add(field);
    const activeItems = Array.from(itemLookup.values()).filter(
      (item) => item.field === field && !ignored.has(item.key),
    );
    confirmedFields.set(field, evidenceKey(field, activeItems));
    syncFieldHighlight(field);
  };

  const setFieldValueProgrammatically = (field, value) => {
    const el = fieldInput(form, field);
    if (!el || el.disabled) return false;
    isProgrammaticUpdate = true;
    try {
      el.value = value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    } finally {
      isProgrammaticUpdate = false;
    }
  };

  const withdrawAutoFill = (field) => {
    if (!autoFilled.has(field)) return;
    autoFilled.delete(field);
    setFieldValueProgrammatically(field, "");
    syncFieldHighlight(field);
  };

  const stopFile = (fileId) => {
    const timer = timers.get(fileId);
    if (timer !== undefined) {
      clearTimeout(timer);
      timers.delete(fileId);
    }
    const controller = controllers.get(fileId);
    if (controller) {
      controller.abort();
      controllers.delete(fileId);
    }
  };

  const fetchAnalysis = async (fileId) => {
    if (!isActive() || !activeFileMap().has(fileId) || controllers.has(fileId))
      return;
    const pendingTimer = timers.get(fileId);
    if (pendingTimer !== undefined) {
      clearTimeout(pendingTimer);
      timers.delete(fileId);
    }
    const controller = new AbortController();
    controllers.set(fileId, controller);
    try {
      const data = await api("/files/" + fileId + "/analysis", {
        signal: controller.signal,
      });
      controllers.delete(fileId);
      if (!isActive() || !activeFileMap().has(fileId)) return;
      results.set(fileId, {
        file_id: fileId,
        status: data?.status || "ready",
        error: data?.error || null,
        suggested_kind:
          typeof data?.suggested_kind === "string" ? data.suggested_kind : null,
        candidates: Array.isArray(data?.candidates) ? data.candidates : [],
      });
      if (data?.status === "queued" || data?.status === "running") {
        timers.set(
          fileId,
          setTimeout(() => {
            timers.delete(fileId);
            fetchAnalysis(fileId);
          }, POLL_INTERVAL_MS),
        );
      }
      render();
    } catch {
      controllers.delete(fileId);
      if (
        controller.signal.aborted ||
        !isActive() ||
        !activeFileMap().has(fileId)
      )
        return;
      results.set(fileId, {
        file_id: fileId,
        status: "error",
        error: "暂时无法获取识别结果，请手动核对，不影响直接提交。",
        suggested_kind: null,
        candidates: [],
      });
      render();
    }
  };

  const collectAnalysis = (files) => {
    const pendingFiles = [];
    const failedFiles = [];
    const grouped = new Map();
    const suggestedKinds = new Map();
    itemLookup.clear();

    for (const file of files) {
      const res = results.get(file.id);
      if (!res || res.status === "queued" || res.status === "running") {
        pendingFiles.push(file);
        continue;
      }
      if (res.status !== "ready") {
        failedFiles.push({ file, error: res.error });
        continue;
      }

      const wrongKind = Boolean(
        res.suggested_kind && res.suggested_kind !== kind,
      );
      if (wrongKind && ACHIEVEMENT_KINDS.has(res.suggested_kind)) {
        const names = suggestedKinds.get(res.suggested_kind) || [];
        names.push(file.name);
        suggestedKinds.set(res.suggested_kind, names);
      }

      for (const candidate of res.candidates) {
        const field = candidate?.field;
        if (
          !fieldOrder.includes(field) ||
          !isFieldEditable(fieldInput(form, field))
        )
          continue;
        const normalizedValue = normalizeFieldValue(field, candidate.value);
        if (!normalizedValue) continue;
        const quote = String(candidate.quote || "").trim();
        const location = formatLocation(candidate);
        const autoFill =
          !wrongKind &&
          field !== "author_order" &&
          quote !== "" &&
          candidate.auto_fill === true;
        const key = JSON.stringify([
          field,
          file.id,
          normalizedValue,
          quote || normalizedValue,
          location,
        ]);
        const list = grouped.get(field) || [];
        const existing = list.find((item) => item.key === key);
        if (existing) {
          if (autoFill) existing.autoFill = true;
          continue;
        }
        const entry = {
          key,
          field,
          fileId: file.id,
          fileName: file.name,
          value: normalizedValue,
          quote: quote || normalizedValue,
          location,
          autoFill,
        };
        list.push(entry);
        grouped.set(field, list);
        itemLookup.set(key, entry);
      }
    }

    return { pendingFiles, failedFiles, grouped, suggestedKinds };
  };

  const reconcileAutoFill = (pendingFiles, grouped) => {
    for (const [field, value] of Array.from(autoFilled.entries())) {
      const currentValue = getFieldValue(field);
      if (!valuesMatch(field, currentValue, value)) {
        autoFilled.delete(field);
        userTouched.add(field);
        syncFieldHighlight(field);
        continue;
      }
      const items = grouped.get(field) || [];
      const hasConflict = distinctValueCount(field, items) > 1;
      const stillSupported = items.some(
        (item) =>
          item.autoFill &&
          !ignored.has(item.key) &&
          valuesMatch(field, value, item.value),
      );
      if (hasConflict || !stillSupported) {
        withdrawAutoFill(field);
      }
    }

    if (pendingFiles.length > 0 || uploadedFileIds.size === 0) return;

    for (const field of fieldOrder) {
      if (userTouched.has(field) || autoFilled.has(field)) continue;
      if (!isFieldEditable(fieldInput(form, field))) continue;
      if (getFieldValue(field).trim() !== "") continue;

      const items = grouped.get(field) || [];
      if (distinctValueCount(field, items) !== 1) continue;

      const autoCandidate = items.find(
        (item) =>
          item.autoFill &&
          !ignored.has(item.key) &&
          uploadedFileIds.has(item.fileId),
      );
      if (!autoCandidate) continue;

      if (setFieldValueProgrammatically(field, autoCandidate.value)) {
        autoFilled.set(field, autoCandidate.value);
        syncFieldHighlight(field);
      }
    }
  };

  const getAdoptableBatch = (orderedFields, grouped, pendingFiles) => {
    if (pendingFiles.length > 0) return [];
    const batch = [];
    for (const field of orderedFields) {
      if (!isFieldEditable(fieldInput(form, field))) continue;
      if (getFieldValue(field).trim() !== "") continue;
      const items = grouped.get(field) || [];
      if (distinctValueCount(field, items) !== 1) continue;
      const firstActive = items.find(
        (item) => item.autoFill && !ignored.has(item.key),
      );
      if (!firstActive) continue;
      batch.push(firstActive);
    }
    return batch;
  };

  const buildFieldState = (field, items) => {
    const currentValue = getFieldValue(field);
    const currentTrimmed = currentValue.trim();
    const editable = isFieldEditable(fieldInput(form, field));
    const isSensitive = field === "author_order";
    const activeItems = items.filter((item) => !ignored.has(item.key));
    const allIgnored = activeItems.length === 0;
    const isAuto = autoFilled.has(field);
    const hasManualValue = currentTrimmed !== "" && !isAuto;
    const hasActiveConflict = distinctValueCount(field, activeItems) > 1;
    const isConfirmed =
      !allIgnored &&
      confirmedFields.get(field) === evidenceKey(field, activeItems);
    const unresolvedConflict = hasActiveConflict && !isConfirmed;
    const differingItems = activeItems.filter(
      (item) => !valuesMatch(field, currentValue, item.value),
    );
    const hasMatch = activeItems.some((item) =>
      valuesMatch(field, currentValue, item.value),
    );
    const hasMismatch =
      editable &&
      !allIgnored &&
      !isConfirmed &&
      ((hasManualValue && differingItems.length > 0) ||
        (currentTrimmed === "" && hasActiveConflict));
    const shouldCollapse =
      !unresolvedConflict &&
      !allIgnored &&
      !hasMismatch &&
      (isAuto || hasMatch || isConfirmed);

    return {
      field,
      items,
      activeItems,
      allIgnored,
      currentValue,
      currentTrimmed,
      editable,
      isSensitive,
      isAuto,
      hasManualValue,
      hasActiveConflict,
      isConfirmed,
      unresolvedConflict,
      differingItems,
      hasMatch,
      hasMismatch,
      shouldCollapse,
    };
  };

  const buildSummary = ({
    missingMsg,
    files,
    pendingFiles,
    failedFiles,
    orderedFields,
    autoCount,
    conflictCount,
    mismatchCount,
    confirmedCount,
  }) => {
    if (missingMsg) return "缺少证明附件";
    if (pendingFiles.length) {
      return `解析中（${files.length - pendingFiles.length}/${files.length}）`;
    }
    const parts = [];
    if (failedFiles.length) parts.push("部分附件未识别");
    if (orderedFields.length) {
      if (conflictCount) parts.push(`${conflictCount} 项冲突`);
      if (mismatchCount) parts.push(`${mismatchCount} 项待核对`);
      if (autoCount) parts.push(`已自动预填 ${autoCount} 项`);
      if (confirmedCount) parts.push(`已确认 ${confirmedCount} 项`);
      const accounted =
        conflictCount + mismatchCount + autoCount + confirmedCount;
      if (accounted === 0) {
        parts.push(`已提取 ${orderedFields.length} 项建议`);
      } else if (orderedFields.length > accounted) {
        parts.push(`共 ${orderedFields.length} 项`);
      }
    }
    if (parts.length > 0) return parts.join(" · ");
    return files.length ? "附件已解析" : "等待上传附件";
  };

  const syncInlineMismatches = (fieldStates) => {
    for (const field of fieldOrder) {
      const el = fieldInput(form, field);
      const existing = form.querySelector(
        `[data-analysis-mismatch="${CSS.escape(field)}"]`,
      );
      const state = fieldStates.get(field);
      el?.classList.toggle(
        "analysis-has-mismatch",
        Boolean(state?.hasMismatch),
      );
      if (!state || !state.hasMismatch || !el) {
        existing?.remove();
        continue;
      }

      const distinctDiffs = distinctCandidates(field, state.differingItems);
      const shownDiffs = distinctDiffs.slice(0, 2);
      const extraCount = distinctDiffs.length - shownDiffs.length;
      const heading = state.unresolvedConflict
        ? "多份附件冲突"
        : "与识别结果有差异";
      const currentText = formatCompactValue(state.currentValue) || "未填写";
      const sourceLines = shownDiffs
        .map(
          (item) =>
            `<span class="analysis-mismatch-pair"><span class="analysis-mismatch-tag">${esc(item.fileName)} · ${esc(item.location)}</span><span class="analysis-mismatch-val">${esc(formatCompactValue(item.value))}</span></span>`,
        )
        .join("");
      const moreHtml = extraCount
        ? `<span class="analysis-mismatch-more">另有 ${extraCount} 处不同来源</span>`
        : "";
      const adoptBtn =
        !state.unresolvedConflict && distinctDiffs.length === 1
          ? `<button type="button" class="linkbtn" data-inline-action="adopt" data-field="${esc(field)}" data-key="${esc(distinctDiffs[0].key)}">采用附件</button>`
          : "";
      const keepBtn = state.hasManualValue
        ? `<button type="button" class="linkbtn" data-inline-action="keep" data-field="${esc(field)}">保留当前</button>`
        : "";
      const jumpBtn = `<button type="button" class="linkbtn" data-inline-action="jump-evidence" data-field="${esc(field)}">查看依据</button>`;

      const html = `<div class="analysis-mismatch-head"><span class="analysis-mismatch-badge">${esc(heading)}</span><div class="analysis-mismatch-actions">${adoptBtn}${keepBtn}${jumpBtn}</div></div><div class="analysis-mismatch-compare"><span class="analysis-mismatch-pair"><span class="analysis-mismatch-tag">当前</span><span class="analysis-mismatch-val">${esc(currentText)}</span></span>${sourceLines}${moreHtml}</div>`;

      if (existing) {
        existing.innerHTML = html;
      } else {
        const node = document.createElement("div");
        node.className = "analysis-inline-mismatch";
        node.dataset.analysisMismatch = field;
        node.setAttribute("role", "note");
        node.innerHTML = html;
        const labelWrap = el.closest("label");
        if (labelWrap) {
          labelWrap.appendChild(node);
        } else {
          el.insertAdjacentElement("afterend", node);
        }
      }
    }
  };

  const focusFieldInput = (field) => {
    const target = fieldInput(form, field);
    if (!target) return;
    if (focusedEvidenceField === field) {
      focusedEvidenceField = null;
      render();
    }
    target.scrollIntoView?.({ block: "center" });
    target.focus();
  };

  const render = () => {
    if (!isActive()) return;
    const files = getFiles();
    const missingMsg = missingProofMessage(kind, form, files);
    const { pendingFiles, failedFiles, grouped, suggestedKinds } =
      collectAnalysis(files);

    reconcileAutoFill(pendingFiles, grouped);

    const orderedFields = fieldOrder.filter((field) => grouped.has(field));
    if (focusedEvidenceField && !grouped.has(focusedEvidenceField)) {
      focusedEvidenceField = null;
    }

    const fieldStates = new Map();
    for (const field of orderedFields) {
      fieldStates.set(field, buildFieldState(field, grouped.get(field)));
    }

    const adoptableBatch = getAdoptableBatch(
      orderedFields,
      grouped,
      pendingFiles,
    );
    let autoCount = 0;
    let conflictCount = 0;
    let mismatchCount = 0;
    let confirmedCount = 0;
    for (const state of fieldStates.values()) {
      if (state.isAuto) autoCount += 1;
      if (state.unresolvedConflict) conflictCount += 1;
      else if (state.hasMismatch) mismatchCount += 1;
      if (state.isConfirmed) confirmedCount += 1;
    }

    const summary = buildSummary({
      missingMsg,
      files,
      pendingFiles,
      failedFiles,
      orderedFields,
      autoCount,
      conflictCount,
      mismatchCount,
      confirmedCount,
    });

    const notices = [];
    if (missingMsg) {
      notices.push(
        `<div class="analysis-notice warn"><span>${esc(missingMsg)}</span><button type="button" class="linkbtn" data-analysis-action="upload">上传证明附件</button></div>`,
      );
    }
    for (const [suggestedKind, fileNames] of suggestedKinds.entries()) {
      if (dismissedKinds.has(suggestedKind)) continue;
      const targetLabel = KIND_LABELS[suggestedKind] || "";
      const currentLabel = KIND_LABELS[kind] || "";
      if (!targetLabel) continue;
      notices.push(
        `<div class="analysis-notice info" data-suggested-kind="${esc(suggestedKind)}"><span>检测到「${esc(fileNames.join("、"))}」更接近「${esc(targetLabel)}」，当前仍按「${esc(currentLabel)}」填写，不会自动切换。</span><button type="button" class="linkbtn" data-analysis-action="dismiss-kind" data-kind="${esc(suggestedKind)}">知道了</button></div>`,
      );
    }
    for (const item of failedFiles) {
      notices.push(
        `<div class="analysis-notice warn"><span>${esc(item.file.name)}：${esc(item.error || "未能识别文字，请手动核对或重新上传清晰原件，不影响直接提交。")}</span><button type="button" class="linkbtn" data-analysis-action="upload" data-replace="${esc(item.file.id)}">重新上传</button></div>`,
      );
    }
    if (pendingFiles.length) {
      notices.push(
        `<p class="analysis-hint">正在后台解析 ${esc(pendingFiles.map((f) => f.name).join("、"))}，可继续填写、保存草稿或直接提交。</p>`,
      );
    }

    const fieldCards = orderedFields
      .map((field) => {
        const state = fieldStates.get(field);
        const {
          items,
          activeItems,
          currentValue,
          editable,
          isSensitive,
          isAuto,
          isConfirmed,
          hasActiveConflict,
          unresolvedConflict,
          allIgnored,
          hasMatch,
          hasManualValue,
          hasMismatch,
          shouldCollapse,
        } = state;
        const isTargeted = focusedEvidenceField === field;

        const statusBadge = unresolvedConflict
          ? '<span class="badge amber">多份附件存在冲突</span>'
          : isAuto
            ? '<span class="badge analysis-badge-auto">已自动预填</span>'
            : allIgnored
              ? '<span class="badge gray">已忽略</span>'
              : isConfirmed
                ? '<span class="badge">已确认</span>'
                : hasMatch && !hasActiveConflict
                  ? '<span class="badge">已填写</span>'
                  : hasMismatch
                    ? '<span class="badge amber">与当前填写不同</span>'
                    : isSensitive
                      ? '<span class="badge amber">需手动确认</span>'
                      : '<span class="badge gray">待核对</span>';

        const returnBtn = isTargeted
          ? '<button type="button" class="linkbtn analysis-return-btn" data-analysis-action="return-field">返回填写处</button>'
          : "";
        const focusBtn =
          '<button type="button" class="linkbtn" data-analysis-action="focus">定位填写位置</button>';
        let headerTools = focusBtn;
        if (isAuto) {
          headerTools = `<button type="button" class="linkbtn" data-analysis-action="confirm-auto">确认保留</button><button type="button" class="linkbtn" data-analysis-action="undo-auto">撤销预填</button>${returnBtn}${focusBtn}`;
        } else if (hasMismatch && hasManualValue) {
          headerTools = `<button type="button" class="linkbtn" data-analysis-action="keep-current">保留当前</button>${returnBtn}${focusBtn}`;
        } else if (returnBtn) {
          headerTools = `${returnBtn}${focusBtn}`;
        }
        const headerActions = `<div class="analysis-field-tools">${headerTools}</div>`;

        const rows = items
          .map((item) => {
            const isIgnored = ignored.has(item.key);
            const isMatch = valuesMatch(field, currentValue, item.value);
            const isDiff = hasManualValue && !isMatch;
            const valueHtml = nameLists.has(field)
              ? `<pre class="analysis-value">${esc(item.value)}</pre>`
              : `<div class="analysis-value">${esc(item.value)}</div>`;
            let actionHtml = "";
            if (isIgnored) {
              actionHtml = `<span class="analysis-muted">已忽略</span><button type="button" class="linkbtn" data-analysis-action="restore" data-key="${esc(item.key)}">恢复</button>`;
            } else if (isAuto && isMatch) {
              actionHtml = `<span class="analysis-muted">已预填</span>`;
            } else if (!editable) {
              actionHtml = `<span class="analysis-muted">当前状态不可填</span><button type="button" class="linkbtn" data-analysis-action="ignore" data-key="${esc(item.key)}">忽略</button>`;
            } else {
              actionHtml = `<button type="button" class="btn analysis-btn" data-analysis-action="adopt" data-key="${esc(item.key)}"${isMatch ? " disabled" : ""}>${isMatch ? "已填写" : "采用"}</button><button type="button" class="linkbtn" data-analysis-action="ignore" data-key="${esc(item.key)}">忽略</button>`;
            }
            return `<div class="analysis-candidate${isIgnored ? " is-ignored" : ""}">
              <div class="analysis-candidate-main">
                ${valueHtml}
                <div class="analysis-meta"><span>${esc(item.fileName)} · ${esc(item.location)}</span>${isDiff && hasActiveConflict ? '<span class="analysis-diff">与当前填写不同</span>' : ""}</div>
                <blockquote class="analysis-quote">${esc(item.quote)}</blockquote>
              </div>
              <div class="analysis-actions">${actionHtml}</div>
            </div>`;
          })
          .join("");

        const conflictTip = unresolvedConflict
          ? '<div class="analysis-conflict-tip">多份附件提取结果不一致，请核对原文后选择采用或手动修改。</div>'
          : "";
        const currentStrip =
          hasManualValue && (!hasMatch || hasActiveConflict)
            ? `<div class="analysis-current"><span class="analysis-current-label">${isConfirmed ? "已确认内容" : "当前填写"}</span><span class="analysis-current-val">${esc(currentValue)}</span></div>`
            : "";

        let bodyHtml = "";
        if (shouldCollapse) {
          const primary = activeItems[0] || items[0];
          const sourceBrief = primary
            ? `${primary.fileName} · ${primary.location}`
            : "原文依据";
          const summaryText =
            isConfirmed && !hasMatch
              ? `已确认当前填写 · 查看原文依据（${items.length} 处）`
              : items.length > 1
                ? `查看原文依据（${items.length} 处） · ${sourceBrief} 等`
                : `查看原文依据 · ${sourceBrief}`;
          const openAttr =
            expandedFields.has(field) || isTargeted ? " open" : "";
          bodyHtml = `<details class="analysis-evidence-details" data-evidence-field="${esc(field)}"${openAttr}><summary class="analysis-evidence-summary">${esc(summaryText)}</summary>${currentStrip}${rows}</details>`;
        } else {
          bodyHtml = `${conflictTip}${currentStrip}${rows}`;
        }

        return `<div class="analysis-field${unresolvedConflict ? " has-conflict" : ""}${hasMismatch ? " has-mismatch" : ""}${isAuto ? " is-autofilled" : ""}${isConfirmed ? " is-confirmed" : ""}${isTargeted ? " is-targeted" : ""}" data-field="${esc(field)}">
          <div class="analysis-field-head">
            <div class="analysis-field-title"><strong>${esc(fieldLabels[field])}</strong>${statusBadge}</div>
            ${headerActions}
          </div>
          ${bodyHtml}
        </div>`;
      })
      .join("");

    const emptyHint =
      !fieldCards && !pendingFiles.length && !failedFiles.length && files.length
        ? `<p class="analysis-hint">已解析 ${files.length} 份附件，未找到可直接核对的信息，请手动填写。</p>`
        : !fieldCards && !missingMsg && !files.length
          ? '<p class="analysis-hint">上传附件后自动解析并在当前窗口提示核对，不会自动提交。</p>'
          : "";

    const adoptAllHtml = adoptableBatch.length
      ? `<button type="button" class="btn analysis-btn analysis-adopt-all" data-analysis-action="adopt-all">一键采用建议（${adoptableBatch.length}）</button>`
      : "";

    panel.innerHTML = `<div class="analysis-head"><div class="analysis-head-main"><strong>附件解析与核对</strong><span class="analysis-summary">${esc(summary)}</span></div>${adoptAllHtml}</div>${notices.join("")}${fieldCards ? `<div class="analysis-fields">${fieldCards}</div>` : ""}${emptyHint}`;

    syncInlineMismatches(fieldStates);

    onStateChange?.({
      fileCount: files.length,
      pendingCount: pendingFiles.length,
      failedCount: failedFiles.length,
      fieldCount: orderedFields.length,
      autoCount,
      conflictCount,
      mismatchCount,
      confirmedCount,
      summary,
    });
  };

  const syncFiles = ({ uploadedIds = [] } = {}) => {
    if (!isActive()) return;
    const files = getFiles();
    const activeIds = new Set(files.map((f) => f.id));

    for (const id of uploadedIds) {
      if (activeIds.has(id)) {
        uploadedFileIds.add(id);
        initialFileIds.delete(id);
      }
    }
    for (const file of files) {
      if (!initialFileIds.has(file.id)) {
        uploadedFileIds.add(file.id);
      }
    }
    for (const fileId of Array.from(uploadedFileIds)) {
      if (!activeIds.has(fileId)) uploadedFileIds.delete(fileId);
    }

    for (const fileId of new Set([
      ...results.keys(),
      ...timers.keys(),
      ...controllers.keys(),
    ])) {
      if (!activeIds.has(fileId)) {
        stopFile(fileId);
        results.delete(fileId);
      }
    }

    for (const file of files) {
      if (
        !results.has(file.id) &&
        !controllers.has(file.id) &&
        !timers.has(file.id)
      ) {
        results.set(file.id, {
          file_id: file.id,
          status: "queued",
          error: null,
          suggested_kind: null,
          candidates: [],
        });
        fetchAnalysis(file.id);
      }
    }
    render();
  };

  const onPanelClick = (event) => {
    const button = event.target.closest("[data-analysis-action]");
    if (!button || !panel.contains(button)) return;
    const action = button.dataset.analysisAction;
    if (action === "upload") {
      fileInput.dataset.replace = button.dataset.replace || "";
      fileInput?.click();
      return;
    }
    if (action === "dismiss-kind") {
      const targetKind = button.dataset.kind || "";
      if (targetKind) dismissedKinds.add(targetKind);
      render();
      return;
    }
    if (action === "adopt-all") {
      const { pendingFiles, grouped } = collectAnalysis(getFiles());
      const orderedFields = fieldOrder.filter((field) => grouped.has(field));
      const batch = getAdoptableBatch(orderedFields, grouped, pendingFiles);
      for (const item of batch) {
        if (setFieldValueProgrammatically(item.field, item.value)) {
          confirmField(item.field);
        }
      }
      render();
      return;
    }
    if (action === "focus" || action === "return-field") {
      const field = button.closest("[data-field]")?.dataset.field || "";
      focusFieldInput(field);
      return;
    }
    if (action === "confirm-auto") {
      const field = button.closest("[data-field]")?.dataset.field || "";
      if (field && autoFilled.has(field)) {
        confirmField(field);
        render();
      }
      return;
    }
    if (action === "keep-current") {
      const field = button.closest("[data-field]")?.dataset.field || "";
      if (field) {
        confirmField(field);
        if (focusedEvidenceField === field) focusedEvidenceField = null;
        render();
      }
      return;
    }
    if (action === "undo-auto") {
      const field = button.closest("[data-field]")?.dataset.field || "";
      if (field && autoFilled.has(field)) {
        withdrawAutoFill(field);
        userTouched.add(field);
        confirmedFields.delete(field);
        render();
      }
      return;
    }
    const key = button.dataset.key || "";
    if (action === "adopt") {
      const item = itemLookup.get(key);
      if (!item || !isFieldEditable(fieldInput(form, item.field))) return;
      if (setFieldValueProgrammatically(item.field, item.value)) {
        confirmField(item.field);
        if (focusedEvidenceField === item.field) focusedEvidenceField = null;
      }
      render();
      return;
    }
    if (action === "ignore") {
      const item = itemLookup.get(key);
      ignored.add(key);
      if (
        item &&
        autoFilled.has(item.field) &&
        valuesMatch(item.field, autoFilled.get(item.field), item.value)
      ) {
        withdrawAutoFill(item.field);
        userTouched.add(item.field);
      }
      render();
      return;
    }
    if (action === "restore") {
      const item = itemLookup.get(key);
      ignored.delete(key);
      if (item) confirmedFields.delete(item.field);
      render();
    }
  };

  const onPanelToggle = (event) => {
    const details = event.target;
    if (
      !(details instanceof HTMLElement) ||
      !details.matches("details[data-evidence-field]")
    )
      return;
    const field = details.dataset.evidenceField;
    if (!field) return;
    if (details.open) expandedFields.add(field);
    else expandedFields.delete(field);
  };

  const onFormClick = (event) => {
    if (panel.contains(event.target)) return;
    const mismatchBox = event.target.closest("[data-analysis-mismatch]");
    if (!mismatchBox || !form.contains(mismatchBox)) return;
    const button = event.target.closest("[data-inline-action]");
    if (!button) {
      event.preventDefault();
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    const action = button.dataset.inlineAction;
    const field =
      button.dataset.field || mismatchBox.dataset.analysisMismatch || "";
    if (!field) return;

    if (action === "adopt") {
      const item = itemLookup.get(button.dataset.key || "");
      if (!item || !isFieldEditable(fieldInput(form, item.field))) return;
      if (setFieldValueProgrammatically(item.field, item.value)) {
        confirmField(item.field);
        if (focusedEvidenceField === item.field) focusedEvidenceField = null;
      }
      render();
      return;
    }
    if (action === "keep") {
      confirmField(field);
      if (focusedEvidenceField === field) focusedEvidenceField = null;
      render();
      return;
    }
    if (action === "jump-evidence") {
      expandedFields.add(field);
      focusedEvidenceField = field;
      render();
      const card = panel.querySelector(`[data-field="${CSS.escape(field)}"]`);
      if (card) {
        card.setAttribute("tabindex", "-1");
        card.scrollIntoView?.({ block: "center" });
        card.focus();
      }
    }
  };

  const isProofField = (name) =>
    (kind === "software_copyright" && name === "registration_status") ||
    (kind === "competition" && name === "publicity_url");

  const onFormInput = (event) => {
    if (isProgrammaticUpdate || panel.contains(event.target)) return;
    const name = event.target?.name;
    if (!name) return;
    const isTrackedField = fieldOrder.includes(name);
    if (!isTrackedField && !isProofField(name)) return;
    if (isTrackedField) {
      userTouched.add(name);
      confirmedFields.delete(name);
      if (focusedEvidenceField === name) focusedEvidenceField = null;
      if (autoFilled.has(name)) {
        autoFilled.delete(name);
        syncFieldHighlight(name);
      }
    }
    render();
  };

  const destroy = () => {
    if (destroyed) return;
    destroyed = true;
    for (const fileId of new Set([...timers.keys(), ...controllers.keys()])) {
      stopFile(fileId);
    }
    for (const field of fieldOrder) {
      autoFilled.delete(field);
      syncFieldHighlight(field);
      fieldInput(form, field)?.classList.remove("analysis-has-mismatch");
    }
    form
      .querySelectorAll("[data-analysis-mismatch]")
      .forEach((node) => node.remove());
    panel.removeEventListener("click", onPanelClick);
    panel.removeEventListener("toggle", onPanelToggle, true);
    form.removeEventListener("click", onFormClick);
    form.removeEventListener("input", onFormInput);
  };

  panel.addEventListener("click", onPanelClick);
  panel.addEventListener("toggle", onPanelToggle, true);
  form.addEventListener("click", onFormClick);
  form.addEventListener("input", onFormInput);
  syncFiles();

  return { syncFiles, destroy };
}
