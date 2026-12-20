import {
  jobLabels,
  reviewName,
  reviewConclusions,
} from "./teacher-chat/field-labels.js";
import {
  checkText,
  displayLabel,
  evidencePlace,
  materialField,
  submissionLabel,
} from "./submission-display.js";
import { KIND_LABELS } from "./prototype/achievements-labels.js";
const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
const correctionLabels = {
  pending: "待管理员处理",
  opened: "更正进行中",
  rejected: "申请已驳回",
  completed: "更正已完成",
};
export function renderPortrait(data) {
  const section = el("section", null, "version");
  section.dataset.testid = "evidence-portrait";
  section.append(
    el("h3", "成长画像与证明材料"),
    el("p", data.notice, "muted"),
    el(
      "p",
      "能力评价：" +
        (/\p{Script=Han}/u.test(data.ability_assessment)
          ? data.ability_assessment
          : "待评价"),
    ),
  );
  section.append(
    el(
      "p",
      "有效论文申报记录 " +
        data.counts.paper_records +
        " · 专利 " +
        (data.counts.patent_records || 0) +
        " · 年度记录 " +
        data.counts.annual_records +
        " · 竞赛获奖 " +
        (data.counts.competition_records || 0) +
        " · 学术交流 " +
        (data.counts.exchange_records || 0),
    ),
  );
  if (data.pending_snapshot_count)
    section.append(
      el(
        "p",
        "有 " +
          data.pending_snapshot_count +
          " 份历史档案尚未计入成长画像，请联系管理员。",
      ),
    );
  if (!data.records.length)
    section.append(
      el("p", "暂无成长记录。材料通过审核并归档后，系统会更新成长画像。"),
    );
  for (const record of data.records) {
    const item = el("details");
    item.append(
      el(
        "summary",
        displayLabel(KIND_LABELS, record.kind, "培养材料") +
          " · " +
          submissionLabel(record.version_number) +
          " · " +
          (record.period || "未标注学年"),
      ),
    );
    for (const fact of record.facts) {
      const entry = materialField(fact.field, fact.value, record.kind);
      if (entry) item.append(el("p", entry.join("：")));
    }
    for (const file of record.files) {
      const p = el("p"),
        link = el("a", "查看证据原件：" + file.name);
      link.href =
        "/api/v1/files/" + encodeURIComponent(file.file_id) + "/download";
      link.target = "_blank";
      link.rel = "noopener";
      p.append(link);
      item.append(p);
    }
    if (record.related_submissions?.length) {
      const related = el("div", null, "actions");
      related.append(el("span", "以下材料与本条合并计为一项"));
      record.related_submissions.forEach(({ submission_id }, index) => {
        const link = el("a", `查看关联材料 ${index + 1}`);
        link.href = `/prototype/?record=${encodeURIComponent(submission_id)}#archives`;
        link.target = "_blank";
        link.rel = "noopener";
        related.append(link);
      });
      item.append(related);
    }
    item.append(el("p", record.limitation, "muted"));
    section.append(item);
  }
  return section;
}
function renderCheckItem(c, student = true) {
  const item = el("div", null, student ? "review-check" : "version");
  const label =
    c.severity === "suggestion" && c.conclusion === "not_applicable"
      ? "提醒"
      : displayLabel(reviewConclusions, c.conclusion, "待核对");
  item.append(
    el(student ? "h4" : "h3", label + " · " + reviewName(c.rule_id)),
    el("p", checkText(c.explanation)),
  );
  if (c.suggestion) item.append(el("p", "建议：" + checkText(c.suggestion)));
  for (const e of c.evidence || []) {
    const place = evidencePlace(e);
    const a = el("a", place ? "查看原件 · " + place : "查看原件");
    a.href =
      "/api/v1/files/" +
      e.file_id +
      "/download" +
      (e.page_number ? "#page=" + e.page_number : "");
    a.target = "_blank";
    a.rel = "noopener";
    item.append(a, el("blockquote", e.quote));
  }
  for (const l of c.limitations || [])
    item.append(el("p", checkText(l), "muted"));
  return item;
}

