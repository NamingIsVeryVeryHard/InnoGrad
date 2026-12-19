/**
 * Targeted attachment correction helpers for standard achievement submissions.
 * Resolves review feedback to specific attachment roles/files, computes diffs
 * against the previous submitted/archived version, and renders reusable UI
 * fragments using existing prototype styles.
 */

import { ACHIEVEMENT_KINDS } from "./attachment-analysis.js";
import {
  achievementValue,
  PATENT_FIELDS,
  submissionLabel,
} from "./achievements-labels.js";
import {
  fieldLabels,
  formatValue,
  reviewText as defaultReviewText,
  reviewName as defaultReviewName,
} from "../teacher-chat/field-labels.js";

const ROLE_FEEDBACK_PATTERNS = {
  patent_application: /专利申请|受理通知|受理证明|patent_application/i,
  patent_publication: /专利公开|公开文件|patent_publication/i,
  patent_certificate: /专利证书|授权证明|patent_certificate/i,
  paper_fulltext: /论文全文|论文正文|全文稿|paper_fulltext/i,
  submission_proof: /投稿(证明|回执|确认)|submission_proof/i,
  author_order_proof:
    /作者顺[位序](证明|说明)|署名顺[位序](证明|说明)|author_order_proof/i,
  acceptance_proof: /录用(通知|证明|函)|接收函|acceptance_proof/i,
  publication_proof: /发表证明|出版证明|见刊证明|publication_proof/i,
  article_page: /文章页面|DOI\s*证明|网页截图|article_page/i,
  contribution_proof: /本人贡献(证明|说明)|贡献(证明|说明)|contribution_proof/i,
  copyright_certificate:
    /软件著作权登记证书|软著登记证书|登记证书|软著证书|copyright_certificate/i,
  registration_application:
    /登记申请|受理证明|受理通知|registration_application/i,
  source_code_doc: /源代码|设计说明书|source_code_doc/i,
  development_proof:
    /个人开发工作证明|开发工作证明|开发证明|development_proof/i,
  experiment_report: /实验报告|experiment_report/i,
  dataset_doc: /数据集(说明|清单|文档)|dataset_doc/i,
  code_artifact: /代码文档|仓库说明|code_artifact/i,
  prototype_doc: /原型(设计|演示|材料)|prototype_doc/i,
  project_proof:
    /项目(参与|结题)?证明|结题证明|立项(通知|证明|批复)|project_proof/i,
  award_certificate: /获奖证书|荣誉证书|award_certificate/i,
  publicity_proof: /公示(页面|截图|证明)?|获奖名单(证明)?|publicity_proof/i,
  team_role_proof:
    /团队成员(与本人角色)?证明|本人角色证明|角色证明|team_role_proof/i,
  attendance_proof: /参会证明|邀请函|注册确认函|attendance_proof/i,
  presentation_proof: /作报告证明|会议议程|报告\s*PPT|presentation_proof/i,
  poster_proof: /海报展示证明|海报原件|海报证明|poster_proof/i,
  practice_task_proof:
    /实践任务证明|结项(材料|证明)|考核材料|practice_task_proof/i,
};

const FILE_LEVEL_RULE_IDS = new Set([
  "ATTACHMENT_READABILITY",
  "OCR_TEXT_EXTRACTION",
]);

const IGNORED_DIFF_FIELDS = new Set([
  "metadata_version",
  "paper_metadata_version",
  "competition_metadata_version",
  "exchange_metadata_version",
  "software_metadata_version",
  "research_project_metadata_version",
  "external_article",
  "external_article_key",
  "competition_key",
  "team_size",
  "is_team",
  "proof_mode",
  "exchange_key",
  "participation_mode_label",
  "software_copyright_key",
  "research_project_key",
]);

