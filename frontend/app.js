import {
  CAMPUS_ACHIEVEMENT_PAGES,
  KIND_SHORT_TITLES,
  PATENT_FILE_ROLES,
} from "./prototype/achievements-labels.js";
import {
  bindPatentForm,
  extractPatentForm,
  renderPatentFields,
  memberNames,
  updateTeamMembers,
} from "./prototype/achievements-ui.js";
import { isAssessment } from "./prototype/assessment-ui.js";
import { enhanceRecord } from "./workflow.js";
import {
  recordStatusLabel,
  renderAnnualOperations,
  renderAnnualReview,
} from "./annual-review.js";
import { enumLabels, reviewOpinion } from "./teacher-chat/field-labels.js";
import {
  checkText,
  displayLabel,
  materialField,
  submissionLabel,
} from "./submission-display.js";
let me = null,
  csrf = "",
  people = [],
  records = [],
  tasks = [],
  annualOperations = [],
  reviewQueue = [],
  notifications = [],
  selected = null,
  draftDirty = false,
  renderedDetailKey = "",
  lastPortraitPending = 0,
  notifOpen = false,
  refreshSeq = 0,
  refreshAbort = null,
  manualRefreshInFlight = false,
  openSeq = 0,
  openAbort = null,
  pollTimer = null;
