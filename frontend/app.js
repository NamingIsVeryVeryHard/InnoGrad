import {
  CAMPUS_ACHIEVEMENT_PAGES,
  KIND_SHORT_TITLES,
} from "./prototype/achievements-labels.js";
import { memberNames, updateTeamMembers } from "./prototype/achievements-ui.js";
import { isAssessment } from "./prototype/assessment-ui.js";
import { enhanceRecord } from "./workflow.js";
import {
  recordStatusLabel,
  renderAnnualOperations,
  renderAnnualReview,
} from "./annual-review.js";
import { fieldLabels, formatValue } from "./teacher-chat/field-labels.js";
let me = null,
  csrf = "",
  people = [],
  records = [],
  tasks = [],
  annualOperations = [],
  selected = null;
const $ = (id) => document.getElementById(id);
const states = {
  draft: "草稿",
  pending_review: "待教师复核",
  returned: "待补正",
  approved: "已通过 · 等待归档",
  archived: "已归档",
};
const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
function message(text, error = false) {
  $("message").textContent = text;
  $("message").className = error ? "error" : "";
  $("message").style.display = "block";
  setTimeout(() => ($("message").style.display = "none"), 6000);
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
      me = null;
      csrf = "";
      publishSession();
      location.reload();
    }
    const error = new Error(
      typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail),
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
    message(e.message, true);
  }
}
function person(id) {
  return people.find((p) => p.id === id)?.name || id;
}
async function refresh() {
  [people, records, tasks, annualOperations] = await Promise.all([
    api("/people"),
    api("/submissions"),
    api("/me/tasks"),
    me.role === "operator" ? api("/annual-review/operations") : [],
  ]);
  render();
  if (selected) await openRecord(selected);
}
function render() {
  $("identity").replaceChildren(
    el(
      "span",
      me.name +
        " · " +
        {
          student: "学生",
          teacher: "导师",
          manager: "管理教师",
          operator: "技术管理员",
        }[me.role],
    ),
  );
  const logout = el("button", "退出", "secondary");
  logout.onclick = () =>
    guard(async () => {
      await api("/auth/logout", { method: "POST" });
      me = null;
      csrf = "";
      publishSession();
      location.reload();
    });
  $("identity").append(logout);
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
  $("stats").replaceChildren(
    ...[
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
    ].map(([title, value]) => {
      const n = el("div", null, "stat");
      n.append(el("span", title), el("strong", String(value)));
      return n;
    }),
  );
  $("records").replaceChildren(
    ...records.map((r) => {
      const form = r.draft?.form || r.versions.at(-1)?.snapshot.form || {};
      const fallback = KIND_SHORT_TITLES[r.kind] || "培养材料";
      const title =
        form.software_name ||
        form.project_name ||
        form.title ||
        form.competition_name ||
        form.activity_name ||
        fallback;
      const n = el(
        "button",
        title,
        "record" + (selected === r.id ? " active" : ""),
      );
      n.append(
        el(
          "small",
          recordStatusLabel(r, states) + " · " + person(r.student_id),
        ),
      );
      n.onclick = () => guard(() => openRecord(r.id));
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
        const b = el("button", "填写报告", "secondary");
        b.onclick = () =>
          guard(async () => {
            const existing = records.find((r) => r.task_id === t.id);
            if (existing) return openRecord(existing.id);
            if (isAssessment(t.requirements?.kind)) {
              location.assign("/prototype/#" + t.requirements.kind);
              return;
            }
            const r = await api("/submissions", {
              method: "POST",
              body: JSON.stringify({ kind: "annual", task_id: t.id }),
            });
            selected = r.id;
            await refresh();
          });
        n.append(b);
      }
      return n;
    }),
  );
  if (!tasks.length) $("tasks").append(el("p", "暂无年度任务", "muted"));
  $("reviewerSelect").replaceChildren(
    ...people
      .filter((p) => p.role === "teacher")
      .map((p) => {
        const o = el("option", p.name);
        o.value = p.id;
        return o;
      }),
  );
  $("studentOptions").replaceChildren(
    ...people
      .filter((p) => p.role === "student")
      .map((p) => {
        const l = el("label");
        const c = el("input");
        c.type = "checkbox";
        c.name = "student_ids";
        c.value = p.id;
        l.append(c, document.createTextNode(p.name));
        return l;
      }),
  );
}
async function openRecord(id, fromChat = false) {
  selected = id;
  const r = await api("/submissions/" + id);
  const editable =
    me.id === r.student_id &&
    !r.annual_review &&
    ["draft", "returned"].includes(r.status);
  const campusPage = isAssessment(r.kind)
    ? r.kind
    : editable && CAMPUS_ACHIEVEMENT_PAGES[r.kind];
  if (campusPage) {
    location.assign(
      `/prototype/?record=${encodeURIComponent(r.id)}#${campusPage}`,
    );
    return;
  }
  const box = $("detail");
  box.replaceChildren(
    el("span", recordStatusLabel(r, states), "pill"),
    el(
      "h2",
      (KIND_SHORT_TITLES[r.kind] || "培养材料") + " · " + person(r.student_id),
    ),
    el(
      "p",
      "当前版本 " + r.versions.length + " · 复核教师 " + person(r.reviewer_id),
    ),
  );
  if (r.annual_review) {
    box.append(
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
  if (editable) {
    const form = el("form");
    form.id = "draftForm";
    const data = r.draft || {};
    let savedValues = data.form || {};
    const fields =
      r.kind === "paper"
        ? [
            ["title", "论文标题"],
            [
              "publication_status",
              "论文状态：submitted / accepted / published",
            ],
            ["submission_date", "投稿日期 YYYY-MM-DD"],
            ["acceptance_date", "录用日期 YYYY-MM-DD"],
            ["publication_date", "发表日期 YYYY-MM-DD"],
            ["contribution", "本人贡献"],
          ]
        : r.kind === "competition"
          ? [
              ["competition_name", "竞赛名称"],
              ["organizer", "主办方"],
              ["award_level", "奖项"],
              ["award_date", "获奖日期 YYYY-MM-DD"],
              ["team_members", "团队成员（每行或逗号分隔）"],
              ["my_role", "本人角色"],
              ["publicity_url", "公示链接（与附件至少填一项）"],
              ["description", "补充说明（选填）"],
            ]
          : r.kind === "exchange"
            ? [
                ["activity_name", "会议或实践项目名称"],
                ["activity_date", "活动日期 YYYY-MM-DD"],
                ["end_date", "结束日期（选填 YYYY-MM-DD）"],
                [
                  "participation_mode",
                  "参与方式：attend / talk / poster / practice_task",
                ],
                ["location_or_organizer", "主办单位 / 地点（选填）"],
                ["presentation_title", "报告或海报题目（talk / poster 必填）"],
                [
                  "practice_task_description",
                  "承担的具体实践任务（practice_task 必填）",
                ],
                ["reference_url", "活动链接（选填）"],
                ["participation_summary", "参与说明（选填）"],
              ]
            : [["summary", "本学年进展与总结"]];
    const textareaFields = new Set([
      "contribution",
      "summary",
      "team_members",
      "description",
      "practice_task_description",
      "participation_summary",
    ]);
    for (const [name, label] of fields) {
      const l = el("label", label);
      const input = el(textareaFields.has(name) ? "textarea" : "input");
      input.name = name;
      const rawValue =
        name === "competition_name" || name === "activity_name"
          ? savedValues[name] || savedValues.title
          : savedValues[name];
      input.value =
        name === "team_members" ? memberNames(rawValue) : rawValue || "";
      l.append(input);
      form.append(l);
    }
    const attached = [...(data.file_ids || [])];
    const fileList = el("div");
    const showFiles = () =>
      fileList.replaceChildren(
        ...attached.map((fid) => {
          const a = el("a", "已关联附件 " + fid.slice(0, 8));
          a.href = "/api/v1/files/" + fid + "/download";
          a.target = "_blank";
          const p = el("p");
          p.append(a);
          return p;
        }),
      );
    showFiles();
    form.append(fileList);
    const l = el("label", "上传 PDF、DOCX、JPG、PNG 证明材料");
    const upload = el("input");
    upload.type = "file";
    upload.accept = ".pdf,.docx,.jpg,.jpeg,.png";
    upload.onchange = () =>
      guard(async () => {
        if (!upload.files.length) return;
        const body = new FormData();
        body.append("file", upload.files[0]);
        const f = await api("/submissions/" + id + "/files", {
          method: "POST",
          body,
        });
        attached.push(f.id);
        showFiles();
        message("上传完成，请保存工作稿");
      });
    l.append(upload);
    form.append(l);
    let lock = r.lock_version;
    const save = async () => {
      const edits = Object.fromEntries(new FormData(form));
      const values = { ...savedValues, ...edits };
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
      const x = await api("/submissions/" + id + "/draft", {
        method: "PATCH",
        body: JSON.stringify({
          expected_lock_version: lock,
          form: values,
          file_ids: attached,
          file_roles: data.file_roles || {},
          reference_ids: data.reference_ids || [],
        }),
      });
      lock = x.lock_version;
      savedValues = values;
    };
    const actions = el("div", null, "actions");
    const saveButton = el("button", "保存草稿");
    saveButton.type = "button";
    saveButton.onclick = () =>
      guard(async () => {
        await save();
        message("工作稿已保存");
      });
    const submit = el("button", "确认并正式提交");
    submit.type = "button";
    submit.onclick = () =>
      guard(async () => {
        submit.disabled = true;
        try {
          await save();
          const submitted = await api("/submissions/" + id + "/submit", {
            method: "POST",
            body: JSON.stringify({ expected_lock_version: lock }),
          });
          message(
            submitted.annual_review || r.kind === "annual"
              ? "提交成功，请查看审核进度"
              : "提交成功，已进入审核流程",
          );
          await refresh();
        } finally {
          submit.disabled = false;
        }
      });
    actions.append(saveButton, submit);
    form.append(actions);
    box.append(form);
  }
  for (const v of [...r.versions].reverse()) {
    const part = el("div", null, "version");
    part.append(
      el(
        "h3",
        "提交版本 " +
          v.number +
          " · " +
          new Date(v.created_at).toLocaleString("zh-CN"),
      ),
    );
    if (
      (fromChat && r.kind === "paper") ||
      r.kind === "annual" ||
      r.kind === "competition" ||
      r.kind === "exchange"
    ) {
      const fields = el("dl");
      const labels =
        r.kind === "annual"
          ? { ...fieldLabels, title: "报告标题", summary: "研究进展与总结" }
          : fieldLabels;
      for (const [field, value] of Object.entries(v.snapshot.form)) {
        if (
          (r.kind === "annual" || Object.hasOwn(labels, field)) &&
          value != null &&
          value !== ""
        )
          fields.append(
            el("dt", Object.hasOwn(labels, field) ? labels[field] : field),
            el("dd", formatValue(value)),
          );
      }
      part.append(fields);
    } else part.append(el("pre", JSON.stringify(v.snapshot.form, null, 2)));
    for (const fid of v.snapshot.file_ids) {
      if (!/^[A-Za-z0-9-]+$/.test(fid)) continue;
      const name = r.files?.find((file) => file.id === fid)?.name;
      const a = el("a", name ? `下载原件 · ${name}` : "下载原件");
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
          { approved: "通过", returned: "退回补正" }[d.outcome] +
            "：" +
            d.opinion,
        ),
      );
    box.append(part);
  }
  if (
    !r.annual_review &&
    me.role === "teacher" &&
    r.reviewer_id === me.id &&
    r.status === "pending_review"
  ) {
    const opinion = el("textarea");
    opinion.placeholder = "填写审核依据或可执行的补正意见";
    box.append(opinion);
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
    box.append(actions);
  }
  await enhanceRecord({
    record: r,
    box,
    me,
    people,
    api,
    refresh,
    message,
    guard,
  });
  if (!r.annual_review && r.status === "approved")
    box.append(
      el(
        "p",
        "审核已通过，等待后台归档 Worker 处理。启动 Worker 后刷新查看。",
        "muted",
      ),
    );
}
window.addEventListener("innograd:open-submission", (event) => {
  const submissionId = event.detail?.submissionId;
  if (!/^[A-Za-z0-9-]+$/.test(submissionId || "")) return;
  guard(async () => {
    await openRecord(submissionId, true);
    $("detail").scrollIntoView({ block: "start" });
  });
});
window.addEventListener("innograd:open-portrait", (event) => {
  const studentId = event.detail?.studentId;
  if (typeof studentId !== "string" || !/^[A-Za-z0-9-]+$/.test(studentId)) return;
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
$("refresh").onclick = () => guard(refresh);
const createStandalone = (kind) =>
  guard(async () => {
    const teacher = people.find((p) => p.role === "teacher");
    if (!teacher) throw Error("尚无有效指导教师");
    const r = await api("/submissions", {
      method: "POST",
      body: JSON.stringify({ kind, reviewer_id: teacher.id }),
    });
    selected = r.id;
    await refresh();
  });
$("createPaper").onclick = () => createStandalone("paper");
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