const EDITABLE_DIFF_FIELDS = {
  patent: Object.keys(PATENT_FIELDS),
  paper: [
    "title",
    "publication_status",
    "journal",
    "submission_date",
    "acceptance_date",
    "publication_date",
    "authors",
    "author_order",
    "author_identity",
    "doi",
    "article_url",
    "contribution",
  ],
  software_copyright: [
    "software_name",
    "version",
    "registration_status",
    "copyright_holders",
    "registration_number",
    "registration_date",
    "period",
    "development_work",
  ],
  research_project: [
    "project_name",
    "project_number",
    "approving_institution",
    "project_start_date",
    "project_end_date",
    "student_role",
    "completion_date",
    "role_description",
    "period",
    "stage_deliverables",
    "linked_artifacts",
  ],
  competition: [
    "competition_name",
    "organizer",
    "award_level",
    "award_date",
    "my_role",
    "team_members",
    "publicity_url",
    "description",
  ],
  exchange: [
    "participation_mode",
    "activity_name",
    "location_or_organizer",
    "activity_date",
    "end_date",
    "presentation_title",
    "practice_task_description",
    "reference_url",
    "participation_summary",
  ],
};

export function isAchievementKind(kind) {
  return ACHIEVEMENT_KINDS.has(kind);
}

export function latestAchievementAiJob(raw) {
  const jobs = Array.isArray(raw?.ai_jobs) ? raw.ai_jobs : [];
  if (!jobs.length) return null;
  if (raw.current_version_id) {
    const forCurrent = jobs
      .filter((job) => job.version_id === raw.current_version_id)
      .at(-1);
    if (forCurrent) return forCurrent;
  }
  return jobs.at(-1) || null;
}

export function latestReturnedDecision(raw) {
  const decisions = Array.isArray(raw?.decisions) ? raw.decisions : [];
  const returned = decisions.filter((d) => d?.outcome === "returned");
  if (!returned.length) return null;
  if (raw.current_version_id) {
    const forCurrent = returned
      .filter((d) => d.version_id === raw.current_version_id)
      .at(-1);
    if (forCurrent) return forCurrent;
  }
  return returned.at(-1) || null;
}

export function baselineVersionFor(raw) {
  if (raw?.status === "archived" && raw.effective_archive?.snapshot) {
    return {
      number: raw.effective_archive.number ?? null,
      versionId: raw.effective_archive.version_id || "",
      snapshot: raw.effective_archive.snapshot,
      fromArchive: true,
    };
  }
  const versions = Array.isArray(raw?.versions) ? raw.versions : [];
  const last = versions.at(-1);
  if (last?.snapshot) {
    return {
      number: last.number ?? versions.length,
      versionId: last.id || "",
      snapshot: last.snapshot,
      fromArchive: false,
    };
  }
  if (raw?.effective_archive?.snapshot) {
    return {
      number: raw.effective_archive.number ?? null,
      versionId: raw.effective_archive.version_id || "",
      snapshot: raw.effective_archive.snapshot,
      fromArchive: true,
    };
  }
  return null;
}

function effectiveFileRole(file, fileRoles, roleOptions) {
  const mapped = fileRoles?.[file.id];
  if (mapped && Object.hasOwn(roleOptions, mapped)) return mapped;
  if (file.role && Object.hasOwn(roleOptions, file.role)) return file.role;
  return "other_proof";
}

function matchRolesInText(text, roleOptions) {
  const haystack = String(text || "");
  if (!haystack.trim()) return [];
  const matched = [];
  for (const [roleKey, roleLabel] of Object.entries(roleOptions || {})) {
    if (roleKey === "other_proof") continue;
    const pattern = ROLE_FEEDBACK_PATTERNS[roleKey];
    const labelHit =
      typeof roleLabel === "string" &&
      roleLabel.length >= 2 &&
      haystack.includes(roleLabel);
    if (labelHit || (pattern && pattern.test(haystack))) {
      matched.push(roleKey);
    }
  }
  return matched;
}

function matchFileInText(text, files) {
  const haystack = String(text || "").toLowerCase();
  if (!haystack.trim()) return [];
  return (files || []).filter((file) => {
    const name = String(file?.name || "").trim();
    return name.length >= 3 && haystack.includes(name.toLowerCase());
  });
}

