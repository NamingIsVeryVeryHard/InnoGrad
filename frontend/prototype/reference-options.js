import { KIND_LABELS, submissionLabel } from "./achievements-labels.js";
import { achievementTitle } from "./achievements-ui.js";

export const REFERENCE_KINDS = [
  "paper",
  "patent",
  "software_copyright",
  "research_project",
  "competition",
  "exchange",
];

const defaultEsc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[c],
  );

const kindLabel = (kind) => KIND_LABELS[kind] || "其他成果";

const PANEL_COPY = {
  scholarship: {
    heading: "关联已认定成果",
    hint: "如任务要求引用成果，请勾选与申报名称相同的论文和竞赛归档。软件著作权按已登记的归档计数，专利请关联相应的归档材料。其他任务按申报表计分。补正材料归档后，请点击“刷新匹配”。",
  },
  midterm: {
    heading: "关联已认定成果",
    hint: "按任务规则匹配有效归档，提交后引用内容将固定。补正材料归档后，请点击“刷新匹配”。",
  },
  annual: {
    heading: "关联已认定成果",
    hint: "按任务周期匹配有效归档，提交后引用内容将固定。",
  },
};

export function renderTaskReferenceFields(esc = defaultEsc) {
  return `<fieldset class="full ref-task-config">
    <legend>可引用成果规则</legend>
    <p class="muted ref-task-help" id="task-ref-help">至少选择一项成果类别（默认全选）。起止日期留空时按统计周期年份匹配，填写时须成对。</p>
    <div class="checklist" role="group" aria-label="允许引用的成果类别">
      ${REFERENCE_KINDS.map(
        (kind) =>
          `<label><input type="checkbox" name="reference_kinds" value="${esc(kind)}" checked>${esc(kindLabel(kind))}</label>`,
      ).join("")}
    </div>
    <div class="ref-task-dates">
      <label>引用开始日期（选填）<input type="date" name="reference_start" aria-describedby="task-ref-help"></label>
      <label>引用结束日期（选填）<input type="date" name="reference_end" aria-describedby="task-ref-help"></label>
    </div>
  </fieldset>`;
}

export function readTaskReferenceConfig(formData) {
  const referenceKinds = formData
    .getAll("reference_kinds")
    .map((v) => String(v || "").trim())
    .filter((v) => REFERENCE_KINDS.includes(v));
  if (!referenceKinds.length) {
    throw Error("请至少选择一项可引用的成果类别");
  }
  const start = String(formData.get("reference_start") || "").trim();
  const end = String(formData.get("reference_end") || "").trim();
  if (Boolean(start) !== Boolean(end)) {
    throw Error("引用开始日期与结束日期需同时填写，或同时留空");
  }
  if (start && end && end < start) {
    throw Error("引用结束日期不能早于引用开始日期");
  }
  return {
    reference_kinds: referenceKinds,
    reference_start: start || null,
    reference_end: end || null,
  };
}

export function renderTaskReferenceSummary(requirements, esc = defaultEsc) {
  if (!requirements || typeof requirements !== "object") return "";
  const kinds = Array.isArray(requirements.reference_kinds)
    ? requirements.reference_kinds
    : null;
  const start = requirements.reference_start || null;
  const end = requirements.reference_end || null;
  if (!kinds && !start && !end) return "";
  const kindText = kinds
    ? kinds.length
      ? kinds.map((k) => kindLabel(k)).join("、")
      : "未启用成果引用"
    : "全部成果类别";
  const rangeText = start && end ? `${start} 至 ${end}` : "按统计周期年份";
  return `<p class="muted">可引用成果范围：${esc(kindText)} · 时间范围：${esc(rangeText)}</p>`;
}

function formatDateRange(start, end) {
  if (start && end) return `${start} 至 ${end}`;
  if (start) return `${start} 起`;
  if (end) return `截至 ${end}`;
  return "按任务周期匹配";
}

function resolveTargetVersion(raw, row) {
  const targetId = row?.version_id;
  if (!targetId || !Array.isArray(raw?.versions)) return null;
  const version = raw.versions.find((v) => v?.id === targetId);
  if (!version?.snapshot || typeof version.snapshot !== "object") return null;
  return version;
}

function sourceTitle(kind, form, fallbackTitle) {
  return achievementTitle(kind, form || {}) || fallbackTitle || "未命名成果";
}