const $ = (id) => document.getElementById(id);
const states = {
  draft: "草稿",
  pending_review: "待教师复核",
  returned: "待补正",
  approved: "已通过 · 等待归档",
  archived: "已归档",
};
const notificationOutcomeLabels = {
  archived: "已通过并归档",
  returned: "退回补正",
  institution_required: "已转交机构复核",
};
const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
let messageTimer = null;
function message(text, error = false) {
  $("message").textContent = text;
  $("message").className = error ? "error" : "";
  $("message").style.display = "block";
  if (messageTimer) clearTimeout(messageTimer);
  messageTimer = setTimeout(() => ($("message").style.display = "none"), 6000);
}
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
async function api(path, options = {}) {
  options.signal?.throwIfAborted();
  const requestUser = me;
  const headers = { "X-CSRF-Token": csrf, ...options.headers };
  if (options.body && !(options.body instanceof FormData))
    headers["Content-Type"] = "application/json";
  if (options.method === "POST")
    headers["Idempotency-Key"] = options.key || randomId();
  const r = await fetch("/api/v1" + path, { ...options, headers });
  const data = await r.json();
  options.signal?.throwIfAborted();
  if (!r.ok) {
    if (r.status === 401 && me && me === requestUser) {
      stopPolling();
      me = null;
      csrf = "";
      publishSession();
      location.reload();
    }
    const error = new Error(
      typeof data.detail === "string" && /\p{Script=Han}/u.test(data.detail)
        ? checkText(data.detail)
        : r.status === 422
          ? "请检查必填项和填写格式后重试。"
          : "操作失败，请稍后重试。",
    );
    error.status = r.status;
    throw error;
  }
  return data;
}
function publishSession({ initial = false } = {}) {
  window.dispatchEvent(
    new CustomEvent("innograd:session", {
      detail: me ? { user: me, api, initial } : null,
    }),
  );
}
async function guard(fn) {
  try {
    await fn();
  } catch (e) {
    if (e?.name === "AbortError") return;
    message(
      /\p{Script=Han}/u.test(e?.message) ? e.message : "操作失败，请稍后重试。",
      true,
    );
  }
}
function person(id) {
  return people.find((p) => p.id === id)?.name || "姓名未登记";
}
function isOrdinarySubmission(r) {
  return Boolean(
    r && !r.annual_review && r.kind !== "annual" && !isAssessment(r.kind),
  );
}
function isOrdinaryStudentRecord(r) {
  return Boolean(
    me?.role === "student" &&
    r &&
    me.id === r.student_id &&
    isOrdinarySubmission(r),
  );
}
function recordTitle(r) {
  if (!r) return "培养材料";
  const form = r.draft?.form || r.versions?.at(-1)?.snapshot?.form || {};
  const fallback = displayLabel(KIND_SHORT_TITLES, r.kind, "培养材料");
  return (
    form.software_name ||
    form.project_name ||
    form.title ||
    form.competition_name ||
    form.activity_name ||
    fallback
  );
}
function currentVersionNumber(r) {
  if (!r?.versions?.length) return 0;
  const matched = r.versions.find((v) => v.id === r.current_version_id);
  return matched?.number || r.versions.length;
}
function queueItemFor(submissionId) {
  return reviewQueue.find((q) => q.submission_id === submissionId) || null;
}
function dedupeById(list) {
  const seen = new Set();
  const out = [];
  for (const item of list) {
    if (!item || seen.has(item.id)) continue;
    seen.add(item.id);
    out.push(item);
  }
  return out;
}
function studentPendingCorrections() {
  if (me?.role !== "student") return [];
  return dedupeById(
    records.filter((r) => r.student_id === me.id && r.status === "returned"),
  );
}
function studentArchivedAdvice() {
  if (me?.role !== "student") return [];
  return dedupeById(
    records.filter(
      (r) =>
        r.student_id === me.id &&
        r.status === "archived" &&
        isOrdinarySubmission(r) &&
        queueItemFor(r.id)?.student_action_required === true,
    ),
  );
}
function studentStatusText(r, q) {
  if (!r) return "状态已更新";
  if (r.annual_review) return recordStatusLabel(r, states);
  if (r.status === "returned") return "待补正";
  if (r.status === "approved") return "已通过 · 正在归档";
  if (r.status === "archived") return "已归档";
  if (r.status === "draft") return "草稿";
  if (r.status === "pending_review") {
    if (q?.institution_required && q.version_id === r.current_version_id)
      return "等待机构复核";
    const job = (r.ai_jobs || [])
      .filter((j) => j.version_id === r.current_version_id)
      .at(-1);
    if (job?.status === "queued") return "排队审核中";
    if (!job || job.status === "running") return "审核中";
    return "待教师复核";
  }
  return recordStatusLabel(r, states);
}
function notificationState(n) {
  const r = records.find((item) => item.id === n.submission_id);
  const q = queueItemFor(n.submission_id);
  if (!r) {
    return {
      stale: true,
      badge: "历史通知",
      currentText: "当前状态已更新",
      actionText: "查看材料",
    };
  }
  const curVer = currentVersionNumber(r);
  const curStatus = studentStatusText(r, q);
  if (
    r.current_version_id &&
    n.version_id &&
    r.current_version_id !== n.version_id
  ) {
    return {
      stale: true,
      badge: "旧通知",
      currentText: `已更新至 ${submissionLabel(curVer)} · 当前：${curStatus}`,
      actionText: "查看最新",
    };
  }
  const stillCurrent =
    (n.outcome === "returned" && r.status === "returned") ||
    (n.outcome === "archived" && r.status === "archived") ||
    (n.outcome === "institution_required" &&
      r.status === "pending_review" &&
      (!q || q.institution_required !== false));
  if (stillCurrent) {
    return {
      stale: false,
      badge: "当前状态",
      currentText: `当前：${curStatus}`,
      actionText: n.outcome === "returned" ? "去补正" : "查看材料",
    };
  }
  return {
    stale: true,
    badge: "旧通知",
    currentText: `状态已变更 · 当前：${curStatus}`,
    actionText: "查看最新",
  };
}
function isEditingDetail() {
  if (draftDirty) return true;
  const detail = $("detail");
  const active = document.activeElement;
  return Boolean(
    detail &&
    active &&
    detail.contains(active) &&
    ["INPUT", "TEXTAREA", "SELECT"].includes(active.tagName),
  );
}
function isEditingManager() {
  const manager = $("manager");
  const active = document.activeElement;
  return Boolean(
    manager && !manager.hidden && active && manager.contains(active),
  );
}
function detailFingerprint(r, aiResult, portrait) {
  const jobs = (r.ai_jobs || [])
    .filter((j) => j.version_id === r.current_version_id)
    .map((j) => `${j.id}:${j.status}`)
    .join(",");
  const aiKey = aiResult
    ? `${aiResult.id}:${aiResult.status}:${aiResult.institution_required}:${aiResult.student_action_required}:${aiResult.error || ""}:${aiResult.result?.checks?.length || 0}`
    : "none";
  const portraitKey = portrait
    ? `${portrait.pending_snapshot_count || 0}:${portrait.records?.length || 0}:${JSON.stringify(portrait.counts || {})}`
    : "none";
  return [
    r.id,
    r.status,
    r.lock_version,
    r.current_version_id || "",
    r.versions?.length || 0,
    r.decisions?.length || 0,
    r.corrections?.length || 0,
    r.effective_archive_id || "",
    r.annual_review?.state || "",
    jobs,
    aiKey,
    portraitKey,
  ].join("|");
}
function hasActiveInFlightWork() {
  if (!me) return false;
  if (lastPortraitPending > 0) return true;
  const scope =
    me.role === "student"
      ? records.filter((r) => r.student_id === me.id)
      : records.filter((r) => r.id === selected);
  return scope.some((r) => {
    if (r.status === "approved") return true;
    if (r.status !== "pending_review") return false;
    const currentJob = (r.ai_jobs || [])
      .filter((j) => j.version_id === r.current_version_id)
      .at(-1);
    if (currentJob && ["queued", "running"].includes(currentJob.status))
      return true;
    if (!currentJob && isOrdinarySubmission(r)) return true;
    return false;
  });
}
function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}
function schedulePolling() {
  stopPolling();
  if (!me || document.hidden) return;
  const fast = hasActiveInFlightWork();
  if (!fast && me.role !== "student") return;
  pollTimer = setTimeout(
    () => {
      pollTimer = null;
      void refresh({ silent: true });
    },
    fast ? 3000 : 15000,
  );
}
document.addEventListener("visibilitychange", () => {
  if (!me) return;
  if (document.hidden) stopPolling();
  else void refresh({ silent: true });
});
window.addEventListener("online", () => {
  if (me) void refresh({ silent: true });
});
async function fetchNotifications({ signal } = {}) {
  if (me?.role !== "student") return [];
  try {
    const list = await api("/review-notifications", { signal });
    return Array.isArray(list) ? list : [];
  } catch (e) {
    if (e?.name === "AbortError") throw e;
    if (e?.status === 404) return [];
    return notifications;
  }
}
async function markNotificationRead(item) {
  if (!item || item.read) return;
  const res = await api(
    "/review-notifications/" + encodeURIComponent(item.id) + "/read",
    {
      method: "POST",
      body: JSON.stringify({}),
    },
  );
  if (res?.read) {
    notifications = notifications.map((n) =>
      n.id === item.id ? { ...n, read: true } : n,
    );
    renderNotifications();
  }
}
function ensureStudentContainers() {
  let attention = $("studentAttention");
  if (!attention && $("stats")) {
    attention = el("div");
    attention.id = "studentAttention";
    $("stats").insertAdjacentElement("afterend", attention);
  }
  let panel = $("reviewNotificationsPanel");
  const header = document.querySelector("header");
  if (!panel && header) {
    panel = el("section", null, "notif-panel");
    panel.id = "reviewNotificationsPanel";
    panel.hidden = true;
    panel.setAttribute("role", "region");
    panel.setAttribute("aria-label", "审核消息通知");
    header.insertAdjacentElement("afterend", panel);
  }
  return { attention, panel };
}
function renderNotifications() {
  const { panel } = ensureStudentContainers();
  const toggle = $("notifToggle");
  const unread = notifications.filter((n) => !n.read).length;
  if (toggle) {
    toggle.setAttribute("aria-expanded", String(notifOpen));
    toggle.replaceChildren(document.createTextNode("消息通知"));
    if (unread > 0) {
      toggle.append(el("span", String(unread), "notif-badge"));
    }
  }
  if (!panel) return;
  if (me?.role !== "student" || !notifOpen) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const head = el("div", null, "notif-head");
  head.append(
    el("strong", unread ? `审核消息通知（${unread} 条未读）` : "审核消息通知"),
  );
  const headActions = el("div", null, "notif-head-actions");
  const close = el("button", "收起", "secondary notif-small-btn");
  close.type = "button";
  close.onclick = () => {
    notifOpen = false;
    renderNotifications();
  };
  headActions.append(close);
  head.append(headActions);
  const list = el("div", null, "notif-list");
  if (!notifications.length) {
    list.append(el("p", "暂无审核消息。审核完成后会在这里通知你。", "muted"));
  }
  for (const n of notifications) {
    const state = notificationState(n);
    const matched = records.find((item) => item.id === n.submission_id);
    const card = el(
      "button",
      null,
      "notif-item" +
        (n.read ? " is-read" : " is-unread") +
        (state.stale ? " is-stale" : ""),
    );
    card.type = "button";
    const top = el("div", null, "notif-item-top");
    const titleWrap = el("span", null, "notif-title");
    if (!n.read) titleWrap.append(el("span", "", "notif-dot"));
    titleWrap.append(
      document.createTextNode(
        (n.title || recordTitle(matched)) +
          (n.version_number ? ` · ${submissionLabel(n.version_number)}` : ""),
      ),
    );
    const stateTag = el(
      "span",
      state.badge,
      "notif-state-tag" + (state.stale ? " stale" : ""),
    );
    top.append(titleWrap, stateTag);
    const outcomeText = displayLabel(
      notificationOutcomeLabels,
      n.outcome,
      "审核状态更新",
    );
    const desc = el(
      "p",
      `${outcomeText} · ${new Date(n.created_at).toLocaleString("zh-CN")}`,
      "notif-meta",
    );
    const foot = el("div", null, "notif-item-foot");
    foot.append(
      el("span", state.currentText, "notif-current"),
      el("span", state.actionText + " →", "notif-action"),
    );
    card.append(top, desc, foot);
    card.onclick = () =>
      guard(async () => {
        await markNotificationRead(n);
        notifOpen = false;
        renderNotifications();
        draftDirty = false;
        await openRecord(n.submission_id, { force: true });
        $("detail")?.scrollIntoView({ block: "start" });
      });
    list.append(card);
  }
  panel.replaceChildren(head, list);
}
function renderStudentAttention() {
  const { attention } = ensureStudentContainers();
  if (!attention) return;
  if (me?.role !== "student") {
    attention.replaceChildren();
    return;
  }
  const pending = studentPendingCorrections();
  const advice = studentArchivedAdvice();
  if (!pending.length && !advice.length) {
    attention.replaceChildren();
    return;
  }
  const wrap = el("div", null, "student-attention");
  if (pending.length) {
    const sec = el("section", null, "card attention-card attention-returned");
    sec.dataset.section = "pending-corrections";
    sec.append(
      el("h2", `待补正（${pending.length}）`),
      el(
        "p",
        "请按审核意见修改材料。重新提交成功后，待补正提醒会自动消失。",
        "muted",
      ),
    );
    const items = el("div", null, "attention-list");
    for (const r of pending) {
      const row = el("div", null, "attention-item");
      const info = el("div");
      const vNum = currentVersionNumber(r);
      info.append(
        el("strong", recordTitle(r)),
        el(
          "small",
          `${displayLabel(KIND_SHORT_TITLES, r.kind, "培养材料")}${vNum ? " · " + submissionLabel(vNum) : ""} · 待补正`,
        ),
      );
      const latestDecision = (r.decisions || []).at(-1);
      if (latestDecision?.opinion) {
        info.append(
          el(
            "p",
            "补正意见：" + reviewOpinion(latestDecision),
            "attention-note",
          ),
        );
      }
      const btn = el("button", "去补正");
      btn.type = "button";
      btn.onclick = () =>
        guard(async () => {
          draftDirty = false;
          await openRecord(r.id, { force: true });
          $("detail")?.scrollIntoView({ block: "start" });
        });
      row.append(info, btn);
      items.append(row);
    }
    sec.append(items);
    wrap.append(sec);
  }
  if (advice.length) {
    const sec = el("section", null, "card attention-card attention-archived");
    sec.dataset.section = "archived-advice";
    sec.append(
      el("h2", `已归档 · 建议补充（${advice.length}）`),
      el("p", "原归档认定继续有效。你可以按建议补充证明。", "muted"),
    );
    const items = el("div", null, "attention-list");
    for (const r of advice) {
      const row = el("div", null, "attention-item");
      const info = el("div");
      const vNum = currentVersionNumber(r);
      info.append(
        el("strong", recordTitle(r)),
        el(
          "small",
          `${displayLabel(KIND_SHORT_TITLES, r.kind, "培养材料")}${vNum ? " · " + submissionLabel(vNum) : ""} · 已归档（原认定有效）`,
        ),
      );
      const btn = el("button", "查看建议", "secondary");
      btn.type = "button";
      btn.onclick = () =>
        guard(async () => {
          draftDirty = false;
          await openRecord(r.id, { force: true });
          $("detail")?.scrollIntoView({ block: "start" });
        });
      row.append(info, btn);
      items.append(row);
    }
    sec.append(items);
    wrap.append(sec);
  }
  attention.replaceChildren(wrap);
}
async function loadSubmissions(signal) {
  const rows = await api("/submissions", { signal });
  if (me?.role !== "student") return rows;
  for (let offset = 100; offset === rows.length; offset += 100) {
    const next = await api(`/submissions?offset=${offset}&limit=100`, {
      signal,
    });
    rows.push(...next);
  }
  return rows;
}
async function refresh({ silent = false } = {}) {
  if (!me) return;
  if (silent && manualRefreshInFlight) {
    schedulePolling();
    return;
  }
  const seq = ++refreshSeq;
  if (!silent) {
    manualRefreshInFlight = true;
    refreshAbort?.abort();
  }
  const controller = new AbortController();
  if (!silent) refreshAbort = controller;
  const signal = controller.signal;
  try {
    const [nextPeople, nextRecords, nextTasks, nextOps, nextQueue, nextNotifs] =
      await Promise.all([
        api("/people", { signal }),
        loadSubmissions(signal),
        api("/me/tasks", { signal }),
        me.role === "operator"
          ? api("/annual-review/operations", { signal })
          : [],
        me.role === "student"
          ? api("/review-queue", { signal }).catch((e) => {
              if (e?.name === "AbortError") throw e;
              return reviewQueue;
            })
          : [],
        me.role === "student" ? fetchNotifications({ signal }) : [],
      ]);
    if (seq !== refreshSeq || !me) return;
    people = nextPeople;
    records = nextRecords;
    tasks = nextTasks;
    annualOperations = nextOps;
    reviewQueue = nextQueue;
    const readIds = new Set(
      notifications.filter((n) => n.read).map((n) => n.id),
    );
    notifications = nextNotifs.map((n) =>
      readIds.has(n.id) ? { ...n, read: true } : n,
    );
    render({ silent });
    if (selected) {
      if (silent && isEditingDetail()) {
        /* Keep user's in-progress edits untouched during background refresh. */
      } else {
        await openRecord(selected, { silent });
      }
    }
  } catch (e) {
    if (e?.name === "AbortError" || silent) return;
    throw e;
  } finally {
    if (!silent && refreshAbort === controller) {
      manualRefreshInFlight = false;
    }
    schedulePolling();
  }
}
function render({ silent = false } = {}) {
  const identityNodes = [
    el(
      "span",
      me.name +
        " · " +
        displayLabel(
          {
            student: "学生",
            teacher: "导师",
            manager: "管理教师",
            operator: "技术管理员",
          },
          me.role,
          "用户",
        ),
    ),
  ];
  if (me.role === "student") {
    const notifBtn = el("button", "消息通知", "secondary notif-toggle");
    notifBtn.id = "notifToggle";
    notifBtn.type = "button";
    notifBtn.onclick = () => {
      notifOpen = !notifOpen;
      renderNotifications();
    };
    identityNodes.push(notifBtn);
  }
  const logout = el("button", "退出", "secondary");
  logout.onclick = () =>
    guard(async () => {
      stopPolling();
      await api("/auth/logout", { method: "POST" });
      me = null;
      csrf = "";
      notifOpen = false;
      publishSession();
      location.reload();
    });
  identityNodes.push(logout);
  $("identity").replaceChildren(...identityNodes);
  renderNotifications();
  $("welcome").textContent =
    me.role === "student" ? "我的材料与进度" : "审核与培养工作台";
  $("newPaper").hidden = me.role !== "student";
  $("manager").hidden = me.role !== "manager";
  $("annualOperations").replaceChildren(
    ...(me.role === "operator"
      ? [
          renderAnnualOperations(annualOperations, {
            api,
            reload: refresh,
            run: guard,
            buttonClass: "secondary",
          }),
        ]
      : []),
  );
  const statItems = [
    ["材料记录", records.length],
    [
      "待复核",
      records.filter((r) =>
        r.annual_review
          ? r.annual_review.can_decide
          : r.status === "pending_review",
      ).length,
    ],
    ["已归档", records.filter((r) => r.status === "archived").length],
  ];
  if (me.role === "student") {
    statItems.splice(1, 0, ["待补正", studentPendingCorrections().length]);
  }
  $("stats").replaceChildren(
    ...statItems.map(([title, value]) => {
      const n = el("div", null, "stat");
      n.append(el("span", title), el("strong", String(value)));
      return n;
    }),
  );
  renderStudentAttention();
  $("records").replaceChildren(
    ...records.map((r) => {
      const title = recordTitle(r);
      const q = me.role === "student" ? queueItemFor(r.id) : null;
      const statusText =
        me.role === "student"
          ? studentStatusText(r, q)
          : recordStatusLabel(r, states);
      const vNum = currentVersionNumber(r);
      const n = el(
        "button",
        title,
        "record" + (selected === r.id ? " active" : ""),
      );
      n.dataset.recordId = r.id;
      n.append(
        el(
          "small",
          statusText +
            (vNum ? " · " + submissionLabel(vNum) : "") +
            " · " +
            person(r.student_id),
        ),
      );
      n.onclick = () =>
        guard(async () => {
          draftDirty = false;
          await openRecord(r.id, { force: true });
        });
      return n;
    }),
  );
  if (!records.length) $("records").append(el("p", "暂无材料", "muted"));
  $("tasks").replaceChildren(
    ...tasks.map((t) => {
      const n = el("div");
      n.append(
        el("h3", t.title),
        el("p", t.period + " · " + new Date(t.deadline).toLocaleString()),
      );
      if (me.role === "student") {
        const published = t.publication_status === "published";
        const b = el(
          "button",
          published ? "查看结果" : "填写报告",
          "secondary",
        );
        b.onclick = () =>
          guard(async () => {
            const existing = records.find((r) => r.task_id === t.id);
            if (existing && !published)
              return openRecord(existing.id, { force: true });
            if (isAssessment(t.requirements?.kind)) {
              location.assign("/prototype/#" + t.requirements.kind);
              return;
            }
            const r = await api("/submissions", {
              method: "POST",
              body: JSON.stringify({ kind: "annual", task_id: t.id }),
            });
            selected = r.id;
            draftDirty = false;
            await refresh();
          });
        n.append(b);
      }
      return n;
    }),
  );
  if (!tasks.length) $("tasks").append(el("p", "暂无年度任务", "muted"));
  if (!(silent && isEditingManager())) {
    const prevReviewer = $("reviewerSelect").value;
    const prevStudents = new Set(
      Array.from(
        $("studentOptions").querySelectorAll("input[name=student_ids]:checked"),
      ).map((input) => input.value),
    );
    $("reviewerSelect").replaceChildren(
      ...people
        .filter((p) => p.role === "teacher")
        .map((p) => {
          const o = el("option", p.name);
          o.value = p.id;
          return o;
        }),
    );
    if (prevReviewer) $("reviewerSelect").value = prevReviewer;
    $("studentOptions").replaceChildren(
      ...people
        .filter((p) => p.role === "student")
        .map((p) => {
          const l = el("label");
          const c = el("input");
          c.type = "checkbox";
          c.name = "student_ids";
          c.value = p.id;
          c.checked = prevStudents.has(p.id);
          l.append(c, document.createTextNode(p.name));
          return l;
        }),
    );
  }
}
function parseReferenceOptions(payload, fallbackIds) {
  const rawEligible = Array.isArray(payload?.eligible) ? payload.eligible : [];
  const eligible = [];
  const seen = new Set();
  for (const row of rawEligible) {
    if (!row || typeof row.submission_id !== "string" || !row.submission_id)
      continue;
    if (seen.has(row.submission_id)) continue;
    seen.add(row.submission_id);
    eligible.push({
      submission_id: row.submission_id,
      kind: typeof row.kind === "string" ? row.kind : "",
      title: typeof row.title === "string" ? row.title.trim() : "",
      version_id: typeof row.version_id === "string" ? row.version_id : "",
      version_number:
        typeof row.version_number === "number" &&
        Number.isFinite(row.version_number)
          ? row.version_number
          : null,
      date: typeof row.date === "string" ? row.date : "",
    });
  }
  const rawSelected = [
    ...(Array.isArray(payload?.selected_ids) ? payload.selected_ids : []),
    ...fallbackIds,
  ];
  const selectedIds = new Set(
    rawSelected.filter((sid) => typeof sid === "string" && sid.length > 0),
  );
  for (const submissionId of fallbackIds) {
    if (
      typeof submissionId === "string" &&
      submissionId &&
      !eligible.some((row) => row.submission_id === submissionId)
    ) {
      eligible.push({
        submission_id: submissionId,
        kind: "",
        title: "历史引用（当前不在自动匹配列表）",
        version_id: "",
        version_number: null,
        date: "",
        legacy: true,
      });
    }
  }
  const correctionsCount = Array.isArray(payload?.corrections)
    ? payload.corrections.length
    : 0;
  return {
    start: typeof payload?.start === "string" ? payload.start : "",
    end: typeof payload?.end === "string" ? payload.end : "",
    eligible,
    selectedIds,
    correctionsCount,
  };
}
async function openRecord(
  id,
  { silent = false, force = false, versionId = "" } = {},
) {
  if (silent && selected === id && isEditingDetail()) return;
  const seq = ++openSeq;
  openAbort?.abort();
  const controller = new AbortController();
  openAbort = controller;
  const signal = controller.signal;
  const isStale = () => seq !== openSeq || selected !== id || !me;
  selected = id;
  for (const item of $("records")?.querySelectorAll(".record") || []) {
    item.classList.toggle("active", item.dataset.recordId === id);
  }
  let r;
  try {
    r = await api("/submissions/" + id, { signal });
  } catch (e) {
    if (e?.name === "AbortError" || silent) return;
    throw e;
  }
  if (isStale()) return;
  if (versionId && versionId !== r.current_version_id) {
    location.assign(
      `/prototype/?record=${encodeURIComponent(id)}&version=${encodeURIComponent(versionId)}#archives`,
    );
    return;
  }
  const editable =
    me.id === r.student_id &&
    !r.annual_review &&
    ["draft", "returned"].includes(r.status);
  const campusPage = isAssessment(r.kind)
    ? r.kind
    : editable && displayLabel(CAMPUS_ACHIEVEMENT_PAGES, r.kind, null);
  if (campusPage && !silent) {
    location.assign(
      `/prototype/?record=${encodeURIComponent(r.id)}#${campusPage}`,
    );
    return;
  }
  const ordinaryStudent = isOrdinaryStudentRecord(r);
  const vNum = currentVersionNumber(r);
  const q = me.role === "student" ? queueItemFor(r.id) : null;
  const statusLabel =
    me.role === "student"
      ? studentStatusText(r, q)
      : recordStatusLabel(r, states);

  // During silent auto-refresh, pre-check whether anything changed before tearing down DOM.
  if (silent && !force) {
    const currentJob = (r.ai_jobs || [])
      .filter((j) => j.version_id === r.current_version_id)
      .at(-1);
    const [peekAi, peekPortrait] = await Promise.all([
      currentJob && !r.annual_review
        ? api("/ai-jobs/" + currentJob.id, { signal }).catch(() => null)
        : null,
      r.effective_archive_id
        ? api("/students/" + r.student_id + "/portrait", { signal }).catch(
            () => null,
          )
        : null,
    ]);
    if (isStale() || isEditingDetail()) return;
    lastPortraitPending = peekPortrait?.pending_snapshot_count || 0;
    const nextKey = detailFingerprint(r, peekAi, peekPortrait);
    if (nextKey === renderedDetailKey) return;
  }

  const fragment = document.createDocumentFragment();
  const reviewMount = ordinaryStudent ? el("div") : null;
  let loadReferenceOptions = null;
  fragment.append(
    el("span", statusLabel, "pill"),
    el(
      "h2",
      displayLabel(KIND_SHORT_TITLES, r.kind, "培养材料") +
        " · " +
        person(r.student_id),
    ),
    el(
      "p",
      (vNum ? submissionLabel(vNum) : "尚未提交") +
        " · 复核教师 " +
        person(r.reviewer_id),
    ),
  );
  if (reviewMount) fragment.append(reviewMount);
  if (r.annual_review) {
    fragment.append(
      renderAnnualReview(r, {
        student: me.id === r.student_id,
        primaryClass: "",
        api,
        run: guard,
        reload: refresh,
        edit: () =>
          location.assign(
            `/prototype/?record=${encodeURIComponent(r.id)}&edit=1#tasks`,
          ),
        buttonClass: "secondary",
      }),
    );
  }
  if (editable && campusPage) {
    const actions = el("div", null, "actions");
    const openCampus = el("button", "前往校园端表单补正");
    openCampus.type = "button";
    openCampus.onclick = () =>
      location.assign(
        `/prototype/?record=${encodeURIComponent(r.id)}#${campusPage}`,
      );
    actions.append(openCampus);
    fragment.append(actions);
  } else if (editable) {
    const form = el("form");
    form.id = "draftForm";
    form.addEventListener("input", () => {
      draftDirty = true;
    });
    form.addEventListener("change", () => {
      draftDirty = true;
    });
    const data = r.draft || {};
    let savedValues = data.form || {};
    let savedReferenceIds = Array.isArray(data.reference_ids)
      ? [...data.reference_ids]
      : [];
    const isAnnual = r.kind === "annual";
    const isPatent = r.kind === "patent";
    if (isPatent) {
      form.innerHTML = renderPatentFields();
      bindPatentForm(form, savedValues);
    }
    let referenceLoaded = false;
    let referenceLoading = isAnnual;
    let referenceLoadSeq = 0;
    const referenceUncheckedIds = new Set();
    let refList = null;
    const fields =
      r.kind === "paper"
        ? [
            ["title", "论文标题"],
            [
              "publication_status",
              "论文状态",
              ["submitted", "accepted", "published"],
            ],
            ["submission_date", "投稿日期（已投稿时必填，例如 2026-05-18）"],
            ["acceptance_date", "录用日期（已录用时必填，例如 2026-05-18）"],
            ["publication_date", "具体发表日（选填，例如 2026-05-18）"],
            ["contribution", "本人贡献"],
          ]
        : r.kind === "competition"
          ? [
              ["competition_name", "竞赛名称"],
              ["organizer", "主办方"],
              ["award_level", "奖项"],
              ["award_date", "获奖日期（例如 2026-05-18）"],
              ["team_members", "团队成员（每行或逗号分隔）"],
              ["my_role", "本人角色"],
              ["publicity_url", "公示链接（与附件至少填一项）"],
              ["description", "补充说明（选填）"],
            ]
          : r.kind === "exchange"
            ? [
                ["activity_name", "会议或实践项目名称"],
                ["activity_date", "活动日期（例如 2026-05-18）"],
                ["end_date", "结束日期（选填，例如 2026-05-18）"],
                [
                  "participation_mode",
                  "参与方式",
                  ["attend", "talk", "poster", "practice_task"],
                ],
                ["location_or_organizer", "主办单位 / 地点（选填）"],
                [
                  "presentation_title",
                  "报告或海报题目（作报告或展示海报时必填）",
                ],
                ["practice_task_description", "具体任务（承担实践任务时必填）"],
                ["reference_url", "活动链接（选填）"],
                ["participation_summary", "参与说明（选填）"],
              ]
            : isPatent
              ? []
              : [["summary", "本学年进展与总结"]];
    const textareaFields = new Set([
      "contribution",
      "summary",
      "team_members",
      "description",
      "practice_task_description",
      "participation_summary",
    ]);
    for (const [name, label, choices] of fields) {
      const l = el("label", label);
      const input = el(
        choices ? "select" : textareaFields.has(name) ? "textarea" : "input",
      );
      input.name = name;
      const rawValue =
        name === "competition_name" || name === "activity_name"
          ? savedValues[name] || savedValues.title
          : savedValues[name];
      if (choices) {
        input.append(new Option("请选择", ""));
        if (rawValue && !choices.includes(rawValue))
          input.append(new Option("原选项待确认，请重新选择", rawValue));
        for (const code of choices)
          input.append(new Option(enumLabels[code], code));
      }
      input.value =
        name === "team_members" ? memberNames(rawValue) : rawValue || "";
      l.append(input);
      form.append(l);
    }
    const attached = [...(data.file_ids || [])];
    const fileRoles = { ...data.file_roles };
    const fileNames = new Map(
      (r.files || []).map((file) => [file.id, file.name]),
    );
    const fileList = el("div");
    const showFiles = () =>
      fileList.replaceChildren(
        ...attached.map((fid, index) => {
          const a = el(
            "a",
            "已关联附件 · " + (fileNames.get(fid) || `附件 ${index + 1}`),
          );
          a.href = "/api/v1/files/" + fid + "/download";
          a.target = "_blank";
          const p = el("p");
          p.append(a);
          if (isPatent) {
            const role = el("select");
            role.setAttribute(
              "aria-label",
              (fileNames.get(fid) || "附件") + " 的材料类型",
            );
            for (const [code, label] of Object.entries(PATENT_FILE_ROLES))
              role.append(new Option(label, code));
            fileRoles[fid] ||= "other_proof";
            role.value = fileRoles[fid];
            role.onchange = () => {
              fileRoles[fid] = role.value;
            };
            const remove = el("button", "移除关联", "secondary");
            remove.type = "button";
            remove.onclick = () => {
              attached.splice(index, 1);
              delete fileRoles[fid];
              draftDirty = true;
              showFiles();
            };
            p.append(role, remove);
          }
          return p;
        }),
      );
    showFiles();
    form.append(fileList);
    const l = el(
      "label",
      isPatent
        ? "专利证明材料（至少一份，支持 PDF、DOCX、JPG、PNG）"
        : "上传 PDF、DOCX、JPG、PNG 证明材料",
    );
    const upload = el("input");
    upload.type = "file";
    upload.accept = ".pdf,.docx,.jpg,.jpeg,.png";
    upload.onchange = () =>
      guard(async () => {
        if (!upload.files.length) return;
        upload.disabled = saveButton.disabled = submit.disabled = true;
        try {
          draftDirty = true;
          const body = new FormData();
          body.append("file", upload.files[0]);
          const f = await api("/submissions/" + id + "/files", {
            method: "POST",
            body,
          });
          attached.push(f.id);
          fileNames.set(f.id, f.name || body.get("file").name);
          showFiles();
          message("上传完成，请保存草稿");
        } finally {
          upload.disabled = saveButton.disabled = submit.disabled = false;
        }
      });
    l.append(upload);
    form.append(l);
    if (isAnnual) {
      const refSection = el("div", null, "version");
      refSection.dataset.section = "annual-references";
      const refHead = el("div", null, "actions");
      refHead.append(el("h3", "自动引用的已归档成果（可取消勾选）"));
      const refRefreshBtn = el("button", "正在加载…", "secondary");
      refRefreshBtn.type = "button";
      refRefreshBtn.disabled = true;
      refRefreshBtn.dataset.refRefresh = "1";
      refHead.append(refRefreshBtn);
      const refHint = el("p", "正在加载可引用成果…", "muted");
      refList = el("div");
      refList.addEventListener("change", (event) => {
        const input = event.target?.closest?.('input[name="reference_ids"]');
        if (!input || !refList.contains(input)) return;
        if (input.checked) referenceUncheckedIds.delete(input.value);
        else referenceUncheckedIds.add(input.value);
      });
      refSection.append(refHead, refHint, refList);
      form.append(refSection);
      loadReferenceOptions = async ({ isRefresh = false } = {}) => {
        const loadSeq = ++referenceLoadSeq;
        referenceLoading = true;
        refRefreshBtn.disabled = true;
        refRefreshBtn.textContent = isRefresh ? "正在刷新…" : "正在加载…";
        if (!referenceLoaded) {
          refHint.textContent = "正在加载可引用成果…";
        }
        try {
          const payload = await api(
            "/submissions/" + encodeURIComponent(id) + "/reference-options",
            { signal },
          );
          if (isStale() || loadSeq !== referenceLoadSeq) return;
          const parsed = parseReferenceOptions(payload, savedReferenceIds);
          let effectiveSelected;
          if (!referenceLoaded) {
            effectiveSelected = parsed.selectedIds;
          } else {
            const currentChecked = new Set(
              Array.from(
                refList.querySelectorAll('input[name="reference_ids"]:checked'),
                (input) => input.value,
              ),
            );
            effectiveSelected = new Set();
            for (const item of parsed.eligible) {
              if (referenceUncheckedIds.has(item.submission_id)) continue;
              if (
                currentChecked.has(item.submission_id) ||
                parsed.selectedIds.has(item.submission_id)
              ) {
                effectiveSelected.add(item.submission_id);
              }
            }
          }
          const rangeText =
            parsed.start && parsed.end
              ? `统计范围：${parsed.start} 至 ${parsed.end}`
              : parsed.start
                ? `统计起始：${parsed.start}`
                : parsed.end
                  ? `统计截止：${parsed.end}`
                  : "";
          const hintParts = [];
          if (rangeText) hintParts.push(rangeText);
          if (parsed.correctionsCount > 0)
            hintParts.push(
              `另有 ${parsed.correctionsCount} 项待补正材料未纳入自动引用`,
            );
          if (!parsed.eligible.length) {
            refHint.textContent = hintParts.length
              ? `当前暂无可引用的已归档成果（${hintParts.join("；")}）`
              : "当前暂无可引用的已归档成果";
            refList.replaceChildren();
          } else {
            refHint.textContent =
              hintParts.join(" · ") ||
              "以下已归档成果已按周期自动匹配，可按需取消勾选";
            refList.replaceChildren(
              ...parsed.eligible.map((item) => {
                const rowLabel = el("label");
                const checkbox = el("input");
                checkbox.type = "checkbox";
                checkbox.name = "reference_ids";
                checkbox.value = item.submission_id;
                checkbox.checked = effectiveSelected.has(item.submission_id);
                const kindLabel = displayLabel(
                  KIND_SHORT_TITLES,
                  item.kind,
                  "",
                );
                const title = item.title || kindLabel || "已归档成果";
                const meta = [
                  item.title ? kindLabel : "",
                  item.version_number != null
                    ? submissionLabel(item.version_number)
                    : "",
                  item.date,
                ].filter(Boolean);
                rowLabel.append(
                  checkbox,
                  document.createTextNode(
                    item.legacy
                      ? title
                      : meta.length
                        ? title + "（" + meta.join(" · ") + "）"
                        : title,
                  ),
                );
                return rowLabel;
              }),
            );
          }
          referenceLoaded = true;
        } catch (e) {
          if (
            e?.name === "AbortError" ||
            isStale() ||
            loadSeq !== referenceLoadSeq
          )
            return;
          if (!referenceLoaded) {
            refHint.textContent = savedReferenceIds.length
              ? `自动引用列表加载失败：可先保存草稿（将保留原有 ${savedReferenceIds.length} 项引用选择），正式提交前请点击“刷新匹配”重试`
              : "自动引用列表加载失败：可先保存草稿（保留原有引用选择），正式提交前请点击“刷新匹配”重试";
            refList.replaceChildren();
          } else {
            refHint.textContent =
              "刷新可引用成果失败，当前仍显示上次加载的结果，可点击“刷新匹配”重试";
          }
        } finally {
          if (!isStale() && loadSeq === referenceLoadSeq) {
            referenceLoading = false;
            refRefreshBtn.disabled = false;
            refRefreshBtn.textContent = "刷新匹配";
          }
        }
      };
      refRefreshBtn.onclick = () => {
        void loadReferenceOptions({ isRefresh: true });
      };
    }
    const resolveReferenceIds = () => {
      if (!isAnnual) return [...savedReferenceIds];
      if (!referenceLoaded || !refList) return undefined;
      const checked = Array.from(
        refList.querySelectorAll('input[name="reference_ids"]:checked'),
        (input) => input.value,
      );
      return Array.from(new Set(checked));
    };
    let lock = r.lock_version;
    const save = async () => {
      const formData = new FormData(form);
      const edits = Object.fromEntries(formData);
      delete edits.reference_ids;
      const values = isPatent
        ? extractPatentForm(formData)
        : { ...savedValues, ...edits };
      delete values.reference_ids;
      if (r.kind === "paper") {
        delete values.external_article;
        delete values.external_article_key;
      } else if (r.kind === "competition") {
        values.title = values.competition_name;
        values.team_members = updateTeamMembers(
          edits.team_members,
          savedValues.team_members,
        );
        delete values.competition_key;
        delete values.team_size;
        delete values.is_team;
        delete values.proof_mode;
      } else if (r.kind === "exchange") {
        values.title = values.activity_name;
        delete values.exchange_key;
        delete values.participation_mode_label;
      }
      const nextReferenceIds = resolveReferenceIds();
      const draftPayload = {
        expected_lock_version: lock,
        form: values,
        file_ids: attached,
        file_roles: fileRoles,
      };
      if (nextReferenceIds !== undefined) {
        draftPayload.reference_ids = nextReferenceIds;
      }
      const x = await api("/submissions/" + id + "/draft", {
        method: "PATCH",
        body: JSON.stringify(draftPayload),
      });
      lock = x.lock_version;
      savedValues = values;
      if (nextReferenceIds !== undefined) {
        savedReferenceIds = [...nextReferenceIds];
      }
      draftDirty = false;
    };
    const actions = el("div", null, "actions");
    const saveButton = el("button", "保存草稿");
    saveButton.type = "button";
    saveButton.onclick = () =>
      guard(async () => {
        await save();
        message("草稿已保存");
      });
    const submit = el("button", "确认并正式提交");
    submit.type = "button";
    submit.onclick = () =>
      guard(async () => {
        if (isPatent) {
          if (!form.reportValidity()) return;
          if (!attached.length) throw Error("请上传至少一份专利证明材料");
        }
        if (isAnnual && (!referenceLoaded || referenceLoading)) {
          message(
            referenceLoading
              ? "可引用成果正在加载，请等待加载完成后再正式提交（可先保存草稿）"
              : "可引用成果加载失败，为避免漏计分请先点击“刷新匹配”重试后再正式提交（可先保存草稿）",
            true,
          );
          return;
        }
        submit.disabled = true;
        try {
          await save();
          const submitted = await api("/submissions/" + id + "/submit", {
            method: "POST",
            body: JSON.stringify({ expected_lock_version: lock }),
          });
          draftDirty = false;
          renderedDetailKey = "";
          const submittedVer =
            submitted.number || (r.versions?.length || 0) + 1;
          message(
            isOrdinarySubmission(r)
              ? `${submissionLabel(submittedVer)}成功，正在自动审核。你可以随时离开此页面。`
              : "提交成功，请查看审核进度",
          );
          await refresh();
        } finally {
          submit.disabled = false;
        }
      });
    actions.append(saveButton, submit);
    form.append(actions);
    fragment.append(form);
  }
  for (const v of [...r.versions].reverse()) {
    const part = el("div", null, "version");
    part.append(
      el(
        "h3",
        submissionLabel(v.number) +
          " · " +
          new Date(v.created_at).toLocaleString("zh-CN"),
      ),
    );
    const fields = el("dl");
    for (const [field, value] of Object.entries(v.snapshot.form)) {
      const entry = materialField(field, value, r.kind);
      if (entry) fields.append(el("dt", entry[0]), el("dd", entry[1]));
    }
    part.append(fields);
    for (const fid of v.snapshot.file_ids) {
      if (!/^[A-Za-z0-9-]+$/.test(fid)) continue;
      const name = r.files?.find((file) => file.id === fid)?.name;
      const role =
        r.kind === "patent" &&
        displayLabel(PATENT_FILE_ROLES, v.snapshot.file_roles?.[fid], "");
      const a = el("a", ["下载原件", role, name].filter(Boolean).join(" · "));
      a.href = "/api/v1/files/" + fid + "/download";
      a.target = "_blank";
      const p = el("p");
      p.append(a);
      part.append(p);
    }
    const d = r.decisions.find((x) => x.version_id === v.id);
    if (d)
      part.append(
        el(
          "p",
          displayLabel(
            { approved: "通过", returned: "退回补正" },
            d.outcome,
            "审核意见",
          ) +
            "：" +
            reviewOpinion(d),
        ),
      );
    fragment.append(part);
  }
  if (
    !r.annual_review &&
    me.role === "teacher" &&
    r.reviewer_id === me.id &&
    r.status === "pending_review"
  ) {
    const opinion = el("textarea");
    opinion.placeholder = "填写审核依据或可执行的补正意见";
    const opinionLabel = el("label", "审核意见");
    opinionLabel.append(opinion);
    fragment.append(opinionLabel);
    const actions = el("div", null, "actions");
    for (const [outcome, label] of [
      ["returned", "退回补正"],
      ["approved", "审核通过"],
    ]) {
      const b = el("button", label, outcome === "returned" ? "secondary" : "");
      b.onclick = () =>
        guard(async () => {
          if (!opinion.value.trim()) throw Error("请填写审核意见");
          await api("/submissions/" + id + "/decision", {
            method: "POST",
            body: JSON.stringify({
              expected_lock_version: r.lock_version,
              version_id: r.current_version_id,
              outcome,
              opinion: opinion.value,
            }),
          });
          message("审核决定已保存");
          await refresh();
        });
      actions.append(b);
    }
    fragment.append(actions);
  }
  const box = $("detail");
  box.replaceChildren(fragment);
  draftDirty = false;
  const [enhanced] = await Promise.all([
    enhanceRecord({
      record: r,
      box,
      reviewMount,
      me,
      people,
      api,
      refresh,
      message,
      guard,
      signal,
      isStale,
      ordinaryStudent,
    }),
    loadReferenceOptions ? loadReferenceOptions() : null,
  ]);
  if (isStale() || !enhanced) return;
  lastPortraitPending = enhanced.portrait?.pending_snapshot_count || 0;
  renderedDetailKey = detailFingerprint(
    r,
    enhanced.aiResult,
    enhanced.portrait,
  );
  if (!r.annual_review && r.status === "approved" && !ordinaryStudent)
    box.append(
      el("p", "审核已通过，正在等待归档。请稍后刷新页面查看进度。", "muted"),
    );
  schedulePolling();
}
window.addEventListener("innograd:open-submission", (event) => {
  const submissionId = event.detail?.submissionId;
  const versionId = event.detail?.versionId || "";
  if (!/^[A-Za-z0-9-]+$/.test(submissionId || "")) return;
  guard(async () => {
    draftDirty = false;
    await openRecord(submissionId, {
      force: true,
      versionId: /^[A-Za-z0-9-]+$/.test(versionId) ? versionId : "",
    });
    $("detail").scrollIntoView({ block: "start" });
  });
});
window.addEventListener("innograd:open-portrait", (event) => {
  const studentId = event.detail?.studentId;
  if (typeof studentId !== "string" || !/^[A-Za-z0-9-]+$/.test(studentId))
    return;
  window.location.assign(`/prototype/?student=${studentId}#portraits`);
});