export function resolveAttachmentTarget({
  text,
  ruleId = "",
  evidence = [],
  roleOptions = {},
  files = [],
  fileRoles = {},
  sourceType = "ai_check",
  sourceId = "",
  reason = "",
}) {
  const matchedRoles = matchRolesInText(
    [ruleId, text].filter(Boolean).join("\n"),
    roleOptions,
  );
  if (matchedRoles.length > 1) return null;

  if (matchedRoles.length === 1) {
    const role = matchedRoles[0];
    const roleLabel = roleOptions[role] || "证明材料";
    const existing = (files || []).filter(
      (file) => effectiveFileRole(file, fileRoles, roleOptions) === role,
    );
    if (existing.length === 1) {
      return {
        located: true,
        mode: "replace",
        role,
        roleLabel,
        fileId: existing[0].id,
        fileName: existing[0].name,
        reason: String(reason || text || "").trim(),
        sourceType,
        sourceId,
      };
    }
    return {
      located: true,
      mode: "add",
      role,
      roleLabel,
      fileId: null,
      fileName: null,
      reason: String(reason || text || "").trim(),
      sourceType,
      sourceId,
    };
  }

  const namedFiles = matchFileInText(text, files);
  if (namedFiles.length === 1) {
    const file = namedFiles[0];
    const role = effectiveFileRole(file, fileRoles, roleOptions);
    return {
      located: true,
      mode: "replace",
      role,
      roleLabel: roleOptions[role] || "证明材料",
      fileId: file.id,
      fileName: file.name,
      reason: String(reason || text || "").trim(),
      sourceType,
      sourceId,
    };
  }

  if (FILE_LEVEL_RULE_IDS.has(ruleId) && Array.isArray(evidence)) {
    const ids = [
      ...new Set(evidence.map((item) => item?.file_id).filter(Boolean)),
    ];
    if (ids.length === 1) {
      const file = (files || []).find((f) => f.id === ids[0]);
      if (file) {
        const role = effectiveFileRole(file, fileRoles, roleOptions);
        return {
          located: true,
          mode: "replace",
          role,
          roleLabel: roleOptions[role] || "证明材料",
          fileId: file.id,
          fileName: file.name,
          reason: String(reason || text || "").trim(),
          sourceType,
          sourceId,
        };
      }
    }
  }

  return null;
}