function renderSourcePreview(preview, esc) {
  if (!preview) return "";
  if (preview.loading) {
    return `<section class="ref-source-preview" role="region" aria-label="引用来源详情" aria-busy="true">
      <div class="ref-source-head">
        <strong>正在加载来源详情…</strong>
        <button type="button" class="linkbtn" data-ref-close-source aria-label="关闭来源核对">关闭</button>
      </div>
    </section>`;
  }
  if (preview.error) {
    return `<section class="ref-source-preview is-error" role="region" aria-label="引用来源详情">
      <div class="ref-source-head">
        <strong>无法加载来源详情</strong>
        <button type="button" class="linkbtn" data-ref-close-source aria-label="关闭来源核对">关闭</button>
      </div>
      <p class="muted">${esc(preview.error)}</p>
    </section>`;
  }
  const { raw, row } = preview;
  const targetVersion = resolveTargetVersion(raw, row);
  if (!targetVersion) {
    const expectedVer = submissionLabel(row?.version_number, "");
    return `<section class="ref-source-preview is-error" role="region" aria-label="引用来源详情">
      <div class="ref-source-head">
        <strong>未找到所选归档材料${expectedVer ? `（${esc(expectedVer)}）` : ""}</strong>
        <button type="button" class="linkbtn" data-ref-close-source aria-label="关闭来源核对">关闭</button>
      </div>
      <p class="muted">请点击“刷新匹配”，重新核对归档材料。</p>
    </section>`;
  }
  const snapshot = targetVersion.snapshot;
  const form =
    snapshot.form && typeof snapshot.form === "object" ? snapshot.form : {};
  const fileIds = Array.isArray(snapshot.file_ids) ? snapshot.file_ids : [];
  const files = (Array.isArray(raw?.files) ? raw.files : []).filter((f) =>
    fileIds.includes(f.id),
  );
  const versionText = submissionLabel(
    targetVersion.number ?? row?.version_number,
  );
  const title = sourceTitle(raw?.kind || row?.kind, form, row?.title);
  const metaPairs = [
    ["成果类别", kindLabel(raw?.kind || row?.kind)],
    [
      "成果日期",
      row?.date ||
        (form.publication_status === "published"
          ? form.publication_date || "发表时间待核实"
          : form.acceptance_date || form.submission_date) ||
        form.registration_date ||
        form.completion_date ||
        form.project_end_date ||
        form.project_start_date ||
        form.award_date ||
        form.activity_date ||
        "未记录",
    ],
  ];
  if (form.journal) metaPairs.push(["期刊 / 会议", form.journal]);
  if (form.organizer) metaPairs.push(["主办方", form.organizer]);
  if (form.award_level) metaPairs.push(["奖项等级", form.award_level]);
  if (form.registration_number)
    metaPairs.push(["登记号", form.registration_number]);
  if (form.project_name) metaPairs.push(["所属项目", form.project_name]);
  return `<section class="ref-source-preview" role="region" aria-label="引用来源详情">
    <div class="ref-source-head">
      <div>
        <strong>来源核对：${esc(title)}</strong>
        <small class="muted"> · ${esc(versionText)}</small>
      </div>
      <button type="button" class="linkbtn" data-ref-close-source aria-label="关闭来源核对">关闭</button>
    </div>
    <dl class="ref-source-facts">
      ${metaPairs
        .map(
          ([label, value]) =>
            `<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>`,
        )
        .join("")}
    </dl>
    ${
      files.length
        ? `<div class="ref-source-files"><span>附件：</span>${files
            .map(
              (f) =>
                `<a href="/api/v1/files/${encodeURIComponent(f.id)}/download" target="_blank" rel="noopener">${esc(f.name)}</a>`,
            )
            .join("、")}</div>`
        : `<p class="muted">本次提交没有附件。</p>`
    }
  </section>`;
}

