const fieldLabels = {
  papers: "论文成果",
  competitions: "竞赛成果",
  grade_stage: "培养阶段",
  research_application: "科研应用价值",
  student_service: "学生工作及社会服务",
  patent_preliminary: "初审专利",
  patent_application_only: "仅申请专利",
  software_count: "软著数量",
  task: "任务",
  task_id: "任务编号",
  task_title: "任务名称",
  period: "申报批次",
  keyword: "关键词",
  grade: "年级",
  campaign_year: "申报批次",
  submitted_at: "提交日期",
  total: "核定总分",
  title: "论文标题",
  publication_status: "发表状态",
  submission_date: "投稿日期",
  acceptance_date: "录用日期",
  publication_date: "发表日期",
  month: "月份",
  status_date: "状态日期",
  journal: "期刊 / 会议",
  doi: "DOI",
  article_url: "文章链接",
  external_article: "论文公开信息",
  external_article_key: "论文索引编号",
  paper_record_count: "论文申报记录数",
  published_paper_count: "已发表论文记录数",
  accepted_paper_count: "已录用论文记录数",
  submitted_paper_count: "已投稿论文记录数",
  authors: "作者列表",
  author_order: "本人作者顺序",
  author_identity: "本人身份",
  contribution: "本人贡献",
  competition_name: "竞赛名称",
  organizer: "主办方",
  award_level: "奖项",
  award_date: "获奖日期",
  team_members: "团队成员",
  team_size: "团队人数",
  my_role: "本人角色",
  proof_mode: "证明方式",
  publicity_url: "公示链接",
  description: "补充说明",
  activity_name: "会议或实践项目名称",
  activity_date: "活动日期",
  end_date: "结束日期",
  participation_mode: "参与方式",
  location_or_organizer: "主办单位 / 地点",
  presentation_title: "报告 / 海报题目",
  practice_task_description: "承担的具体实践任务",
  participation_summary: "参与说明",
  reference_url: "活动链接",
  review_status: "审核状态",
  review_actor_type: "审核方式",
  degree: "培养层次",
  major: "专业",
  direction: "研究方向",
  year: "年级",
  stage: "培养阶段",
  student_name: "学生",
  record_count: "记录数",
  student_count: "学生人数",
  student_id: "学生编号",
  student_number: "学号",
  submission_id: "提交编号",
  version_number: "提交版本",
  archived_at: "归档日期",
  latest_status_date: "最近状态日期",
  matched_record_count: "符合条件的记录数",
  has_doi: "是否有 DOI",
  simulation: "模拟记录",
  verification: "核验状态",
  summary: "摘要",
  plan: "下一阶段计划",
  notice: "说明",
  software_name: "软件全称",
  version: "版本号",
  copyright_holders: "著作权人",
  development_work: "学生承担的开发工作",
  registration_status: "登记状态",
  registration_number: "登记号",
  registration_date: "登记日期",
  project_name: "项目或课题名称",
  project_number: "项目编号",
  approving_institution: "批准机构",
  project_start_date: "项目开始日期",
  project_end_date: "项目结束日期",
  student_role: "学生本人角色",
  role_description: "角色补充说明",
  stage_deliverables: "本阶段完成的具体事项",
  completion_date: "完成时间",
  linked_artifacts: "关联材料",
};

const enumLabels = {
  submitted: "已投稿",
  accepted: "已录用",
  published: "已发表",
  unregistered: "未登记",
  applying: "申请登记中",
  registered: "已登记",
  lead: "项目/子课题负责人",
  core_member: "核心成员",
  participant: "参与成员",
  other: "其他",
  experiment_report: "实验报告",
  dataset: "数据集",
  code: "代码",
  prototype: "原型",
  pending_review: "待审核",
  returned: "待补正",
  approved: "已通过",
  archived: "已归档",
  current_effective_archives: "当前有效归档",
  submitted_latest: "最新提交版本",
  doctoral: "博士",
  master: "硕士",
  paper_record: "论文申报",
  student: "学生",
  aggregate: "统计",
  list: "明细",
  portrait: "学生画像",
  paper: "论文成果",
  annual: "年度报告",
  midterm: "中期考核",
  software_copyright: "软件著作权",
  research_project: "科研项目",
  competition: "竞赛与获奖",
  exchange: "学术交流",
  scholarship: "奖学金",
  attend: "参会",
  talk: "作报告",
  poster: "展示海报",
  practice_task: "承担具体实践任务",
  certificate_and_link: "证书附件 + 公示链接",
  certificate_only: "仅证书附件",
  link_only: "仅公示链接",
  first_author: "第一作者",
  co_first_author: "共同第一作者",
  corresponding_author: "通讯作者",
  other_author: "其他作者",
  human: "人工审核",
  agent: "智能审核",
  simulation: "模拟审核",
  human_approved_submission: "人工审核通过",
  agent_approved_submission: "智能审核通过",
  simulated_approved_submission: "模拟审核通过",
  submitted_unarchived_version: "已提交，尚未归档",
};