function currentVersionNumber(r) {
  const matched = (r.versions || []).find((v) => v.id === r.current_version_id);
  return matched?.number || r.versions?.length;
}

function studentReviewBanner(r, result) {
  const submission = submissionLabel(currentVersionNumber(r));
  let cls = "callout info-box";
  let text = `${submission}的审核结果待更新。你可以随时离开此页面。`;
  if (r.status === "approved") {
    cls = "callout";
    text = `${submission}已通过审核，正在归档并更新成长画像。你可以随时离开此页面。`;
  } else if (r.status === "archived" && result?.student_action_required) {
    cls = "callout sage-box";
    text = `${submission}的归档记录继续有效。你可以按建议补充证明。`;
  } else if (r.status === "archived") {
    cls = "callout";
    text = `${submission}已通过审核并完成归档。`;
  } else if (r.status === "returned") {
    cls = "callout warn-box";
    text = `${submission}需要补正。请按下方审核意见修改材料或补充证明后重新提交。`;
  } else if (r.status === "pending_review" && result?.institution_required) {
    cls = "callout info-box";
    text = `${submission}已转交机构复核。复核完成后会通知你。`;
  } else if (
    r.status === "pending_review" &&
    (!result || ["queued", "running"].includes(result.status))
  ) {
    cls = "callout info-box";
    const stage =
      result?.status === "running" ? "正在自动审核" : "正在排队等待审核";
    text = `${submission}${stage}。你可以随时离开此页面，审核进度会自动更新。`;
  } else if (
    r.status === "pending_review" &&
    ["failed", "cancelled"].includes(result?.status)
  ) {
    cls = "callout warn-box";
    text = `${submission}的自动审核暂时中断。材料已保留，复核教师或管理员会跟进处理。`;
  }
  const banner = el("div", text, cls);
  banner.dataset.studentProgress = "";
  return banner;
}