export function mountReferencePanel(
  container,
  {
    submissionId,
    kind = "annual",
    api,
    toast = () => {},
    initialSelectedIds = [],
    onSelectionChange,
    saveDraft,
    openCorrection,
    esc = defaultEsc,
  },
) {
  const copy = PANEL_COPY[kind] || PANEL_COPY.annual;
  const headingId = `ref-panel-heading-${String(submissionId || "draft").replace(/[^A-Za-z0-9_-]/g, "")}`;
  let destroyed = false;
  let loaded = false;
  let loading = false;
  let loadError = "";
  let statusMessage = "正在加载可引用成果…";
  let payload = null;
  let selectedIds = new Set(initialSelectedIds || []);
  const legacySelectedIds = new Set(initialSelectedIds || []);
  const uncheckedIds = new Set();
  let sourcePreview = null;
  let sourceSeq = 0;
  let optionsEpoch = 0;

  const currentEligibleRows = () =>
    Array.isArray(payload?.eligible) ? payload.eligible : [];
  const currentCorrectionRows = () =>
    Array.isArray(payload?.corrections) ? payload.corrections : [];
  const notifySelection = () =>
    onSelectionChange?.(
      currentEligibleRows().filter((row) => selectedIds.has(row.submission_id)),
    );

  const findRow = (id) =>
    currentEligibleRows().find((r) => r.submission_id === id) ||
    currentCorrectionRows().find((r) => r.submission_id === id) ||
    null;

  function render() {
    if (destroyed || !container || !container.isConnected) return;
    const kindsFromPayload = Array.isArray(payload?.kinds) ? payload.kinds : [];
    const eligible = currentEligibleRows();
    const corrections = currentCorrectionRows();
    const extraKinds = [...eligible, ...corrections]
      .map((r) => r.kind)
      .filter((k) => k && !kindsFromPayload.includes(k));
    const orderedKinds = [...kindsFromPayload, ...new Set(extraKinds)];
    const rangeText = payload
      ? formatDateRange(payload.start, payload.end)
      : "";

    let bodyHtml = "";
    if (!loaded && loading) {
      bodyHtml = `<p class="muted">正在按任务规则匹配已认定成果…</p>`;
    } else if (!loaded && loadError) {
      bodyHtml = `<div class="callout amber"><p>${esc(loadError)}。当前可先保存草稿（保留原有引用选择），正式提交前请点击“刷新匹配”重试。</p><button type="button" class="btn" data-ref-refresh>重新加载匹配</button></div>`;
    } else if (!orderedKinds.length) {
      bodyHtml = `<p class="muted">当前任务未配置可引用成果类别。</p>`;
    } else {
      bodyHtml = `<div class="ref-groups">${orderedKinds
        .map((groupKind) => {
          const matched = eligible.filter((r) => r.kind === groupKind);
          const pending = corrections.filter((r) => r.kind === groupKind);
          const label = kindLabel(groupKind);
          const badgeClass = matched.length
            ? "ref-badge is-matched"
            : pending.length
              ? "ref-badge is-pending"
              : "ref-badge is-missing";
          const badgeText = matched.length
            ? `已匹配 ${matched.length} 项`
            : pending.length
              ? `${pending.length} 项待处理`
              : "缺项";

          const matchedHtml = matched.length
            ? `<ul class="ref-list" aria-label="${esc(label)}已匹配成果">${matched
                .map((row) => {
                  const checked = selectedIds.has(row.submission_id);
                  const verText = submissionLabel(row.version_number);
                  const metaParts = [verText, "有效归档"];
                  if (row.date) metaParts.push(row.date);
                  return `<li class="ref-row">
                    <label class="ref-row-check">
                      <input type="checkbox" name="reference_ids" value="${esc(row.submission_id)}" ${checked ? "checked" : ""}>
                      <span class="ref-row-main">
                        <span class="ref-row-title">${esc(row.title)}</span>
                        <small class="ref-row-meta">${esc(metaParts.join(" · "))}</small>
                      </span>
                    </label>
                    <div class="ref-row-actions">
                      <button type="button" class="linkbtn" data-ref-source="${esc(row.submission_id)}" aria-label="查看来源：${esc(row.title)}">查看来源</button>
                    </div>
                  </li>`;
                })
                .join("")}</ul>`
            : `<p class="ref-missing-note">缺项：暂无符合条件的${esc(label)}有效归档。</p>`;

          const pendingHtml = pending.length
            ? `<div class="ref-corrections">
                <p class="ref-corrections-title">待处理材料（暂未计入）</p>
                <ul class="ref-list" aria-label="${esc(label)}待处理材料">${pending
                  .map((row) => {
                    const metaParts = [
                      row.version_number
                        ? submissionLabel(row.version_number)
                        : "待补正",
                      row.pending_reason ? "有效归档" : "缺少有效归档",
                    ];
                    if (row.date) metaParts.push(row.date);
                    return `<li class="ref-row is-correction">
                      <div class="ref-row-main">
                        <span class="ref-row-title">${esc(row.title)}</span>
                        <small class="ref-row-meta">${esc(metaParts.join(" · "))}</small>
                        ${row.pending_reason ? `<span>${esc(row.pending_reason)}</span>` : ""}
                      </div>
                      <div class="ref-row-actions">
                        <button type="button" class="linkbtn" data-ref-source="${esc(row.submission_id)}" aria-label="查看来源：${esc(row.title)}">查看来源</button>
                        ${row.pending_reason ? "" : `<button type="button" class="btn ref-correct-btn" data-ref-correct="${esc(row.submission_id)}" aria-label="去补正：${esc(row.title)}">去补正</button>`}
                      </div>
                    </li>`;
                  })
                  .join("")}</ul>
              </div>`
            : "";

          return `<section class="ref-group" data-ref-kind="${esc(groupKind)}">
            <div class="ref-group-head">
              <h4>${esc(label)}</h4>
              <span class="${badgeClass}">${esc(badgeText)}</span>
            </div>
            ${matchedHtml}
            ${pendingHtml}
          </section>`;
        })
        .join("")}</div>`;
    }

    container.innerHTML = `<section class="ref-panel" aria-labelledby="${esc(headingId)}">
      <div class="ref-panel-head">
        <div>
          <h3 id="${esc(headingId)}">${esc(copy.heading)}</h3>
          ${rangeText ? `<p class="ref-panel-scope">匹配范围：${esc(rangeText)}</p>` : ""}
        </div>
        <button type="button" class="btn" data-ref-refresh ${loading ? 'disabled aria-busy="true"' : ""}>${loading ? "正在刷新…" : "刷新匹配"}</button>
      </div>
      <p class="muted ref-panel-hint">${esc(copy.hint)}</p>
      <div class="ref-panel-status" role="status" aria-live="polite">${esc(statusMessage)}</div>
      ${bodyHtml}
      ${renderSourcePreview(sourcePreview, esc)}
    </section>`;
  }

  async function loadOptions({ isRefresh = false } = {}) {
    if (loading || destroyed) return;
    loading = true;
    loadError = "";
    statusMessage = isRefresh ? "正在刷新可引用成果…" : "正在加载可引用成果…";
    render();
    try {
      const data = await api(
        `/submissions/${encodeURIComponent(submissionId)}/reference-options`,
      );
      if (destroyed) return;
      const nextEligible = Array.isArray(data?.eligible) ? data.eligible : [];
      const nextEligibleIds = new Set(nextEligible.map((r) => r.submission_id));
      const serverSelected = new Set(
        Array.isArray(data?.selected_ids) ? data.selected_ids : [],
      );

      if (!loaded) {
        selectedIds = new Set([...serverSelected, ...legacySelectedIds]);
      } else {
        const merged = new Set();
        for (const id of nextEligibleIds) {
          if (uncheckedIds.has(id)) continue;
          if (selectedIds.has(id) || serverSelected.has(id)) {
            merged.add(id);
          }
        }
        selectedIds = merged;
      }

      payload = data;
      loaded = true;
      optionsEpoch++;
      if (sourcePreview) {
        const nextRow = findRow(sourcePreview.id);
        const stale =
          sourcePreview.loading ||
          Boolean(sourcePreview.error) ||
          !nextRow ||
          nextRow.version_id !== sourcePreview.row?.version_id;
        if (stale) {
          sourcePreview = null;
          sourceSeq++;
        } else {
          sourcePreview = { ...sourcePreview, row: nextRow };
        }
      }
      const eligibleCount = nextEligible.length;
      const correctionCount = Array.isArray(data?.corrections)
        ? data.corrections.length
        : 0;
      statusMessage = isRefresh
        ? `已刷新匹配：${eligibleCount} 项有效归档${correctionCount ? `，${correctionCount} 项待处理` : ""}。`
        : `已匹配 ${eligibleCount} 项有效归档${correctionCount ? `，${correctionCount} 项待处理` : ""}。`;
    } catch (err) {
      if (destroyed) return;
      loadError = err?.message || "加载可引用成果失败";
      statusMessage = `加载失败：${loadError}`;
    } finally {
      loading = false;
      render();
    }
    if (!destroyed && !loadError) notifySelection();
  }

  async function openSource(targetId) {
    const seq = ++sourceSeq;
    const epoch = optionsEpoch;
    const row = findRow(targetId);
    if (!row) {
      sourcePreview = {
        loading: false,
        id: targetId,
        row: null,
        error: "该成果已不在当前匹配列表中，请点击“刷新匹配”后重试。",
      };
      render();
      return;
    }
    sourcePreview = { loading: true, id: targetId, row };
    render();
    try {
      const raw = await api(`/submissions/${encodeURIComponent(targetId)}`);
      if (destroyed || seq !== sourceSeq || epoch !== optionsEpoch) return;
      const latestRow = findRow(targetId);
      if (!latestRow || latestRow.version_id !== row.version_id) {
        sourcePreview = null;
        render();
        return;
      }
      sourcePreview = { loading: false, id: targetId, row: latestRow, raw };
    } catch (err) {
      if (destroyed || seq !== sourceSeq || epoch !== optionsEpoch) return;
      sourcePreview = {
        loading: false,
        id: targetId,
        row,
        error: err?.message || "无法读取来源材料",
      };
    }
    render();
  }

  async function handleCorrection(targetId, triggerBtn) {
    if (triggerBtn) triggerBtn.disabled = true;
    try {
      if (saveDraft) {
        const ok = await saveDraft();
        if (!ok) return;
      }
      toast("当前在填内容已自动保存为草稿，正在打开待补正材料");
      if (openCorrection) {
        await openCorrection(targetId);
      }
    } catch (err) {
      toast(err?.message || "保存草稿失败，已保留当前编辑内容");
    } finally {
      if (triggerBtn && triggerBtn.isConnected) triggerBtn.disabled = false;
    }
  }

  const onChange = (event) => {
    const checkbox = event.target.closest('input[name="reference_ids"]');
    if (!checkbox || !container.contains(checkbox)) return;
    const val = checkbox.value;
    if (checkbox.checked) {
      selectedIds.add(val);
      uncheckedIds.delete(val);
    } else {
      selectedIds.delete(val);
      uncheckedIds.add(val);
    }
    notifySelection();
  };

  const onClick = (event) => {
    const refreshBtn = event.target.closest("[data-ref-refresh]");
    if (refreshBtn && container.contains(refreshBtn)) {
      event.preventDefault();
      void loadOptions({ isRefresh: true });
      return;
    }
    const closeBtn = event.target.closest("[data-ref-close-source]");
    if (closeBtn && container.contains(closeBtn)) {
      event.preventDefault();
      sourceSeq++;
      sourcePreview = null;
      render();
      return;
    }
    const sourceBtn = event.target.closest("[data-ref-source]");
    if (sourceBtn && container.contains(sourceBtn)) {
      event.preventDefault();
      void openSource(sourceBtn.dataset.refSource);
      return;
    }
    const correctBtn = event.target.closest("[data-ref-correct]");
    if (correctBtn && container.contains(correctBtn)) {
      event.preventDefault();
      void handleCorrection(correctBtn.dataset.refCorrect, correctBtn);
    }
  };

  container.addEventListener("change", onChange);
  container.addEventListener("click", onClick);
  void loadOptions({ isRefresh: false });

  return {
    isLoaded() {
      return loaded;
    },
    isLoading() {
      return loading;
    },
    getLoadError() {
      return loadError;
    },
    getSelectedIds() {
      if (!loaded) return undefined;
      const eligibleIds = new Set(
        currentEligibleRows().map((r) => r.submission_id),
      );
      return [...selectedIds].filter(
        (id) => eligibleIds.has(id) || legacySelectedIds.has(id),
      );
    },
    refresh() {
      return loadOptions({ isRefresh: true });
    },
    destroy() {
      destroyed = true;
      sourceSeq++;
      container.removeEventListener("change", onChange);
      container.removeEventListener("click", onClick);
    },
  };
}