export function extractReviewFeedback(
  raw,
  ai,
  {
    roleOptions = {},
    reviewName = defaultReviewName,
    reviewText = defaultReviewText,
    reviewConclusions = {},
  } = {},
) {
  const draftFileIds = Array.isArray(raw?.draft?.file_ids)
    ? raw.draft.file_ids
    : null;
  const currentFiles = (raw?.files || []).filter((f) =>
    draftFileIds ? draftFileIds.includes(f.id) : true,
  );
  const currentFileRoles = {
    ...(raw?.draft?.file_roles || {}),
  };
  for (const file of currentFiles) {
    if (!currentFileRoles[file.id] && file.role) {
      currentFileRoles[file.id] = file.role;
    }
  }

  const items = [];
  const checks = Array.isArray(ai?.result?.checks) ? ai.result.checks : [];
  const actionableChecks = checks.filter(
    (check) =>
      !["compliant", "not_applicable"].includes(check.conclusion) ||
      Boolean(check.limitations?.length),
  );

  for (let i = 0; i < actionableChecks.length; i++) {
    const check = actionableChecks[i];
    const explanation = reviewText(check.explanation);
    const suggestion = check.suggestion ? reviewText(check.suggestion) : "";
    const limitations = (check.limitations || []).map((note) =>
      reviewText(note),
    );
    const combinedText = [explanation, suggestion, ...limitations]
      .filter(Boolean)
      .join("\n");
    const target = resolveAttachmentTarget({
      text: combinedText,
      ruleId: check.rule_id || "",
      evidence: check.evidence || [],
      roleOptions,
      files: currentFiles,
      fileRoles: currentFileRoles,
      sourceType: "ai_check",
      sourceId: check.rule_id || `check-${i}`,
      reason: suggestion || explanation,
    });
    items.push({
      id: `check:${check.rule_id || i}`,
      sourceType: "ai_check",
      ruleId: check.rule_id || "",
      title: reviewName(check.rule_id),
      conclusionLabel: reviewConclusions[check.conclusion] || "待核对",
      summary: explanation,
      suggestion,
      limitations,
      target,
    });
  }

  const returnedDecision = latestReturnedDecision(raw);
  const decisionOpinion = String(returnedDecision?.opinion || "").trim();
  const isAgentSummaryOpinion =
    returnedDecision?.actor_type === "agent" ||
    (!returnedDecision?.actor_type &&
      decisionOpinion.startsWith("Agent 材料审核退回补正"));
  if (decisionOpinion && (!isAgentSummaryOpinion || !actionableChecks.length)) {
    const summary = isAgentSummaryOpinion
      ? reviewText(decisionOpinion)
      : decisionOpinion;
    const target = resolveAttachmentTarget({
      text: decisionOpinion,
      roleOptions,
      files: currentFiles,
      fileRoles: currentFileRoles,
      sourceType: "decision",
      sourceId: returnedDecision?.version_id || "decision-latest",
      reason: summary,
    });
    items.push({
      id: `decision:${returnedDecision?.version_id || "latest"}`,
      sourceType: "decision",
      ruleId: "",
      title: isAgentSummaryOpinion ? "退回补正意见" : "教师复核退回意见",
      conclusionLabel: "已退回",
      summary,
      suggestion: "",
      limitations: [],
      target,
    });
  }

  const seenKeys = new Set();
  const actionableTargets = [];
  for (const item of items) {
    if (!item.target) continue;
    const key = `${item.target.mode}:${item.target.role}:${item.target.fileId || ""}`;
    if (seenKeys.has(key)) continue;
    seenKeys.add(key);
    actionableTargets.push(item.target);
  }

  return {
    items,
    actionableTargets,
    baselineVersion: baselineVersionFor(raw),
  };
}

export function targetActionLabel(target, { forArchivedUpdate = false } = {}) {
  if (!target) {
    return forArchivedUpdate ? "通过更新成果进展修改" : "打开完整编辑页";
  }
  const verb = target.mode === "replace" ? "替换" : "补交";
  const noun =
    target.mode === "replace" && target.fileName
      ? `「${target.roleLabel}」（${target.fileName}）`
      : `「${target.roleLabel}」`;
  return forArchivedUpdate ? `更新进展并${verb}${noun}` : `直接${verb}${noun}`;
}

function normalizeComparableField(value) {
  if (value == null) return "";
  if (Array.isArray(value)) {
    return value
      .map((item) => {
        if (item && typeof item === "object" && "name" in item) {
          return String(item.name || "").trim();
        }
        if (item && typeof item === "object" && "title" in item) {
          return String(item.title || "").trim();
        }
        return String(item ?? "").trim();
      })
      .filter(Boolean)
      .join(" / ");
  }
  if (typeof value === "object") {
    return JSON.stringify(value);
  }
  return String(value).trim();
}

function displayFieldValue(key, value) {
  const formatted = achievementValue(key, value, formatValue);
  return formatted === "—" || formatted === "" ? "（空）" : formatted;
}