$("loginForm").onsubmit = (e) => {
  e.preventDefault();
  guard(async () => {
    const data = await api("/auth/login", {
      method: "POST",
      body: JSON.stringify(Object.fromEntries(new FormData(e.target))),
    });
    csrf = data.csrf_token;
    me = data.user;
    publishSession();
    e.target.reset();
    $("login").hidden = true;
    $("workspace").hidden = false;
    await refresh();
  });
};
$("refresh").onclick = () => guard(() => refresh());
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && notifOpen) {
    notifOpen = false;
    renderNotifications();
  }
});
document.addEventListener("click", (e) => {
  if (!notifOpen) return;
  const panel = $("reviewNotificationsPanel");
  const toggle = $("notifToggle");
  if (
    panel &&
    !panel.contains(e.target) &&
    (!toggle || !toggle.contains(e.target))
  ) {
    notifOpen = false;
    renderNotifications();
  }
});
const createStandalone = (kind) =>
  guard(async () => {
    const teacher = people.find((p) => p.role === "teacher");
    if (!teacher) throw Error("尚无有效指导教师");
    const r = await api("/submissions", {
      method: "POST",
      body: JSON.stringify({ kind, reviewer_id: teacher.id }),
    });
    selected = r.id;
    draftDirty = false;
    renderedDetailKey = "";
    await refresh();
  });
$("createPaper").onclick = () => createStandalone("paper");
$("createPatent").onclick = () => createStandalone("patent");
if ($("createCompetition"))
  $("createCompetition").onclick = () => createStandalone("competition");
if ($("createExchange"))
  $("createExchange").onclick = () => createStandalone("exchange");
$("taskForm").onsubmit = (e) => {
  e.preventDefault();
  guard(async () => {
    const data = new FormData(e.target);
    const body = {
      title: data.get("title"),
      period: data.get("period"),
      deadline: new Date(data.get("deadline")).toISOString(),
      reviewer_id: data.get("reviewer_id"),
      student_ids: data.getAll("student_ids"),
    };
    await api("/cultivation-tasks", {
      method: "POST",
      body: JSON.stringify(body),
    });
    message("任务已发布");
    await refresh();
  });
};
try {
  me = await api("/me");
  csrf = me.csrf_token;
  publishSession({ initial: true });
  $("login").hidden = true;
  $("workspace").hidden = false;
  await refresh();
} catch {
  /* Unauthenticated visitors see login. */
}
