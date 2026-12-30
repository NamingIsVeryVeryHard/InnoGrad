import { openIntake } from "./intake.js";
import {
  checkText as reviewText,
  evidencePlace,
  submissionLabel,
} from "../submission-display.js";
import {
  renderGrowth,
  renderReviewNoticeList,
  renderWarnings,
} from "./growth-ui.js?v=campus-v1";
import {
  assessmentPage,
  reviewDeadlineField,
  reviewDeadlinePayload,
  editAssessment,
  openAssessment,
  showAssessmentResults,
  isAssessment,
  ASSESSMENT_LABELS,
} from "./assessment-ui.js";
import {
  labelFor,
  jobLabels,
  reviewName,
  reviewOpinion,
  reviewConclusions,
  fieldLabels,
  formatValue,
} from "../teacher-chat/field-labels.js";
import {
  ALL_FILE_ROLE_LABELS,
  KIND_LABELS,
  achievementPrimaryText,
  achievementStatusSummary,
  achievementTitle,
  bindPatentForm,
  extractPatentForm,
  renderPatentFields,
  bindResearchProjectForm,
  bindSoftwareCopyrightForm,
  extractResearchProjectForm,
  extractSoftwareCopyrightForm,
  fileRoleLabelsForKind,
  memberNames,
  renderAchievementDetail,
  renderResearchProjectFields,
  renderSoftwareCopyrightFields,
  renderVersionStructuredFields,
  syncResearchProjectFileOptions,
  updateTeamMembers,
} from "./achievements-ui.js";
import { bindDoiLookup } from "./doi-lookup.js";
import { CAMPUS_ACHIEVEMENT_PAGES } from "./achievements-labels.js";
import {
  annualIssueName,
  annualReviewLabels,
  recordStatusLabel,
  renderAnnualOperations,
  renderAnnualReview,
} from "../annual-review.js";
import {
  ACHIEVEMENT_KINDS,
  createAttachmentAnalysis,
} from "./attachment-analysis.js";
import {
  computeDraftDiff,
  extractReviewFeedback,
  isAchievementKind,
  latestAchievementAiJob,
  renderCorrectionReviewSummary,
  renderCorrectionTargetBanner,
  renderDiffListHtml,
  renderSubmitConfirmPanel,
  targetActionLabel,
} from "./attachment-correction.js";
const activeCorrectionTargets = new Map();
import {
  mountReferencePanel,
  readTaskReferenceConfig,
  renderFrozenReferences,
  renderTaskReferenceFields,
  renderTaskReferenceSummary,
} from "./reference-options.js";
const $ = (s) => document.querySelector(s),
  esc = (v) =>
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
const authorNames = (authors) =>
  Array.isArray(authors)
    ? [...authors]
        .sort((a, b) => a.order - b.order)
        .map((a) => a.name)
        .join("\n")
    : String(authors || "");
const icons = {
  grid: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  users:
    "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M16 3a4 4 0 0 1 0 8 M22 21v-2a4 4 0 0 0-3-3.87 M13 7a4 4 0 1 1-8 0a4 4 0 0 1 8 0",
  task: "M9 3h6v4H9z M9 5H5v16h14V5h-4 M8 12h8 M8 16h5",
  review: "M9 3H4v18h16V9 M14 3l7 7 M10 14l10-10-3-3L7 11l-1 4z",
  paper: "M14 2H5v20h14V7z M14 2v6h5 M8 12h8 M8 16h6",
  archive: "M3 3h18v5H3z M5 8v13h14V8 M9 12h6",
  chart: "M4 3v18h17 M8 16v-5 M13 16V7 M18 16v-9",
  bell: "M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9 M10 21h4",
  settings:
    "M12 8a4 4 0 1 0 0 8a4 4 0 0 0 0-8 M12 2v3 M12 19v3 M2 12h3 M19 12h3 M5 5l2 2 M17 17l2 2 M5 19l2-2 M17 7l2-2",
  search: "M21 21l-5-5 M18 10a8 8 0 1 1-16 0a8 8 0 0 1 16 0",
  arrow: "M5 12h14 M14 7l5 5-5 5",
  plus: "M12 5v14 M5 12h14",
  download: "M12 3v12 M7 10l5 5 5-5 M4 17v4h16v-4",
  calendar: "M4 5h16v16H4z M8 2v6 M16 2v6 M4 10h16",
  check: "M5 12l4 4L19 6",
  clock: "M12 8v5l3 2 M22 12a10 10 0 1 1-20 0a10 10 0 0 1 20 0",
  shield: "M12 2l9 4v6c0 6-9 10-9 10S3 18 3 12V6z M8 11l3 3 5-6",
  book: "M12 5v16 M12 5C8 2 3 3 2 4v16c3-2 7-2 10 1c3-3 7-3 10-1V4c-3-2-7-2-10 1",
  logout: "M9 3H3v18h6 M10 12h12 M18 8l4 4-4 4",
  menu: "M3 6h18 M3 12h18 M3 18h18",
  history: "M3 11a9 9 0 1 1 2 7 M3 3v8h8 M12 7v6l4 2",
  spark: "M12 2l3 7 7 3-7 3-3 7-3-7-7-3 7-3z",
  trophy:
    "M6 9H4.5a2.5 2.5 0 0 1 0-5H6 M18 9h1.5a2.5 2.5 0 0 0 0-5H18 M4 22h16 M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22 M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22 M18 2H6v7a6 6 0 0 0 12 0V2z",
  globe:
    "M12 2a10 10 0 1 0 0 20a10 10 0 0 0 0-20 M2 12h20 M12 2a15.3 15.3 0 0 1 4 10a15.3 15.3 0 0 1-4 10a15.3 15.3 0 0 1-4-10a15.3 15.3 0 0 1 4-10z",
};
const icon = (n, size = 18) =>
  `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[n] || icons.paper}"/></svg>`;
const randomId = () => {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const b = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(b);
  else for (let i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = Array.from(b, (v) => v.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
};
const id = () => randomId(),
  stamp = () =>
    new Date().toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      hour12: false,
    }),
  date = (d) => {
    if (!d) return "";
    const v = new Date(d);
    return Number.isNaN(v.getTime())
      ? String(d).slice(0, 10)
      : new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(
          v,
        );
  },
  btn = (label, action, primary = false, ico = "") =>
    `<button type="button" class="btn ${primary ? "primary" : ""}" data-action="${action}">${ico ? icon(ico) : ""}${label}</button>`;
const statusLabels = {
    draft: "草稿",
    pending: "待自动审核",
    returned: "待补正",
    archived: "已归档",
    approved: "待后台归档",
  },
  visibleStatusLabels = () =>
    role === "student" ? { ...statusLabels, pending: "审核中" } : statusLabels,
  studentPendingStatusLabel = (item) => {
    const jobStatus = item?.job_status ?? item?.status;
    if (jobStatus === "queued") return "排队审核中";
    if (jobStatus === "running") return "正在审核";
    if (item?.institution_required && !item?.historical_only)
      return "已转交教师复核";
    if (["failed", "cancelled"].includes(jobStatus)) return "等待后续处理";
    return "已提交，等待审核";
  },
  recordDisplayStatus = (status, annualReview, recordId = "", ai = null) => {
    if (annualReviewLabels[annualReview?.state])
      return annualReviewLabels[annualReview.state];
    if (role === "student" && status === "pending") {
      const rec = recordId
        ? records().find((item) => item.id === recordId)
        : null;
      if (!annualReview && !isAssessment(rec?.kind)) {
        return studentPendingStatusLabel(ai || queueItemFor(recordId));
      }
      return "审核中";
    }
    return visibleStatusLabels()[status] || "待确认";
  },
  badge = (s, annualReview, recordId = "", ai = null) =>
    `<span class="badge ${{ pending: "amber", returned: "red", draft: "gray", archived: "" }[s] || ""}">${esc(recordDisplayStatus(s, annualReview, recordId, ai))}</span>`;
const paperFileRoleLabels = fileRoleLabelsForKind("paper");
const competitionFileRoleLabels = {
  award_certificate: "获奖证书",
  publicity_proof: "公示页面或获奖名单证明",
  team_role_proof: "团队成员与本人角色证明",
  other_proof: "其他证明材料",
};
const exchangeFileRoleLabels = {
  attendance_proof: "参会证明 / 邀请函",
  presentation_proof: "作报告证明 / 议程 / PPT",
  poster_proof: "海报展示证明 / 海报原件",
  practice_task_proof: "实践任务证明 / 结项或考核材料",
  other_proof: "其他证明材料",
};
const fileRoleLabelsByKind = {
  paper: paperFileRoleLabels,
  annual: paperFileRoleLabels,
  competition: competitionFileRoleLabels,
  exchange: exchangeFileRoleLabels,
};
const achievementUploads = {
  patent: {
    action: "上传专利证明",
    description:
      "提交前请上传受理通知书、公开文件或专利证书。请核对识别结果，并填写专利状态和本人排序。",
  },
  paper: {
    action: "上传论文",
    description: "可填写题目、期刊或会议、作者、DOI 和发表日期。也可直接手填。",
  },
  competition: {
    action: "上传获奖证书",
    description:
      "可填写竞赛名称、主办方、奖项、获奖日期和团队成员。也可手填并提供公示链接。",
  },
  exchange: {
    action: "上传参会或实践证明",
    description: "可填写活动名称、主办单位或地点、活动日期和报告或海报题目。",
  },
  software_copyright: {
    action: "上传登记材料",
    description:
      "可填写软件全称、版本和著作权人。已登记的软件还可核对登记号和日期。",
  },
  research_project: {
    action: "上传项目材料",
    description: "可填写项目名称、编号、批准机构和日期。也可直接手填。",
  },
};

const attachmentNames = {
  patent_application: /专利申请|受理通知|受理证明/,
  patent_publication: /公开文件|公开证明|公开说明书/,
  patent_certificate: /专利证书|授权证明|授权通知/,
  paper_fulltext: /论文全文|论文正文|全文稿/,
  submission_proof: /投稿(证明|回执|确认)/,
  acceptance_proof: /录用(通知|证明|函)|接收函/,
  publication_proof: /发表证明|出版证明/,
  author_order_proof: /作者顺[位序]证明/,
  article_page: /文章页面|DOI\s*证明/i,
  contribution_proof: /贡献(说明|证明)/,
  copyright_certificate: /登记证书|软著证书/,
  registration_application: /登记申请|受理证明/,
  source_code_doc: /源代码|设计说明书/,
  development_proof: /开发工作证明/,
  experiment_report: /实验报告/,
  dataset_doc: /数据集(说明|清单)/,
  code_artifact: /代码文档|仓库说明/,
  prototype_doc: /原型(设计|演示)/,
  project_proof: /项目(参与)?证明|结题证明|立项(通知|证明|批复)/,
  award_certificate: /获奖证书|荣誉证书/,
  publicity_proof: /公示|获奖名单/,
  team_role_proof: /团队成员证明|角色证明/,
  attendance_proof: /参会证明|邀请函/,
  presentation_proof: /作报告证明|会议议程|报告PPT/i,
  poster_proof: /海报/,
  practice_task_proof: /实践(任务|证明)|结项证明/,
};

function suggestedFileRole(name, options) {
  const text = String(name || "");
  const matches = Object.keys(options).filter((role) =>
    attachmentNames[role]?.test(text),
  );
  return matches.length === 1 ? matches[0] : null;
}

const allFileRoleLabels = {
  ...ALL_FILE_ROLE_LABELS,
  ...competitionFileRoleLabels,
  ...exchangeFileRoleLabels,
};
const exchangeModeLabels = {
  attend: "参会",
  talk: "作报告",
  poster: "展示海报",
  practice_task: "承担具体实践任务",
};
const exchangeModeMeta = [
  {
    value: "attend",
    label: "参会",
    summary: "参加学术会议、论坛或专题研讨",
    proofHint: "请上传参会证明、注册确认函或会议日程",
    portraitTarget: "学术交流",
  },
  {
    value: "talk",
    label: "作报告",
    summary: "在会议或学术活动中做口头报告",
    proofHint: "请填写报告题目，并上传议程、邀请函或报告 PPT",
    portraitTarget: "学术交流",
  },
  {
    value: "poster",
    label: "展示海报",
    summary: "在学术会议上展示研究成果海报",
    proofHint: "请填写海报题目，并上传海报原件或现场展示证明",
    portraitTarget: "学术交流",
  },
  {
    value: "practice_task",
    label: "承担具体实践任务",
    summary: "在科研实践项目或联合应用中承担明确任务",
    proofHint: "请详述承担的具体实践任务，并上传结项、考核或实践证明",
    portraitTarget: "实践落地",
  },
];
const proofModeLabels = {
  certificate_and_link: "证书+公示链接",
  certificate_only: "证书附件",
  link_only: "仅公示链接",
};
const exchangeModeFileRoles = {
  attend: "attendance_proof",
  talk: "presentation_proof",
  poster: "poster_proof",
  practice_task: "practice_task_proof",
};
const safeExternalLink = (url) =>
  /^https?:\/\//i.test(String(url || "").trim())
    ? `<a href="${esc(url.trim())}" target="_blank" rel="noopener noreferrer">${esc(url.trim())} ↗</a>`
    : esc(url || "—");
let me = null,
  role = "",
  csrf = "",
  people = [],
  state = {
    students: [],
    records: [],
    tasks: [],
    alerts: [],
    rules: [],
    logs: [],
    corrections: [],
  },
  capabilities = {},
  systemStatus = {},
  portraitsCache = {},
  reviewQueue = [],
  reviewNotifications = [],
  annualOperations = [],
  workbench = null,
  detailFiles = [];
let refreshSeq = 0,
  recordSeq = 0,
  connectionLost = false,
  autoPollTick = 0,
  lastRenderKey = "",
  activeEditCleanup = null;
let page = location.hash.slice(1) || "dashboard",
  filter = "all",
  subFilter = "all",
  query = "",
  pageNum = 1,
  selectedStudent = "",
  menu = false;
const roleName = () =>
    ({
      manager: "管理教师",
      teacher: "导师",
      student: "学生",
      operator: "技术管理员",
    })[role] || "",
  actor = () => me?.name || "";
function toast(text) {
  $("#toast").textContent = text;
  $("#toast").style.display = "block";
  clearTimeout(window.toastTimer);
  window.toastTimer = setTimeout(
    () => ($("#toast").style.display = "none"),
    5000,
  );
}
const student = (s, students = state.students) =>
    students.find((p) => p.id === s) || {
      id: s,
      name: "不可访问的学生",
      number: "—",
    },
  person = (sid, students) => {
    const s = student(sid, students);
    return `<div class="person"><span class="avatar">${esc(s.name.replace(/（模拟）$/, "").slice(-2))}</span><div><span class="cell-title">${esc(s.name)}</span><small>${esc(s.number)}</small></div></div>`;
  };
const visibleStudents = () => state.students,
  records = () => state.records,
  tasks = () => state.tasks;
const navGroups = [
  {
    id: "training",
    label: "培养管理",
    icon: "task",
    pages: ["tasks", "midterm", "scholarship"],
  },
  {
    id: "achievements",
    label: "成果管理",
    icon: "paper",
    pages: [
      "papers",
      "patents",
      "software",
      "projects",
      "competitions",
      "exchanges",
      "archives",
    ],
  },
];
const groupFor = (key) => navGroups.find((group) => group.pages.includes(key));
const pendingCount = () =>
  workbench?.todos.pending.count ??
  records().filter((r) =>
    role !== "student" && r.raw.annual_review
      ? r.raw.annual_review.can_decide
      : r.status === "pending" &&
        (role !== "teacher" ||
          isAssessment(r.kind) ||
          r.raw.reviewer_id === me.id),
  ).length;
const dashboardTaskCount = () => workbench?.task_count ?? tasks().length;
const archivedCount = () =>
  workbench?.archived ?? records().filter((r) => r.effective).length;
const navs = [
  ["dashboard", "grid", "工作概览"],
  ["students", "users", "学生管理"],
  ["tasks", "task", "培养任务"],
  ["scholarship", "trophy", "奖学金评审"],
  ["midterm", "task", "中期考核"],
  ["papers", "paper", "论文成果"],
  ["patents", "shield", "专利成果"],
  ["software", "shield", "软件著作权"],
  ["projects", "book", "科研项目"],
  ["competitions", "trophy", "竞赛与获奖"],
  ["exchanges", "globe", "学术交流"],
  ["archives", "archive", "成果档案"],
  ["portraits", "chart", "成长画像"],
  ["reviews", "spark", "自动审核"],
  ["alerts", "bell", "关注与提醒"],
  ["rules", "shield", "规则与模板"],
  ["logs", "history", "操作记录"],
  ["settings", "settings", "系统设置"],
];
function formatDateTime(d) {
  if (!d) return "";
  const v = new Date(d);
  return Number.isNaN(v.getTime())
    ? String(d)
    : v.toLocaleString("zh-CN", {
        timeZone: "Asia/Shanghai",
        hour12: false,
      });
}
function dedupeById(list) {
  const seen = new Set();
  return list.filter((item) => {
    if (!item?.id || seen.has(item.id)) return false;
    seen.add(item.id);
    return true;
  });
}
function hasDialogInput(dialog) {
  if (!dialog?.open) return false;
  if (dialog.querySelector?.("#edit-form, #modal-form, #csv-file")) return true;
  for (const field of dialog.querySelectorAll?.("input,textarea,select") ||
    []) {
    if (field.type === "checkbox" || field.type === "radio") {
      if (field.checked !== field.defaultChecked) return true;
    } else if (field.type === "file") {
      if (field.files?.length) return true;
    } else if (field.tagName === "SELECT") {
      if (
        Array.from(field.options || []).some(
          (opt) => opt.selected !== opt.defaultSelected,
        )
      )
        return true;
    } else if (field.value !== field.defaultValue) {
      return true;
    }
  }
  return false;
}
function isEditingNow() {
  if ($("#innograd-agent")?.shadowRoot?.querySelector("textarea:focus"))
    return true;
  if (document.querySelector?.("input:focus,textarea:focus,select:focus"))
    return true;
  if (hasDialogInput($("#dialog"))) return true;
  const listInput = $("#list-query");
  if (listInput && listInput.value !== query) return true;
  return false;
}
function hasActiveReviewWork() {
  const current = parseDialogRecord($("#dialog"));
  if (["pending_review", "approved"].includes(current?.status)) return true;
  return (
    records().some((r) => ["pending", "approved"].includes(r.status)) ||
    reviewQueue.some((q) => ["queued", "running"].includes(q.job_status))
  );
}
function queueItemFor(recordId) {
  return reviewQueue.find((item) => item.submission_id === recordId) || null;
}
function hasStudentReviewAdvice(r) {
  if (r.raw.annual_review || isAssessment(r.kind)) return false;
  return queueItemFor(r.id)?.student_action_required === true;
}
function isStudentCorrectionNeeded(r) {
  if (!r) return false;
  if (r.raw?.annual_review) {
    return (
      r.raw.annual_review.state === "returned" ||
      Boolean(r.raw.annual_review.can_supplement)
    );
  }
  return r.status === "returned";
}
function hasArchivedReviewAdvice(r) {
  return Boolean(r && r.status === "archived" && hasStudentReviewAdvice(r));
}
function pageForKind(kind) {
  return (
    {
      paper: "papers",
      patent: "patents",
      software_copyright: "software",
      research_project: "projects",
      competition: "competitions",
      exchange: "exchanges",
      annual: "tasks",
      midterm: "midterm",
      scholarship: "scholarship",
    }[kind] || ""
  );
}
const reviewNotificationOutcomeMeta = {
  archived: {
    label: "审核通过并已归档",
    tone: "",
    nextStep: "成果已正式归档并同步至成长画像，点击查看归档详情。",
  },
  returned: {
    label: "已退回，需要补正",
    tone: "red",
    nextStep: "请查看审核意见，修改材料后重新提交。",
  },
  institution_required: {
    label: "已转交机构复核",
    tone: "amber",
    nextStep: "无需重复提交，请等待教师或管理端复核结果。",
  },
};
function describeReviewNotification(n) {
  const base = reviewNotificationOutcomeMeta[n.outcome] || {
    label: "审核状态更新",
    tone: "gray",
    nextStep: "点击查看对应材料详情。",
  };
  const rec = records().find((r) => r.id === n.submission_id) || null;
  const queueItem = rec ? queueItemFor(rec.id) : null;
  const latestVersion = rec
    ? (rec.versionNumber ?? rec.versions?.length ?? 0)
    : null;
  const currentVersionId = rec?.raw?.current_version_id || "";
  const versionChanged = Boolean(
    rec &&
    ((currentVersionId && n.version_id && currentVersionId !== n.version_id) ||
      (latestVersion && latestVersion > n.version_number)),
  );
  const expectedStatus =
    n.outcome === "archived"
      ? "archived"
      : n.outcome === "returned"
        ? "returned"
        : "pending";
  const statusChanged = Boolean(
    rec &&
    rec.status !== expectedStatus &&
    !(n.outcome === "archived" && rec.status === "approved"),
  );
  const institutionRetried = Boolean(
    rec &&
    n.outcome === "institution_required" &&
    !versionChanged &&
    rec.status === "pending" &&
    queueItem &&
    !queueItem.institution_required,
  );
  const isStale = versionChanged || statusChanged || institutionRetried;
  const currentStatusText = rec
    ? recordDisplayStatus(rec.status, rec.raw?.annual_review, rec.id)
    : "";
  const staleSummary = isStale
    ? versionChanged && latestVersion
      ? `历史通知 · 已更新至${submissionLabel(latestVersion)}（${currentStatusText}）`
      : `历史通知 · 当前状态：${currentStatusText}`
    : "";
  const nextStep = isStale
    ? rec.status === "returned"
      ? "该材料当前仍待补正，点击查看最新意见并修改。"
      : "该材料已有最新进展，点击查看最新提交和审核进度。"
    : base.nextStep;
  return {
    ...n,
    outcomeLabel: base.label,
    outcomeTone: base.tone,
    timeText: formatDateTime(n.created_at),
    nextStep,
    isStale,
    staleSummary,
    currentVersion: latestVersion,
    currentStatusText,
  };
}
function unreadReviewNotificationCount() {
  if (role !== "student") return 0;
  return reviewNotifications.filter((n) => !n.read).length;
}
function reviewFinding(check, actionHtml = "") {
  const name = reviewName(check.rule_id);
  const label =
    check.severity === "suggestion" && check.conclusion === "not_applicable"
      ? "提醒"
      : reviewConclusions[check.conclusion] || "待核对";
  const evidence = check.evidence || [];
  return `<div class="review-finding">
    <div class="review-line"><strong>${esc(name)}</strong><span>${esc(label)}</span></div>
    <p>${esc(reviewText(check.explanation))}</p>
    ${check.suggestion ? `<p><strong>建议</strong> ${esc(reviewText(check.suggestion))}</p>` : ""}
    ${(check.limitations || []).map((note) => `<p>${esc(reviewText(note))}</p>`).join("")}
    ${
      evidence.length
        ? `<details><summary>查看原文依据（${evidence.length}）</summary>
      ${evidence
        .map(
          (item) => `<blockquote>${esc(item.quote)}
        <button class="linkbtn" data-action="file:${esc(item.file_id)}">下载原件${evidencePlace(item) ? " · " + esc(evidencePlace(item)) : ""}</button>
      </blockquote>`,
        )
        .join("")}</details>`
        : ""
    }
    ${actionHtml ? `<div class="actions" style="margin-top:8px;margin-bottom:0">${actionHtml}</div>` : ""}
  </div>`;
}

function studentReviewStatusText(raw, ai) {
  if (ai?.result?.simulation) return "审核演示模式";
  if (raw.status === "approved") return "审核通过，正在自动归档";
  if (raw.status === "archived")
    return ai?.student_action_required
      ? "已归档 · 可补充证明"
      : "审核通过并已归档";
  if (raw.status === "returned") return "待补正";
  if (raw.status === "pending_review") return studentPendingStatusLabel(ai);
  return "待提交";
}