export function computeDraftDiff({
  kind = "",
  baselineVersion,
  allFiles = [],
  currentFiles = [],
  currentFileRoles = {},
  currentForm = {},
  roleOptions = {},
  allRoleLabels = {},
  replacedPairs = [],
}) {
  const fileIndex = new Map();
  for (const f of allFiles || []) fileIndex.set(f.id, f);
  for (const f of currentFiles || []) fileIndex.set(f.id, f);

  const labelOfRole = (role) =>
    roleOptions[role] || allRoleLabels[role] || "其他证明材料";

  if (!baselineVersion?.snapshot) {
    return {
      baselineVersionNumber: null,
      addedFiles: [],
      removedFiles: [],
      replacedFiles: [],
      roleChangedFiles: [],
      changedFields: [],
      hasChanges: false,
    };
  }

  const snap = baselineVersion.snapshot;
  const baseFileIds = Array.isArray(snap.file_ids) ? snap.file_ids : [];
  const baseFileRoles = snap.file_roles || {};
  const baseForm = snap.form || {};

  const currentIds = new Set(currentFiles.map((f) => f.id));
  const baseIdSet = new Set(baseFileIds);

  const rawRemoved = baseFileIds
    .filter((fid) => !currentIds.has(fid))
    .map((fid) => {
      const f = fileIndex.get(fid);
      const role = baseFileRoles[fid] || f?.role || "other_proof";
      return {
        id: fid,
        name: f?.name || "原附件",
        role,
        roleLabel: labelOfRole(role),
      };
    });

  const rawAdded = currentFiles
    .filter((f) => !baseIdSet.has(f.id))
    .map((f) => {
      const role = currentFileRoles[f.id] || f.role || "other_proof";
      return {
        id: f.id,
        name: f.name,
        role,
        roleLabel: labelOfRole(role),
      };
    });

  const replacedFiles = [];
  const pairedRemoved = new Set();
  const pairedAdded = new Set();

  for (const pair of replacedPairs || []) {
    const rem = rawRemoved.find(
      (item) => item.id === pair.fromId && !pairedRemoved.has(item.id),
    );
    const add = rawAdded.find(
      (item) => item.id === pair.toId && !pairedAdded.has(item.id),
    );
    if (rem && add) {
      replacedFiles.push({ from: rem, to: add });
      pairedRemoved.add(rem.id);
      pairedAdded.add(add.id);
    }
  }

  // Fallback across draft save/reopen: if a role has exactly 1 removed and 1 added,
  // present it clearly as a replacement.
  const remainingRemovedByRole = new Map();
  for (const rem of rawRemoved) {
    if (pairedRemoved.has(rem.id)) continue;
    const list = remainingRemovedByRole.get(rem.role) || [];
    list.push(rem);
    remainingRemovedByRole.set(rem.role, list);
  }
  const remainingAddedByRole = new Map();
  for (const add of rawAdded) {
    if (pairedAdded.has(add.id)) continue;
    const list = remainingAddedByRole.get(add.role) || [];
    list.push(add);
    remainingAddedByRole.set(add.role, list);
  }
  for (const [role, remList] of remainingRemovedByRole.entries()) {
    const addList = remainingAddedByRole.get(role) || [];
    if (remList.length === 1 && addList.length === 1) {
      replacedFiles.push({ from: remList[0], to: addList[0] });
      pairedRemoved.add(remList[0].id);
      pairedAdded.add(addList[0].id);
    }
  }

  const removedFiles = rawRemoved.filter((item) => !pairedRemoved.has(item.id));
  const addedFiles = rawAdded.filter((item) => !pairedAdded.has(item.id));

  const roleChangedFiles = [];
  for (const f of currentFiles) {
    if (!baseIdSet.has(f.id)) continue;
    const fromRole = baseFileRoles[f.id] || f.role || "other_proof";
    const toRole = currentFileRoles[f.id] || f.role || "other_proof";
    if (fromRole !== toRole) {
      roleChangedFiles.push({
        id: f.id,
        name: f.name,
        fromRole,
        fromRoleLabel: labelOfRole(fromRole),
        toRole,
        toRoleLabel: labelOfRole(toRole),
      });
    }
  }

  const changedFields = [];
  const editableFields =
    kind && Object.hasOwn(EDITABLE_DIFF_FIELDS, kind)
      ? EDITABLE_DIFF_FIELDS[kind]
      : null;
  const keysToCompare =
    editableFields ||
    new Set([
      ...Object.keys(baseForm || {}),
      ...Object.keys(currentForm || {}),
    ]);
  for (const key of keysToCompare) {
    if (!editableFields) {
      if (IGNORED_DIFF_FIELDS.has(key)) continue;
      if (
        key === "title" &&
        (Object.hasOwn(currentForm, "competition_name") ||
          Object.hasOwn(currentForm, "activity_name") ||
          Object.hasOwn(currentForm, "software_name") ||
          Object.hasOwn(currentForm, "project_name") ||
          Object.hasOwn(baseForm, "competition_name") ||
          Object.hasOwn(baseForm, "activity_name") ||
          Object.hasOwn(baseForm, "software_name") ||
          Object.hasOwn(baseForm, "project_name"))
      ) {
        continue;
      }
    }
    const beforeRaw = baseForm[key];
    const afterRaw = currentForm[key];
    if (
      normalizeComparableField(beforeRaw) === normalizeComparableField(afterRaw)
    )
      continue;
    changedFields.push({
      key,
      label:
        kind === "patent" ? PATENT_FIELDS[key] : fieldLabels[key] || "其他信息",
      before: displayFieldValue(key, beforeRaw),
      after: displayFieldValue(key, afterRaw),
    });
  }

  const hasChanges = Boolean(
    addedFiles.length ||
    removedFiles.length ||
    replacedFiles.length ||
    roleChangedFiles.length ||
    changedFields.length,
  );

  return {
    baselineVersionNumber: baselineVersion.number ?? null,
    addedFiles,
    removedFiles,
    replacedFiles,
    roleChangedFiles,
    changedFields,
    hasChanges,
  };
}