export function renderFrozenReferences(refs, { esc = defaultEsc } = {}) {
  const list = Array.isArray(refs) ? refs : [];
  if (!list.length) return "";
  return `<div class="ref-frozen-list">${list
    .map((ref) => {
      const kind = ref?.kind;
      const title =
        (ref?.form && achievementTitle(kind, ref.form)) ||
        ref?.title ||
        "已引用成果";
      const version = submissionLabel(ref?.version_number, "");
      const recognitionText =
        ref?.recognition === "archived" || !ref?.recognition
          ? "已认定归档"
          : "待核验";
      const metaParts = [];
      if (version) metaParts.push(version);
      metaParts.push(recognitionText, "引用内容已固定");
      const sourceAction = ref?.submission_id
        ? ref?.version_id
          ? `reference-source:${esc(ref.submission_id)}:${esc(ref.version_id)}`
          : `reference-source:${esc(ref.submission_id)}`
        : "";
      const sourceBtn = sourceAction
        ? `<button type="button" class="linkbtn" data-action="${sourceAction}" aria-label="查看来源：${esc(title)}">查看来源 ↗</button>`
        : "";
      return `<div class="evidence ref-frozen-item">
        <div class="ref-frozen-main">
          <span class="ref-frozen-kind">${esc(kindLabel(kind))}</span>
          <strong>${esc(title)}</strong>
          <small class="muted">${esc(metaParts.join(" · "))}</small>
        </div>
        ${sourceBtn}
      </div>`;
    })
    .join("")}</div>`;
}
