import { KIND_LABELS } from "./achievements-labels.js";

export const ACHIEVEMENT_KINDS = new Set([
  "paper",
  "software_copyright",
  "research_project",
  "competition",
  "exchange",
]);

const POLL_INTERVAL_MS = 1200;

const PAPER_FIELDS = [
  ["title", "论文题目"],
  ["journal", "期刊 / 会议"],
  ["authors", "作者列表"],
  ["author_order", "本人作者顺序"],
  ["doi", "DOI"],
];

function normalizeFieldValue(field, value) {
  if (field === "authors") {
    return String(value ?? "")
      .split(/[\r\n,，、;；]+/)
      .map((part) => part.trim())
      .filter(Boolean)
      .join("\n");
  }
  const raw = String(value ?? "").trim();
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

function formatLocation(candidate) {
  if (candidate.page_number) return `第 ${candidate.page_number} 页`;
  if (candidate.paragraph_id) {
    return `第 ${String(candidate.paragraph_id).replace(/^p-/, "")} 段`;
  }
  return "附件原文";
}

function missingProofMessage(kind, form, files) {
  if (files.length > 0) return "";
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

  const fieldEntries = kind === "paper" ? PAPER_FIELDS : [];
  const fieldOrder = fieldEntries.map(([field]) => field);
  const fieldLabels = Object.fromEntries(fieldEntries);

  let destroyed = false;
  let isProgrammaticUpdate = false;
  const results = new Map();
  const controllers = new Map();
  const timers = new Map();
  const ignored = new Set();
  const itemLookup = new Map();
  const initialFileIds = new Set(getFiles().map((f) => f.id));
  const uploadedFileIds = new Set();
  const userTouched = new Set();
  const confirmedFields = new Set();
  const autoFilled = new Map();
  const dismissedKinds = new Set();
  const dialog = form.closest("dialog");

  const isActive = () =>
    !destroyed &&
    form.isConnected &&
    panel.isConnected &&
    (!dialog || dialog.open);

  const activeFileMap = () => new Map(getFiles().map((f) => [f.id, f]));

  const getFieldValue = (field) => fieldInput(form, field)?.value || "";

  const syncFieldHighlight = (field) => {
    fieldInput(form, field)?.classList.toggle(
      "analysis-autofilled",
      autoFilled.has(field),
    );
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
        error: "暂时无法获取识别结果，请手动核对。",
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
      if (res.status === "failed" || res.status === "error") {
        failedFiles.push({ file, error: res.error });
        continue;
      }
      if (res.status !== "ready") continue;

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
        if (!fieldOrder.includes(field) || !fieldInput(form, field)) continue;
        const normalizedValue = normalizeFieldValue(field, candidate.value);
        if (!normalizedValue) continue;
        const quote = String(candidate.quote || "").trim();
        const location = formatLocation(candidate);
        const autoFill = !wrongKind && candidate.auto_fill === true;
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
          hasQuote: quote !== "",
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
      if (field === "author_order") continue;
      if (userTouched.has(field) || autoFilled.has(field)) continue;
      if (!isFieldEditable(fieldInput(form, field))) continue;
      if (getFieldValue(field).trim() !== "") continue;

      const items = grouped.get(field) || [];
      if (distinctValueCount(field, items) !== 1) continue;

      const autoCandidate = items.find(
        (item) =>
          item.autoFill &&
          item.hasQuote &&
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
      if (field === "author_order") continue;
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

  const render = () => {
    if (!isActive()) return;
    const files = getFiles();
    const missingMsg = missingProofMessage(kind, form, files);
    const { pendingFiles, failedFiles, grouped, suggestedKinds } =
      collectAnalysis(files);

    reconcileAutoFill(pendingFiles, grouped);

    const orderedFields = fieldOrder.filter((field) => grouped.has(field));
    const adoptableBatch = getAdoptableBatch(
      orderedFields,
      grouped,
      pendingFiles,
    );
    const autoCount = orderedFields.filter((field) =>
      autoFilled.has(field),
    ).length;
    const conflictCount = orderedFields.filter(
      (field) => distinctValueCount(field, grouped.get(field) || []) > 1,
    ).length;

    const summary = missingMsg
      ? "缺少证明附件"
      : pendingFiles.length
        ? `解析中（${files.length - pendingFiles.length}/${files.length}）`
        : failedFiles.length
          ? "部分附件未识别"
          : conflictCount
            ? `已提取 ${orderedFields.length} 项 · ${conflictCount} 项冲突`
            : autoCount
              ? `已自动预填 ${autoCount} 项 · 共 ${orderedFields.length} 项`
              : orderedFields.length
                ? `已提取 ${orderedFields.length} 项建议`
                : files.length
                  ? "附件已解析"
                  : "等待上传附件";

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
        `<div class="analysis-notice warn"><span>${esc(item.file.name)}：${esc(item.error || "未能识别文字，请重新上传清晰原件。")}</span><button type="button" class="linkbtn" data-analysis-action="upload" data-replace="${esc(item.file.id)}">重新上传</button></div>`,
      );
    }
    if (pendingFiles.length) {
      notices.push(
        `<p class="analysis-hint">正在后台解析 ${esc(pendingFiles.map((f) => f.name).join("、"))}，可继续填写或保存草稿。</p>`,
      );
    }

    const fieldCards = orderedFields
      .map((field) => {
        const items = grouped.get(field);
        const currentValue = getFieldValue(field);
        const editable = isFieldEditable(fieldInput(form, field));
        const isSensitive = field === "author_order";
        const isAuto = autoFilled.has(field);
        const isConfirmed = confirmedFields.has(field);
        const hasConflict = distinctValueCount(field, items) > 1;
        const allIgnored = items.every((item) => ignored.has(item.key));
        const hasMatch = items.some((item) =>
          valuesMatch(field, currentValue, item.value),
        );
        const hasManualValue = currentValue.trim() !== "" && !isAuto;

        const statusBadge = hasConflict
          ? '<span class="badge amber">多份附件存在冲突</span>'
          : isAuto
            ? '<span class="badge analysis-badge-auto">已自动预填</span>'
            : allIgnored
              ? '<span class="badge gray">已忽略</span>'
              : hasMatch
                ? `<span class="badge">${isConfirmed ? "已确认" : "已填写"}</span>`
                : hasManualValue
                  ? '<span class="badge amber">与当前填写不同</span>'
                  : isSensitive
                    ? '<span class="badge amber">需手动确认</span>'
                    : '<span class="badge gray">待核对</span>';

        const headerActions = isAuto
          ? `<div class="analysis-field-tools"><button type="button" class="linkbtn" data-analysis-action="confirm-auto">确认保留</button><button type="button" class="linkbtn" data-analysis-action="undo-auto">撤销预填</button><button type="button" class="linkbtn" data-analysis-action="focus">定位字段</button></div>`
          : `<button type="button" class="linkbtn" data-analysis-action="focus">定位字段</button>`;

        const rows = items
          .map((item) => {
            const isIgnored = ignored.has(item.key);
            const isMatch = valuesMatch(field, currentValue, item.value);
            const isDiff = hasManualValue && !isMatch;
            const valueHtml =
              field === "authors"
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
                <div class="analysis-meta"><span>${esc(item.fileName)} · ${esc(item.location)}</span>${isDiff && hasConflict ? '<span class="analysis-diff">与当前填写不同</span>' : ""}</div>
                <blockquote class="analysis-quote">${esc(item.quote)}</blockquote>
              </div>
              <div class="analysis-actions">${actionHtml}</div>
            </div>`;
          })
          .join("");

        const conflictTip = hasConflict
          ? '<div class="analysis-conflict-tip">多份附件提取结果不一致，请核对原文后选择采用或手动修改。</div>'
          : "";
        const currentStrip =
          hasManualValue && (!hasMatch || hasConflict)
            ? `<div class="analysis-current"><span class="analysis-current-label">当前手填</span><span class="analysis-current-val">${esc(currentValue)}</span></div>`
            : "";

        return `<div class="analysis-field${hasConflict ? " has-conflict" : ""}${isAuto ? " is-autofilled" : ""}" data-field="${esc(field)}">
          <div class="analysis-field-head">
            <div class="analysis-field-title"><strong>${esc(fieldLabels[field])}</strong>${statusBadge}</div>
            ${headerActions}
          </div>
          ${conflictTip}
          ${currentStrip}
          ${rows}
        </div>`;
      })
      .join("");

    const emptyHint =
      !fieldCards && !pendingFiles.length && !failedFiles.length && files.length
        ? `<p class="analysis-hint">已解析 ${files.length} 份附件，未提取到可直接核对的字段，请手动填写。</p>`
        : !fieldCards && !missingMsg && !files.length
          ? '<p class="analysis-hint">上传附件后自动解析并在当前窗口提示核对，不会自动提交。</p>'
          : "";

    const adoptAllHtml = adoptableBatch.length
      ? `<button type="button" class="btn analysis-btn analysis-adopt-all" data-analysis-action="adopt-all">一键采用建议（${adoptableBatch.length}）</button>`
      : "";

    panel.innerHTML = `<div class="analysis-head"><div class="analysis-head-main"><strong>附件解析与核对</strong><span class="analysis-summary">${esc(summary)}</span></div>${adoptAllHtml}</div>${notices.join("")}${fieldCards ? `<div class="analysis-fields">${fieldCards}</div>` : ""}${emptyHint}`;
    onStateChange?.({
      fileCount: files.length,
      pendingCount: pendingFiles.length,
      failedCount: failedFiles.length,
      fieldCount: orderedFields.length,
      autoCount,
      conflictCount,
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
          autoFilled.delete(item.field);
          userTouched.add(item.field);
          confirmedFields.add(item.field);
          syncFieldHighlight(item.field);
        }
      }
      render();
      return;
    }
    if (action === "focus") {
      const field = button.closest("[data-field]")?.dataset.field || "";
      const target = fieldInput(form, field);
      if (target) {
        target.scrollIntoView?.({ block: "center" });
        target.focus();
      }
      return;
    }
    if (action === "confirm-auto") {
      const field = button.closest("[data-field]")?.dataset.field || "";
      if (field && autoFilled.has(field)) {
        autoFilled.delete(field);
        userTouched.add(field);
        confirmedFields.add(field);
        syncFieldHighlight(field);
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
        autoFilled.delete(item.field);
        userTouched.add(item.field);
        confirmedFields.add(item.field);
        syncFieldHighlight(item.field);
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
      ignored.delete(key);
      render();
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
    }
    panel.removeEventListener("click", onPanelClick);
    form.removeEventListener("input", onFormInput);
    dialog?.removeEventListener("close", destroy);
  };

  panel.addEventListener("click", onPanelClick);
  form.addEventListener("input", onFormInput);
  dialog?.addEventListener("close", destroy);
  syncFiles();

  return { syncFiles, destroy };
}