export function renderCorrectionTargetBanner(
  target,
  { esc, files = [], fileRoles = {}, roleOptions = {} },
) {
  if (!target) return "";
  const existing = (files || []).filter(
    (f) => effectiveFileRole(f, fileRoles, roleOptions) === target.role,
  );
  const matchedFile = target.fileId
    ? (files || []).find((f) => f.id === target.fileId)
    : existing.length === 1
      ? existing[0]
      : null;

  const actionButtons = matchedFile
    ? `<button type="button" class="btn primary" data-targeted-replace="${esc(matchedFile.id)}" data-targeted-role="${esc(target.role)}">替换「${esc(target.roleLabel)}」</button><button type="button" class="btn" data-targeted-upload-role="${esc(target.role)}">另补交一份「${esc(target.roleLabel)}」</button>`
    : `<button type="button" class="btn primary" data-targeted-upload-role="${esc(target.role)}">补交「${esc(target.roleLabel)}」</button>`;

  return `<div class="callout amber" id="correction-target-banner" role="region" aria-label="指定附件补正定位" tabindex="-1">
    <strong>已定位补正位置：${esc(target.roleLabel)}${matchedFile ? `（当前附件：${esc(matchedFile.name)}）` : "（尚未上传）"}</strong>
    ${target.reason ? `<p style="margin:6px 0 0">${esc(target.reason)}</p>` : ""}
    <p style="margin:6px 0 0">补交或替换后会自动保留已填写的表单信息和其他附件，可先保存草稿或直接提交复审。</p>
    <div class="actions" style="margin-top:10px">${actionButtons}</div>
  </div>`;
}

export function renderDiffListHtml(diff, esc) {
  if (!diff || !diff.baselineVersionNumber) {
    return '<p class="review-message">暂无提交记录。</p>';
  }
  if (!diff.hasChanges) {
    return `<p class="review-message">与${submissionLabel(diff.baselineVersionNumber)}相比，附件和填写内容均无变化。</p>`;
  }
  const rows = [];
  for (const pair of diff.replacedFiles) {
    rows.push(
      `<li><strong>替换附件</strong>（${esc(pair.to.roleLabel)}）：${esc(pair.from.name)} → ${esc(pair.to.name)}</li>`,
    );
  }
  for (const item of diff.addedFiles) {
    rows.push(
      `<li><strong>新增附件</strong>（${esc(item.roleLabel)}）：${esc(item.name)}</li>`,
    );
  }
  for (const item of diff.removedFiles) {
    rows.push(
      `<li><strong>移除附件</strong>（${esc(item.roleLabel)}）：${esc(item.name)}</li>`,
    );
  }
  for (const item of diff.roleChangedFiles) {
    rows.push(
      `<li><strong>调整材料类型</strong>（${esc(item.name)}）：${esc(item.fromRoleLabel)} → ${esc(item.toRoleLabel)}</li>`,
    );
  }
  for (const item of diff.changedFields) {
    rows.push(
      `<li><strong>修改「${esc(item.label)}」</strong>：${esc(item.before)} → ${esc(item.after)}</li>`,
    );
  }
  return `<ul style="margin:8px 0 0;padding-left:18px">${rows.join("")}</ul>`;
}