function materialReview(raw, ai, action, options = {}) {
  const isStudent = role === "student";
  const simulatedDecision =
    !ai &&
    raw.decisions?.find(
      (d) =>
        d.version_id === raw.current_version_id &&
        d.actor_type === "simulation",
    );
  const {
    canCorrect = false,
    canUpdate = false,
    roleOptions = {},
    registerTarget = null,
  } = options;
  const busy =
    ["queued", "running"].includes(ai?.status) ||
    raw.status === "approved" ||
    (raw.status === "pending_review" && !ai && Boolean(raw.current_version_id));
  const findings = [];
  const other = [];
  for (const check of ai?.result?.checks || []) {
    const needsAttention =
      check.severity === "suggestion" ||
      !["compliant", "not_applicable"].includes(check.conclusion) ||
      check.limitations?.length;
    if (needsAttention) findings.push(check);
    else other.push(check);
  }
  const supportTargeted =
    isStudent &&
    isAchievementKind(raw.kind) &&
    (canCorrect || canUpdate) &&
    typeof registerTarget === "function";
  const feedback = supportTargeted
    ? extractReviewFeedback(raw, ai, {
        roleOptions,
        reviewName,
        reviewText,
        reviewConclusions,
      })
    : null;
  const feedbackByRule = new Map(
    (feedback?.items || [])
      .filter((item) => item.sourceType === "ai_check")
      .map((item) => [item.ruleId, item]),
  );
  let hasTargetedButton = false;
  const makeTargetButton = (target) => {
    if (!target || !supportTargeted) return "";
    const key = registerTarget(target);
    hasTargetedButton = true;
    const actionPrefix = canUpdate ? "update-attachment" : "correct-attachment";
    return btn(
      targetActionLabel(target, { forArchivedUpdate: canUpdate }),
      `${actionPrefix}:${raw.id}:${key}`,
      true,
    );
  };
  const findingsHtml = findings
    .map((check) => {
      const target = feedbackByRule.get(check.rule_id || "")?.target || null;
      return reviewFinding(check, makeTargetButton(target));
    })
    .join("");
  const decisionItems = (feedback?.items || []).filter(
    (item) => item.sourceType === "decision",
  );
  const decisionHtml = decisionItems
    .map((item) => {
      const targetBtn = makeTargetButton(item.target);
      return `<div class="review-finding">
        <div class="review-line"><strong>${esc(item.title)}</strong><span>${esc(item.conclusionLabel)}</span></div>
        <p style="white-space:pre-wrap">${esc(item.summary)}</p>
        ${targetBtn ? `<div class="actions" style="margin-top:8px;margin-bottom:0">${targetBtn}</div>` : ""}
      </div>`;
    })
    .join("");
  const fallbackAction =
    hasTargetedButton && action
      ? canUpdate
        ? btn("通过更新成果进展打开完整编辑页", "update:" + raw.id)
        : btn("打开完整编辑页", "edit:" + raw.id)
      : action;
  const status = isStudent
    ? studentReviewStatusText(raw, ai)
    : ai?.result?.simulation || simulatedDecision
      ? "演示报告，仅供预览"
      : ai
        ? jobLabels[ai.status] || "等待更新"
        : capabilities.model_configured
          ? "尚未启动"
          : "待配置";
  const history = ai?.historical_only && !ai.student_action_required && !busy;
  const title = ai?.student_action_required
    ? raw.status === "archived"
      ? "建议补充证明材料"
      : "材料待补正"
    : raw.status === "returned"
      ? "材料待补正"
      : "材料审核";
  const studentProgressHint =
    isStudent && busy
      ? '<p class="review-message">材料正在后台审核，您可以关闭窗口、离开页面或继续填写其他材料，审核结果将自动更新并发送站内提醒。</p>'
      : isStudent &&
          ["failed", "cancelled"].includes(ai?.status) &&
          raw.status === "pending_review"
        ? '<p class="review-message">本次自动核验未完成，系统或教师将跟进处理，无需重复提交。</p>'
        : "";
  const toolsHtml = isStudent
    ? `<div class="actions">${btn("刷新进度", "record:" + raw.id)}</div>`
    : `<details class="review-tools" ${busy || ai?.error || !ai ? "open" : ""}><summary>审核任务</summary>
      ${!ai && !simulatedDecision ? "<p>材料正式提交后将排队审核。</p>" : ""}
      <div class="actions">
        ${raw.current_version_id && !busy ? btn(capabilities.model_configured ? "启动或重新审核" : "查看服务状态", "ai:" + raw.id) : ""}
        ${["queued", "running"].includes(ai?.status) ? btn("取消本次审核", "cancel-ai:" + ai.id + ":" + raw.id) : ""}
        ${btn("刷新详情", "record:" + raw.id)}
      </div>
    </details>`;
  return `<section class="material-review" aria-label="材料审核">
    <div class="review-line"><h3>${title}</h3><span role="status">${history ? "历史参考 · " : ""}${esc(status)}</span></div>
    ${materialReviewNotice(raw, ai)}
    ${simulatedDecision ? `<p>${esc(reviewOpinion(simulatedDecision))}</p>` : ""}
    ${studentProgressHint}
    ${!isStudent && ai?.error ? `<p class="warn">${esc(reviewText(ai.error))}</p>` : ""}
    ${findingsHtml}
    ${decisionHtml}
    ${fallbackAction}
    ${other.length ? `<details class="review-rest"><summary>${findings.length || decisionItems.length ? "其他核对项" : "查看核对结果"}（${other.length}）</summary>${other.map((check) => reviewFinding(check)).join("")}</details>` : ""}
    ${toolsHtml}
  </section>`;
}

function materialReviewNotice(raw, ai) {
  if (!ai) return "";
  const label = ai.material_review?.label || "请核对审核意见";
  const activePending = raw.status === "pending_review" && !ai.historical_only;
  if (ai.student_action_required) {
    if (me.id !== raw.student_id) {
      return `<p class="review-message">${raw.status === "archived" ? "已建议学生补充证明。原归档记录仍然有效。" : "等待学生修改并重新提交。"}</p>`;
    }
    const message =
      raw.status === "archived"
        ? "原归档记录仍然有效。如需补充证明，可通过“更新成果进展”提交新版本。"
        : "请按以下意见修改材料、补充证明后重新提交。";
    return `<p class="review-message">${message}</p>`;
  }
  if (
    raw.status === "returned" &&
    ai.historical_only &&
    me.id === raw.student_id
  ) {
    return '<p class="review-message">以下审核意见针对上次提交的版本。请按退回意见修改材料后重新提交。</p>';
  }
  if (ai.institution_required && activePending) {
    return `<div class="callout amber">已转交机构处理：${esc(label)}</div>`;
  }
  return "";
}
function studentNavCounts() {
  const counts = { training: 0, achievements: 0, byPage: {} };
  if (role !== "student") return counts;
  const submitted = new Set();
  const mine = dedupeById(records().filter((r) => r.student === me.id));
  for (const record of mine) {
    if (record.task && record.status !== "draft") submitted.add(record.task);
    if (!isStudentCorrectionNeeded(record)) continue;
    const targetPage = pageForKind(record.kind);
    if (targetPage) {
      counts.byPage[targetPage] = (counts.byPage[targetPage] || 0) + 1;
    }
    if (isAssessment(record.kind) || record.kind === "annual")
      counts.training++;
    else counts.achievements++;
  }
  counts.training += tasks().filter(
    (task) =>
      task.students.includes(me.id) &&
      task.publication_status !== "published" &&
      !submitted.has(task.id) &&
      new Date(task.deadline) >= new Date(),
  ).length;
  return counts;
}
function sidebar(available, notices) {
  const previous = document.querySelector(".sidebar nav[data-current]");
  const counts = studentNavCounts();
  const badge = (count, label) =>
    count ? `<span class="count" title="${label}">${count}</span>` : "";
  function link([key, symbol, label], child = false) {
    const current = page === key;
    const count =
      key === "reviews"
        ? badge(pendingCount(), "待审核")
        : key === "alerts"
          ? badge(notices, "待处理提醒与未读通知")
          : role === "student" && counts.byPage[key]
            ? badge(counts.byPage[key], "待补正")
            : "";
    return `<button class="nav${child ? " nav-child" : ""}${current ? " active" : ""}" data-page="${key}" title="${label}"${current ? ' aria-current="page"' : ""}>
      ${child ? "" : `<span class="campus-nav-icon">${icon(symbol, 16)}</span>`}
      <span class="nav-text">${label}</span>${count}</button>`;
  }
  const items = available.map((item) => {
    const key = item[0];
    if (key === "settings") return "";
    const group = groupFor(key);
    if (!group) return link(item);
    const children = group.pages
      .map((id) => available.find(([value]) => value === id))
      .filter(Boolean);
    if (children[0] !== item) return "";
    const active = group.pages.includes(page);
    const expanded =
      previous?.dataset.current === page
        ? previous.querySelector(`[data-group="${group.id}"]`)?.open
        : active;
    return `<details data-group="${group.id}" ${expanded ? "open" : ""}>
      <summary class="nav${active ? " group-active" : ""}" title="${group.label}">
        <span class="campus-nav-icon">${icon(group.icon, 16)}</span>
        <span class="nav-text">${group.label}</span>
        ${badge(counts[group.id], group.id === "training" ? "培养待办" : "待补正成果")}
        <span class="nav-chevron" aria-hidden="true">›</span>
      </summary>
      ${children.map((child) => link(child, true)).join("")}
    </details>`;
  });
  return `<nav aria-label="业务服务" data-current="${page}">${items.join("")}</nav>
    <div class="sidebar-bottom">
      ${link(available.find(([key]) => key === "settings"))}
      <button class="online" data-action="logout">${icon("logout", 16)}<span>退出登录</span></button>
    </div>`;
}
async function go(p) {
  $("#dialog").close();
  page = p;
  filter = p === "alerts" ? "active" : "all";
  subFilter = "all";
  query = "";
  pageNum = 1;
  menu = false;
  if (
    p !== "portraits" &&
    new URLSearchParams(location.search).has("student")
  ) {
    const url = new URL(location.href);
    url.searchParams.delete("student");
    history.replaceState(null, "", url);
  }
  location.hash = p;
  await refresh();
}
function normalizePage() {
  if (role === "operator" && !["dashboard", "settings", "logs"].includes(page))
    page = "settings";
  if (
    (role === "student" &&
      ["students", "reviews", "rules", "logs"].includes(page)) ||
    (role !== "manager" && page === "rules")
  )
    page = "dashboard";
  if (!navs.some((n) => n[0] === page)) page = "dashboard";
}
function render() {
  if (!me) return loginView();
  normalizePage();
  const title = navs.find((n) => n[0] === page)[2];
  const parent = groupFor(page);
  const available = navs.filter(
    (n) =>
      (role !== "operator" ||
        ["dashboard", "settings", "logs"].includes(n[0])) &&
      !(
        role === "student" &&
        ["students", "reviews", "rules", "logs"].includes(n[0])
      ) &&
      !(role === "teacher" && n[0] === "rules"),
  );
  const notices =
    (workbench?.reminder_count ??
      visibleAlerts().filter((a) => a.status === "open").length) +
    unreadReviewNotificationCount();
  $("#app").innerHTML =
    `<div class="shell campus-shell ${menu ? "menu-open" : ""}"><header class="campus-masthead"><button class="campus-menu" data-action="menu" aria-label="展开或收起导航">${icon("menu", 24)}</button><a class="campus-brand" href="#dashboard" data-page="dashboard"><span class="campus-seal">${icon("book", 25)}</span><span><strong>InnoGrad</strong><span class="campus-brand-title">研究生培养管理</span><small>上海智能教育研究院</small></span></a><nav class="campus-topnav" aria-label="主导航"><button data-page="dashboard" class="${page === "dashboard" ? "active" : ""}">我的首页</button>${role !== "operator" ? `<button data-page="portraits" class="${page === "portraits" ? "active" : ""}">学业生涯</button><button data-page="alerts" class="${page === "alerts" ? "active" : ""}">消息中心 ${notices ? `<em>${notices}</em>` : ""}</button><button data-page="tasks" class="${page === "tasks" ? "active" : ""}">培养任务</button>` : ""}</nav><form id="global-search" class="searchbox campus-search">${icon("search", 16)}<input aria-label="全局搜索" name="q" placeholder="搜索学生、任务、成果" autocomplete="off"></form><button class="campus-account" data-page="settings" aria-label="当前账号与系统设置"><span class="avatar">${esc(actor().slice(0, 1))}</span><span>${esc(actor())}<small>${roleName()}</small></span></button></header><div class="mobile-scrim" data-action="menu"></div><aside class="sidebar">${sidebar(available, notices)}</aside><div class="main"><header class="topbar"><nav class="campus-crumbs" aria-label="面包屑"><button class="campus-home-tab" data-page="dashboard">首页</button>${parent ? `<span>${parent.label}</span>` : ""}<span class="campus-current-tab" aria-current="page">${title}</span></nav><div class="campus-tab-tools"><button data-action="refresh" aria-label="刷新当前页面">${icon("history", 15)}</button><span>${new Date().toLocaleDateString("zh-CN")}</span></div></header><main class="content">${views[page]()}<footer class="footer"><span>InnoGrad · 上海智能教育研究院</span><span>研究生培养与成长管理</span></footer></main></div></div>`;
  const operations = $("#annual-operations");
  if (operations) {
    operations.append(
      renderAnnualOperations(annualOperations, {
        api,
        reload: refresh,
        run: (fn) => fn().catch(showError),
        buttonClass: "btn",
      }),
    );
  }
  lastRenderKey = refreshStateKey();
  bind();
}
const heading = (title, sub, actions = "") =>
  `<div class="page-heading"><div><h1>${title}</h1><p>${sub}</p></div><div class="actions">${actions}</div></div>`;
const empty = (
  text = "暂无相关记录",
  sub = "调整筛选条件，或创建一条新记录。",
) => `<div class="empty">${icon("archive")}<h3>${text}</h3><p>${sub}</p></div>`;
function statCards(statusCounts) {
  const total = Object.values(statusCounts).reduce(
    (sum, count) => sum + count,
    0,
  );
  return `<div class="stats">${[
    [
      role === "student" ? "我的培养任务" : "在读研究生",
      role === "student"
        ? dashboardTaskCount()
        : (workbench?.student_count ?? visibleStudents().length),
      role === "student" ? "项" : "人",
      "users",
      "当前授权范围内",
    ],
    [
      role === "student" ? "审核中的材料" : "待我审核",
      pendingCount(),
      "份",
      "review",
      role === "student" ? "材料处理进度" : "我的审核待办",
    ],
    ["已归档成果", archivedCount(), "份", "archive", "可查看每次提交的材料"],
    [
      "材料归档率",
      Math.round(((statusCounts.archived || 0) / (total || 1)) * 100),
      "%",
      "chart",
      "按当前材料记录计算",
    ],
  ]
    .map(
      ([label, value, unit, ico, foot]) =>
        `<div class="stat"><div class="stat-label">${label}</div><div class="stat-icon">${icon(ico)}</div><div class="stat-value">${value}<span>${unit}</span></div><div class="stat-foot"><em>↗</em>${foot}</div></div>`,
    )
    .join("")}</div>`;
}
function recordTable(rr, compact = false) {
  if (!rr.length)
    return empty("暂无相关材料", "材料提交后，可在这里查看审核进度。");
  return `<div class="table-wrap campus-records"><table><thead><tr><th>学生</th><th>材料类型 / 名称</th>${compact ? "" : "<th>复核教师</th><th>更新时间</th>"}<th>状态</th><th>操作</th></tr></thead><tbody>${rr
    .map((r) => {
      const compactTitle =
        r.kind === "paper"
          ? "论文成果申报"
          : r.kind === "annual"
            ? "年度考核报告"
            : r.title;
      const versionNumber = r.versionNumber ?? r.versions?.length;
      const subBadges =
        r.kind === "competition"
          ? `${r.awardLevel ? `<span class="award-pill">${esc(r.awardLevel)}</span>` : ""}${r.proofMode ? `<span class="mode-pill mode-proof">${esc(proofModeLabels[r.proofMode] || r.proofMode)}</span>` : ""}`
          : r.kind === "exchange" && r.participationMode
            ? `<span class="mode-pill mode-${esc(r.participationMode)}">${esc(exchangeModeLabels[r.participationMode] || r.participationMode)}</span>`
            : "";
      const archivedAdvice = hasArchivedReviewAdvice(r);
      const studentActionLabel =
        role === "student" && r.raw.annual_review?.state === "needs_evidence"
          ? "查看补证要求"
          : role === "student" && archivedAdvice
            ? "查看补充建议"
            : role === "student" && r.status === "returned"
              ? "查看意见并修改"
              : role === "student" && r.status === "draft"
                ? "继续填写"
                : r.status === "pending" &&
                    ["teacher", "manager"].includes(role) &&
                    (r.raw.annual_review?.can_decide ??
                      r.raw.reviewer_id === me.id)
                  ? "去审核"
                  : "查看详情";
      return `<tr><td>${person(r.student)}</td><td><div class="cell-title" style="--title-width:${compact ? "190" : "280"}px">${esc(compact ? compactTitle : r.title)}</div><small style="display:block;margin-top:6px">${esc(KIND_LABELS[r.kind] || "培养材料")}${subBadges ? " " + subBadges : ""} · ${versionNumber ? submissionLabel(versionNumber) : "草稿"}</small></td>${compact ? "" : `<td data-label="复核教师">${esc(r.reviewer)}</td><td data-label="更新时间">${esc(date(r.updated))}</td>`}<td>${badge(r.status, r.raw.annual_review, r.id)}${archivedAdvice ? ' <span class="badge amber">可补充证明</span>' : ""}</td><td><button class="linkbtn" data-action="record:${r.id}">${studentActionLabel} &nbsp;↗</button></td></tr>`;
    })
    .join("")}</tbody></table></div>`;
}

