import {
  checkText,
  displayLabel,
  evidencePlace,
  submissionLabel,
} from "./submission-display.js";

export const annualReviewLabels = {
  reviewing: "系统审核中",
  needs_evidence: "待补充证明",
  retrying: "系统正在重试",
  operations: "技术运维处理中",
  disputed: "待老师处理",
  approved: "审核通过",
  returned: "已退回修改",
  archived: "已归档",
};

const progressText = {
  reviewing: "系统正在核对本次提交的材料，审核结束后会更新进度。",
  retrying: "审核服务暂时不可用。系统会自动重试，你无需重交这份报告。",
  operations: "系统多次尝试审核均未成功，已转交运维人员处理，无需重交。",
  approved: "系统正在归档。",
  archived: "这份报告已归档，无需继续操作。",
};

const ruleNames = {
  submission_date_recorded: "论文投稿日期",
  ATTACHMENT_READABILITY: "附件是否清晰完整",
  FORM_COMPLETENESS: "报告必填内容",
  REFERENCE_RECOGNITION: "引用成果的认定情况",
  SUBMISSION_TIMELINESS: "报告提交时间",
  REVIEW_EVIDENCE_COVERAGE: "证明材料与报告内容的对应关系",
  OCR_TEXT_EXTRACTION: "附件文字识别",
};

export function annualIssueName(item) {
  return Object.hasOwn(ruleNames, item.rule_id)
    ? ruleNames[item.rule_id]
    : checkText(item.explanation) || "需要核对的报告内容";
}

const issueStates = {
  needs_evidence: "需要补充材料",
  disputed: "等待老师处理",
  approved: "已认可",
  returned: "需要修改",
};

const processingStates = new Set([
  "reviewing",
  "retrying",
  "operations",
  "approved",
]);