const titleLabels = {
  software_copyright: fieldLabels.software_name,
  research_project: fieldLabels.project_name,
  competition: fieldLabels.competition_name,
  exchange: fieldLabels.activity_name,
  scholarship: "申请标题",
};

export function labelFor(value, domain) {
  if (value === "title" && domain)
    return titleLabels[domain] ?? fieldLabels.title;
  if (Object.hasOwn(fieldLabels, value)) return fieldLabels[value];
  return Object.hasOwn(enumLabels, value)
    ? enumLabels[value]
    : String(value ?? "");
}

export function applicationFilterLabels(query) {
  const labels = Object.entries(query?.application_filters ?? {}).map(
    ([field, value]) => {
      const missing = field === "task_id" ? "未关联任务" : "未填写";
      return `${labelFor(field, "scholarship")}：${value === null ? missing : formatValue(value)}`;
    },
  );
  if (query?.application_group)
    labels.push(`分组：${labelFor(query.application_group, "scholarship")}`);
  return labels;
}

const shanghaiDate = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai",
});

export function calendarDate(value) {
  if (!value) return "";
  if (/^\d{4}-\d{1,2}-\d{1,2}$/.test(value)) return value;
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? String(value)
    : shanghaiDate.format(date);
}

export function formatDate(value) {
  return calendarDate(value).replace(
    /^(\d{4})-(\d{1,2})-(\d{1,2})$/,
    (_, year, month, day) => `${year}年${Number(month)}月${Number(day)}日`,
  );
}

export function formatValue(value) {
  if (value == null || value === "") return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "string") {
    if (/^\d{4}-\d{2}-\d{2}/.test(value)) return formatDate(value);
    return Object.hasOwn(enumLabels, value) ? enumLabels[value] : value;
  }
  if (Array.isArray(value)) {
    if (!value.length) return "—";
    return value
      .map((item) => {
        if (item && typeof item === "object" && "name" in item) {
          const prefix = item.order ? `${item.order}. ` : "";
          const selfTag = item.is_self ? "（本人）" : "";
          return `${prefix}${item.name}${selfTag}`;
        }
        if (item && typeof item === "object" && "title" in item)
          return item.title;
        return formatValue(item);
      })
      .join("、");
  }
  if (typeof value === "object")
    return Object.entries(value)
      .map(
        ([key, part]) =>
          (fieldLabels[key] || "其他信息") + "：" + formatValue(part),
      )
      .join("、");
  return String(value);
}

export { enumLabels, fieldLabels };

const reviewLabels = {
  ...fieldLabels,
  ATTACHMENT_READABILITY: "附件可读性",
  MATERIAL_EVIDENCE: "证明材料",
  FORM_COMPLETENESS: "必填信息",
  paper_title: "论文标题",
  authors_order: "作者顺序",
  doi_and_article_url: "DOI 与文章链接",
  publication_date_recorded: "发表日期",
  doi_and_url: "DOI 与文章链接",
  title_consistency: "论文标题",
  author_order_and_identity: "作者顺序与身份",
  journal_and_doi: "期刊与 DOI",
  contribution_statement: "本人贡献声明",
  external_article_metadata: "论文公开信息",
  software_copyright_name: "软件全称",
  is_self: "本人",
};

export function reviewText(text) {
  return String(text || "").replace(
    /https?:\/\/[^\s]+|[A-Za-z][A-Za-z0-9_]*/g,
    (word) => {
      if (Object.hasOwn(reviewLabels, word)) return reviewLabels[word];
      return Object.hasOwn(enumLabels, word) ? enumLabels[word] : word;
    },
  );
}

export const reviewConclusions = {
  compliant: "符合",
  non_compliant: "不符合",
  unable_to_determine: "无法判断",
  not_applicable: "不适用",
};

export function reviewName(id) {
  if (Object.hasOwn(reviewLabels, id)) return reviewLabels[id];
  const field = String(id).replace(
    /^(paper|software_copyright|research_project|exchange|competition)_/,
    "",
  );
  return Object.hasOwn(reviewLabels, field) ? reviewLabels[field] : "材料核对";
}

export function reviewOpinion(decision) {
  if (decision.actor_type !== "agent") return decision.opinion;
  if (
    decision.outcome === "approved" &&
    decision.opinion.startsWith("Agent 审核通过")
  )
    return "材料检查完整，审核依据可查。";
  const text = decision.opinion
    .replace(/^Agent 材料审核退回补正[^\n]*\n/, "")
    .replace(
      /^(\[(?:不符合|无法判断|存在限制)\]) ([A-Za-z0-9_]+)/gm,
      (_, label, rule) => label + " " + reviewName(rule),
    )
    .replaceAll("Agent 审核详情", "审核详情");
  return reviewText(text);
}

export const jobLabels = {
  queued: "排队中",
  running: "审核中",
  succeeded: "审核已完成",
  failed: "审核失败",
  cancelled: "已取消",
};