export function renderCorrectionReviewSummary({
  feedback,
  diff,
  effectiveArchive,
  esc,
}) {
  const items = feedback?.items || [];
  const versionTag = diff?.baselineVersionNumber
    ? `对比${submissionLabel(diff.baselineVersionNumber)}`
    : "补正核对";
  if (!items.length && !diff?.baselineVersionNumber && !effectiveArchive) {
    return "";
  }
  const archiveNotice = effectiveArchive
    ? `<div class="callout" style="margin-top:10px">重新提交后将进入复审。新材料归档前，原有效归档（${submissionLabel(effectiveArchive.number, "上次归档材料")}）继续有效。</div>`
    : "";
  const opinionsHtml = items.length
    ? items
        .map(
          (item) => `<div class="review-finding">
            <div class="review-line"><strong>${esc(item.title)}</strong><span>${esc(item.conclusionLabel)}</span></div>
            <p>${esc(item.summary)}</p>
            ${item.suggestion ? `<p><strong>建议</strong> ${esc(item.suggestion)}</p>` : ""}
            ${(item.limitations || []).map((note) => `<p>${esc(note)}</p>`).join("")}
          </div>`,
        )
        .join("")
    : '<p class="review-message">当前无关联的退回审核意见。</p>';

  return `<section class="full material-review" id="correction-review-summary" aria-label="原审核意见与本次修改核对">
    <div class="review-line"><h3>原审核意见与本次修改</h3><span>${esc(versionTag)}</span></div>
    ${archiveNotice}
    <div style="margin-top:8px"><strong>原审核意见</strong>${opinionsHtml}</div>
    <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--line)">
      <strong>本次修改摘要</strong>
      <div id="correction-diff-body">${renderDiffListHtml(diff, esc)}</div>
    </div>
  </section>`;
}

export function renderSubmitConfirmPanel({
  feedback,
  diff,
  effectiveArchive,
  esc,
}) {
  const items = feedback?.items || [];
  const nextVersionHint = diff?.baselineVersionNumber
    ? `本次为${submissionLabel(Number(diff.baselineVersionNumber) + 1)}，提交后将进入复审。仍可查看${submissionLabel(diff.baselineVersionNumber)}的材料。`
    : "提交后将进入复审，仍可查看之前提交的材料。";
  const archiveHint = effectiveArchive
    ? `新材料归档前，原有效归档（${submissionLabel(effectiveArchive.number, "上次归档材料")}）继续有效。`
    : "";
  const opinionsHtml = items.length
    ? `<ul style="margin:6px 0 0;padding-left:18px">${items
        .map(
          (item) =>
            `<li><strong>${esc(item.title)}</strong>：${esc(item.suggestion || item.summary)}</li>`,
        )
        .join("")}</ul>`
    : '<p style="margin:6px 0 0">无额外退回意见。</p>';

  return `<div class="callout amber" role="region" aria-label="提交前核对" tabindex="-1">
    <strong>提交前核对原审核意见与本次修改</strong>
    <p style="margin:6px 0 0">${esc(nextVersionHint + archiveHint)}</p>
    <div style="margin-top:8px"><strong>原审核意见：</strong>${opinionsHtml}</div>
    <div style="margin-top:8px"><strong>本次修改：</strong>${renderDiffListHtml(diff, esc)}</div>
    <div class="actions" style="margin-top:12px">
      <button type="button" class="btn" data-cancel-submit-confirm>返回继续修改</button>
      <button type="button" class="btn primary" data-confirm-resubmit>确认无误并提交新版本</button>
    </div>
  </div>`;
}