const jobLabels = {
  queued: "排队中",
  running: "执行中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

export function recordStatusLabel(record, labels) {
  return displayLabel(
    annualReviewLabels,
    record.annual_review?.state,
    displayLabel(labels, record.status, "状态待确认"),
  );
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function actionButton(label, onClick, className) {
  const button = node("button", label, className);
  button.type = "button";
  button.onclick = async () => {
    button.disabled = true;
    try {
      await onClick();
    } finally {
      button.disabled = false;
    }
  };
  return button;
}

function field(label, input) {
  const wrapper = node("label", label);
  wrapper.append(input);
  return wrapper;
}

function original(fileId, text, page) {
  const link = node("a", text);
  link.href = `/api/v1/files/${encodeURIComponent(fileId)}/download${page ? `#page=${page}` : ""}`;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function renderEvidence(citations, files) {
  const groups = new Map();
  for (const evidence of citations) {
    const key = JSON.stringify([
      evidence.file_id,
      evidence.page_number,
      evidence.paragraph_id,
    ]);
    let group = groups.get(key);
    if (!group) {
      group = node("div", null, "annual-source");
      const place = evidencePlace(evidence);
      group.append(
        original(
          evidence.file_id,
          [files.get(evidence.file_id) || "查看原件", place]
            .filter(Boolean)
            .join(" · "),
          evidence.page_number,
        ),
      );
      groups.set(key, group);
    }
    group.append(node("blockquote", evidence.quote));
  }
  return [...groups.values()];
}

function issueForm({ type, record, issue, files, submit, buttonClass }) {
  const form = node("form");
  form.dataset.annualAction = type;
  const note = node("textarea");
  note.name = type === "decision" ? "opinion" : "note";
  note.required = true;
  note.rows = 3;
  note.placeholder = {
    supplement: "例如：第 2 页末尾写有本次申报的投稿日期。",
    appeal: "请说明你不同意哪一点，希望老师核对什么。",
    decision: "请说明采信的依据，或写清学生需要补交什么。",
  }[type];
  if (type === "supplement") {
    const file = node("select");
    file.name = "file_id";
    file.append(new Option("不选择附件", ""));
    const version = record.versions.find(
      (v) => v.id === record.annual_review.version_id,
    );
    for (const id of version?.snapshot.file_ids || []) {
      file.append(new Option(files.get(id) || "已交附件", id));
    }
    const page = node("input");
    page.name = "page_number";
    page.type = "number";
    page.min = "1";
    const paragraph = node("input");
    paragraph.name = "paragraph_id";
    paragraph.type = "number";
    paragraph.min = "1";
    const pageField = field("PDF 页码（选填）", page);
    const paragraphField = field("原文段落序号（选填）", paragraph);
    const updateLocation = () => {
      const name = files.get(file.value) || "";
      pageField.hidden = !/\.pdf$/i.test(name);
      paragraphField.hidden = !/\.docx$/i.test(name);
      page.disabled = pageField.hidden;
      paragraph.disabled = paragraphField.hidden;
      page.value = paragraph.value = "";
    };
    file.onchange = updateLocation;
    updateLocation();
    form.append(field("选择已交附件", file), pageField, paragraphField);
  }
  if (type === "decision") {
    const outcome = node("select");
    outcome.name = "outcome";
    outcome.required = true;
    const prompt = new Option("请选择处理结果", "", true, true);
    prompt.disabled = true;
    outcome.append(
      prompt,
      new Option("认可该项证明", "approved"),
      new Option("退回学生修改", "returned"),
    );
    form.append(field("处理结果", outcome));
  }
  form.append(
    field(
      {
        supplement: "原文位置说明",
        appeal: "申诉理由",
        decision: "给学生的意见",
      }[type],
      note,
    ),
  );
  const button = node(
    "button",
    {
      supplement: "提交位置并重新核对",
      appeal: "提交给老师处理",
      decision: "提交处理结果",
    }[type],
    buttonClass,
  );
  button.type = "submit";
  form.append(button);
  form.onsubmit = async (event) => {
    event.preventDefault();
    const text = note.value.trim();
    if (!text) {
      note.value = "";
      note.reportValidity();
      return;
    }
    const data = new FormData(form);
    const body =
      type === "decision"
        ? { outcome: data.get("outcome"), opinion: text }
        : { note: text };
    if (type === "supplement") {
      if (data.get("file_id")) body.file_id = data.get("file_id");
      if (data.get("page_number"))
        body.page_number = Number(data.get("page_number"));
      if (data.get("paragraph_id")?.trim())
        body.paragraph_id = `p-${Number(data.get("paragraph_id"))}`;
    }
    const buttons = form
      .closest("[data-annual-review]")
      .querySelectorAll("button");
    buttons.forEach((item) => {
      item.disabled = true;
    });
    try {
      await submit(type, { ...body, issue_id: issue.id });
    } finally {
      buttons.forEach((item) => {
        item.disabled = false;
      });
    }
  };
  return form;
}

export function renderAnnualReview(
  record,
  {
    api,
    run,
    reload,
    edit,
    student,
    buttonClass,
    primaryClass,
    isVisible = () => true,
  },
) {
  const review = record.annual_review;
  const section = node("section", null, "annual-review version evidence");
  section.dataset.annualReview = "";
  const version = record.versions.find((v) => v.id === review.version_id);
  const files = new Map(record.files.map((file) => [file.id, file.name]));
  const heading = node("div", null, "annual-heading");
  const status = node("h3", recordStatusLabel(record, {}));
  status.setAttribute("role", "status");
  heading.append(
    status,
    node(
      "span",
      version ? `年度报告 · ${submissionLabel(version.number)}` : "年度报告",
    ),
    actionButton("刷新审核进度", () => run(reload), "annual-refresh"),
  );
  section.append(heading);
  const need = review.issues.filter(
    (issue) => issue.state === "needs_evidence",
  ).length;
  const disputed = review.issues.filter(
    (issue) => issue.state === "disputed",
  ).length;
  const guidance = review.can_decide
    ? `请处理以下 ${disputed} 项争议。每项意见都会发给学生。`
    : review.can_supplement || review.can_appeal
      ? `请补充以下 ${need} 项材料。若已提交相关证明，请注明证明所在的位置。`
      : displayLabel(
          {
            needs_evidence: "学生正在补充材料，您无需审核。",
            disputed: student
              ? "已交给指定老师处理，你可以在这里查看结果。"
              : "已交给指定老师处理，您无需操作。",
            returned: student
              ? "请按老师的意见修改报告或补充证明后重新提交。"
              : "已退回学生修改，您无需操作。",
          },
          review.state,
          displayLabel(progressText, review.state, ""),
        );
  if (guidance) section.append(node("p", guidance, "annual-guidance"));
  for (const hint of review.reference_hints || []) {
    const message = node("div", null, "annual-message");
    message.append(
      node("strong", "成果关联提醒"),
      node("p", hint.explanation),
      node("p", hint.suggestion),
      ...renderEvidence(hint.evidence, files),
    );
    section.append(message);
  }
  const correction =
    student &&
    review.state === "returned" &&
    record.corrections.find(
      (item) =>
        item.status === "opened" &&
        item.archive_id === record.effective_archive?.id,
    );
  if (correction) {
    const message = node("div", null, "annual-message");
    message.append(
      node("strong", "更正批准意见"),
      node("p", correction.opinion),
    );
    section.append(message);
  }
  const submit = (type, data) =>
    run(async () => {
      await api(`/submissions/${record.id}/annual-review/${type}`, {
        method: "POST",
        body: JSON.stringify({
          ...data,
          version_id: review.version_id,
          expected_lock_version: record.lock_version,
        }),
      });
      await reload();
    });

  const editButton = (label, primary = false) =>
    actionButton(label, () => run(edit), primary ? primaryClass : buttonClass);
  for (const issue of review.issues) {
    const card = node("section", null, "annual-issue");
    card.dataset.annualIssue = issue.id;
    const name = annualIssueName(issue);
    card.append(node("h4", name));
    if (review.issues.length > 1)
      card.append(
        node(
          "p",
          displayLabel(issueStates, issue.state, "待核对"),
          "annual-item-state",
        ),
      );
    if (issue.decision) {
      const message = node("div", null, "annual-message");
      message.append(
        node(
          "strong",
          issue.decision.outcome === "approved"
            ? "老师已认可这项证明"
            : "老师的修改意见",
        ),
        node("p", issue.decision.opinion),
      );
      card.append(message);
    }
    if (issue.student_note && !issue.decision) {
      const note = node("div", null, "annual-note");
      note.append(
        node("strong", student ? "你提交的说明" : "学生说明"),
        node("p", issue.student_note),
      );
      card.append(note);
    }
    const deciding = issue.state === "disputed" && review.can_decide;
    const conflicting =
      student &&
      issue.state === "needs_evidence" &&
      issue.issue_kind === "conflicting_evidence";
    if (conflicting)
      card.append(
        node(
          "p",
          "两份证明的内容不一致。请指出哪份对应本次申报，并说明依据。如果原件记载有误，请上传更正后的证明。",
        ),
      );
    else if (student && issue.state === "needs_evidence" && issue.suggestion)
      card.append(node("p", checkText(issue.suggestion)));
    const source = node("details", null, "annual-basis");
    source.open = deciding || conflicting;
    source.append(node("summary", "核对说明与原件"));
    const explanation = checkText(issue.explanation);
    if (explanation && name !== explanation)
      source.append(node("p", explanation));
    source.append(...renderEvidence(issue.evidence, files));
    const citedFiles = new Set(issue.evidence.map((item) => item.file_id));
    for (const id of issue.file_ids) {
      if (!citedFiles.has(id))
        source.append(original(id, files.get(id) || "查看对应材料"));
    }
    if (issue.student_note && issue.decision)
      source.append(node("p", `学生说明：${issue.student_note}`));
    if (source.open) card.append(source);
    if (issue.state === "needs_evidence" && review.can_supplement) {
      const locate = node("details", null, "annual-choice");
      locate.append(
        node(
          "summary",
          conflicting ? "说明本次申报对应哪份证明" : "已交过证明，标出原文位置",
        ),
        issueForm({
          type: "supplement",
          record,
          issue,
          files,
          submit,
          buttonClass: primaryClass,
        }),
      );
      card.append(locate);
    }
    if (review.can_edit && edit && issue.state === "needs_evidence")
      card.append(editButton("修改报告或上传新证明"));
    if (issue.state === "needs_evidence" && review.can_appeal) {
      const appeal = node("details", null, "annual-appeal");
      appeal.append(
        node("summary", "对结果有异议，请老师处理"),
        issueForm({
          type: "appeal",
          record,
          issue,
          files,
          submit,
          buttonClass: primaryClass,
        }),
      );
      card.append(appeal);
    }
    if (deciding)
      card.append(
        issueForm({
          type: "decision",
          record,
          issue,
          files,
          submit,
          buttonClass: primaryClass,
        }),
      );
    if (issue.state === "returned" && review.can_edit && edit)
      card.append(editButton("按意见修改报告", true));
    if (!source.open && source.childElementCount > 1) card.append(source);
    section.append(card);
  }
  if (
    review.can_edit &&
    edit &&
    !review.issues.some((i) => ["needs_evidence", "returned"].includes(i.state))
  )
    section.append(editButton("修改报告或上传新证明"));

  for (const job of [...record.ai_jobs].reverse()) {
    const isCurrent = job.id === review.job_id;
    if (isCurrent && job.status !== "succeeded") continue;
    const jobVersion = record.versions.find(
      (item) => item.id === job.version_id,
    );
    if (!jobVersion) continue;
    const history = node("details", null, "version");
    const label = isCurrent ? "本次审核报告" : "历史审核";
    history.append(
      node(
        "summary",
        `${label} · ${submissionLabel(jobVersion.number)} · ${displayLabel(jobLabels, job.status, "状态待确认")}`,
      ),
    );
    const body = node("div");
    history.append(body);
    section.append(history);
    history.ontoggle = () => {
      if (!history.open) return;
      body.replaceChildren(node("p", "正在读取审核记录…"));
      run(async () => {
        const result = await api(`/ai-jobs/${job.id}`);
        body.replaceChildren(
          node(
            "p",
            `${displayLabel(jobLabels, result.status, "状态待确认")} · ${label}`,
          ),
        );
        if (result.error)
          body.append(node("p", "本次审核未完成，请查看最新审核进度。"));
        for (const check of result.result?.checks || []) {
          const title = annualIssueName(check);
          body.append(node("h4", title));
          const explanation = checkText(check.explanation);
          if (explanation && title !== explanation)
            body.append(node("p", explanation));
          if (check.suggestion)
            body.append(node("p", checkText(check.suggestion)));
          for (const limitation of check.limitations || [])
            body.append(node("p", checkText(limitation)));
          body.append(...renderEvidence(check.evidence || [], files));
        }
      });
    };
  }
  if (record.draft && processingStates.has(review.state)) {
    const poll = async () => {
      if (!section.isConnected || !isVisible()) return;
      if (!document.hidden && !section.querySelector("form")) {
        const updated = await api(`/submissions/${record.id}`).catch(
          () => null,
        );
        if (!section.isConnected || !isVisible()) return;
        if (
          updated?.annual_review &&
          (updated.annual_review.state !== review.state ||
            updated.current_version_id !== record.current_version_id)
        ) {
          await run(reload);
          if (!section.isConnected) return;
        }
      }
      setTimeout(poll, 3000);
    };
    setTimeout(poll, 3000);
  }
  return section;
}

export function renderAnnualOperations(
  rows,
  { api, reload, run, buttonClass },
) {
  const section = node("section", null, "card annual-review");
  section.dataset.annualOperations = "";
  section.append(node("h2", "年度报告审核故障"));
  if (!rows.length)
    section.append(node("p", "目前没有需要处理的年度报告审核故障。"));
  for (const job of rows) {
    const row = node("section", null, "version evidence");
    row.dataset.annualOperation = job.job_id;
    row.append(
      node("h3", `年度报告审核失败 · 已尝试 ${job.attempts} 次`),
      node("p", job.error),
    );
    if (job.finished_at) {
      row.append(
        node(
          "p",
          `失败时间　${new Date(job.finished_at).toLocaleString("zh-CN")}`,
        ),
      );
    }
    row.append(
      actionButton(
        "重新排队",
        () =>
          run(async () => {
            await api(`/annual-review/operations/${job.job_id}/retry`, {
              method: "POST",
            });
            await reload();
          }),
        buttonClass,
      ),
    );
    section.append(row);
  }
  return section;
}