function progress(t) {
  const ids = t.students.filter((s) =>
      visibleStudents().some((v) => v.id === s),
    ),
    done = records().filter(
      (r) => r.task === t.id && r.effective && ids.includes(r.student),
    ).length,
    total = ids.length;
  return { done, total, percent: Math.round((done / (total || 1)) * 100) };
}
const heroArt = `<svg class="hero-art" viewBox="0 0 300 200" fill="none" aria-hidden="true"><circle cx="170" cy="115" r="87" stroke="#c4d4bd"/><circle cx="170" cy="115" r="66" stroke="#cfddc6"/><path d="M40 170L153 105l113 56-108 57z" fill="#d0dcc6"/><path d="M89 147l67-37 67 34-67 39z" fill="#a7bea1"/><path d="M89 147v12l67 34v-10z" fill="#789c7c"/><path d="M156 183l67-39v12l-67 37z" fill="#c1d0b2"/><path d="M95 132l67-37 67 34-67 39z" fill="#f9fbf2"/><path d="M95 132v10l67 34v-8z" fill="#bdcead"/><path d="M162 168l67-39v10l-67 37z" fill="#dce5d1"/><path d="M107 112l55-31 55 28-55 32z" fill="#5b8566"/><path d="M107 112v10l55 29v-10z" fill="#3d684e"/><path d="M162 141l55-32v10l-55 32z" fill="#82a17a"/><path d="M119 65l48-25 52 26-48 27z" fill="#284f3f"/><path d="M138 80v20c18 12 35 11 51-1V82" fill="#517b58"/><path d="M119 65l48-25 52 26-48 27z" fill="#355f49"/><path d="M171 67l29 15v30" stroke="#c4ba7f" stroke-width="2"/><path d="M196 111h8l2 16h-12z" fill="#c4ba7f"/><path d="M63 107v-18m-9 9h18M244 70V58m-6 6h12" stroke="#9eb497"/><circle cx="83" cy="53" r="3" fill="#a4ba9b"/><circle cx="250" cy="141" r="3" fill="#9ab391"/></svg>`;
function dashboard() {
  const rr = dedupeById(records());
  const statusCounts =
    workbench?.status_counts ??
    rr.reduce((counts, r) => {
      const status = r.status === "pending" ? "pending_review" : r.status;
      counts[status] = (counts[status] || 0) + 1;
      return counts;
    }, {});
  const todoGroups =
    workbench?.todos ??
    Object.fromEntries(
      ["all", "pending", "returned"].map((key) => {
        const matched = rr.filter((r) => {
          const review = r.raw.annual_review;
          if (review && role === "student") {
            return (
              key !== "pending" &&
              (review.state === "returned" ||
                review.can_supplement ||
                review.can_appeal)
            );
          }
          if (review && role === "manager") {
            return key !== "returned" && review.can_decide;
          }
          if (role === "student") {
            if (key === "returned") return isStudentCorrectionNeeded(r);
            if (key === "pending")
              return ["pending", "approved"].includes(r.status);
            return ["pending", "approved", "returned", "draft"].includes(
              r.status,
            );
          }
          return key === "all"
            ? ["pending", "returned", "draft"].includes(r.status)
            : r.status === key;
        });
        return [key, { count: matched.length, items: matched.slice(0, 4) }];
      }),
    );
  const todo = todoGroups[filter] || todoGroups.all;
  const archivedAdviceRecords =
    role === "student"
      ? rr.filter((r) => r.student === me.id && hasArchivedReviewAdvice(r))
      : [];
  const taskPreview =
    workbench?.tasks ??
    tasks()
      .slice(0, 3)
      .map((t) => ({ ...t, ...progress(t) }));
  const reminders =
    workbench?.reminders ??
    visibleAlerts()
      .filter((a) => a.status === "open")
      .slice(0, 3);
  const studentNotices =
    role === "student"
      ? [...reviewNotifications]
          .sort((a, b) => Number(a.read) - Number(b.read))
          .slice(0, 3)
          .map(describeReviewNotification)
      : [];
  const unreadNoticeCount = unreadReviewNotificationCount();
  const archivedAdviceSection = archivedAdviceRecords.length
    ? `<section class="card" style="margin-top:22px"><div class="card-head"><div><h2>已归档材料的补充建议 <span class="badge amber">${archivedAdviceRecords.length} 项</span></h2><p>原归档记录持续有效，不计入待补正，可按需补充证明材料</p></div></div>${recordTable(archivedAdviceRecords.slice(0, 4), true)}</section>`
    : "";
  const reviewNoticeCards = renderReviewNoticeList(studentNotices, {
    esc,
    icon,
    compact: true,
  });
  return (
    heading(
      role === "student" ? `${esc(actor())}，你好！` : "研究生培养工作台",
      "查看培养任务、材料审核进度和成长提醒。",
      btn("导出概览", "export:overview", false, "download") +
        btn(
          role === "manager"
            ? "发布培养任务"
            : role === "student"
              ? "登记论文成果"
              : role === "operator"
                ? "审核故障"
                : "自动审核",
          role === "manager"
            ? "new-task"
            : role === "student"
              ? "new-paper"
              : role === "operator"
                ? "navigate:settings"
                : "navigate:reviews",
          true,
          "plus",
        ),
    ) +
    `<section class="hero"><div class="hero-copy"><div class="eyebrow">EVERY STEP COUNTS</div><h2>培养进度概览</h2><p>当前有 ${dashboardTaskCount()} 项培养任务，${pendingCount()} 份材料${role === "student" ? "正在处理" : "待我审核"}。<br>请留意任务截止日期和材料补正要求。</p><button class="hero-link" data-page="tasks">查看本学年培养任务 ${icon("arrow", 15)}</button></div>${heroArt}<span class="hero-tag">GROWTH, WITH EVIDENCE.</span></section>${statCards(statusCounts)}<div class="dashboard-grid"><div class="stack" style="display:block"><section class="card"><div class="card-head"><h2>我的待办 <span class="badge amber">${todo.count} 项</span></h2><button class="linkbtn" data-page="${role === "student" ? "tasks" : "reviews"}">查看全部 →</button></div><div class="tabs">${[
      ["all", "全部待办"],
      ["pending", "待审核"],
      ["returned", role === "student" ? "待补正" : "待补证或补正"],
    ]
      .map(
        ([v, t]) =>
          `<button class="tab ${filter === v ? "active" : ""}" data-filter="${v}">${t}<span>${todoGroups[v].count}</span></button>`,
      )
      .join(
        "",
      )}</div>${recordTable(todo.items, true)}<div class="table-footer"><span>${role === "student" ? "保存草稿后，待补正提醒仍会保留。重新提交成功后，材料将进入审核。" : "年度报告审核通过后自动归档。材料有缺漏或内容不一致时，需由学生补充说明。"}</span><span>显示 ${todo.items.length} / ${todo.count}</span></div></section>${archivedAdviceSection}<section class="card" style="margin-top:22px"><div class="card-head"><div><h2>材料状态分布</h2><p>当前范围内全部材料 · 实时统计</p></div><div class="legend"><span><i style="background:#79a085"></i>材料数量</span></div></div><div class="chart">${distribution(statusCounts)}</div></section></div><div class="stack"><section class="card"><div class="card-head"><h2>培养任务进度</h2><button class="linkbtn" data-page="tasks">全部 ↗</button></div><div class="progress-body">${
      taskPreview
        .map((t) => {
          const percent = Math.round((t.done / (t.total || 1)) * 100);
          return `<div class="progress-row"><div class="progress-top"><span>${esc(t.title)}</span><span>${percent}%</span></div><div class="progress-track"><i style="width:${percent}%"></i></div><div class="progress-meta"><span>已归档 ${t.done} / ${t.total} 人</span><span>${date(t.deadline)} 截止</span></div></div>`;
        })
        .join("") || empty("暂无培养任务")
    }</div></section><section class="card"><div class="card-head"><h2>值得关注 ${unreadNoticeCount ? `<span class="badge red">${unreadNoticeCount} 条未读</span>` : ""}</h2><button class="linkbtn" data-page="alerts">关注与提醒 →</button></div>${reviewNoticeCards}${
      reminders
        .map(
          (a) =>
            `<div class="notice"><span class="notice-icon">${icon("bell")}</span><div><h3>${esc(student(a.student).name)} · ${esc(a.title)}</h3><p>${esc(a.text)}</p><button class="linkbtn" data-action="${a.automatic ? "warning" : "alert"}:${a.id}">查看并跟进 →</button></div></div>`,
        )
        .join("") ||
      (reviewNoticeCards
        ? ""
        : '<div class="notice"><p>暂无需要跟进的提醒。</p></div>')
    }<div class="notice"><span class="notice-icon" style="background:#edf5ff;color:#7596cc">${icon("shield")}</span><div><h3>如何解读成长画像</h3><p>成长画像展示材料记录，不能据此判定学生能力。</p></div></div></section></div></div>`
  );
}
function distribution(statusCounts) {
  const labels = visibleStatusLabels();
  const count = (status) =>
    statusCounts[status === "pending" ? "pending_review" : status] || 0;
  const max = Math.max(1, ...Object.keys(labels).map(count));
  return `<svg viewBox="0 0 600 160" role="img" aria-label="材料状态数量柱状图">${[0, 1, 2, 3].map((i) => `<line x1="35" y1="${25 + i * 32}" x2="580" y2="${25 + i * 32}" stroke="#e6eaf1" stroke-dasharray="3 4"/>`).join("")}${Object.entries(
    labels,
  )
    .map(([s, t], i) => {
      let n = count(s),
        h = (n / max) * 85;
      return `<rect x="${65 + i * 110}" y="${120 - h}" width="64" height="${h}" rx="4" fill="${["#a4b2cd", "#ffb17b", "#e78b98", "#34b5a2", "#8a7bdc"][i]}"/><text x="${97 + i * 110}" y="${112 - h}" text-anchor="middle" fill="#68768b" font-size="11">${n}</text><text x="${97 + i * 110}" y="145" text-anchor="middle" fill="#8c96a5" font-size="11">${t}</text>`;
    })
    .join("")}</svg>`;
}
function listing(kind) {
  const meta = {
    papers: {
      title: "论文成果",
      sub: "记录论文进展和本人贡献。",
      action: ["登记论文", "new-paper"],
      match: (r) => r.kind === "paper",
    },
    patents: {
      title: "专利成果",
      sub: "登记专利申请，归档后可继续更新公开或授权进展。",
      action: ["登记专利", "new-patent"],
      match: (r) => r.kind === "patent",
    },
    software: {
      title: "软件著作权",
      sub: "登记软件全称、版本号、著作权人、个人开发工作及登记状态；已登记时补充登记号与登记日期。",
      action: ["登记软著", "new-software"],
      match: (r) => r.kind === "software_copyright",
    },
    projects: {
      title: "科研项目",
      sub: "记录科研项目或课题的阶段性成果，可关联实验报告、数据集、代码或原型。",
      action: ["登记科研项目", "new-project"],
      match: (r) => r.kind === "research_project",
    },
    competitions: {
      title: "竞赛与获奖",
      sub: "登记竞赛、奖项与本人角色，附证书或公示链接。",
      action: ["登记竞赛获奖", "new-competition"],
      match: (r) => r.kind === "competition",
    },
    exchanges: {
      title: "学术交流",
      sub: "记录参会、报告、海报与实践任务，并关联参与证明。",
      action: ["登记学术交流", "new-exchange"],
      match: (r) => r.kind === "exchange",
    },
    archives: {
      title: "成果档案",
      sub: "可查看历次提交的材料。更正期间原认定仍然有效。",
      action: null,
      match: (r) => !!r.effective,
    },
  }[kind] || {
    title: "审核工作台",
    sub: "从提交材料到正式归档，让每项审核有据可循。",
    action: null,
    match: (r) => (role === "teacher" ? r.raw.reviewer_id === me.id : true),
  };
  const kindRecords = dedupeById(records().filter(meta.match));
  const studentReturnedCount =
    role === "student"
      ? kindRecords.filter((r) => isStudentCorrectionNeeded(r)).length
      : 0;
  const studentArchivedAdviceCount =
    role === "student"
      ? kindRecords.filter((r) => hasArchivedReviewAdvice(r)).length
      : 0;
  const studentNoticeStrip =
    role === "student" && (studentReturnedCount || studentArchivedAdviceCount)
      ? `<div class="student-list-notices">${
          studentReturnedCount
            ? `<div class="callout amber student-action-banner"><span>当前有 <strong>${studentReturnedCount}</strong> 份材料待补正，请点击“查看意见并修改”完成补正并重新提交。</span><button type="button" class="linkbtn" data-action="filter-returned">${filter === "returned" ? "显示全部状态" : "仅看待补正"}</button></div>`
            : ""
        }${
          studentArchivedAdviceCount
            ? `<div class="callout student-action-banner"><span>另有 <strong>${studentArchivedAdviceCount}</strong> 份已归档材料有补充证明建议（原归档持续有效，不计入待补正）。</span></div>`
            : ""
        }</div>`
      : "";
  let rr = kindRecords;
  rr = rr.filter(
    (r) =>
      (filter === "all" || r.status === filter) &&
      (kind !== "competitions" ||
        subFilter === "all" ||
        r.proofMode === subFilter) &&
      (kind !== "exchanges" ||
        subFilter === "all" ||
        r.participationMode === subFilter) &&
      (!query ||
        (
          r.title +
          " " +
          (r.searchText || "") +
          " " +
          student(r.student).name +
          " " +
          student(r.student).number
        )
          .toLowerCase()
          .includes(query.toLowerCase())),
  );
  const summaryStrip =
    kind === "competitions"
      ? `<div class="summary-strip">${[
          ["竞赛总数", kindRecords.length],
          ["已归档", kindRecords.filter((r) => r.effective).length],
          ["待审核", kindRecords.filter((r) => r.status === "pending").length],
          [
            "附证书附件",
            kindRecords.filter((r) =>
              ["certificate_only", "certificate_and_link"].includes(
                r.proofMode,
              ),
            ).length,
          ],
          [
            "附公示链接",
            kindRecords.filter((r) =>
              ["link_only", "certificate_and_link"].includes(r.proofMode),
            ).length,
          ],
        ]
          .map(
            ([label, count]) =>
              `<div class="summary-chip"><span>${label}</span><strong>${count}</strong></div>`,
          )
          .join("")}</div>`
      : kind === "exchanges"
        ? `<div class="summary-strip">${[
            ["交流总数", kindRecords.length],
            ...exchangeModeMeta.map((m) => [
              m.label,
              kindRecords.filter((r) => r.participationMode === m.value).length,
            ]),
          ]
            .map(
              ([label, count]) =>
                `<div class="summary-chip"><span>${esc(label)}</span><strong>${count}</strong></div>`,
            )
            .join("")}</div>`
        : "";
  const subTabs =
    kind === "competitions"
      ? `<div class="tabs sub-tabs">${[
          ["all", "全部证明方式"],
          ["certificate_and_link", "证书+公示链接"],
          ["certificate_only", "仅证书附件"],
          ["link_only", "仅公示链接"],
        ]
          .map(
            ([v, t]) =>
              `<button class="tab ${subFilter === v ? "active" : ""}" data-subfilter="${v}">${t}<span>${v === "all" ? kindRecords.length : kindRecords.filter((r) => r.proofMode === v).length}</span></button>`,
          )
          .join("")}</div>`
      : kind === "exchanges"
        ? `<div class="tabs sub-tabs">${[
            ["all", "全部方式"],
            ...exchangeModeMeta.map((m) => [m.value, m.label]),
          ]
            .map(
              ([v, t]) =>
                `<button class="tab ${subFilter === v ? "active" : ""}" data-subfilter="${v}">${esc(t)}<span>${v === "all" ? kindRecords.length : kindRecords.filter((r) => r.participationMode === v).length}</span></button>`,
            )
            .join("")}</div>`
        : "";
  return (
    heading(
      meta.title,
      meta.sub,
      btn("导出清单", "export:" + kind, false, "download") +
        (meta.action && role === "student"
          ? btn(meta.action[0], meta.action[1], true, "plus")
          : ""),
    ) +
    summaryStrip +
    studentNoticeStrip +
    `<section class="card">${subTabs}<div class="toolbar"><input id="list-query" aria-label="筛选材料" placeholder="搜索学生姓名、学号或材料标题" value="${esc(query)}"><select id="status-filter" aria-label="材料状态"><option value="all">全部状态</option>${Object.entries(
      visibleStatusLabels(),
    )
      .map(
        ([v, t]) =>
          `<option value="${v}" ${filter === v ? "selected" : ""}>${t}</option>`,
      )
      .join(
        "",
      )}</select>${btn("查询", "search-list", true, "search")}</div>${recordTable(rr.slice((pageNum - 1) * 6, pageNum * 6))}<div class="table-footer"><span>共 ${rr.length} 条记录 · 当前角色：${roleName()}</span><div class="pagers">${Array.from({ length: Math.max(1, Math.ceil(rr.length / 6)) }, (_, i) => `<button data-pager="${i + 1}" class="${pageNum === i + 1 ? "active" : ""}">${i + 1}</button>`).join("")}</div></div></section>${kind === "archives" ? correctionPanel() : ""}`
  );
}
function correctionPanel() {
  const cc = state.corrections.filter((c) =>
    records().some((r) => r.id === c.record),
  );
  return cc.length
    ? `<section class="card" style="margin-top:22px"><div class="card-head"><h2>档案更正申请</h2></div>${cc.map((c) => `<div class="notice" style="justify-content:space-between"><div><h3>${esc(state.records.find((r) => r.id === c.record).title)}</h3><p>${esc(c.reason)} · ${esc({ pending: "待处理", opened: "更正中", rejected: "已驳回", completed: "已完成" }[c.status] || "待确认")}</p></div>${role === "manager" && c.status === "待处理" ? btn("处理申请", "handle-correction:" + c.id) : ""}</div>`).join("")}</section>`
    : "";
}
function taskView() {
  return (
    heading(
      "培养任务",
      "按培养阶段发布任务，查看应提交材料的学生名单和提交进度。",
      role === "manager" ? btn("发布培养任务", "new-task", true, "plus") : "",
    ) +
    `<div class="task-grid">${tasks()
      .map((t) => {
        const p = progress(t);
        return `<section class="card task-card"><div class="tagline"><span class="badge">${new Date(t.deadline) < new Date() ? "已截止" : "进行中"}</span><small>${esc(t.period)} 学年</small></div><h2>${esc(t.title)}</h2><p>${icon("calendar", 13)} &nbsp;截止日期 ${esc(date(t.deadline))}</p><p style="margin-top:7px">${icon("shield", 13)} &nbsp;${esc(t.template)}</p><div class="mini-progress"><div class="progress-top"><span>材料归档进度</span><span>${p.done} / ${p.total}</span></div><div class="progress-track"><i style="width:${p.percent}%"></i></div></div><div class="task-bottom"><small>复核教师 ${esc(t.reviewer)}</small><button class="linkbtn" data-action="task:${t.id}">${role === "student" && t.publication_status !== "published" ? "填写报告" : "查看任务"} →</button></div></section>`;
      })
      .join("")}</div>` +
    (tasks().length ? "" : empty("暂无任务"))
  );
}
function studentsView() {
  const ss = visibleStudents().filter((s) =>
    (s.name + s.number + s.major).includes(query),
  );
  return (
    heading(
      "学生管理",
      "学生主档、导师关系与研究方向，汇聚到同一份成长记录。",
      btn("批量登记材料", "intake") +
        (role === "manager"
          ? btn("导入名单", "import", false, "download") +
            btn("新增学生", "new-student", true, "plus")
          : ""),
    ) +
    `<section class="card" style="margin-bottom:20px"><div class="toolbar"><input id="list-query" aria-label="搜索学生" placeholder="搜索姓名、学号或专业" value="${esc(query)}">${btn("查询", "search-list", true, "search")}</div></section><div class="student-grid">${ss.map((s) => `<section class="card"><div class="profile-head"><span class="avatar">${esc(s.name.replace(/（模拟）$/, "").slice(-2))}</span><div><h2>${esc(s.name)}</h2><small>${esc(s.number)} · ${esc(s.year)}${s.degree && s.degree !== "未标注" ? " · " + esc(s.degree) : ""}</small></div></div><div class="profile-body"><p>${esc(s.major)} <span class="badge gray">${esc(s.stage)}</span></p><p class="muted" style="margin-top:12px">研究方向 · ${esc(s.direction)}<br>指导教师 · ${esc(s.teacher)}</p><div class="task-bottom"><small>${records().filter((r) => r.student === s.id && r.effective).length} 份已归档材料</small><div class="actions">${role === "manager" ? btn("编辑资料", "profile:" + s.id) : ""}<button class="linkbtn" data-action="student:${s.id}">查看学生档案 →</button></div></div></div></section>`).join("")}</div>` +
    (ss.length ? "" : empty("未找到学生"))
  );
}
const visibleAlerts = () =>
  [
    ...warningsData
      .filter((w) => ["open", "tracking"].includes(w.status))
      .map((w) => ({ ...w, status: "open", automatic: true })),
    ...state.alerts,
  ].filter((a) => visibleStudents().some((s) => s.id === a.student));
function alertsView() {
  return renderWarnings({
    warnings: warningsData,
    esc,
    icon,
    btn,
    heading,
    role,
    filter,
    query,
    student,
    manualAlerts: state.alerts,
    reviewNotifications:
      role === "student"
        ? reviewNotifications.map(describeReviewNotification)
        : [],
  });
}
function rulesView() {
  return (
    heading(
      "规则与模板",
      "新规则只用于之后发布的任务。",
      role === "manager" ? btn("发布规则新版本", "new-rule", true, "plus") : "",
    ) +
    `<div class="callout">发布后无法修改规则。如需调整，请重新发布规则。已有任务仍按原规则审核。</div><div class="task-grid">${[
      ...state.rules,
    ]
      .reverse()
      .map(
        (r) =>
          `<section class="card task-card"><div class="tagline"><span class="badge">${r.date ? "已发布" : "内置规则"}</span><small>${esc(r.date)}</small></div><h2>${esc(r.title)}</h2><p>${esc(r.content)}</p><div class="task-bottom"><small>已发布 · 不可覆盖</small><button class="linkbtn" data-action="rule:${r.id}">查看要求 →</button></div></section>`,
      )
      .join("")}</div>`
  );
}
const auditLabels = {
  login: "登录",
  logout: "退出登录",
  "submission.created": "创建申报",
  "draft.saved": "保存草稿",
  "version.submitted": "提交材料",
  "file.uploaded": "上传附件",
  "file.downloaded": "下载附件",
  "reviewer.reassigned": "调整复核教师",
  "review.approved": "审核通过",
  "review.returned": "退回补正",
  "agent.review_approved": "自动审核通过",
  "agent.review_returned": "自动退回补正",
  "ai.requested": "发起材料审核",
  "ai.cancelled": "取消材料审核",
  "portrait.snapshot_created": "更新成长画像",
  "correction.requested": "申请更正",
  "correction.opened": "同意更正",
  "correction.rejected": "驳回更正申请",
  "export.requested": "申请导出档案",
  "export.downloaded": "下载档案",
  "student.created": "新增学生",
  "student.profile_updated": "更新学生档案",
  "student_import.previewed": "预览学生导入结果",
  "student_import.committed": "导入学生",
  "rule.published": "发布规则",
  "task.published": "发布培养任务",
  "assessment.export": "导出评审结果",
  "assessment.review_deadline_updated": "修改核对截止时间",
  "assessment.correction_opened": "修改评审申报",
  "assessment.scored": "核定评分",
  "assessment.returned": "退回评审材料",
  "assessment.passed": "考核合格",
  "assessment.failed": "考核不合格",
  "annual_review.supplemented": "补交年度报告证明",
  "annual_review.appealed": "申请复核年度报告",
  "annual_review.decided": "裁定年度报告",
  "annual_review.operations_retried": "重试年度报告审核",
  "growth.goal": "设置阶段目标",
  "growth.milestone": "记录研究节点",
  "growth.feedback": "填写阶段反馈",
  "growth.reflection": "填写研究反思",
  "growth.plan_revised": "修改阶段计划",
  "growth.status_updated": "更新研究进度",
  "reminder.created": "创建提醒",
  "reminder.updated": "更新提醒",
  "warning.tracking": "跟进提醒",
  "warning.resolved": "处理提醒",
  "warning.dismissed": "排除提醒",
  "teacher_agent.create": "新建教师对话",
  "teacher_agent.rename": "重命名教师对话",
  "teacher_agent.archive": "归档教师对话",
  "teacher_agent.restore": "恢复教师对话",
  "teacher_agent.turn": "提交教师提问",
  "teacher_agent.query.error": "教师查询失败",
  "teacher_agent.query.clarification": "请求补充查询条件",
  "simulation.material_loaded": "载入模拟材料",
  "simulation.rich_cohort_loaded": "载入模拟学生数据",
};
function auditLabel(action) {
  if (Object.hasOwn(auditLabels, action)) return auditLabels[action];
  if (action.startsWith("teacher_agent.")) return "教师助手查询";
  if (action.endsWith(".update_opened")) return "更新成果进展";
  return "其他操作";
}

function logsView() {
  return (
    heading(
      "操作记录",
      "查看权限范围内的操作记录，最近 1000 条可导出。",
      btn("导出记录", "export:logs", false, "download"),
    ) +
    `<section class="card"><div class="table-wrap"><table><thead><tr><th>操作时间</th><th>操作人</th><th>操作内容</th><th>结果</th></tr></thead><tbody>${state.logs
      .slice(0, 100)
      .map(
        (l) =>
          `<tr><td>${esc(l.time)}</td><td>${esc(l.actor)}</td><td style="white-space:normal">${esc(auditLabel(l.action))}</td><td>${esc({ success: "成功", failure: "失败" }[l.result] || "—")}</td></tr>`,
      )
      .join("")}</tbody></table></div></section>`
  );
}
const views = {
  scholarship: () => assessmentPage(assessmentContext(), "scholarship"),
  midterm: () => assessmentPage(assessmentContext(), "midterm"),
  dashboard,
  students: studentsView,
  tasks: taskView,
  reviews: agentReviewView,
  papers: () => listing("papers"),
  patents: () => listing("patents"),
  software: () => listing("software"),
  projects: () => listing("projects"),
  competitions: () => listing("competitions"),
  exchanges: () => listing("exchanges"),
  archives: () => listing("archives"),
  portraits,
  alerts: alertsView,
  rules: rulesView,
  logs: logsView,
  settings: settingsView,
};
function assessmentContext() {
  return {
    me,
    role,
    state,
    api,
    post,
    patch,
    modal,
    refresh,
    toast,
    showRecord,
    editRecord,
  };
}
function modal(title, body, foot = "") {
  activeEditCleanup?.();
  activeEditCleanup = null;
  const d = $("#dialog");
  recordSeq++;
  delete d.dataset.record;
  d.innerHTML = `<div class="dialog-head"><h2 id="dialog-title">${esc(title)}</h2><button class="close" data-close aria-label="关闭">×</button></div><div class="dialog-body">${body}</div>${foot ? `<div class="dialog-foot">${foot}</div>` : ""}`;
  if (!d.open) d.showModal();
  d.querySelectorAll("[data-close]").forEach(
    (b) => (b.onclick = () => d.close()),
  );
  bind(d);
}
function formModal(title, fields, save, submit = "保存") {
  modal(
    title,
    `<form id="modal-form"><div class="form-grid">${fields}</div><div style="display:flex;justify-content:flex-end;gap:10px;margin-top:25px"><button type="button" class="btn" data-close>取消</button><button class="btn primary">${submit}</button></div></form>`,
  );
  $("#modal-form").onsubmit = async (e) => {
    e.preventDefault();
    const b = e.submitter;
    b.disabled = true;
    try {
      const result = await save(new FormData(e.target));
      $("#dialog").close();
      await refresh().catch(showError);
      if (result?.created) credentialsDialog(result.created);
      if (result?.openEdit)
        await editRecord({ id: result.openEdit }, result.editOptions);
    } catch (err) {
      toast(err.message);
    } finally {
      b.disabled = false;
    }
  };
}
const degreeSelect = (value) =>
  `<label>培养层次<select name="degree">${["未标注", "博士", "硕士"].map((v) => `<option value="${v}" ${value === v ? "selected" : ""}>${v}</option>`).join("")}</select></label>`;
const field = (label, name, value = "", type = "text", full = false) =>
    `<label class="${full ? "full" : ""}">${label}<input type="${type}" name="${name}" value="${esc(value)}" required></label>`,
  area = (label, name, value = "", required = true) =>
    `<label class="full">${label}<textarea name="${name}" ${required ? "required" : ""}>${esc(value)}</textarea></label>`;
async function openTask(id) {
  const isDashboardPreview = Boolean(workbench);
  const [students, materials, currentTasks, currentPeople] = isDashboardPreview
    ? await Promise.all([
        api("/students"),
        loadSubmissions(),
        api("/me/tasks"),
        api("/people"),
      ])
    : [visibleStudents(), state.records, tasks(), people];
  people = currentPeople;
  const task = currentTasks.find((t) => t.id === id);
  if (!task) throw Error("当前没有该任务的访问范围");
  taskDialog(
    task,
    students,
    isDashboardPreview ? materials.map(normalize) : materials,
  );
}
function taskTemplate(requirements) {
  return ASSESSMENT_LABELS[requirements.kind] || "年度报告";
}
function taskDialog(t, students, materials) {
  const closed = ["published", "ready_to_publish"].includes(
    t.publication_status,
  );
  const ids = (t.students || t.student_ids).filter((s) =>
    students.some((v) => v.id === s),
  );
  modal(
    t.title,
    `<div class="callout">${esc(t.period)} 学年 · ${esc(date(t.deadline))} 截止 · ${esc(taskTemplate(t.requirements))}</div><p>复核教师：${esc(t.reviewer || personName(t.reviewer_id))}。${closed ? (t.publication_status === "published" ? "成绩已发布。" : "核对期已结束。") : "请按任务要求填写并提交材料。"}</p>${renderTaskReferenceSummary(t.requirements, esc)}<h3 style="margin:20px 0">应交名单与当前进度</h3><div class="table-wrap"><table><thead><tr><th>学生</th><th>当前状态</th><th>操作</th></tr></thead><tbody>${ids
      .map((sid) => {
        const r = materials.find((r) => r.task === t.id && r.student === sid);
        let action;
        if (r)
          action = `<button class="linkbtn" data-action="record:${r.id}">查看材料</button>`;
        else if (closed)
          action =
            t.publication_status === "published"
              ? "已发布，未提交"
              : "核对期已结束，未提交";
        else if (role === "student")
          action = btn("开始填写", "start-task:" + t.id, true);
        else action = btn("添加提醒", "remind:" + t.id + ":" + sid);
        return `<tr><td>${person(sid, students)}</td><td>${r ? badge(r.status, r.raw.annual_review, r.id) : '<span class="badge gray">未提交</span>'}</td><td>${action}</td></tr>`;
      })
      .join("")}</tbody></table></div>`,
  );
}
function download(name, data, type = "application/json") {
  const blob =
    data instanceof Blob
      ? data
      : new Blob(
          [typeof data === "string" ? data : JSON.stringify(data, null, 2)],
          { type },
        );
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function parseCSV(text) {
  const rows = [];
  let row = [],
    cell = "",
    quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === '"') {
      if (quoted && text[i + 1] === '"') {
        cell += '"';
        i++;
      } else quoted = !quoted;
    } else if (ch === "," && !quoted) {
      row.push(cell);
      cell = "";
    } else if ((ch === "\n" || ch === "\r") && !quoted) {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(cell);
      if (row.some((v) => v.trim())) rows.push(row);
      row = [];
      cell = "";
    } else cell += ch;
  }
  if (quoted) throw Error("CSV 引号不完整");
  row.push(cell);
  if (row.some((v) => v.trim())) rows.push(row);
  return rows.map((r) => r.map((v) => v.trim().replace(/^\uFEFF/, "")));
}
function bind(root = document) {
  root.querySelectorAll(".sidebar summary").forEach((summary) => {
    summary.onclick = (event) => {
      if (!menu || !window.matchMedia("(min-width: 701px)").matches) return;
      event.preventDefault();
      menu = false;
      document.querySelector(".campus-shell").classList.remove("menu-open");
      summary.parentElement.open = true;
    };
  });
  root.querySelectorAll("[data-page]").forEach(
    (b) =>
      (b.onclick = (e) => {
        e.preventDefault();
        $("#dialog").close();
        go(b.dataset.page).catch(showError);
      }),
  );
  root.querySelectorAll("[data-action]").forEach((b) => {
    b.type = "button";
    b.onclick = async () => {
      if (b.disabled) return;
      b.disabled = true;
      try {
        await action(b.dataset.action);
      } catch (e) {
        showError(e);
      } finally {
        b.disabled = false;
      }
    };
  });
  root.querySelectorAll("[data-filter]").forEach(
    (b) =>
      (b.onclick = () => {
        filter = b.dataset.filter;
        pageNum = 1;
        render();
      }),
  );
  root.querySelectorAll("[data-subfilter]").forEach(
    (b) =>
      (b.onclick = () => {
        subFilter = b.dataset.subfilter;
        pageNum = 1;
        render();
      }),
  );
  root.querySelectorAll("[data-pager]").forEach(
    (b) =>
      (b.onclick = () => {
        pageNum = +b.dataset.pager;
        render();
      }),
  );
  root
    .querySelectorAll("[data-close]")
    .forEach((b) => (b.onclick = () => $("#dialog").close()));
  if (root !== document) return;
  if ($("#status-filter"))
    $("#status-filter").onchange = (e) => {
      filter = e.target.value;
      pageNum = 1;
      render();
    };
  if ($("#list-query"))
    $("#list-query").onkeydown = (e) => {
      if (e.key === "Enter") action("search-list");
    };
  const selectedPlan = $(".pa-scroll [aria-pressed=true]");
  if (selectedPlan) {
    const list = selectedPlan.closest(".pa-scroll");
    const bottom =
      selectedPlan.getBoundingClientRect().bottom -
      list.getBoundingClientRect().bottom;
    if (bottom > 0) list.scrollTop = bottom;
  }
  if ($("#growth-period"))
    $("#growth-period").onchange = (e) => {
      growthFocus = "";
      growthPeriod = e.target.value;
      refresh().catch(showError);
    };
  if ($("#portrait-student"))
    $("#portrait-student").onchange = (e) => {
      selectedStudent = e.target.value;
      growthTab = "personal";
      refresh().catch(showError);
    };
  $("#global-search").onsubmit = async (e) => {
    e.preventDefault();
    const q = new FormData(e.target).get("q").trim();
    if (!q) return;
    try {
      const [students, materials, cultivationTasks] = await Promise.all([
        api("/students"),
        loadSubmissions(),
        api("/me/tasks"),
      ]);
      const hits = [
        ...students
          .filter((s) => (s.name + s.number).includes(q))
          .map((s) => ({
            title: s.name + " · " + s.number,
            action: "student:" + s.id,
          })),
        ...materials
          .map(normalize)
          .filter((r) => r.title.includes(q))
          .map((r) => ({ title: r.title, action: "record:" + r.id })),
        ...cultivationTasks
          .filter((t) => t.title.includes(q))
          .map((t) => ({ title: t.title, action: "task:" + t.id })),
      ];
      modal(
        "搜索结果",
        `<div class="search-results">${hits.map((h) => `<button data-action="${h.action}">${esc(h.title)} <span style="float:right">↗</span></button>`).join("") || empty("没有找到匹配内容", "尝试学生姓名、学号或材料标题。")}</div>`,
      );
    } catch (error) {
      showError(error);
    }
  };
}

function publishSession({ initial = false } = {}) {
  window.dispatchEvent(
    new CustomEvent("innograd:session", {
      detail: me ? { user: me, api, initial } : null,
    }),
  );
}
async function api(path, options = {}) {
  options.signal?.throwIfAborted();
  const requestUser = me;
  const headers = { "X-CSRF-Token": csrf, ...options.headers };
  if (options.body && !(options.body instanceof FormData))
    headers["Content-Type"] = "application/json";
  if (
    options.method === "POST" ||
    (options.method === "PATCH" && path.startsWith("/assessment-tasks/"))
  )
    headers["Idempotency-Key"] = options.key || id();
  let response;
  try {
    response = await fetch("/api/v1" + path, {
      credentials: "same-origin",
      cache: "no-store",
      ...options,
      headers,
    });
  } catch {
    options.signal?.throwIfAborted();
    throw Error("网络连接中断。请刷新页面，确认操作是否成功。");
  }
  const data = await response
    .json()
    .catch(() => ({ detail: "暂时无法读取结果，请刷新后重试。" }));
  options.signal?.throwIfAborted();
  if (!response.ok) {
    if (response.status === 401 && me === requestUser) {
      refreshSeq++;
      recordSeq++;
      lastRenderKey = "";
      connectionLost = false;
      me = null;
      csrf = "";
      workbench = null;
      reviewNotifications = [];
      detailFiles = [];
      publishSession();
      state = {
        students: [],
        records: [],
        tasks: [],
        alerts: [],
        rules: [],
        logs: [],
        corrections: [],
      };
      $("#dialog").close();
      loginView();
    }
    const error = new Error(
      typeof data.detail === "string"
        ? data.detail
        : Array.isArray(data.detail)
          ? "请检查必填内容和填写格式后重试。"
          : "请求失败",
    );
    error.status = response.status;
    throw error;
  }
  return data;
}
const post = (p, b = {}) => api(p, { method: "POST", body: JSON.stringify(b) });
function modalPost(path) {
  const keys = new Map();
  return async (payload) => {
    const body = JSON.stringify(payload);
    if (!keys.has(body)) keys.set(body, id());
    const result = await api(path, {
      method: "POST",
      body,
      key: keys.get(body),
    });
    if (!result?.id) throw Error("未收到完整的创建结果，请重试");
    return result;
  };
}
const patch = (p, b) => api(p, { method: "PATCH", body: JSON.stringify(b) });
const personName = (id) => people.find((p) => p.id === id)?.name || "未分配";
const displayStatus = (status) =>
  status === "pending_review" ? "pending" : status;
function proofMode(form, hasFiles) {
  if (form.proof_mode) return form.proof_mode;
  if (hasFiles)
    return form.publicity_url ? "certificate_and_link" : "certificate_only";
  return form.publicity_url ? "link_only" : "";
}
function normalizePreview(row) {
  return {
    id: row.id,
    raw: { reviewer_id: row.reviewer_id, annual_review: row.annual_review },
    student: row.student_id,
    kind: row.kind,
    status: displayStatus(row.status),
    title: achievementTitle(row.kind, row.form),
    awardLevel: row.form.award_level,
    proofMode: proofMode(row.form, row.has_files),
    participationMode: row.form.participation_mode,
    versionNumber: row.version_number,
  };
}
function normalize(r, versionId = "") {
  const v =
      (versionId && r.versions.find((item) => item.id === versionId)) ||
      r.versions.at(-1),
    editable =
      me.id === r.student_id && ["draft", "returned"].includes(r.status),
    form = editable
      ? r.draft?.form || {}
      : v?.snapshot.form || r.draft?.form || {},
    fileIds = editable
      ? r.draft?.file_ids || []
      : v?.snapshot.file_ids || r.draft?.file_ids || [];
  const effective = r.effective_archive
    ? {
        id: r.effective_archive.id,
        number: r.effective_archive.number,
        title: achievementTitle(r.kind, r.effective_archive.snapshot.form),
        time: r.effective_archive.created_at,
      }
    : null;
  return {
    id: r.id,
    raw: r,
    student: r.student_id,
    task: r.task_id,
    kind: r.kind,
    form,
    status: displayStatus(r.status),
    title: achievementTitle(r.kind, form),
    summary: form.summary || "",
    plan: form.plan || "",
    contribution: achievementPrimaryText(r.kind, form),
    authors: form.authors || [],
    authorOrder: form.author_order || "",
    authorIdentity: form.author_identity || "",
    publication: form.publication_status || "submitted",
    journal: form.journal || "",
    doi: form.doi || "",
    articleUrl: form.article_url || "",
    competitionName: form.competition_name || form.title || "",
    organizer: form.organizer || "",
    awardLevel: form.award_level || "",
    awardDate: form.award_date || "",
    teamMembers: form.team_members || [],
    myRole: form.my_role || "",
    proofMode: proofMode(form, fileIds.length > 0),
    teamSize:
      form.team_size ||
      (Array.isArray(form.team_members) ? form.team_members.length : 0),
    dedupeKey:
      form.competition_key ||
      form.exchange_key ||
      form.external_article_key ||
      "",
    publicityUrl: form.publicity_url || "",
    description: form.description || "",
    activityName: form.activity_name || form.title || "",
    activityDate: form.activity_date || "",
    endDate: form.end_date || "",
    participationMode: form.participation_mode || "",
    locationOrOrganizer: form.location_or_organizer || "",
    presentationTitle: form.presentation_title || "",
    practiceTaskDescription: form.practice_task_description || "",
    participationSummary: form.participation_summary || "",
    referenceUrl: form.reference_url || "",
    searchText: [
      form.title,
      form.application_number,
      form.applicant,
      form.inventors,
      form.publication_number,
      form.grant_number,
      form.competition_name,
      form.organizer,
      form.award_level,
      form.my_role,
      form.activity_name,
      form.location_or_organizer,
      form.presentation_title,
      form.practice_task_description,
      form.journal,
      form.doi,
    ]
      .filter(Boolean)
      .join(" "),
    reviewer: personName(r.reviewer_id),
    effective,
    updated: v?.created_at || r.created_at,
    files: (r.files || [])
      .filter((f) => fileIds.includes(f.id))
      .map((file) => ({
        ...file,
        role:
          (editable ? r.draft : v?.snapshot)?.file_roles?.[file.id] ||
          file.role,
      })),
    versions: r.versions,
    refs: v?.snapshot.references || [],
    history: [
      ...r.versions.map((v) => ({
        text: `学生${submissionLabel(v.number)}`,
        time: v.created_at,
      })),
      ...r.decisions.map((d) => ({
        text:
          (d.outcome === "approved"
            ? d.actor_type === "simulation"
              ? "模拟审核记录："
              : d.actor_type === "agent"
                ? "自动审核通过："
                : "机构审核通过："
            : "退回补正：") + reviewOpinion(d),
        time: d.created_at,
      })),
      ...r.reviewer_changes.map((c) => ({
        text: c.reason,
        time: c.created_at,
      })),
    ].sort((a, b) => a.time.localeCompare(b.time)),
  };
}
let growthCache = {},
  growthPeriod = "",
  growthTab = "personal",
  growthFocus = "",
  growthOverview = null,
  warningsData = [];
async function loadSubmissions() {
  const records = [];
  for (let offset = 0; ; offset += 100) {
    const part = await api(`/submissions?offset=${offset}&limit=100`);
    records.push(...part);
    if (part.length < 100) return records;
  }
}
function refreshStateKey() {
  return JSON.stringify({
    u: me?.id || "",
    p: page,
    f: filter,
    sf: subFilter,
    q: query,
    pn: pageNum,
    s: selectedStudent,
    gp: growthPeriod,
    gt: growthTab,
    wb: workbench,
    st: state,
    rq: reviewQueue,
    rn: reviewNotifications,
    w: warningsData,
    ao: annualOperations,
    cap: capabilities,
    sys: systemStatus,
    pc: page === "portraits" ? portraitsCache[selectedStudent] || null : null,
    gc:
      page === "portraits"
        ? growthCache[selectedStudent + "|" + growthPeriod] || null
        : null,
    go:
      page === "portraits" && growthTab !== "personal" ? growthOverview : null,
  });
}
let refreshInFlight = null;
async function refresh(manual = false, { silent = false } = {}) {
  if (!me) {
    loginView();
    return false;
  }
  if (!manual && silent && (isEditingNow() || refreshInFlight)) return false;
  const sessionUser = me;
  normalizePage();
  const requestedPage = page;
  const seq = ++refreshSeq;
  const activity = manual
    ? { headers: { "X-Session-Activity": "1" } }
    : undefined;
  const current = (async () => {
    try {
      if (role === "teacher" && requestedPage === "dashboard") {
        const summary = await api("/workbench/summary", activity);
        if (seq !== refreshSeq || me !== sessionUser || page !== requestedPage)
          return false;
        for (const todo of Object.values(summary.todos)) {
          todo.items = todo.items.map(normalizePreview);
        }
        state = {
          students: summary.students,
          records: [],
          tasks: [],
          alerts: [],
          rules: [],
          logs: [],
          corrections: [],
        };
        workbench = summary;
        connectionLost = false;
        if (!manual && silent && isEditingNow()) return true;
        if (!manual && silent && refreshStateKey() === lastRenderKey)
          return true;
        render();
        return true;
      }
      const [
        all,
        pp,
        ss,
        tt,
        aa,
        rr,
        ll,
        cap,
        sys,
        queue,
        warnings,
        operations,
        notifications,
      ] = await Promise.all([
        loadSubmissions(),
        api("/people"),
        api("/students"),
        api("/me/tasks"),
        api("/alerts"),
        api("/rules"),
        api("/audit-logs"),
        api("/ai/capabilities"),
        api("/workspace/status", activity),
        api("/review-queue"),
        api("/warnings"),
        role === "operator" && requestedPage === "settings"
          ? api("/annual-review/operations")
          : [],
        role === "student"
          ? api("/review-notifications").catch(() => reviewNotifications)
          : [],
      ]);
      if (seq !== refreshSeq || me !== sessionUser || page !== requestedPage)
        return false;
      workbench = null;
      people = pp;
      capabilities = cap;
      systemStatus = sys;
      reviewQueue = queue;
      annualOperations = operations;
      warningsData = warnings;
      // A refresh that started before the read was saved may still report it as unread.
      const readIds = new Set(
        reviewNotifications.filter((n) => n.read).map((n) => n.id),
      );
      reviewNotifications = notifications.map((n) =>
        readIds.has(n.id) ? { ...n, read: true } : n,
      );
      state = {
        students: ss.map((s) => ({
          ...s,
          teacher: s.teachers.map((t) => t.name).join("、") || "待分配",
        })),
        records: all.map(normalize),
        tasks: tt.map((t) => ({
          ...t,
          students: t.student_ids,
          reviewer: personName(t.reviewer_id),
          template: taskTemplate(t.requirements),
        })),
        alerts: aa,
        rules: rr,
        logs: ll,
        corrections: all.flatMap((r) =>
          r.corrections.map((c) => ({
            ...c,
            record: r.id,
            status: {
              pending: "待处理",
              opened: "更正中",
              rejected: "已驳回",
              completed: "已完成",
            }[c.status],
          })),
        ),
      };
      if (!selectedStudent || !ss.some((s) => s.id === selectedStudent))
        selectedStudent = ss[0]?.id || "";
      if (page === "portraits" && selectedStudent) {
        const url = new URL(location.href);
        if (url.searchParams.get("student") !== selectedStudent) {
          url.searchParams.set("student", selectedStudent);
          history.replaceState(null, "", url);
        }
        const [portraitData, growthData, overviewData] = await Promise.all([
          api("/students/" + selectedStudent + "/portrait"),
          api(
            "/students/" +
              selectedStudent +
              "/growth" +
              (growthPeriod
                ? "?period=" + encodeURIComponent(growthPeriod)
                : ""),
          ),
          growthTab !== "personal" && role !== "student"
            ? api(
                "/growth-overview" +
                  (growthPeriod
                    ? "?period=" + encodeURIComponent(growthPeriod)
                    : ""),
              )
            : null,
        ]);
        if (seq !== refreshSeq || me !== sessionUser || page !== requestedPage)
          return false;
        portraitsCache[selectedStudent] = portraitData;
        growthCache[selectedStudent + "|" + growthPeriod] = growthData;
        if (overviewData !== null) growthOverview = overviewData;
      }
      connectionLost = false;
      if (seq !== refreshSeq || me !== sessionUser || page !== requestedPage)
        return false;
      if (!manual && silent && isEditingNow()) return true;
      if (!manual && silent && refreshStateKey() === lastRenderKey) return true;
      render();
      return true;
    } catch (error) {
      if (!error?.status) connectionLost = true;
      if (!silent) throw error;
      return false;
    } finally {
      if (refreshInFlight === current) refreshInFlight = null;
    }
  })();
  refreshInFlight = current;
  return current;
}
function parseDialogRecord(dialog) {
  if (!dialog?.dataset?.record) return null;
  try {
    return JSON.parse(dialog.dataset.record);
  } catch {
    return null;
  }
}
async function syncOpenRecordDialog() {
  const dialog = $("#dialog");
  if (!dialog?.open || hasDialogInput(dialog)) return;
  const context = parseDialogRecord(dialog);
  if (!context?.id) return;
  const latest = records().find((r) => r.id === context.id);
  const queueItem = queueItemFor(context.id);
  let changed = false;
  if (latest) {
    changed =
      latest.raw?.lock_version !== context.lock ||
      latest.raw?.status !== context.status ||
      (latest.raw?.current_version_id || "") !== (context.version || "") ||
      (queueItem &&
        ((queueItem.job_id || "") !== context.jobId ||
          (queueItem.job_status || "") !== context.jobStatus));
  } else if (
    ["pending_review", "approved"].includes(context.status) ||
    ["queued", "running"].includes(context.jobStatus)
  ) {
    const sessionUser = me;
    const seq = recordSeq;
    const latestRaw = await api("/submissions/" + context.id).catch(() => null);
    if (
      !latestRaw ||
      seq !== recordSeq ||
      me !== sessionUser ||
      !dialog.open ||
      hasDialogInput(dialog) ||
      parseDialogRecord(dialog)?.id !== context.id
    )
      return;
    const latestJob = latestRaw.ai_jobs
      .filter((j) => j.version_id === latestRaw.current_version_id)
      .at(-1);
    changed =
      latestRaw.lock_version !== context.lock ||
      latestRaw.status !== context.status ||
      (latestRaw.current_version_id || "") !== (context.version || "") ||
      (latestJob?.id || "") !== (context.jobId || "") ||
      (latestJob?.status || "") !== (context.jobStatus || "");
  }
  if (!changed) return;
  await showRecord({ id: context.id }, { silent: true }).catch(() => {});
}
function showError(e) {
  toast(e.message || String(e));
}
async function openInitialPage() {
  const url = new URL(location.href);
  const portraitStudent =
    page === "portraits" && url.searchParams.get("student");
  if (portraitStudent) {
    const roster = await api("/students");
    if (!roster.some((student) => student.id === portraitStudent)) {
      url.searchParams.delete("student");
      history.replaceState(null, "", url);
      await go("dashboard");
      toast("学生不存在或无权查看此画像");
      return;
    }
    selectedStudent = portraitStudent;
  }
  await refresh();
  const id = url.searchParams.get("record");
  const versionId = url.searchParams.get("version") || "";
  if (
    /^[A-Za-z0-9-]+$/.test(id || "") &&
    (page === "tasks" ||
      page === "dashboard" ||
      page === "reviews" ||
      page === "alerts" ||
      page === "papers" ||
      page === "patents" ||
      page === "competitions" ||
      page === "exchanges" ||
      page === "archives" ||
      isAssessment(page) ||
      Object.values(CAMPUS_ACHIEVEMENT_PAGES).includes(page))
  ) {
    const edit = page === "tasks" && url.searchParams.get("edit") === "1";
    url.searchParams.delete("record");
    url.searchParams.delete("edit");
    url.searchParams.delete("version");
    history.replaceState(null, "", url);
    if (edit) await editRecord({ id });
    else await showRecord({ id }, { versionId });
  }
}
function loginView() {
  $("#app").innerHTML =
    `<div class="login-shell"><section class="login-art"><div class="brand"><span class="brandmark">iG</span><div class="brandname">InnoGrad<small>GRADUATE OS</small></div></div><div><div class="eyebrow">EVERY STEP COUNTS</div><h1>每一步成长，<br>都有据可循。</h1><p>连接研究进展、成果审核与培养档案，<br>让每一次积累成为下一程的起点。</p></div>${heroArt}<small>研究生全周期智能审核与管理系统</small></section><section class="login-panel"><div class="eyebrow">WELCOME BACK</div><h1>登录培养工作空间</h1><p class="muted" style="margin:13px 0 30px">使用已建立的业务账号，进入你的授权工作空间。</p><form id="auth-form" class="form-grid"><label class="full">账号<input name="username" autocomplete="username" required placeholder="请输入账号或学号"></label><label class="full">密码<input name="password" type="password" autocomplete="current-password" required placeholder="请输入登录密码"></label><button class="btn primary full" style="padding:14px">登录工作台 ${icon("arrow")}</button><p class="full" id="auth-error" role="alert" style="color:#b76850"></p></form><div class="callout" style="margin-top:25px">账号身份与数据范围由服务器校验。学生、导师和管理教师分别登录自己的账号。</div></section></div>`;
  $("#auth-form").onsubmit = async (e) => {
    e.preventDefault();
    const b = e.submitter;
    b.disabled = true;
    try {
      const result = await post(
        "/auth/login",
        Object.fromEntries(new FormData(e.target)),
      );
      me = result.user;
      csrf = result.csrf_token;
      role = me.role;
      lastRenderKey = "";
      connectionLost = false;
      page = location.hash.slice(1) || "dashboard";
      publishSession();
      await openInitialPage();
    } catch (err) {
      if ($("#auth-error")) $("#auth-error").textContent = err.message;
      else showError(err);
    } finally {
      b.disabled = false;
    }
  };
}
function growthContext() {
  return {
    esc,
    icon,
    btn,
    heading,
    state,
    role,
    me,
    selectedStudent,
    data: growthCache[selectedStudent + "|" + growthPeriod],
    period: growthPeriod,
    tab: growthTab,
    overview: growthOverview,
    focus: growthFocus,
    query,
  };
}
function portraits() {
  return renderGrowth(growthContext());
}
function settingsView() {
  return (
    heading(
      "系统设置",
      "查看账号信息和材料管理选项。",
      btn("刷新状态", "refresh", false, "history"),
    ) +
    (role === "operator" ? '<div id="annual-operations"></div>' : "") +
    `<section class="card"><div class="detail-content">
      <div class="switch-row"><div><h3>当前账号</h3><p>${esc(actor())} · ${roleName()}</p></div>${btn("退出登录", "logout")}</div>
      ${
        role !== "student"
          ? `<div class="switch-row"><div><h3>审核与归档</h3><p>${systemStatus.worker_last_seen ? "上次检查时间 " + esc(new Date(systemStatus.worker_last_seen).toLocaleString("zh-CN")) : "暂时无法确认服务状态，请联系管理员。"}</p></div><span class="badge ${systemStatus.worker_online ? "" : "amber"}">${systemStatus.worker_online ? "运行中" : "待检查"}</span></div>
      <div class="switch-row"><div><h3>自动审核</h3><p>${capabilities.model_configured ? "在材料详情中查看审核进度和意见。" : "请联系管理员开通审核服务。"}</p></div><span class="badge">${capabilities.model_configured ? "已配置" : "待配置"}</span></div>`
          : ""
      }
      <div class="switch-row"><div><h3>证明材料</h3><p>每个附件最大 50 MB。</p></div></div>
      <div class="switch-row"><div><h3>成果档案</h3><p>查看认定结果，下载已归档的材料。</p></div>${btn("打开成果档案", "navigate:archives")}</div>
    </div></section>`
  );
}
function versionFields(kind, form) {
  return renderVersionStructuredFields(kind, form, esc, {
    fieldLabels,
    formatValue,
  });
}
async function findDuplicateRecords(r) {
  if (!r.dedupeKey) return [];
  const matches = await api(
    "/workbench/duplicates?submission_id=" + encodeURIComponent(r.id),
  );
  return matches.map((row) => ({
    id: row.id,
    title: achievementTitle(row.kind, row.form),
    status: displayStatus(row.status),
  }));
}
function recordDetailBody(r) {
  if (r.kind === "competition") {
    const memberChips =
      Array.isArray(r.teamMembers) && r.teamMembers.length
        ? `<div class="member-chips">${r.teamMembers
            .map(
              (m) =>
                `<span class="member-chip">${m.order ? `<em>${m.order}</em>` : ""}${esc(typeof m === "string" ? m : m.name)}${m.is_self ? "（本人）" : ""}</span>`,
            )
            .join("")}</div>`
        : "—";
    const teamTag = r.teamSize
      ? `${r.teamSize > 1 ? `团队赛 · ${r.teamSize} 人` : "个人赛 · 1 人"}`
      : "—";
    return `<dl class="facts"><div><dt>材料类别</dt><dd>竞赛与获奖</dd></div><div><dt>获奖等级</dt><dd><span class="award-pill">${esc(r.awardLevel || "—")}</span></dd></div><div><dt>主办方</dt><dd>${esc(r.organizer || "—")}</dd></div><div><dt>获奖日期</dt><dd>${esc(r.awardDate || "—")}</dd></div><div><dt>本人角色</dt><dd>${esc(r.myRole || "—")}</dd></div><div><dt>团队规模</dt><dd>${esc(teamTag)}</dd></div><div><dt>证明方式</dt><dd><span class="mode-pill mode-proof">${esc(proofModeLabels[r.proofMode] || "—")}</span></dd></div><div><dt>公示链接</dt><dd>${r.publicityUrl ? safeExternalLink(r.publicityUrl) : "未填写"}</dd></div><div class="full"><dt>团队成员</dt><dd>${memberChips}</dd></div></dl>${r.description ? `<h3>补充说明</h3><p style="white-space:pre-wrap;margin:12px 0;color:#70816c">${esc(r.description)}</p>` : ""}`;
  }
  if (r.kind === "exchange") {
    const modeLabel = exchangeModeLabels[r.participationMode] || "—";
    const portraitTarget =
      r.participationMode === "practice_task" ? "实践落地" : "学术交流";
    const dateRange = r.endDate
      ? `${r.activityDate} 至 ${r.endDate}`
      : r.activityDate || "—";
    return `<dl class="facts"><div><dt>材料类别</dt><dd>学术交流</dd></div><div><dt>参与方式</dt><dd><span class="mode-pill mode-${esc(r.participationMode || "attend")}">${esc(modeLabel)}</span> <span class="mode-pill mode-target">画像归入：${portraitTarget}</span></dd></div><div><dt>活动日期</dt><dd>${esc(dateRange)}</dd></div><div><dt>主办单位 / 地点</dt><dd>${esc(r.locationOrOrganizer || "—")}</dd></div>${r.presentationTitle ? `<div><dt>${r.participationMode === "talk" ? "报告题目" : "海报题目"}</dt><dd>${esc(r.presentationTitle)}</dd></div>` : ""}<div><dt>活动链接</dt><dd>${r.referenceUrl ? safeExternalLink(r.referenceUrl) : "—"}</dd></div></dl>${r.practiceTaskDescription ? `<h3>承担的具体实践任务</h3><p style="white-space:pre-wrap;margin:12px 0;color:#70816c">${esc(r.practiceTaskDescription)}</p>` : ""}${r.participationSummary ? `<h3>参与说明</h3><p style="white-space:pre-wrap;margin:12px 0;color:#70816c">${esc(r.participationSummary)}</p>` : ""}`;
  }
  return "";
}
async function showReferenceSource(submissionId, versionId) {
  const seq = ++recordSeq;
  const sessionUser = me;
  const isDashboardPreview = Boolean(workbench);
  const [raw, currentPeople] = await Promise.all([
    api("/submissions/" + encodeURIComponent(submissionId)),
    isDashboardPreview ? api("/people") : people,
  ]);
  if (seq !== recordSeq || me !== sessionUser) return;
  people = currentPeople;
  const targetVersion = versionId
    ? (raw.versions || []).find((v) => v?.id === versionId)
    : null;
  if (
    !targetVersion ||
    !targetVersion.snapshot ||
    typeof targetVersion.snapshot !== "object"
  ) {
    detailFiles = [];
    modal(
      "无法查看引用的材料",
      '<div class="callout amber">找不到提交时引用的材料。请联系教师核对这条成果记录。</div>',
      '<button class="btn" data-close>关闭</button>',
    );
    return;
  }
  const snapshot = targetVersion.snapshot;
  const form =
    snapshot.form && typeof snapshot.form === "object" ? snapshot.form : {};
  const fileIds = Array.isArray(snapshot.file_ids) ? snapshot.file_ids : [];
  const versionFiles = (raw.files || []).filter((f) => fileIds.includes(f.id));
  const versionNumber = Number(targetVersion.number);
  const versionLabel = submissionLabel(versionNumber, "提交时的材料");
  const title = achievementTitle(raw.kind, form) || "未命名成果";
  const studentName =
    currentPeople.find((p) => p.id === raw.student_id)?.name ||
    student(raw.student_id).name;
  const reviewerName = personName(raw.reviewer_id);
  const isOlderVersion = Boolean(
    raw.current_version_id && raw.current_version_id !== targetVersion.id,
  );
  const versionNotice = isOlderVersion
    ? "该成果后来有过更新。这里显示的是当时引用的材料和附件。"
    : "这里显示的是提交时引用的材料和附件。";
  const filesHtml = versionFiles.length
    ? versionFiles
        .map((f) => {
          const fileRole =
            snapshot.file_roles?.[f.id] || f.role || "other_proof";
          return `<div class="file"><span>${icon("paper", 15)} ${esc(f.name)} <small>${esc(allFileRoleLabels[fileRole] || "其他证明材料")} · ${Math.ceil(f.size / 1024)} KB</small></span><button class="linkbtn" data-action="file:${esc(f.id)}">下载原件</button></div>`;
        })
        .join("")
    : '<p class="muted">本次提交未附带证明材料。</p>';
  modal(
    `${KIND_LABELS[raw.kind] || "成果"} · 引用来源核对（${versionLabel}）`,
    `<div class="actions" style="margin-bottom:18px"><span class="badge">${esc(versionLabel)} · 仅供查看</span><span class="muted">${esc(studentName)} · ${esc(reviewerName)}复核 · 提交于 ${esc(date(targetVersion.created_at))}</span></div>
    <h2>${esc(title)}</h2>
    <div class="callout">${versionNotice}</div>
    <dl class="facts">
      <div><dt>材料类别</dt><dd>${esc(KIND_LABELS[raw.kind] || "培养材料")}</dd></div>
      <div><dt>引用的材料</dt><dd>${esc(versionLabel)}</dd></div>
      <div><dt>成果状态</dt><dd>${esc(achievementStatusSummary(raw.kind, form, ""))}</dd></div>
    </dl>
    ${versionFields(raw.kind, form)}
    <h3>证明材料（${esc(versionLabel)}）</h3>
    ${filesHtml}`,
    '<button class="btn" data-close>关闭</button>',
  );
  detailFiles = versionFiles;
}
async function showRecord(
  record,
  { silent = false, submitted = null, versionId = "" } = {},
) {
  const submitInfo = record?.submitted || submitted;
  const seq = ++recordSeq;
  const sessionUser = me;
  const dialog = $("#dialog");
  const isSilentActive = () =>
    dialog?.open &&
    !hasDialogInput(dialog) &&
    parseDialogRecord(dialog)?.id === record.id;
  if (silent && !isSilentActive()) return;
  const isDashboardPreview = Boolean(workbench);
  const [raw, currentCapabilities, currentPeople] = await Promise.all([
    api("/submissions/" + record.id),
    isDashboardPreview ? api("/ai/capabilities") : capabilities,
    isDashboardPreview ? api("/people") : people,
  ]);
  if (seq !== recordSeq || me !== sessionUser) return;
  if (silent && !isSilentActive()) return;
  capabilities = currentCapabilities;
  people = currentPeople;
  if (isAssessment(raw.kind)) return openAssessment(raw, assessmentContext());
  const r = normalize(raw, versionId),
    mine = me.id === raw.student_id,
    editable =
      mine && !raw.annual_review && ["draft", "returned"].includes(raw.status),
    review =
      !raw.annual_review &&
      (role === "manager" ||
        (role === "teacher" && raw.reviewer_id === me.id)) &&
      raw.status === "pending_review";
  const job = isAchievementKind(raw.kind)
    ? latestAchievementAiJob(raw)
    : raw.ai_jobs.filter((j) => j.version_id === raw.current_version_id).at(-1);
  const [ai, duplicates, detailTasks] = await Promise.all([
    job && !raw.annual_review ? api("/ai-jobs/" + job.id) : null,
    findDuplicateRecords(r),
    isDashboardPreview && r.task ? api("/me/tasks") : tasks(),
  ]);
  if (seq !== recordSeq || me !== sessionUser) return;
  if (silent && !isSilentActive()) return;
  const studentName =
    currentPeople.find((p) => p.id === r.student)?.name ||
    student(r.student).name;
  const canConfirm =
    review &&
    (capabilities.workflow !== "agent" ||
      (ai?.institution_required &&
        !ai?.historical_only &&
        !ai?.student_action_required));
  const correction =
    mine && r.kind !== "annual" && r.effective
      ? raw.corrections.find(
          (item) =>
            item.status === "opened" && item.archive_id === r.effective.id,
        )
      : null;
  const correctionOpinion = correction?.opinion
    ? `<div class="callout" style="margin-top:17px"><strong>更正批准意见</strong><p style="white-space:pre-wrap">${esc(correction.opinion)}</p></div>`
    : "";
  const duplicateBanner = duplicates.length
    ? `<div class="callout amber" style="margin-top:14px">发现 ${duplicates.length} 条可能重复的申报，请核对：${duplicates.map((d) => `<button class="linkbtn" data-action="record:${d.id}">${esc(d.title)}（${esc(recordDisplayStatus(d.status, null, d.id))}）↗</button>`).join("、")}。</div>`
    : "";
  const customDetail = renderAchievementDetail(r.kind, r.form, r.files, esc);
  const taskPeriod = detailTasks.find((t) => t.id === r.task)?.period || "";
  const isAchievement = isAchievementKind(r.kind);
  const canUpdate = mine && r.status === "archived" && isAchievement;
  const editAction = editable
    ? btn("编辑材料", "edit:" + r.id, true)
    : canUpdate
      ? btn("更新成果进展", "update:" + r.id, true)
      : "";
  const submittedNumber = submitInfo?.number || r.versions.at(-1)?.number;
  const submitReceipt = submitInfo
    ? `<div class="callout submit-receipt" role="status"><strong>已正式提交${submittedNumber ? `（${submissionLabel(submittedNumber)}）` : ""}，材料已进入审核</strong><p>现在可以关闭窗口、离开页面或继续填写其他材料，审核完成后系统会自动更新状态并发送站内提醒。</p></div>`
    : "";
  activeCorrectionTargets.clear();
  let targetCounter = 0;
  const detailRoleOptions =
    fileRoleLabelsByKind[raw.kind] || fileRoleLabelsForKind(raw.kind);
  const registerTarget = (target) => {
    const key = "t" + ++targetCounter;
    activeCorrectionTargets.set(key, target);
    return key;
  };
  const reviewSection = raw.annual_review
    ? ""
    : materialReview(
        raw,
        ai,
        ai?.student_action_required || raw.status === "returned"
          ? editAction
          : "",
        {
          canCorrect: editable,
          canUpdate,
          roleOptions: detailRoleOptions,
          registerTarget,
        },
      );
  const showFooterEdit =
    !ai?.student_action_required && raw.status !== "returned";
  modal(
    (KIND_LABELS[r.kind] || "培养材料") + " · 材料详情",
    `<div class="actions" style="margin-bottom:18px">${badge(r.status, raw.annual_review, r.id, ai)}<span class="muted">${esc(studentName)} · ${esc(r.reviewer)}复核 · ${r.versions.length ? submissionLabel(r.versions.length) : "草稿"}</span></div><h2>${esc(r.title)}</h2>${submitReceipt}${reviewSection}${raw.annual_review ? '<div id="annual-review-detail"></div>' : ""}${r.effective ? `<div class="callout" style="margin-top:17px">有效认定 · ${submissionLabel(r.effective.number)} · ${esc(r.effective.title)} · ${date(r.effective.time)}。新版本归档前，此认定持续有效。</div>` : ""}${correctionOpinion}${!raw.annual_review && r.status === "approved" ? '<div class="callout amber" style="margin-top:17px">审核已通过，正在自动归档并更新画像。可关闭窗口继续其他操作，完成后会自动更新。</div>' : ""}<dl class="facts"><div><dt>材料类别</dt><dd>${esc(KIND_LABELS[r.kind] || "培养材料")}</dd></div><div><dt>${raw.annual_review ? "培养周期" : "当前状态"}</dt><dd>${esc(achievementStatusSummary(r.kind, r.form, taskPeriod))}</dd></div></dl>${duplicateBanner}${["competition", "exchange"].includes(r.kind) ? recordDetailBody(r) : customDetail || `<h3>${r.kind === "paper" ? "本人贡献" : "研究进展"}</h3><p style="white-space:pre-wrap;margin:12px 0;color:#70816c">${esc(r.kind === "paper" ? r.contribution : r.summary)}</p>${r.plan ? `<h3>下一阶段计划</h3><p>${esc(r.plan)}</p>` : ""}`}${r.refs.length ? `<h3>引用成果</h3>${renderFrozenReferences(r.refs, { esc })}` : ""}<h3>证明材料</h3>${r.files.map((f) => `<div class="file"><span>${icon("paper", 15)} ${esc(f.name)} <small>${esc(allFileRoleLabels[f.role] || "其他证明材料")} · ${Math.ceil(f.size / 1024)} KB</small></span><button class="linkbtn" data-action="file:${f.id}">下载原件</button></div>`).join("") || '<p class="muted">尚无附件。</p>'}${canConfirm ? `<h3 style="margin-top:20px">机构异常处理意见</h3><textarea id="opinion" aria-label="机构异常处理意见" style="width:100%;margin:12px 0" placeholder="请说明复核依据或学生需要补正的内容"></textarea><label style="display:flex;gap:8px;margin-bottom:15px"><input id="confirm-evidence" type="checkbox">我已核对异常项与原件，确认此次处理意见</label><div class="actions">${btn("退回补正", "decide:" + r.id + ":returned")}${btn("异常核验通过并归档", "decide:" + r.id + ":approved", true, "check")}</div>` : ""}<h3 style="margin-top:25px">流转记录</h3><div class="timeline">${r.history.map((h) => `<div class="timeline-item"><p>${esc(h.text)}</p><small>${esc(new Date(h.time).toLocaleString("zh-CN"))}</small></div>`).join("")}</div><div class="version-list">${[
      ...r.versions,
    ]
      .reverse()
      .map(
        (v) =>
          `<details><summary>${submissionLabel(v.number)}的材料 · ${date(v.created_at)}</summary>${versionFields(r.kind, v.snapshot.form)}${(v.snapshot.references || []).length ? `<h4>引用成果</h4>${renderFrozenReferences(v.snapshot.references, { esc })}` : ""}${v.snapshot.file_ids.map((fid) => `<button class="linkbtn" data-action="file:${fid}">下载原件 · ${esc(raw.files.find((f) => f.id === fid)?.name || "附件")} · ${esc(allFileRoleLabels[raw.files.find((f) => f.id === fid)?.role] || "其他证明材料")}</button><br>`).join("")}</details>`,
      )
      .join("")}</div>`,
    `${showFooterEdit ? editAction : ""}${r.effective ? btn("生成归档导出", "export-record:" + r.id) : ""}${r.status === "archived" ? btn("申请更正", "correct:" + r.id) : ""}${role === "manager" && ["pending", "returned"].includes(r.status) ? btn("调整复核教师", "reassign:" + r.id) : ""}<button class="btn" data-close>关闭</button>`,
  );
  if (raw.annual_review) {
    $("#annual-review-detail").append(
      renderAnnualReview(raw, {
        student: mine,
        primaryClass: "btn primary",
        api,
        run: (fn) => fn().catch(showError),
        reload: async () => {
          await refresh();
          await showRecord({ id: r.id });
        },
        edit: () => editRecord({ id: r.id }),
        buttonClass: "btn",
        isVisible: () => $("#dialog").open,
      }),
    );
  }
  detailFiles = raw.files;
  dialog.dataset.record = JSON.stringify({
    id: r.id,
    lock: raw.lock_version,
    version: raw.current_version_id || "",
    status: raw.status,
    jobId: job?.id || "",
    jobStatus: ai?.status || job?.status || "",
  });
}
window.addEventListener("innograd:open-submission", (event) => {
  const submissionId = event.detail?.submissionId;
  const versionId = event.detail?.versionId || "";
  if (!/^[A-Za-z0-9-]+$/.test(submissionId || "")) return;
  showRecord({ id: submissionId }, { versionId }).catch(showError);
});
window.addEventListener("innograd:open-portrait", (event) => {
  const studentId = event.detail?.studentId;
  if (!/^[A-Za-z0-9-]+$/.test(studentId || "")) return;
  selectedStudent = studentId;
  growthTab = "personal";
  growthPeriod = "";
  go("portraits").catch(showError);
});
async function editRecord(record, options = {}) {
  recordSeq++;
  delete $("#dialog").dataset.record;
  const raw = await api("/submissions/" + record.id);
  if (
    raw.task_id &&
    raw.student_id === me.id &&
    !records().some((r) => r.id === raw.id)
  ) {
    refreshSeq++;
    state.records.push(normalize(raw));
  }
  if (isAssessment(raw.kind)) return editAssessment(raw, assessmentContext());
  if (
    raw.student_id !== me.id ||
    !(raw.annual_review?.can_edit ?? ["draft", "returned"].includes(raw.status))
  )
    throw Error("当前记录不可编辑");
  const form = raw.draft?.form || {},
    isPaper = raw.kind === "paper",
    isPatent = raw.kind === "patent",
    isSoftware = raw.kind === "software_copyright",
    isProject = raw.kind === "research_project",
    isCompetition = raw.kind === "competition",
    isExchange = raw.kind === "exchange",
    task = state.tasks.find((t) => t.id === raw.task_id),
    required = task?.requirements.required_fields || ["summary"],
    roleOptions =
      fileRoleLabelsByKind[raw.kind] || fileRoleLabelsForKind(raw.kind);
  const isAchievement = ACHIEVEMENT_KINDS.has(raw.kind);
  const latestJob = isAchievement ? latestAchievementAiJob(raw) : null;
  const editAi =
    isAchievement && latestJob
      ? await api("/ai-jobs/" + latestJob.id).catch(() => null)
      : null;
  const correctionFeedback = isAchievement
    ? extractReviewFeedback(raw, editAi, {
        roleOptions,
        reviewName,
        reviewText,
        reviewConclusions,
      })
    : { items: [], actionableTargets: [], baselineVersion: null };
  const activeCorrectionTarget = options.correctionTarget
    ? { ...options.correctionTarget }
    : correctionFeedback.actionableTargets.length === 1
      ? { ...correctionFeedback.actionableTargets[0] }
      : null;
  const needsCorrectionReview = Boolean(
    isAchievement &&
    (correctionFeedback.items.length ||
      correctionFeedback.baselineVersion ||
      raw.effective_archive),
  );
  const draftFileIds = Array.isArray(raw.draft?.file_ids)
    ? raw.draft.file_ids
    : [];
  let lock = raw.lock_version,
    files = [...(raw.files || []).filter((f) => draftFileIds.includes(f.id))],
    allKnownFiles = [...(raw.files || [])],
    fileRoles = {
      ...Object.fromEntries(
        files
          .filter((f) => f.role && Object.hasOwn(roleOptions, f.role))
          .map((f) => [f.id, f.role]),
      ),
      ...(raw.draft.file_roles || {}),
    },
    customizedRoles = new Set(Object.keys(raw.draft.file_roles || {})),
    autoSuggestedRoles = new Set(),
    replacedPairs = [],
    confirmedResubmit = false,
    uploading = false;
  const activeExchangeMode = () =>
    $("#edit-form input[name='participation_mode']:checked")?.value ||
    form.participation_mode ||
    "attend";
  const defaultFileRole = () =>
    isCompetition
      ? "award_certificate"
      : isExchange
        ? exchangeModeFileRoles[activeExchangeMode()] || "attendance_proof"
        : "other_proof";
  const selectedExchangeMode = form.participation_mode || "attend";
  const achievementFields = {
    patent: renderPatentFields,
    software_copyright: () => renderSoftwareCopyrightFields(form, esc),
    research_project: () => renderResearchProjectFields(form, files, esc),
  };
  const formBody =
    achievementFields[raw.kind]?.() ??
    (isPaper
      ? field("论文题目", "title", form.title || "", "text", true) +
        `<label>论文状态<select name="publication_status">${[
          ["submitted", "已投稿"],
          ["accepted", "已录用"],
          ["published", "已发表"],
        ]
          .map(
            ([v, t]) =>
              `<option value="${v}" ${form.publication_status === v ? "selected" : ""}>${t}</option>`,
          )
          .join(
            "",
          )}</select></label><label>期刊 / 会议（选填）<input name="journal" value="${esc(form.journal || "")}"></label>${[
          ["submission_date", "投稿日期"],
          ["acceptance_date", "录用日期"],
          ["publication_date", "具体发表日（选填）"],
        ]
          .map(
            ([n, l]) =>
              `<label><span>${l}</span><input name="${n}" type="date" value="${esc(form[n] || "")}"></label>`,
          )
          .join(
            "",
          )}<label class="full">作者列表（按作者顺序，每行一名）<textarea name="authors" required rows="3" placeholder="张三\n李四">${esc(authorNames(form.authors))}</textarea></label><label>本人作者顺序<input name="author_order" type="number" min="1" required value="${esc(form.author_order || "")}"></label><label>本人身份<select name="author_identity" required><option value="">请选择</option>${[
          ["first_author", "第一作者"],
          ["co_first_author", "共同第一作者"],
          ["corresponding_author", "通讯作者"],
          ["other_author", "其他作者"],
        ]
          .map(
            ([v, t]) =>
              `<option value="${v}" ${form.author_identity === v ? "selected" : ""}>${t}</option>`,
          )
          .join(
            "",
          )}</select></label><label>DOI（与文章链接至少填一项）<input name="doi" value="${esc(form.doi || "")}" placeholder="10.xxxx/xxxxx"></label><label>文章链接（DOI 或链接至少填一项）<input name="article_url" type="url" value="${esc(form.article_url || "")}" placeholder="https://..."></label>${area("本人贡献", "contribution", form.contribution || "")}`
      : isCompetition
        ? field(
            "竞赛名称",
            "competition_name",
            form.competition_name || form.title || "",
            "text",
            true,
          ) +
          field("主办方", "organizer", form.organizer || "") +
          `<label>奖项<input name="award_level" list="award-level-presets" value="${esc(form.award_level || "")}" placeholder="如：国家级一等奖" required></label><datalist id="award-level-presets"><option value="国家级特等奖"><option value="国家级一等奖"><option value="国家级二等奖"><option value="国家级三等奖"><option value="省级一等奖"><option value="省级二等奖"><option value="校级一等奖"></datalist>` +
          field("获奖日期", "award_date", form.award_date || "", "date") +
          `<label>本人角色<input name="my_role" list="competition-role-presets" value="${esc(form.my_role || "")}" placeholder="如：队长 / 核心算法" required></label><datalist id="competition-role-presets"><option value="队长"><option value="核心成员"><option value="算法设计与实现"><option value="系统研发与测试"><option value="实验与数据分析"><option value="独立参赛"></datalist>` +
          `<label class="full">团队成员（按顺序列出，每行或逗号分隔一名）<textarea name="team_members" required rows="3" placeholder="张三\n李四">${esc(memberNames(form.team_members))}</textarea><small class="form-hint" id="competition-member-count"></small></label><label class="full">公示链接（已上传证书可不填）<input name="publicity_url" type="url" value="${esc(form.publicity_url || "")}" placeholder="https://..."></label><div class="full proof-status" id="competition-proof-status"></div>${area("补充说明（选填）", "description", form.description || "", false)}`
        : isExchange
          ? `<div class="full"><span class="field-heading">参与方式</span><div class="mode-cards">${exchangeModeMeta
              .map(
                (m) =>
                  `<label class="mode-card ${selectedExchangeMode === m.value ? "active" : ""}"><input type="radio" name="participation_mode" value="${m.value}" ${selectedExchangeMode === m.value ? "checked" : ""} required><div><strong>${esc(m.label)}</strong><small>${esc(m.summary)}</small><span class="mode-target">画像归入：${esc(m.portraitTarget)}</span></div></label>`,
              )
              .join(
                "",
              )}</div><div class="callout" id="exchange-mode-guide" style="margin-top:10px"></div></div><label class="full"><span id="exchange-name-label">${selectedExchangeMode === "practice_task" ? "实践项目名称" : "会议 / 学术活动名称"}</span><input name="activity_name" value="${esc(form.activity_name || form.title || "")}" required></label><label class="full">主办单位 / 地点（选填）<input name="location_or_organizer" value="${esc(form.location_or_organizer || "")}" placeholder="如：华东师范大学 · 上海"></label>${field("活动 / 开始日期", "activity_date", form.activity_date || "", "date")}<label>结束日期（选填）<input name="end_date" type="date" value="${esc(form.end_date || "")}"></label><label id="exchange-presentation-wrap" class="full"><span id="exchange-presentation-label">${selectedExchangeMode === "talk" ? "报告题目" : "海报题目"}</span><input id="exchange-presentation-input" name="presentation_title" value="${esc(form.presentation_title || "")}" placeholder="作报告或展示海报时必填"></label><label id="exchange-practice-wrap" class="full">承担的具体实践任务<textarea id="exchange-practice-input" name="practice_task_description" rows="3" placeholder="承担具体实践任务时必填，说明具体任务分工与交付内容">${esc(form.practice_task_description || "")}</textarea></label><label class="full">活动 / 会议链接（选填）<input name="reference_url" type="url" value="${esc(form.reference_url || "")}" placeholder="https://..."></label>${area("参与说明（选填）", "participation_summary", form.participation_summary || "", false)}`
          : `<label class="full">材料标题${required.includes("title") ? "（必填）" : "（选填）"}<input name="title" value="${esc(form.title ?? task?.title ?? "")}" ${required.includes("title") ? "required" : ""}></label>
            ${task?.requirements.instructions ? `<div class="full callout">${esc(task.requirements.instructions)}</div>` : ""}
            ${area("研究进展与总结（必填）", "summary", form.summary || "")}
            <p class="full muted">请写明本年度完成的工作和本人贡献。涉及跨年项目时，请另列项目累计成果。</p>
            ${area("下一阶段计划" + (required.includes("plan") ? "（必填）" : "（选填）"), "plan", form.plan || "", required.includes("plan"))}
            <div class="full" id="annual-references"></div>`);
  const uploadMeta = achievementUploads[raw.kind];
  const uploadIconSvg =
    '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13V4"/><path d="M6.5 7.5 10 4l3.5 3.5"/><path d="M4 13.5v1.25A1.25 1.25 0 0 0 5.25 16h9.5A1.25 1.25 0 0 0 16 14.75V13.5"/></svg>';
  const review = raw.annual_review;
  const openIssues =
    review?.issues.filter((issue) =>
      ["needs_evidence", "returned"].includes(issue.state),
    ) || [];
  const supplementFields = openIssues.length
    ? `<label class="full">新版回应的疑点（选填）<select name="supplement_issue_id"><option value="">不附说明</option>${openIssues.map((issue) => `<option value="${esc(issue.id)}">${esc(annualIssueName(issue))}</option>`).join("")}</select></label>${area("新版补证说明", "supplement_note", "", false)}`
    : "";
  const fileInput =
    '<input type="file" id="attachments" class="upload-native-input" multiple accept=".pdf,.docx,.jpg,.jpeg,.png" tabindex="-1">';
  const uploadHint = "可拖放或选择 PDF、DOCX、JPG、PNG 文件，每份不超过 50 MB";
  const attachedList =
    '<div role="alert" id="upload-errors" hidden></div><div class="attached-list" id="attached"></div>';
  const correctionTargetSlot = isAchievement
    ? '<div id="correction-target-slot"></div>'
    : "";
  const uploadControl = uploadMeta
    ? `<section class="full paper-upload-card" id="upload-dropzone" aria-labelledby="upload-title">
        ${fileInput}
        ${correctionTargetSlot}
        <div class="paper-upload-main">
          <div class="paper-upload-copy">
            <h3 id="upload-title" class="paper-upload-title">${uploadMeta.action}，自动填写</h3>
            <p class="paper-upload-desc">${uploadMeta.description}</p>
            <p class="paper-upload-meta">${uploadHint}</p>
          </div>
          <div class="paper-upload-actions"><button type="button" class="btn primary upload-trigger" data-upload-trigger>${uploadIconSvg}<span>${uploadMeta.action}</span></button></div>
        </div>
        <label class="analysis-consent paper-upload-consent"><input type="checkbox" id="attachment-use-agent"><span>允许将附件中的部分文字发给 AI，辅助识别（可选）</span></label>
        <div class="paper-upload-status" id="paper-upload-status" hidden>
          <span class="paper-upload-status-text" id="paper-upload-status-text" role="status"></span>
          <button type="button" class="linkbtn paper-upload-jump" data-jump-analysis>核对识别结果</button>
        </div>
        ${attachedList}
      </section>`
    : `<div class="full upload-field" id="upload-dropzone">${fileInput}<div class="upload-field-bar"><div class="upload-field-copy"><strong class="upload-field-title">证明材料</strong><p class="upload-field-hint">${uploadHint}</p></div><button type="button" class="btn upload-trigger" data-upload-trigger>${uploadIconSvg}<span>选择附件</span></button></div>${attachedList}</div>`;
  const analysisPanel = isAchievement
    ? '<section class="full attachment-analysis" id="attachment-analysis" aria-label="附件解析与核对" aria-live="polite"></section>'
    : "";
  const initialDiff = needsCorrectionReview
    ? computeDraftDiff({
        kind: raw.kind,
        baselineVersion: correctionFeedback.baselineVersion,
        allFiles: allKnownFiles,
        currentFiles: files,
        currentFileRoles: fileRoles,
        currentForm: form,
        roleOptions,
        allRoleLabels: allFileRoleLabels,
        replacedPairs,
      })
    : null;
  const correctionSummaryHtml = needsCorrectionReview
    ? renderCorrectionReviewSummary({
        feedback: correctionFeedback,
        diff: initialDiff,
        effectiveArchive: raw.effective_archive,
        esc,
      })
    : "";
  const submitConfirmSlot = needsCorrectionReview
    ? '<div class="full" id="correction-submit-confirm" hidden></div>'
    : "";
  modal(
    "编辑" + (KIND_LABELS[raw.kind] || "材料"),
    `<form id="edit-form"><div class="form-grid">${isAchievement ? `${uploadControl}${formBody}${supplementFields}${analysisPanel}${correctionSummaryHtml}${submitConfirmSlot}` : `${formBody}${supplementFields}${uploadControl}${analysisPanel}`}</div><div class="actions" style="justify-content:flex-end;margin-top:22px"><button type="button" class="btn" data-close>取消</button><button class="btn" value="draft" formnovalidate>保存草稿</button><button class="btn primary" value="submit">${review || needsCorrectionReview ? "提交新版并复审" : "确认并提交"}</button></div></form>`,
  );
  const editFormEl = $("#edit-form");
  if (isPaper) {
    bindDoiLookup(editFormEl);
    const status = editFormEl.elements.publication_status;
    const syncDates = () => {
      for (const [name, label, state] of [
        ["submission_date", "投稿日期", "submitted"],
        ["acceptance_date", "录用日期", "accepted"],
      ]) {
        const input = editFormEl.elements.namedItem(name);
        input.required = status.value === state;
        input.previousElementSibling.textContent =
          label + (input.required ? "（必填）" : "（选填）");
      }
    };
    status.addEventListener("change", syncDates);
    syncDates();
  }
  if (isPatent) bindPatentForm(editFormEl, form);
  let latestAnalysisState = null;
  const syncUploadStatus = (analysisState = latestAnalysisState) => {
    if (!isAchievement) return;
    latestAnalysisState = analysisState;
    const statusBar = editFormEl.querySelector("#paper-upload-status");
    const statusText = editFormEl.querySelector("#paper-upload-status-text");
    const jumpBtn = editFormEl.querySelector("[data-jump-analysis]");
    if (!statusBar || !statusText) return;
    if (uploading) {
      statusBar.hidden = false;
      statusBar.classList.remove("is-warn");
      statusText.textContent = "正在上传附件…";
      if (jumpBtn) jumpBtn.hidden = true;
      return;
    }
    if (!files.length) {
      statusBar.hidden = true;
      statusBar.classList.remove("is-warn");
      statusText.textContent = "";
      return;
    }
    const hasWarn = Boolean(
      analysisState?.conflictCount || analysisState?.failedCount,
    );
    statusBar.hidden = false;
    statusBar.classList.toggle("is-warn", hasWarn);
    statusText.textContent = `已上传 ${files.length} 份 · ${analysisState?.summary || "附件已解析"}`;
    if (jumpBtn) jumpBtn.hidden = false;
  };
  if (isSoftware) bindSoftwareCopyrightForm(editFormEl);
  if (isProject) bindResearchProjectForm(editFormEl, () => files, esc);
  const attachmentAnalysis = isAchievement
    ? createAttachmentAnalysis({
        form: editFormEl,
        panel: $("#attachment-analysis"),
        fileInput: $("#attachments"),
        kind: raw.kind,
        api,
        esc,
        getFiles: () => files,
        onStateChange: syncUploadStatus,
      })
    : null;
  const annualRefPanel =
    raw.kind === "annual" && $("#annual-references")
      ? mountReferencePanel($("#annual-references"), {
          submissionId: raw.id,
          kind: "annual",
          api,
          toast,
          initialSelectedIds: raw.draft.reference_ids || [],
          esc,
          saveDraft: async () => {
            if (uploading) {
              toast("附件正在上传，请稍候");
              return false;
            }
            const data = new FormData(editFormEl);
            const values = Object.fromEntries(data);
            delete values.reference_ids;
            delete values.supplement_issue_id;
            delete values.supplement_note;
            const fallbackRole = defaultFileRole();
            const referenceIds = annualRefPanel.getSelectedIds();
            const draftPayload = {
              expected_lock_version: lock,
              form: { ...form, ...values },
              file_ids: files.map((f) => f.id),
              file_roles: Object.fromEntries(
                files.map((f) => [
                  f.id,
                  Object.hasOwn(roleOptions, fileRoles[f.id])
                    ? fileRoles[f.id]
                    : fallbackRole,
                ]),
              ),
            };
            if (referenceIds !== undefined) {
              draftPayload.reference_ids = referenceIds;
            }
            const saved = await patch(
              "/submissions/" + raw.id + "/draft",
              draftPayload,
            );
            lock = saved.lock_version;
            return true;
          },
          openCorrection: async (targetId) => {
            await editRecord({ id: targetId });
          },
        })
      : null;
  if (attachmentAnalysis || annualRefPanel)
    activeEditCleanup = () => {
      attachmentAnalysis?.destroy();
      annualRefPanel?.destroy();
    };
  const syncCompetitionHints = () => {
    if (!isCompetition) return;
    const membersText =
      $("#edit-form textarea[name='team_members']")?.value || "";
    const memberCount = membersText
      .split(/[\r\n,，、]+/)
      .map((n) => n.trim())
      .filter(Boolean).length;
    const countNode = $("#competition-member-count");
    if (countNode) {
      countNode.textContent = memberCount
        ? `当前已识别 ${memberCount} 名成员 · ${memberCount > 1 ? "团队赛" : "个人赛"}`
        : "尚未填写成员（支持换行、逗号或顿号分隔）";
    }
    const urlVal =
      $("#edit-form input[name='publicity_url']")?.value.trim() || "";
    const statusNode = $("#competition-proof-status");
    if (statusNode) {
      const hasFiles = files.length > 0;
      const hasUrl = Boolean(urlVal);
      statusNode.className = `full proof-status ${hasFiles || hasUrl ? "ok" : "warn"}`;
      statusNode.textContent =
        hasFiles && hasUrl
          ? `已上传 ${files.length} 份附件并填写公示链接（完整双证）`
          : hasFiles
            ? `已上传 ${files.length} 份证明附件（满足提交条件）`
            : hasUrl
              ? "已填写公示链接（未上传附件时，提交后将由教师人工核对链接）"
              : "请至少上传一份获奖证书附件，或填写有效的公示链接";
    }
  };
  const collectFormValues = (data) => {
    if (isPatent) return extractPatentForm(data);
    if (isSoftware) return extractSoftwareCopyrightForm(data);
    if (isProject) return extractResearchProjectForm(editFormEl, data);
    let values = Object.fromEntries(data);
    delete values.reference_ids;
    delete values.supplement_issue_id;
    delete values.supplement_note;
    if (raw.kind === "annual") values = { ...form, ...values };
    if (isPaper) {
      values.paper_metadata_version = 2;
      values.authors = String(values.authors || "")
        .split(/[\r\n,，、]+/)
        .map((name) => name.trim())
        .filter(Boolean)
        .map((name, index) => ({ name, order: index + 1 }));
      values.author_order = Number(values.author_order);
    } else if (isCompetition) {
      values.competition_metadata_version = 1;
      values.title = values.competition_name;
      values.team_members = updateTeamMembers(
        values.team_members,
        form.team_members,
      );
    } else if (isExchange) {
      values.exchange_metadata_version = 1;
      values.title = values.activity_name;
      if (!["talk", "poster"].includes(values.participation_mode))
        values.presentation_title = "";
      if (values.participation_mode !== "practice_task")
        values.practice_task_description = "";
    }
    return values;
  };
  const currentDraftDiff = () =>
    computeDraftDiff({
      kind: raw.kind,
      baselineVersion: correctionFeedback.baselineVersion,
      allFiles: allKnownFiles,
      currentFiles: files,
      currentFileRoles: fileRoles,
      currentForm: collectFormValues(new FormData(editFormEl)),
      roleOptions,
      allRoleLabels: allFileRoleLabels,
      replacedPairs,
    });
  const hideSubmitConfirm = () => {
    confirmedResubmit = false;
    const confirmBox = editFormEl.querySelector("#correction-submit-confirm");
    if (confirmBox) {
      confirmBox.hidden = true;
      confirmBox.innerHTML = "";
    }
  };
  const syncCorrectionPanels = () => {
    if (!isAchievement) return;
    const targetSlot = editFormEl.querySelector("#correction-target-slot");
    if (targetSlot) {
      targetSlot.innerHTML = renderCorrectionTargetBanner(
        activeCorrectionTarget,
        { esc, files, fileRoles, roleOptions },
      );
      targetSlot
        .querySelectorAll("[data-targeted-upload-role]")
        .forEach((btnEl) => {
          btnEl.onclick = () => {
            if (uploading) return;
            delete attachmentInput.dataset.replace;
            delete attachmentInput.dataset.replaceRole;
            attachmentInput.dataset.targetRole =
              btnEl.dataset.targetedUploadRole;
            attachmentInput.multiple = true;
            attachmentInput.click();
          };
        });
      targetSlot
        .querySelectorAll("[data-targeted-replace]")
        .forEach((btnEl) => {
          btnEl.onclick = () => {
            if (uploading) return;
            attachmentInput.dataset.replace = btnEl.dataset.targetedReplace;
            attachmentInput.dataset.replaceRole =
              btnEl.dataset.targetedRole || "";
            delete attachmentInput.dataset.targetRole;
            attachmentInput.multiple = false;
            attachmentInput.click();
          };
        });
    }
    const diffBody = editFormEl.querySelector("#correction-diff-body");
    if (diffBody && needsCorrectionReview) {
      diffBody.innerHTML = renderDiffListHtml(currentDraftDiff(), esc);
    }
  };
  const renderFiles = (uploadedIds = [], replacement) => {
    const fallbackRole = defaultFileRole();
    $("#attached").innerHTML = files
      .map((f) => {
        const activeRole = Object.hasOwn(roleOptions, fileRoles[f.id])
          ? fileRoles[f.id]
          : fallbackRole;
        const roleHeading = autoSuggestedRoles.has(f.id)
          ? "材料类型 · 已识别"
          : "材料类型";
        const isTargetFile = Boolean(
          isAchievement &&
          activeCorrectionTarget &&
          ((activeCorrectionTarget.fileId &&
            activeCorrectionTarget.fileId === f.id) ||
            (!activeCorrectionTarget.fileId &&
              activeCorrectionTarget.role === activeRole)),
        );
        return `<div class="file"${isTargetFile ? ' data-correction-target-file="true"' : ""}><span>${esc(f.name)}</span><label class="file-role"><span class="file-role-label">${roleHeading}</span><select data-role="${f.id}" aria-label="${esc(f.name)} 的材料类型">${Object.entries(
          roleOptions,
        )
          .map(
            ([value, label]) =>
              `<option value="${value}" ${activeRole === value ? "selected" : ""}>${label}</option>`,
          )
          .join(
            "",
          )}</select></label>${isAchievement ? `<button type="button" class="linkbtn" data-replace-file="${f.id}" data-replace-role="${esc(activeRole)}">替换</button>` : ""}<button type="button" class="linkbtn" data-remove="${f.id}">移除关联</button></div>`;
      })
      .join("");
    $("#attached")
      .querySelectorAll("[data-role]")
      .forEach((select) => {
        select.onchange = () => {
          const id = select.dataset.role;
          customizedRoles.add(id);
          autoSuggestedRoles.delete(id);
          fileRoles[id] = select.value;
          const labelEl = select
            .closest(".file-role")
            ?.querySelector(".file-role-label");
          if (labelEl) labelEl.textContent = "材料类型";
          const replaceBtn = select
            .closest(".file")
            ?.querySelector("[data-replace-file]");
          if (replaceBtn) replaceBtn.dataset.replaceRole = select.value;
          hideSubmitConfirm();
          syncCorrectionPanels();
        };
      });
    $("#attached")
      .querySelectorAll("[data-replace-file]")
      .forEach((b) => {
        b.onclick = () => {
          if (uploading) return;
          attachmentInput.dataset.replace = b.dataset.replaceFile;
          attachmentInput.dataset.replaceRole = b.dataset.replaceRole || "";
          delete attachmentInput.dataset.targetRole;
          attachmentInput.multiple = false;
          attachmentInput.click();
        };
      });
    $("#attached")
      .querySelectorAll("[data-remove]")
      .forEach(
        (b) =>
          (b.onclick = () => {
            const removeId = b.dataset.remove;
            files = files.filter((f) => f.id !== removeId);
            delete fileRoles[removeId];
            customizedRoles.delete(removeId);
            autoSuggestedRoles.delete(removeId);
            hideSubmitConfirm();
            renderFiles();
          }),
      );
    if (isProject)
      syncResearchProjectFileOptions(editFormEl, files, esc, replacement);
    syncCompetitionHints();
    attachmentAnalysis?.syncFiles({ uploadedIds });
    syncCorrectionPanels();
  };
  const syncExchangeMode = () => {
    if (!isExchange) return;
    const mode = activeExchangeMode();
    const meta =
      exchangeModeMeta.find((item) => item.value === mode) ||
      exchangeModeMeta[0];
    const needPresentation = mode === "talk" || mode === "poster";
    const needPractice = mode === "practice_task";
    $("#exchange-name-label").textContent =
      mode === "practice_task" ? "实践项目名称" : "会议 / 学术活动名称";
    $("#exchange-mode-guide").textContent =
      `${meta.proofHint}（归档后将归入成长画像「${meta.portraitTarget}」维度）。`;
    const presWrap = $("#exchange-presentation-wrap");
    const presInput = $("#exchange-presentation-input");
    presWrap.hidden = !needPresentation;
    presWrap.style.display = needPresentation ? "" : "none";
    presInput.required = needPresentation;
    presInput.disabled = !needPresentation;
    $("#exchange-presentation-label").textContent =
      mode === "talk" ? "报告题目" : "海报题目";
    const pracWrap = $("#exchange-practice-wrap");
    const pracInput = $("#exchange-practice-input");
    pracWrap.hidden = !needPractice;
    pracWrap.style.display = needPractice ? "" : "none";
    pracInput.required = needPractice;
    pracInput.disabled = !needPractice;
    $("#edit-form")
      .querySelectorAll(".mode-card")
      .forEach((card) => {
        const input = card.querySelector("input[type='radio']");
        card.classList.toggle("active", Boolean(input?.checked));
      });
  };
  if (isCompetition) {
    $("#edit-form textarea[name='team_members']")?.addEventListener(
      "input",
      syncCompetitionHints,
    );
    $("#edit-form input[name='publicity_url']")?.addEventListener(
      "input",
      syncCompetitionHints,
    );
    syncCompetitionHints();
  }
  if (isExchange) {
    syncExchangeMode();
    $("#edit-form")
      .querySelectorAll("input[name='participation_mode']")
      .forEach((radio) => {
        radio.onchange = () => {
          const nextDefault =
            exchangeModeFileRoles[activeExchangeMode()] || "attendance_proof";
          for (const f of files) {
            if (!customizedRoles.has(f.id) && !autoSuggestedRoles.has(f.id))
              fileRoles[f.id] = nextDefault;
          }
          syncExchangeMode();
          renderFiles();
        };
      });
  }
  const attachmentInput = editFormEl.querySelector("#attachments");
  const uploadDropzone = editFormEl.querySelector("#upload-dropzone");
  const uploadTrigger = editFormEl.querySelector("[data-upload-trigger]");
  const jumpAnalysisBtn = editFormEl.querySelector("[data-jump-analysis]");
  renderFiles();
  if (needsCorrectionReview) {
    editFormEl.addEventListener("input", () => {
      hideSubmitConfirm();
      syncCorrectionPanels();
    });
    editFormEl.addEventListener("change", () => {
      hideSubmitConfirm();
      syncCorrectionPanels();
    });
  }
  if (options.correctionTarget && isAchievement) {
    const focusEl =
      editFormEl.querySelector("#correction-target-banner button.primary") ||
      editFormEl.querySelector(
        '[data-correction-target-file="true"] [data-replace-file]',
      ) ||
      editFormEl.querySelector("#correction-target-banner") ||
      uploadTrigger;
    focusEl?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
    focusEl?.focus?.({ preventScroll: true });
  }
  const clearUploadIntent = () => {
    delete attachmentInput.dataset.replace;
    delete attachmentInput.dataset.replaceRole;
    delete attachmentInput.dataset.targetRole;
    attachmentInput.multiple = true;
  };
  const uploadSelectedFiles = async (selectedFiles) => {
    const incoming = Array.from(selectedFiles || []);
    if (uploading || !incoming.length) return;
    const replaceId = attachmentInput.dataset.replace || "";
    const replaceRole = attachmentInput.dataset.replaceRole || "";
    const targetRole = attachmentInput.dataset.targetRole || "";
    clearUploadIntent();
    attachmentInput.disabled = true;
    uploading = true;
    uploadDropzone?.classList.add("is-uploading");
    const agentCheckbox = editFormEl.querySelector("#attachment-use-agent");
    if (agentCheckbox) agentCheckbox.disabled = true;
    const buttons = editFormEl.querySelectorAll("button");
    buttons.forEach((b) => (b.disabled = true));
    syncUploadStatus();
    const uploadedIds = [];
    const errors = editFormEl.querySelector("#upload-errors");
    errors.replaceChildren();
    errors.hidden = true;
    let replacement;
    try {
      const useAgent = Boolean(agentCheckbox?.checked);
      const uploadPath =
        "/submissions/" +
        raw.id +
        "/files" +
        (useAgent ? "?use_agent=true" : "");
      const filesToUpload = replaceId ? incoming.slice(0, 1) : incoming;
      for (const f of filesToUpload) {
        const data = new FormData();
        data.append("file", f);
        let uploaded;
        try {
          uploaded = await api(uploadPath, { method: "POST", body: data });
        } catch (error) {
          if (!editFormEl.isConnected) return;
          if (error.status !== 422) throw error;
          const message = document.createElement("p");
          message.textContent = `${f.name} 上传失败：${error.message}`;
          errors.append(message);
          errors.hidden = false;
          continue;
        }
        if (!editFormEl.isConnected) return;
        allKnownFiles.push(uploaded);
        let replacedIndex = -1;
        let preservedRole = "";
        if (replaceId) {
          replacedIndex = files.findIndex((file) => file.id === replaceId);
          preservedRole =
            (Object.hasOwn(roleOptions, replaceRole) && replaceRole) ||
            (Object.hasOwn(roleOptions, fileRoles[replaceId]) &&
              fileRoles[replaceId]) ||
            "";
          delete fileRoles[replaceId];
          customizedRoles.delete(replaceId);
          autoSuggestedRoles.delete(replaceId);
          replacement = { fromId: replaceId, toId: uploaded.id };
          replacedPairs.push(replacement);
          if (activeCorrectionTarget?.fileId === replaceId) {
            activeCorrectionTarget.fileId = uploaded.id;
            activeCorrectionTarget.fileName = uploaded.name;
          }
        }
        const explicitRole =
          (Object.hasOwn(roleOptions, targetRole) && targetRole) ||
          preservedRole;
        if (explicitRole) {
          fileRoles[uploaded.id] = explicitRole;
          customizedRoles.add(uploaded.id);
        } else if (isAchievement) {
          const suggested = suggestedFileRole(uploaded.name, roleOptions);
          if (suggested) {
            fileRoles[uploaded.id] = suggested;
            autoSuggestedRoles.add(uploaded.id);
          }
        }
        if (replacedIndex >= 0) {
          files.splice(replacedIndex, 1, uploaded);
        } else {
          files.push(uploaded);
        }
        uploadedIds.push(uploaded.id);
      }
      if (!isAchievement && errors.hidden)
        toast("上传完成，请保存草稿或正式提交");
    } catch (e) {
      showError(e);
    } finally {
      uploading = false;
      attachmentInput.disabled = false;
      attachmentInput.value = "";
      uploadDropzone?.classList.remove("is-uploading");
      if (agentCheckbox) agentCheckbox.disabled = false;
      buttons.forEach((b) => (b.disabled = false));
      if (editFormEl.isConnected) {
        if (uploadedIds.length) hideSubmitConfirm();
        renderFiles(uploadedIds, replacement);
        syncUploadStatus();
      }
    }
  };
  uploadTrigger?.addEventListener("click", () => {
    if (uploading) return;
    clearUploadIntent();
    attachmentInput.click();
  });
  jumpAnalysisBtn?.addEventListener("click", () => {
    const panelEl = editFormEl.querySelector("#attachment-analysis");
    if (!panelEl) return;
    panelEl.setAttribute("tabindex", "-1");
    panelEl.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
    panelEl.focus?.({ preventScroll: true });
  });
  if (uploadDropzone) {
    const setDragState = (active) => {
      uploadDropzone.classList.toggle(
        "is-dragover",
        Boolean(active && !uploading),
      );
    };
    uploadDropzone.addEventListener("dragenter", (event) => {
      event.preventDefault();
      if (uploading) return;
      setDragState(true);
    });
    uploadDropzone.addEventListener("dragover", (event) => {
      event.preventDefault();
      if (uploading) return;
      if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
      setDragState(true);
    });
    uploadDropzone.addEventListener("dragleave", (event) => {
      if (!uploadDropzone.contains(event.relatedTarget)) setDragState(false);
    });
    uploadDropzone.addEventListener("drop", (event) => {
      event.preventDefault();
      setDragState(false);
      if (uploading) return;
      const dropped = event.dataTransfer?.files;
      if (!dropped?.length) return;
      clearUploadIntent();
      uploadSelectedFiles(dropped);
    });
  }
  attachmentInput.oncancel = clearUploadIntent;
  attachmentInput.onchange = (e) => uploadSelectedFiles(e.target.files);
  $("#edit-form").onsubmit = async (e) => {
    e.preventDefault();
    if (uploading) return;
    const b = e.submitter;
    b.disabled = true;
    try {
      const data = new FormData(e.target);
      const values = collectFormValues(data);
      if (b.value === "submit") {
        if (isPatent && !files.length)
          throw Error("请上传至少一份专利证明材料");
        if (
          isSoftware &&
          values.registration_status === "registered" &&
          !files.length
        )
          throw Error("已登记的软件著作权至少提供一份登记证书或证明附件");
        if (
          isCompetition &&
          !files.length &&
          !String(values.publicity_url || "").trim()
        )
          throw Error(
            "竞赛与获奖申报需上传证书等证明附件，或填写有效的公示链接（至少提供一项）",
          );
        if (
          isProject &&
          values.project_start_date &&
          values.project_end_date &&
          values.project_end_date < values.project_start_date
        )
          throw Error("项目结束日期不能早于项目开始日期");
        if (isExchange) {
          if (values.end_date && values.end_date < values.activity_date)
            throw Error("结束日期不能早于活动日期");
          if (!files.length)
            throw Error("学术交流申报至少需要上传一份参与证明附件");
        }
        if (needsCorrectionReview && !confirmedResubmit) {
          const confirmBox = editFormEl.querySelector(
            "#correction-submit-confirm",
          );
          if (confirmBox) {
            confirmBox.innerHTML = renderSubmitConfirmPanel({
              feedback: correctionFeedback,
              diff: currentDraftDiff(),
              effectiveArchive: raw.effective_archive,
              esc,
            });
            confirmBox.hidden = false;
            const cancelBtn = confirmBox.querySelector(
              "[data-cancel-submit-confirm]",
            );
            const confirmBtn = confirmBox.querySelector(
              "[data-confirm-resubmit]",
            );
            if (cancelBtn) cancelBtn.onclick = hideSubmitConfirm;
            if (confirmBtn) {
              confirmBtn.onclick = () => {
                confirmedResubmit = true;
                editFormEl.requestSubmit(
                  editFormEl.querySelector('button[value="submit"]'),
                );
              };
            }
            confirmBox.scrollIntoView?.({
              behavior: "smooth",
              block: "nearest",
            });
            confirmBtn?.focus?.({ preventScroll: true });
            return;
          }
        }
      }
      const issueId = data.get("supplement_issue_id");
      const note = data.get("supplement_note")?.trim();
      if (b.value === "submit" && Boolean(issueId) !== Boolean(note)) {
        throw Error("请选择要回应的疑点并填写新版补证说明");
      }
      if (
        b.value === "submit" &&
        raw.kind === "annual" &&
        annualRefPanel &&
        (!annualRefPanel.isLoaded() || annualRefPanel.isLoading())
      ) {
        throw Error(
          annualRefPanel.isLoading()
            ? "可引用成果正在加载，请等待加载完成后再正式提交（可先保存草稿）"
            : "可引用成果加载失败，为避免漏计分请先点击“刷新匹配”重试后再正式提交（可先保存草稿）",
        );
      }
      const fallbackRole = defaultFileRole();
      const draftPayload = {
        expected_lock_version: lock,
        form: values,
        file_ids: files.map((f) => f.id),
        file_roles: Object.fromEntries(
          files.map((f) => [
            f.id,
            Object.hasOwn(roleOptions, fileRoles[f.id])
              ? fileRoles[f.id]
              : fallbackRole,
          ]),
        ),
      };
      if (raw.kind === "annual") {
        const referenceIds = annualRefPanel
          ? annualRefPanel.getSelectedIds()
          : data.getAll("reference_ids");
        if (referenceIds !== undefined) {
          draftPayload.reference_ids = referenceIds;
        }
      } else {
        draftPayload.reference_ids = raw.draft.reference_ids || [];
      }
      const result = await patch(
        "/submissions/" + raw.id + "/draft",
        draftPayload,
      );
      lock = result.lock_version;
      if (b.value === "submit") {
        const submitted = await post("/submissions/" + raw.id + "/submit", {
          expected_lock_version: lock,
          ...(issueId && note
            ? { supplement: { issue_id: issueId, note } }
            : {}),
        });
        confirmedResubmit = false;
        const versionText = submitted?.number
          ? `（${submissionLabel(submitted.number)}）`
          : "";
        await showRecord({ id: raw.id, submitted });
        refresh(false, { silent: true }).catch(() => {});
        toast(
          `已正式提交${versionText}，后台正在审核，可离开或继续填写其他材料`,
        );
      } else {
        $("#dialog").close();
        await refresh();
        toast("草稿已保存");
      }
    } catch (e) {
      confirmedResubmit = false;
      showError(e);
    } finally {
      b.disabled = false;
    }
  };
}
async function downloadFile(url, name) {
  const response = await fetch(url, {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) {
    let data = await response.json().catch(() => ({}));
    throw Error(data.detail || "下载失败，请重新登录或刷新");
  }
  download(name, await response.blob());
}
async function exportArchive(ids) {
  if (!ids.length) throw Error("当前没有可导出的有效档案");
  if (ids.length > 100)
    throw Error("单次最多导出 100 份，请使用档案详情逐份导出");
  const job = await post("/exports", { submission_ids: ids });
  await exportStatus(job.id);
}
async function exportStatus(ident) {
  const job = await api("/exports/" + ident);
  modal(
    "归档清单导出",
    `<div class="callout">${esc({ queued: "后台正在排队", running: "正在生成", succeeded: "导出已就绪", failed: "导出失败" }[job.status] || job.status)}</div><p>任务 ${esc(ident)}<br>有效期至 ${esc(new Date(job.expires_at).toLocaleString("zh-CN"))}</p>${job.error ? `<p class="warn">${esc(job.error)}</p>` : ""}`,
    job.status === "succeeded"
      ? btn("下载归档清单", "download-export:" + ident, true, "download")
      : btn("刷新导出状态", "export-status:" + ident, true),
  );
}
function credentialsDialog(rows) {
  modal(
    "学生账号已创建",
    `<div class="callout amber">初始密码仅在本次返回中显示，请妥善交付学生。刷新页面后无法再次查看。</div><div class="table-wrap"><table><thead><tr><th>姓名</th><th>账号</th><th>初始密码</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(r.name)}</td><td>${esc(r.username)}</td><td><code>${esc(r.initial_password)}</code></td></tr>`).join("")}</tbody></table></div>`,
    '<button class="btn" data-close>已记录并关闭</button>',
  );
}
async function exportData(type) {
  if (type === "archives") {
    const materials = await loadSubmissions();
    return exportArchive(
      materials.filter((r) => r.effective_archive).map((r) => r.id),
    );
  }
  const summary =
    type === "overview" && workbench ? await api("/workbench/summary") : null;
  const data =
    type === "logs"
      ? await api("/audit-logs")
      : type === "portrait"
        ? await api(
            "/students/" +
              selectedStudent +
              "/growth" +
              (growthPeriod
                ? "?period=" + encodeURIComponent(growthPeriod)
                : ""),
          )
        : type === "overview"
          ? {
              generated_at: new Date().toISOString(),
              scope: roleName(),
              students: summary?.student_count ?? state.students.length,
              tasks: summary?.task_count ?? tasks().length,
              pending: summary?.todos.pending.count ?? pendingCount(),
              archived: summary?.archived ?? archivedCount(),
            }
          : (await loadSubmissions()).filter((r) => {
              if (type === "patents") return r.kind === "patent";
              if (type === "papers") return r.kind === "paper";
              if (type === "software") return r.kind === "software_copyright";
              if (type === "projects") return r.kind === "research_project";
              if (type === "competitions") return r.kind === "competition";
              if (type === "exchanges") return r.kind === "exchange";
              return true;
            });
  download("InnoGrad-" + type + "-" + date(new Date()) + ".json", data);
  toast("已导出当前授权数据");
}
async function action(raw) {
  const [a, arg, extra] = raw.split(":");
  if (a === "intake") return openIntake({ api, modal, esc, id, refresh });
  if (a === "assessment-results")
    return showAssessmentResults(arg, assessmentContext());
  if (a.startsWith("growth-") || a === "warning" || a === "warning-method") {
    return growthAction(a, arg, extra);
  } else if (a === "menu") {
    menu = !menu;
    render();
  } else if (a === "navigate") await go(arg);
  else if (a === "agent-config") {
    if (role !== "student") agentConfigDialog();
  } else if (a === "refresh") {
    await refresh(true);
  } else if (a === "logout") {
    await post("/auth/logout");
    refreshSeq++;
    recordSeq++;
    lastRenderKey = "";
    connectionLost = false;
    me = null;
    csrf = "";
    workbench = null;
    reviewNotifications = [];
    detailFiles = [];
    publishSession();
    portraitsCache = {};
    $("#dialog").close();
    loginView();
  } else if (a === "export") await exportData(arg);
  else if (a === "search-list") {
    growthFocus = "";
    query = $("#list-query").value.trim();
    pageNum = 1;
    render();
  } else if (a === "record") await showRecord({ id: arg });
  else if (a === "reference-source") await showReferenceSource(arg, extra);
  else if (a === "task") await openTask(arg);
  else if (a === "student") {
    selectedStudent = arg;
    growthTab = "personal";
    growthPeriod = "";
    await go("portraits");
  } else if (a === "edit") await editRecord({ id: arg });
  else if (a === "correct-attachment") {
    const correctionTarget = activeCorrectionTargets.get(extra) || null;
    await editRecord({ id: arg }, { correctionTarget });
  } else if (a === "update-attachment") {
    const correctionTarget = activeCorrectionTargets.get(extra) || null;
    const r = await api("/submissions/" + arg);
    const defaultReason = correctionTarget
      ? `按审核意见${correctionTarget.mode === "replace" ? "替换" : "补交"}「${correctionTarget.roleLabel}」`
      : "按审核意见补充证明材料";
    formModal(
      "更新成果进展",
      `<div class="full callout">新版本归档前，原归档认定${r.effective_archive?.number ? `（${submissionLabel(r.effective_archive.number)}）` : ""}持续有效。确认后将保留已有表单与附件，并直接定位到对应上传位置。</div>` +
        area("说明原因", "reason", defaultReason),
      async (d) => {
        await post("/submissions/" + arg + "/updates", {
          expected_lock_version: r.lock_version,
          reason: d.get("reason"),
        });
        toast("已重开草稿，原认定持续有效");
        return { openEdit: arg, editOptions: { correctionTarget } };
      },
      "继续补交材料",
    );
  } else if (
    a === "new-paper" ||
    a === "new-patent" ||
    a === "new-software" ||
    a === "new-project" ||
    a === "new-competition" ||
    a === "new-exchange"
  ) {
    const teachers = people.filter((p) => p.role === "teacher");
    if (!teachers.length) throw Error("尚无有效指导教师，请联系管理教师");
    const kindCfg = {
      "new-paper": {
        kind: "paper",
        title: "登记论文成果",
        targetPage: "papers",
        msg: "已创建论文草稿",
      },
      "new-patent": {
        kind: "patent",
        title: "登记专利",
        targetPage: "patents",
        msg: "已创建专利草稿",
      },
      "new-software": {
        kind: "software_copyright",
        title: "登记软件著作权",
        targetPage: CAMPUS_ACHIEVEMENT_PAGES.software_copyright,
        msg: "已创建软件著作权草稿",
      },
      "new-project": {
        kind: "research_project",
        title: "登记科研项目阶段成果",
        targetPage: CAMPUS_ACHIEVEMENT_PAGES.research_project,
        msg: "已创建科研项目草稿",
      },
      "new-competition": {
        kind: "competition",
        title: "登记竞赛与获奖",
        targetPage: "competitions",
        msg: "已创建竞赛与获奖草稿",
      },
      "new-exchange": {
        kind: "exchange",
        title: "登记学术交流",
        targetPage: "exchanges",
        msg: "已创建学术交流草稿",
      },
    }[a];
    const createDraft = modalPost("/submissions");
    formModal(
      kindCfg.title,
      teachers.length === 1
        ? `<p class="full">复核教师：${esc(teachers[0].name)}<input type="hidden" name="reviewer_id" value="${esc(teachers[0].id)}"></p>`
        : `<label class="full">复核教师<select name="reviewer_id">${teachers.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</select></label>`,
      async (d) => {
        const created = await createDraft({
          kind: kindCfg.kind,
          reviewer_id: d.get("reviewer_id"),
        });
        toast(kindCfg.msg);
        page = kindCfg.targetPage;
        location.hash = page;
        return { openEdit: created.id };
      },
      "创建草稿",
    );
  } else if (a === "start-task") {
    let r = records().find((r) => r.task === arg && r.student === me.id);
    if (r && !["draft", "returned"].includes(r.raw?.status))
      return showRecord(r);
    if (!r)
      r = await post("/submissions", {
        kind:
          state.tasks.find((t) => t.id === arg)?.requirements.kind || "annual",
        task_id: arg,
      });
    await editRecord(r);
  } else if (a === "new-task") {
    const publishTask = modalPost("/cultivation-tasks");
    const orderedRules = [...state.rules].reverse();
    const defaultRule = arg
      ? orderedRules.find((r) => r.requirements?.kind === arg)?.id
      : undefined;
    formModal(
      arg === "scholarship"
        ? "发布奖学金评审任务"
        : arg === "midterm"
          ? "发布中期考核任务"
          : "发布培养任务",
      field("任务名称", "title") +
        field("统计周期", "period", String(new Date().getFullYear())) +
        field("截止日期", "deadline", "", "date") +
        reviewDeadlineField() +
        `<label>中期考核权重模板（其他任务忽略）<select name="assessment_profile"><option value="balanced">综合平衡</option><option value="evidence-strict">证据严格</option><option value="early-stage">博一博二培养</option><option value="graduation-stage">毕业阶段成果</option></select></label><label>中期培养方案要求学分（未提供可留空）<input name="required_credits" type="number" min="0" max="999" step="0.1"></label>` +
        `<label>复核教师<select name="reviewer_id">${people
          .filter((p) => p.role === "teacher")
          .map((p) => `<option value="${p.id}">${esc(p.name)}</option>`)
          .join(
            "",
          )}</select></label><label class="full">已发布规则版本<select name="rule_id">${orderedRules
          .map(
            (r) =>
              `<option value="${r.id}"${r.id === defaultRule ? " selected" : ""}>${esc(r.title)} · ${r.date ? esc(new Date(r.date).toLocaleString("zh-CN")) : "内置规则"}</option>`,
          )
          .join(
            "",
          )}</select></label>${renderTaskReferenceFields(esc)}<div class="full"><p>应交学生名单（请选择复核教师指导的学生）</p><div class="checklist">${state.students.map((s) => `<label><input type="checkbox" name="student_ids" value="${s.id}">${esc(s.name)}</label>`).join("")}</div></div>`,
      async (d) => {
        if (!d.getAll("student_ids").length) throw Error("请选择应交学生");
        const refConfig = readTaskReferenceConfig(d);
        const deadline = d.get("deadline") + "T23:59:59+08:00";
        await publishTask({
          title: d.get("title"),
          period: d.get("period"),
          deadline,
          ...reviewDeadlinePayload(d.get("review_deadline"), deadline),
          reviewer_id: d.get("reviewer_id"),
          rule_id: d.get("rule_id"),
          assessment_profile: d.get("assessment_profile"),
          required_credits:
            d.get("required_credits") === ""
              ? null
              : Number(d.get("required_credits")),
          student_ids: d.getAll("student_ids"),
          ...refConfig,
        });
        toast("培养任务已发布");
      },
      "确认发布",
    );
    const form = $("#modal-form");
    const rule = form.elements.rule_id;
    const reviewDeadline = form.elements.review_deadline;
    const syncReviewDeadline = () => {
      const selected = orderedRules.find((item) => item.id === rule.value);
      reviewDeadline.disabled = !isAssessment(selected?.requirements?.kind);
      reviewDeadline.closest("label").hidden = reviewDeadline.disabled;
    };
    rule.addEventListener("change", syncReviewDeadline);
    syncReviewDeadline();
  } else if (a === "decide") {
    const context = JSON.parse($("#dialog").dataset.record),
      opinion = $("#opinion").value.trim();
    if (!opinion || !$("#confirm-evidence").checked)
      throw Error("请填写意见并确认已核对原件");
    await post("/submissions/" + arg + "/decision", {
      expected_lock_version: context.lock,
      version_id: context.version,
      outcome: extra,
      opinion,
    });
    await refresh();
    await showRecord({ id: arg });
    toast(
      extra === "approved"
        ? "已确认，正在归档并更新成长画像"
        : "已退回学生补正",
    );
  } else if (a === "assessment-retry") {
    await post("/submissions/" + arg + "/ai-jobs", { version_id: extra });
    await showRecord({ id: arg });
  } else if (a === "ai") {
    if (role === "student") return;
    if (!capabilities.model_configured) {
      agentConfigDialog();
      return;
    }
    const r = await api("/submissions/" + arg);
    await post("/submissions/" + arg + "/ai-jobs", {
      version_id: r.current_version_id,
    });
    await showRecord({ id: arg });
  } else if (a === "cancel-ai") {
    if (role === "student") return;
    await post("/ai-jobs/" + arg + "/cancel");
    await showRecord({ id: extra });
  } else if (a === "review-notice") {
    const notice = reviewNotifications.find((item) => item.id === arg);
    if (!notice) throw Error("通知已更新，请刷新查看");
    if (!notice.read) {
      await post("/review-notifications/" + notice.id + "/read", {});
      const current = reviewNotifications.find((item) => item.id === arg);
      if (!current || !me) return;
      current.read = true;
      render();
    }
    await showRecord({ id: notice.submission_id });
    refresh(false, { silent: true }).catch(() => {});
  } else if (a === "filter-returned") {
    filter = filter === "returned" ? "all" : "returned";
    pageNum = 1;
    render();
  } else if (a === "file") {
    const f =
      detailFiles.find((f) => f.id === arg) ||
      records()
        .flatMap((r) => r.raw.files)
        .find((f) => f.id === arg);
    await downloadFile(
      "/api/v1/files/" + arg + "/download",
      f?.name || "证明材料",
    );
  } else if (a === "export-record") await exportArchive([arg]);
  else if (a === "export-status") await exportStatus(arg);
  else if (a === "download-export")
    await downloadFile(
      "/api/v1/exports/" + arg + "/download",
      "归档清单-" + arg + ".json",
    );
  else if (a === "update" || a === "correct") {
    const r = await api("/submissions/" + arg);
    formModal(
      a === "update" ? "更新成果进展" : "申请档案更正",
      area("说明原因", "reason"),
      async (d) => {
        await post(
          "/submissions/" +
            arg +
            (a === "update" ? "/updates" : "/corrections"),
          { expected_lock_version: r.lock_version, reason: d.get("reason") },
        );
        toast(a === "update" ? "已重开草稿，原认定持续有效" : "已提交更正申请");
        if (a === "update") return { openEdit: arg };
      },
    );
  } else if (a === "handle-correction") {
    const c = state.corrections.find((c) => c.id === arg),
      r = await api("/submissions/" + c.record);
    formModal(
      "处理档案更正",
      `<div class="full callout">${esc(c.reason)}</div><label class="full">处理决定<select name="outcome"><option value="approve">批准更正</option><option value="reject">驳回申请</option></select></label>` +
        area("处理意见", "opinion"),
      async (d) => {
        await post("/corrections/" + arg + "/handle", {
          expected_lock_version: r.lock_version,
          outcome: d.get("outcome"),
          opinion: d.get("opinion"),
        });
        toast("更正申请处理完成");
      },
    );
  } else if (a === "reassign") {
    const r = await api("/submissions/" + arg),
      s = student(r.student_id);
    formModal(
      "调整复核教师",
      `<label class="full">具有有效指导关系的教师<select name="reviewer_id">${s.teachers.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("")}</select></label>` +
        area("调整原因", "reason"),
      async (d) => {
        await post("/submissions/" + arg + "/reviewer", {
          expected_lock_version: r.lock_version,
          reviewer_id: d.get("reviewer_id"),
          reason: d.get("reason"),
        });
        toast("审核责任已更新");
      },
    );
  } else if (a === "alert") {
    const alerts = workbench ? await api("/alerts") : state.alerts;
    const al = alerts.find((x) => x.id === arg);
    if (!al) throw Error("提醒已更新，请刷新查看");
    formModal(
      "提醒跟进 · " + student(al.student).name,
      `<div class="full callout">${esc(al.title)}<br>${esc(al.text)}</div>` +
        area("跟进记录", "note", al.note) +
        `<label class="full">状态<select name="status"><option value="open">持续关注</option><option value="done" ${al.status === "done" ? "selected" : ""}>已处理</option></select></label>`,
      async (d) => {
        await patch("/alerts/" + arg, {
          note: d.get("note"),
          status: d.get("status"),
          expected_lock_version: al.lock_version,
        });
        toast("跟进记录已保存");
      },
    );
  } else if (a === "remind") {
    const scopedTasks = workbench ? await api("/me/tasks") : tasks();
    const t = scopedTasks.find((t) => t.id === arg);
    if (!t) throw Error("当前没有该任务的访问范围");
    await post("/alerts", {
      student_id: extra,
      task_id: arg,
      title: "培养任务待提交",
      text: t.title + "，截止 " + date(t.deadline),
    });
    await refresh();
    toast("站内提醒已创建，学生登录后可见");
  } else if (a === "profile") {
    const s = student(arg);
    formModal(
      "编辑学生培养资料",
      field("年级", "year", s.year) +
        degreeSelect(s.degree) +
        field("专业", "major", s.major) +
        field("研究方向", "direction", s.direction) +
        field("培养阶段", "stage", s.stage),
      async (d) => {
        await patch("/students/" + arg + "/profile", Object.fromEntries(d));
        toast("培养资料已更新");
      },
    );
  } else if (a === "new-student") {
    formModal(
      "新增学生与业务账号",
      field("姓名", "name") +
        field("学号 / 登录账号", "number") +
        field("年级", "year") +
        degreeSelect("未标注") +
        field("专业", "major") +
        field("研究方向", "direction") +
        `<label>指导教师<select name="teacher_id">${people
          .filter((p) => p.role === "teacher")
          .map((p) => `<option value="${p.id}">${esc(p.name)}</option>`)
          .join("")}</select></label>`,
      async (d) => ({
        created: [await post("/students", Object.fromEntries(d))],
      }),
    );
  } else if (a === "import") importDialog();
  else if (a === "new-rule") {
    formModal(
      "发布年度报告规则新版本",
      field("规则名称", "title", "", "text", true) +
        area("材料要求与审核说明", "content") +
        `<div class="full"><p>提交时必填的内容</p><div class="checklist"><label><input type="checkbox" checked disabled>研究总结（始终必填）</label><label><input type="checkbox" name="required_fields" value="title" checked>材料标题</label><label><input type="checkbox" name="required_fields" value="plan">下一阶段计划</label></div></div>`,
      async (d) => {
        await post("/rules", {
          title: d.get("title"),
          content: d.get("content"),
          required_fields: ["summary", ...d.getAll("required_fields")],
        });
        toast("规则已发布，已有任务仍使用原规则");
      },
      "发布新版本",
    );
  } else if (a === "rule") {
    const r = state.rules.find((r) => r.id === arg);
    modal(
      r.title,
      `<div class="callout">必填内容：${esc(r.requirements.required_fields.map((key) => ({ title: "材料标题", summary: "研究总结", plan: "下一阶段计划" })[key] || fieldLabels[key] || "其他材料信息").join("、"))}</div><p>${esc(r.content)}</p>`,
    );
  }
}
function importDialog() {
  modal(
    "导入学生名单",
    `<div class="callout">UTF-8 CSV 列名：姓名,学号,年级,专业,导师,研究方向,培养层次。兼容原六列格式；层次填写博士、硕士或未标注。导师需填写当前范围内的教师姓名；请核对预览结果后确认导入。最多 100 行。</div><button class="btn" id="csv-template">下载 CSV 模板</button><input type="file" id="csv-file" accept=".csv" style="display:block;width:100%;margin:18px 0" aria-label="上传 CSV 名单"><div id="import-preview"></div>`,
  );
  $("#csv-template").onclick = () =>
    download(
      "学生导入模板.csv",
      "\uFEFF姓名,学号,年级,专业,导师,研究方向,培养层次\n",
      "text/csv;charset=utf-8",
    );
  $("#csv-file").onchange = async (e) => {
    try {
      const file = e.target.files[0];
      if (!file) return;
      if (file.size > 1024 * 1024) throw Error("名单文件不得超过 1 MB");
      const rows = parseCSV(await file.text());
      if (
        ![
          "姓名,学号,年级,专业,导师,研究方向",
          "姓名,学号,年级,专业,导师,研究方向,培养层次",
        ].includes(rows.shift()?.join(","))
      )
        throw Error("列名不匹配，请使用 CSV 模板");
      const entries = rows.map((v) => {
        const matches = people.filter(
          (p) => p.role === "teacher" && p.name === v[4],
        );
        if (matches.length !== 1)
          throw Error("导师姓名不存在或重名，请先核对：" + v[4]);
        return {
          name: v[0],
          number: v[1],
          year: v[2],
          major: v[3],
          degree: v[6] || "未标注",
          teacher_id: matches[0].id,
          direction: v[5],
        };
      });
      const result = await post("/student-imports", { rows: entries });
      $("#import-preview").innerHTML =
        `<p>共 ${result.checks.length} 行 · 已核对</p><div class="table-wrap"><table><thead><tr><th>姓名</th><th>学号</th><th>校验结果</th></tr></thead><tbody>${result.checks.map((c) => `<tr><td>${esc(c.row.name)}</td><td>${esc(c.row.number)}</td><td>${esc(c.error || "可导入")}</td></tr>`).join("")}</tbody></table></div><button class="btn primary" id="confirm-import" style="margin-top:15px" ${result.valid ? "" : "disabled"}>确认导入</button>`;
      $("#confirm-import").onclick = async (e) => {
        e.target.disabled = true;
        try {
          const data = await post("/student-imports/" + result.id + "/commit");
          credentialsDialog(data.created);
          await refresh();
        } catch (e) {
          showError(e);
        }
      };
    } catch (e) {
      $("#import-preview").textContent = e.message;
      showError(e);
    }
  };
}
function agentConfigDialog() {
  modal(
    "自动审核暂不可用",
    '<div class="callout amber">材料已保存，请联系管理员恢复审核服务。恢复后，可在材料详情中重新启动审核。</div>',
    btn("查看系统状态", "navigate:settings"),
  );
}
function agentReviewView() {
  let rows = reviewQueue.filter((q) => {
    const r = records().find((r) => r.id === q.submission_id);
    return (
      r &&
      (!q.annual_review || q.annual_review.can_decide) &&
      (!query || (r.title + student(r.student).name).includes(query)) &&
      (filter === "all" ||
        (filter === "exceptions" &&
          (q.annual_review?.can_decide ||
            (q.institution_required &&
              !q.student_action_required &&
              q.business_status === "pending_review"))) ||
        q.job_status === filter)
    );
  });
  return (
    heading(
      "自动审核",
      "查看每次提交的材料、审核进度和意见。",
      btn("服务状态", "navigate:settings", false, "settings") +
        btn("刷新任务", "refresh", true, "history"),
    ) +
    (!capabilities.model_configured
      ? '<div class="callout amber">材料和历史记录已保存。请联系管理员开通服务，再启动自动审核。</div>'
      : '<div class="callout">审核通过后，系统会归档并更新学生画像。学生申诉的年度报告会进入教师待办。</div>') +
    `<section class="card"><div class="review-flow"><span>01 材料解析</span> → <span>02 规则与证据核验</span> → <span>03 审核意见</span> → <span>04 自动归档与画像更新</span></div><div class="toolbar"><input id="list-query" aria-label="筛选材料" placeholder="搜索学生或材料标题" value="${esc(query)}"><select id="status-filter" aria-label="任务状态"><option value="all">全部任务</option><option value="exceptions" ${filter === "exceptions" ? "selected" : ""}>仅机构异常</option>${[
      ["queued", "排队中"],
      ["running", "执行中"],
      ["succeeded", "已完成"],
      ["failed", "失败"],
      ["cancelled", "已取消"],
    ]
      .map(
        ([v, t]) =>
          `<option value="${v}" ${filter === v ? "selected" : ""}>${t}</option>`,
      )
      .join(
        "",
      )}</select>${btn("查询", "search-list", false, "search")}</div><div class="callout" style="margin:16px 23px">${reviewQueue.filter((q) => (q.annual_review ? q.annual_review.can_decide : q.institution_required && !q.student_action_required && q.business_status === "pending_review")).length} 份材料待处理 · 正常通过无需人工确认</div>${
      rows.length
        ? `<div class="table-wrap"><table><thead><tr><th>学生</th><th>材料与提交次数</th><th>审核进度</th><th>操作</th></tr></thead><tbody>${rows
            .map((q) => {
              const r = records().find((r) => r.id === q.submission_id);
              const busy = ["queued", "running"].includes(q.job_status);
              const studentAdvice =
                !q.annual_review &&
                (q.student_action_required || hasStudentReviewAdvice(r));
              const badgeTone =
                q.business_status === "archived"
                  ? studentAdvice
                    ? "amber"
                    : ""
                  : q.outcome.state === "passed"
                    ? ""
                    : "amber";
              const statusText = q.annual_review
                ? recordStatusLabel(
                    {
                      annual_review: q.annual_review,
                      status: q.business_status,
                    },
                    statusLabels,
                  )
                : q.simulation
                  ? q.institution_required
                    ? "模拟审核异常"
                    : `模拟审核 · ${statusLabels[q.business_status] || q.outcome.label}`
                  : q.business_status === "archived"
                    ? studentAdvice
                      ? "已归档 · 建议学生更新"
                      : "已归档"
                    : q.business_status === "returned"
                      ? studentAdvice
                        ? "已退回学生修改"
                        : "待补正"
                      : q.business_status === "approved"
                        ? "正在自动归档"
                        : capabilities.model_configured
                          ? q.outcome.label
                          : "审核服务待配置";
              return `<tr><td>${person(r.student)}</td><td><span class="cell-title">${esc(r.title)}</span><small style="display:block;margin-top:5px">${submissionLabel(r.versions.length)} · ${esc(r.reviewer)}</small></td><td><span class="badge ${badgeTone}">${esc(statusText)}</span></td><td><div class="actions"><button class="linkbtn" data-action="record:${r.id}">${q.annual_review ? "查看争议项" : "查看材料与报告"} ↗</button>${q.annual_review || busy ? "" : `<button class="linkbtn" data-action="ai:${r.id}">${capabilities.model_configured ? "启动 / 重试" : "配置说明"}</button>`}</div></td></tr>`;
            })
            .join("")}</tbody></table></div>`
        : empty("暂无审核任务", "学生正式提交后，任务会出现在这里。")
    }</section>`
  );
}
async function growthAction(a, arg, extra) {
  if (a === "growth-tab") {
    query = "";
    growthFocus = "";
    growthTab = arg;
    await refresh();
    return;
  }
  if (a === "growth-node") {
    const scroll = $(".pa-scroll");
    const top = scroll.scrollTop,
      left = scroll.scrollLeft;
    growthFocus = arg;
    render();
    const next = $(".pa-scroll");
    next.scrollTop = top;
    next.scrollLeft = left;
    next.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
    return;
  }
  if (a === "growth-focus") {
    const board = $(".rs-board")?.parentElement;
    const top = board?.scrollTop || 0,
      left = board?.scrollLeft || 0;
    growthFocus = arg;
    render();
    const next = $(".rs-board")?.parentElement;
    if (next) {
      next.scrollTop = top;
      next.scrollLeft = left;
      next
        .querySelector('[aria-pressed="true"]')
        ?.focus({ preventScroll: true });
    }
    return;
  }
  if (a === "growth-person") {
    selectedStudent = arg;
    growthTab = "personal";
    await refresh();
    return;
  }
  const current = growthCache[selectedStudent + "|" + growthPeriod];
  if (a === "growth-method") {
    modal(
      "材料观察的指标口径",
      `<div class="callout">可按六个方向查看学习和科研记录。</div><p>雷达图展示每类方向的可追溯来源条数。年度报告中的研究总结/计划关联“年度目标”；论文状态与竞赛奖项关联“科研训练”；论文个人贡献与竞赛本人角色关联“课题与贡献”；学术交流的参会/作报告/展示海报关联“学术交流”，承担具体实践任务关联“实践落地”。其他方向由授权教师引用归档材料中的原文添加观察记录。</p><p style="margin-top:14px">相同版本、字段和引用文字只计一次；更正后的旧版本仍可追溯，但不继续计入当前覆盖。学年仅使用任务或记录中明确填写的周期，未标注学年的材料不自动推断。</p><p style="margin-top:14px">归档月份分布仅表示有效记录的归档时间。它不表示科研能力提升，也不用于学生排名。</p>`,
    );
    return;
  }
  if (a === "warning-method") {
    modal(
      "自动预警规则",
      `<div class="callout">成长提醒列出需要核实的事项，不能据此判定学生能力或学业资格。</div><div class="evidence"><h4>材料与任务</h4><p>已过截止时间仍未正式提交的任务，需优先核实。任务将在 7 天内截止且尚未提交时，系统会提醒学生准备材料。材料退回或重开时，系统会提醒学生补正。</p></div><div class="evidence"><h4>自动审核</h4><p>自动审核中断或需要进一步确认时，系统会提示教师核对材料。审核服务暂不可用时，学生无需重复提交。</p></div><div class="evidence"><h4>研究计划</h4><p>研究目标或里程碑超过填写的日期后，若状态仍为“计划中”，系统会提醒师生沟通进展或调整安排。</p></div><p>同一来源的同一版本只显示一条提醒。触发条件消失后，提醒会从待跟进列表中移除，跟进记录仍会保留。学生和授权教师可查看处理意见。</p>`,
    );
    return;
  }
  if (a === "growth-dimension") {
    const d = current.dimensions.find((d) => d.key === arg);
    modal(
      d.label + " · 材料依据",
      `<div class="callout">${esc(d.description)}。去除重复项后，共有 ${d.count} 条来源记录。暂无能力评分。</div>${d.evidence.map((ref) => `<div class="evidence"><h4>${esc(ref.title)}</h4><p>${ref.origin === "observation" ? "教师关联的观察依据" : "归档材料"}</p><blockquote style="white-space:pre-wrap">${esc(ref.quote)}</blockquote><small>引用自${esc(labelFor(ref.field, current.sources.find((s) => s.submission_id === ref.submission_id)?.kind))}</small><br><button class="linkbtn" data-action="record:${ref.submission_id}">查看材料与原件 ↗</button></div>`).join("") || empty("尚未关联此方向的材料", "缺少材料不表示该项能力不足。")}`,
    );
    return;
  }
  if (a === "growth-history") {
    modal(
      "成长记录 · " + student(selectedStudent).name,
      `${(current?.entries || []).map((x) => `<div class="evidence"><h4>${esc({ goal: "阶段目标", milestone: "里程碑", reflection: "研究反思", feedback: "阶段反馈", observation: "材料观察" }[x.kind])} · ${esc(x.title)}</h4>${x.plan_id ? `<small>关联节点 · ${esc(current.entries.find((p) => p.id === x.plan_id)?.title || "历史节点")}</small>` : ""}<p style="white-space:pre-wrap">${esc(x.body)}</p><small>${esc(x.author)} · ${esc(x.period)} · ${date(x.created_at)}</small>${x.source ? `<blockquote>${esc(x.source.quote)}</blockquote><button class="linkbtn" data-action="record:${x.source.submission_id}">来源 ${submissionLabel(x.source.number)} · ${x.source.current ? "当前有效" : "历史版本"}</button>` : ""}</div>`).join("") || empty("暂无成长记录")}`,
    );
    return;
  }
  if (a === "growth-complete") {
    const row = current.entries.find((x) => x.id === arg);
    await patch("/growth/" + arg, {
      expected_lock_version: row.lock_version,
      status: extra,
    });
    await refresh();
    toast("研究计划状态已保存");
    return;
  }
  if (a === "growth-edit") {
    const row = current.entries.find((x) => x.id === arg);
    formModal(
      "调整研究计划",
      field("计划标题", "title", row.title, "text", true) +
        area("计划内容", "body", row.body) +
        `<label class="full">计划完成日期（选填）<input name="due_date" type="date" value="${esc(row.due_date || "")}"></label>`,
      async (d) => {
        await patch("/growth/" + arg + "/plan", {
          expected_lock_version: row.lock_version,
          title: d.get("title"),
          body: d.get("body"),
          due_date: d.get("due_date") || null,
        });
        toast("研究计划已更新，预警将按新日期重新判断");
      },
    );
    return;
  }
  if (a === "growth-new") {
    if (!current) throw Error("请先选择学生画像");
    const names = {
      goal: "记录研究目标",
      milestone: "添加研究里程碑",
      reflection: "写一条研究反思",
      feedback: "记录阶段反馈",
      observation: "关联材料观察",
    };
    const dims = current.dimensions;
    const plan =
      extra && ["feedback", "reflection"].includes(arg)
        ? current.entries.find(
            (x) => x.id === extra && ["goal", "milestone"].includes(x.kind),
          )
        : null;
    if (extra && !plan) throw Error("节点已更新，请重新选择");
    const periodInput = plan
      ? `<div class="full callout">关联节点 · ${esc(plan.title)}（${esc(plan.period)}）</div>`
      : field(
          "所属学年 / 周期",
          "period",
          growthPeriod ||
            current.periods[0] ||
            String(new Date().getFullYear()),
        );
    formModal(
      names[arg],
      `<div class="full callout">该学生和授权教师可查看记录。计划和反思不会自动认定为成果。</div>${field("记录标题", "title", "", "text", true)}${periodInput}${["goal", "milestone"].includes(arg) ? '<label>计划完成日期（选填）<input name="due_date" type="date"></label>' : ""}${area(arg === "feedback" ? "具体反馈与下一步建议" : arg === "observation" ? "观察内容与关联理由" : "具体内容", "body")}<label class="full">材料观察方向${arg === "observation" ? "（必选）" : "（选填）"}<select name="dimension" ${arg === "observation" ? "required" : ""}><option value="">不关联方向</option>${dims.map((d) => `<option value="${d.key}">${esc(d.label)}</option>`).join("")}</select></label><label class="full">来源档案${arg === "observation" ? "（必选）" : "（选填）"}<select id="growth-source" name="source_submission_id" ${arg === "observation" ? "required" : ""}><option value="">不关联档案</option>${current.sources.map((s) => `<option value="${s.submission_id}">${esc(s.title)} · ${submissionLabel(s.number)}</option>`).join("")}</select></label><div class="full" id="growth-source-fields"></div>`,
      async (d) => {
        const body = {
          kind: arg,
          title: d.get("title"),
          plan_id: plan?.id || null,
          period: plan?.period || d.get("period"),
          body: d.get("body"),
          dimension: d.get("dimension") || null,
          due_date: d.get("due_date") || null,
          source_submission_id: d.get("source_submission_id") || null,
          source_field: d.get("source_field") || null,
          source_quote: d.get("source_quote") || null,
        };
        const result = await post(
          "/students/" + selectedStudent + "/growth",
          body,
        );
        if (["goal", "milestone"].includes(arg)) growthFocus = result.id;
        toast("成长记录已保存");
      },
    );
    $("#growth-source").onchange = (e) => {
      const source = current.sources.find(
        (s) => s.submission_id === e.target.value,
      );
      const box = $("#growth-source-fields");
      if (!source) {
        box.innerHTML = "";
        return;
      }
      const fields = Object.entries(source.form).filter(
        ([k, v]) =>
          k !== "patent_status" &&
          Object.hasOwn(fieldLabels, k) &&
          !/_(id|key)$/.test(k) &&
          typeof v === "string" &&
          v.trim(),
      );
      if (!fields.length) {
        box.textContent = "这项成果没有可引用的文字，请选择其他成果。";
        return;
      }
      box.innerHTML = `<label style="display:block;margin-bottom:10px">引用内容<select id="growth-source-field" name="source_field" style="width:100%;margin-top:8px">${fields.map(([k, v]) => `<option value="${esc(k)}">${esc(labelFor(k, source.kind))}</option>`).join("")}</select></label><label>原文摘录（请保留原文表述）<textarea id="growth-source-quote" name="source_quote" required style="width:100%;margin-top:8px">${esc(fields[0]?.[1].slice(0, 4000) || "")}</textarea></label>`;
      $("#growth-source-field").onchange = (e) => {
        $("#growth-source-quote").value = source.form[e.target.value].slice(
          0,
          4000,
        );
      };
    };
    return;
  }
  if (a === "warning") {
    if (workbench) warningsData = await api("/warnings");
    const w = warningsData.find((x) => x.id === arg);
    if (!w) throw Error("预警已更新，请刷新查看");
    const statusText = {
      open: "待跟进",
      tracking: "跟进中",
      resolved: "已处理",
      dismissed: "已排除",
      cleared: "条件已消除",
    };
    const body = `<div class="callout ${w.active ? "amber" : ""}">${esc(student(w.student).name)} · ${statusText[w.status]}<br>${esc(w.text)}</div><p class="muted">${w.active ? "这条提醒仍然有效。" : "触发这条提醒的情况已消除。"}</p><div class="actions" style="margin:15px 0">${btn("查看来源依据", "growth-warning-source:" + w.id)}</div><h3 style="margin:20px 0 12px">跟进历史</h3>${w.history.map((h) => `<div class="evidence"><h4>${statusText[h.status]} · ${esc(h.actor)}</h4><p style="white-space:pre-wrap">${esc(h.note)}</p><small>${esc(new Date(h.time).toLocaleString("zh-CN"))}</small></div>`).join("") || '<p class="muted">暂无跟进记录。</p>'}`;
    if (role === "student" || !w.active) {
      modal(w.title, body);
      return;
    }
    formModal(
      w.title,
      `<div class="full">${body}</div><label class="full">下一步状态<select name="status"><option value="tracking">正在跟进</option><option value="resolved">已沟通处理</option><option value="dismissed">核验后排除</option></select></label>${area("核对依据、沟通结果与下一步行动", "note")}`,
      async (d) => {
        await post("/warnings/" + w.id + "/actions", {
          expected_revision: w.revision,
          status: d.get("status"),
          note: d.get("note"),
        });
        toast("预警跟进已保存并留痕");
      },
      "保存跟进",
    );
    return;
  }
  if (a === "growth-warning-source") {
    const w = warningsData.find((x) => x.id === arg);
    if (w.source_type === "submission") {
      await showRecord({ id: w.source_id });
      return;
    }
    if (w.source_type === "task") {
      await openTask(w.source_id);
      return;
    }
    selectedStudent = w.student;
    growthTab = "personal";
    growthPeriod = "";
    $("#dialog").close();
    await go("portraits");
    toast("已打开对应学生的研究计划与里程碑");
    return;
  }
}
window.addEventListener("hashchange", () => {
  const next = location.hash.slice(1) || "dashboard";
  if (next !== page) {
    page = next;
    filter = "all";
    subFilter = "all";
    query = "";
    pageNum = 1;
    refresh().catch(showError);
  }
});
$("#dialog")?.addEventListener("close", (event) => {
  if (event.currentTarget.open) return;
  activeEditCleanup?.();
  activeEditCleanup = null;
  recordSeq++;
  delete event.currentTarget.dataset.record;
});
setInterval(() => {
  if (!me || document.hidden || isEditingNow()) return;
  autoPollTick++;
  if (!hasActiveReviewWork() && !connectionLost && autoPollTick % 5 !== 1)
    return;
  refresh(false, { silent: true })
    .then((ok) => {
      if (ok) return syncOpenRecordDialog();
    })
    .catch(() => {});
}, 3000);
window.addEventListener?.("online", () => {
  if (!me || isEditingNow()) return;
  const wasOffline = connectionLost;
  refresh(false, { silent: true })
    .then((ok) => {
      if (!ok) return;
      if (wasOffline) toast("网络已恢复，页面数据已同步");
      return syncOpenRecordDialog();
    })
    .catch(() => {});
});
document.addEventListener?.("visibilitychange", () => {
  if (!me || document.hidden || isEditingNow()) return;
  refresh(false, { silent: true })
    .then((ok) => {
      if (ok) return syncOpenRecordDialog();
    })
    .catch(() => {});
});
try {
  me = await api("/me");
  csrf = me.csrf_token;
  role = me.role;
  publishSession({ initial: true });
  await openInitialPage();
} catch (e) {
  if (me) showError(e);
  else loginView();
}