export async function enhanceRecord({
  record: r,
  box,
  reviewMount = null,
  me,
  people,
  api,
  refresh,
  message,
  guard,
  signal,
  isStale,
  ordinaryStudent = false,
  prefetchedAi = null,
  prefetchedPortrait = null,
}) {
  let portrait = null;
  let aiResult = null;
  if (r.effective_archive_id) {
    portrait =
      prefetchedPortrait ||
      (await api("/students/" + r.student_id + "/portrait", { signal }));
    if (isStale?.()) return null;
    box.append(renderPortrait(portrait));
  }
  const section = el("section", null, "version");
  section.append(el("h3", "审核管理与档案操作"));
  const actions = el("div", null, "actions");
  section.append(actions);
  let hasManagementContent = false;
  function button(label, action) {
    hasManagementContent = true;
    const b = el("button", label, "secondary");
    b.type = "button";
    b.onclick = () =>
      guard(async () => {
        b.disabled = true;
        try {
          await action();
        } finally {
          b.disabled = false;
        }
      });
    actions.append(b);
    return b;
  }
  function reasonInput(label) {
    hasManagementContent = true;
    const l = el("label", label);
    const input = el("textarea");
    l.append(input);
    section.append(l);
    return input;
  }
  let correctionReason = null;
  if (r.status === "archived") {
    const progressKind =
      me.id === r.student_id && { paper: "论文", patent: "专利" }[r.kind];
    correctionReason = reasonInput(
      progressKind ? `更正原因或${progressKind}进展更新说明` : "更正原因",
    );
    button("申请档案更正", async () => {
      if (!correctionReason.value.trim()) throw Error("请填写更正原因");
      await api("/submissions/" + r.id + "/corrections", {
        method: "POST",
        body: JSON.stringify({
          expected_lock_version: r.lock_version,
          reason: correctionReason.value,
        }),
      });
      message("更正申请已提交，原档案继续有效");
      await refresh();
    });
    if (progressKind)
      button(`更新${progressKind}进展`, async () => {
        if (!correctionReason.value.trim()) throw Error("请填写进展更新说明");
        await api("/submissions/" + r.id + "/updates", {
          method: "POST",
          body: JSON.stringify({
            expected_lock_version: r.lock_version,
            reason: correctionReason.value,
          }),
        });
        message("已创建草稿，原认定继续有效");
        await refresh();
      });
  }
  for (const c of r.corrections || []) {
    hasManagementContent = true;
    const item = el("div");
    item.append(
      el(
        "p",
        displayLabel(correctionLabels, c.status, "待确认") + "：" + c.reason,
      ),
    );
    if (c.opinion) item.append(el("p", "处理意见：" + c.opinion));
    if (me.role === "manager" && c.status === "pending") {
      const opinion = el("textarea");
      const opinionLabel = el("label", "处理意见");
      opinionLabel.append(opinion);
      item.append(opinionLabel);
      for (const [outcome, label] of [
        ["approve", "批准更正"],
        ["reject", "驳回申请"],
      ]) {
        const b = el("button", label, "secondary");
        b.onclick = () =>
          guard(async () => {
            if (!opinion.value.trim()) throw Error("请填写处理意见");
            await api("/corrections/" + c.id + "/handle", {
              method: "POST",
              body: JSON.stringify({
                expected_lock_version: r.lock_version,
                outcome,
                opinion: opinion.value,
              }),
            });
            await refresh();
          });
        item.append(b);
      }
    }
    section.append(item);
  }
  if (
    me.role === "manager" &&
    ["pending_review", "returned"].includes(r.status)
  ) {
    hasManagementContent = true;
    const select = el("select");
    for (const p of people.filter((p) => p.role === "teacher")) {
      const o = el("option", p.name);
      o.value = p.id;
      select.append(o);
    }
    select.value = r.reviewer_id;
    const reason = reasonInput("调整复核教师的原因");
    const reviewerLabel = el("label", "复核教师");
    reviewerLabel.append(select);
    section.append(reviewerLabel);
    button("调整复核教师", async () => {
      if (!reason.value.trim()) throw Error("请填写调整原因");
      await api("/submissions/" + r.id + "/reviewer", {
        method: "POST",
        body: JSON.stringify({
          expected_lock_version: r.lock_version,
          reviewer_id: select.value,
          reason: reason.value,
        }),
      });
      await refresh();
    });
  }
  for (const c of r.reviewer_changes || []) {
    hasManagementContent = true;
    section.append(el("p", "变更说明：" + c.reason, "muted"));
  }
  if (r.effective_archive_id) {
    const exportState = el("div");
    section.append(exportState);
    button("导出归档清单", async () => {
      const job = await api("/exports", {
        method: "POST",
        body: JSON.stringify({ submission_ids: [r.id] }),
      });
      exportState.replaceChildren(
        el("p", "正在准备归档清单，请稍后查看导出进度。"),
      );
      const check = el("button", "检查导出进度", "secondary");
      check.onclick = () =>
        guard(async () => {
          const result = await api("/exports/" + job.id);
          message(
            displayLabel(
              {
                queued: "正在排队",
                running: "正在导出",
                succeeded: "导出完成",
                failed: "导出失败",
                cancelled: "已取消导出",
              },
              result.status,
              "等待更新",
            ),
          );
          if (result.status === "succeeded") {
            const link = el("a", "下载归档清单（JSON）");
            link.href = "/api/v1/exports/" + job.id + "/download";
            exportState.replaceChildren(link);
          } else if (result.error)
            message("导出失败，请重新导出归档清单。", true);
        });
      exportState.append(check);
    });
  }
  if (hasManagementContent || !ordinaryStudent) box.append(section);
  if (!r.current_version_id || r.annual_review) {
    return { portrait, aiResult };
  }
  const current = (r.ai_jobs || [])
    .filter((j) => j.version_id === r.current_version_id)
    .at(-1);
  if (ordinaryStudent) {
    if (current) {
      aiResult =
        prefetchedAi?.id === current.id
          ? prefetchedAi
          : await api("/ai-jobs/" + current.id, { signal });
      if (isStale?.()) return null;
    }
    const ai = el("section", null, "student-review-section");
    ai.dataset.studentReview = "";
    const heading =
      r.status === "archived" && aiResult?.student_action_required
        ? "已归档 · 建议补充证明"
        : r.status === "returned"
          ? "材料补正意见"
          : "审核进度与结果";
    ai.append(el("h3", heading), studentReviewBanner(r, aiResult));
    const findings = [];
    const otherChecks = [];
    for (const c of aiResult?.result?.checks || []) {
      const needsAttention =
        c.severity === "suggestion" ||
        !["compliant", "not_applicable"].includes(c.conclusion) ||
        c.limitations?.length;
      if (needsAttention) findings.push(c);
      else otherChecks.push(c);
    }
    for (const c of findings) ai.append(renderCheckItem(c));
    if (otherChecks.length) {
      const details = el("details", null, "review-other");
      details.append(
        el(
          "summary",
          `${findings.length ? "其他核对项" : "查看核对结果"}（${otherChecks.length}）`,
        ),
      );
      for (const c of otherChecks) details.append(renderCheckItem(c));
      ai.append(details);
    }
    if (reviewMount) reviewMount.replaceChildren(ai);
    else box.append(ai);
    return { portrait, aiResult };
  }
  const ai = el("section", null, "version");
  ai.append(el("h3", "材料初审"));
  const cap = await api("/ai/capabilities", { signal });
  if (isStale?.()) return null;
  box.append(ai);
  ai.append(
    el(
      "p",
      cap.mode === "rules"
        ? "系统仅按审核规则检查材料，请对照原件核实。"
        : cap.mode === "configuration_error"
          ? "智能初审暂不可用，请联系管理员。您可以继续人工复核。"
          : "请结合初审结果和原件核实材料。",
    ),
  );
  ai.append(
    el(
      "p",
      cap.ocr_configured
        ? "请核对图片和扫描件中的识别结果。"
        : "请人工核对图片和扫描件中的文字。",
      "muted",
    ),
  );
  const run = el("button", "重新初审本次提交的材料", "secondary");
  run.onclick = () =>
    guard(async () => {
      await api("/submissions/" + r.id + "/ai-jobs", {
        method: "POST",
        body: JSON.stringify({ version_id: r.current_version_id }),
      });
      message("初审任务已排队");
      await refresh();
    });
  ai.append(run);
  if (!current) return { portrait, aiResult };
  aiResult =
    prefetchedAi?.id === current.id
      ? prefetchedAi
      : await api("/ai-jobs/" + current.id, { signal });
  if (isStale?.()) return null;
  ai.append(
    el(
      "p",
      "初审进度：" +
        displayLabel(jobLabels, aiResult.status, "等待更新") +
        (aiResult.historical_only ? " · 仅供历史参考" : ""),
    ),
  );
  if (aiResult.error)
    ai.append(el("p", "本次初审未完成，请重试或人工核对材料。"));
  if (["queued", "running"].includes(aiResult.status)) {
    const cancel = el("button", "取消本次初审", "secondary");
    cancel.onclick = () =>
      guard(async () => {
        await api("/ai-jobs/" + aiResult.id + "/cancel", { method: "POST" });
        await refresh();
      });
    ai.append(cancel);
  }
  for (const c of aiResult.result?.checks || []) {
    ai.append(renderCheckItem(c, false));
  }
  if (aiResult.result?.blocks?.length) {
    const details = el("details");
    details.append(el("summary", "展开本次提取文本与位置"));
    for (const b of aiResult.result.blocks) {
      details.append(
        el(
          "p",
          ["原件", evidencePlace(b)].filter(Boolean).join(" · "),
          "muted",
        ),
        el("pre", b.text),
      );
    }
    ai.append(details);
  }
  return { portrait, aiResult };
}
