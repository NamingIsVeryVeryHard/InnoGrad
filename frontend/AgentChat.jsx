import React, {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import styles from "./agent-chat.css?inline";
import { renderMarkdown } from "./chat-markdown.js";
import { assistantText } from "./teacher-chat/field-labels.js";

const TeacherChat = React.lazy(() =>
  import("./teacher-chat/TeacherChat.jsx").then(({ TeacherChat }) => ({
    default: TeacherChat,
  })),
);

const guides = [
  [
    "论文",
    "请进入「论文成果」页面，新建论文工作稿，填写论文信息并上传材料。核对内容后正式提交，即可进入审核流程。",
  ],
  [
    "竞赛",
    "请进入「竞赛与获奖」页面，创建竞赛申报工作稿，填写竞赛名称、主办方、奖项、获奖日期、团队成员与本人角色，并上传获奖证书或填写公示链接后提交。",
  ],
  [
    "学术交流",
    "请进入「学术交流」页面，填写会议或实践项目名称、日期，明确选择参与方式（参会、作报告、展示海报或承担具体实践任务）并上传对应证明后提交。",
  ],
  [
    "审核",
    "在材料详情中查看每次提交和审核记录。如被退回，请按补正意见修改后重新提交。有审核权限的用户可在审核页面查看任务进度、材料和报告。",
  ],
  [
    "任务",
    "请进入「培养任务」查看已发布任务、统计周期与截止时间。选择对应任务后填写年度报告，并在截止前正式提交。",
  ],
];

function Bubble({ role, text }) {
  const node = useRef(null);
  useLayoutEffect(() => {
    if (role === "assistant")
      node.current.replaceChildren(renderMarkdown(assistantText(text)));
  }, [role, text]);
  return (
    <div ref={node} className={`bubble ${role}`}>
      {role === "user" ? text : null}
    </div>
  );
}

export function AgentChat({ hideForStudents = false }) {
  const host = useRef(null);
  const input = useRef(null);
  const launcher = useRef(null);
  const guideContent = useRef(null);
  const [shadow, setShadow] = useState(null);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [messages, setMessages] = useState([]);
  const [hidden, setHidden] = useState(hideForStudents);
  const [teacherSession, setTeacherSession] = useState(null);
  const [wide, setWide] = useState(false);

  useLayoutEffect(() => {
    if (hidden) return;
    const element = host.current;
    setShadow(element.shadowRoot || element.attachShadow({ mode: "open" }));
    const receive = (event) => {
      const text = event.detail?.content;
      if (typeof text === "string")
        setMessages((previous) => [...previous, { role: "assistant", text }]);
    };
    element.addEventListener("agent:reply", receive);
    return () => element.removeEventListener("agent:reply", receive);
  }, [hidden]);

  useLayoutEffect(() => {
    const sessionChanged = (event) => {
      const next = event.detail;
      const role = next?.user?.role;
      setHidden(hideForStudents && (!role || role === "student"));
      const canAsk = ["teacher", "manager"].includes(role);
      setTeacherSession(canAsk ? next : null);
      setDraft("");
      setMessages([]);
      if (!next?.initial) setOpen(false);
      setWide(false);
    };
    window.addEventListener("innograd:session", sessionChanged);
    return () => window.removeEventListener("innograd:session", sessionChanged);
  }, [hideForStudents]);

  useLayoutEffect(() => {
    if (guideContent.current && open)
      guideContent.current.scrollTop = guideContent.current.scrollHeight;
  }, [messages, open]);

  useEffect(() => {
    if (!teacherSession) return;
    const collapse = () => setOpen(false);
    window.addEventListener("innograd:open-portrait", collapse);
    return () => window.removeEventListener("innograd:open-portrait", collapse);
  }, [teacherSession]);

  useEffect(() => {
    if (open) input.current?.focus();
    else setWide(false);
  }, [open, teacherSession]);

  const toggle = useCallback(() => {
    if (open) launcher.current?.focus();
    setOpen((value) => !value);
  }, [open]);

  function submit(value) {
    const text = value.trim();
    if (!text) return;
    const guide = guides.find(([keyword]) => text.includes(keyword));
    const reply = guide
      ? `使用指引\n${guide[1]}`
      : "这里提供操作指引。你可以询问如何提交材料、查看审核进度或查找培养任务。";
    setMessages((previous) => [
      ...previous,
      { role: "user", text },
      { role: "assistant", text: reply },
    ]);
    setDraft("");
    input.current?.focus();
  }

  function enter(event) {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      submit(draft);
    }
  }

  if (hidden) return null;
  return (
    <div
      id="innograd-agent"
      ref={host}
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) {
          event.stopPropagation();
          toggle();
        }
      }}
    >
      {shadow &&
        createPortal(
          <>
            <style>{styles}</style>
            <section
              className={`panel ${teacherSession ? "teacher-panel" : ""} ${teacherSession && wide ? "is-wide" : ""}`}
              id="agent-panel"
              role="dialog"
              aria-label="InnoGrad Agent 对话"
              hidden={!open}
            >
              {teacherSession ? (
                <React.Suspense fallback={<p role="status">正在加载对话…</p>}>
                  <TeacherChat
                    session={teacherSession}
                    open={open}
                    wide={wide}
                    onWidthChange={setWide}
                    onClose={toggle}
                  />
                </React.Suspense>
              ) : (
                <>
                  <header>
                    <div className="mark">✦</div>
                    <div>
                      <strong>InnoGrad 使用指南</strong>
                      <small>你的研究生成长助手</small>
                    </div>
                    <button
                      onClick={toggle}
                      className="close"
                      aria-label="收起对话"
                    >
                      ×
                    </button>
                  </header>
                  <div className="content" ref={guideContent}>
                    <div hidden={messages.length > 0} className="welcome">
                      <h2>
                        你好，
                        <br />
                        有什么可以帮你？
                      </h2>
                      <p>选择一个问题，查看操作步骤。</p>
                      <div className="suggestions">
                        {[
                          "如何提交论文材料？",
                          "如何登记竞赛与获奖？",
                          "如何填报学术交流记录？",
                          "在哪里查看审核进度？",
                          "如何查看我的培养任务？",
                        ].map((question) => (
                          <button
                            type="button"
                            key={question}
                            onClick={() => submit(question)}
                          >
                            {question}
                            <span>↗</span>
                          </button>
                        ))}
                      </div>
                    </div>
                    <div
                      className="messages"
                      role="log"
                      aria-label="聊天消息"
                      aria-live="polite"
                    >
                      {messages.map((message, index) => (
                        <Bubble key={index} {...message} />
                      ))}
                    </div>
                  </div>
                  <footer>
                    <form
                      onSubmit={(event) => {
                        event.preventDefault();
                        submit(draft);
                      }}
                    >
                      <textarea
                        ref={input}
                        value={draft}
                        onChange={(event) => setDraft(event.target.value)}
                        onKeyDown={enter}
                        aria-label="输入消息"
                        placeholder="输入你的问题…"
                        maxLength="2000"
                        rows="1"
                      />
                      <button
                        className="send"
                        aria-label="发送消息"
                        disabled={!draft.trim()}
                      >
                        <svg viewBox="0 0 24 24">
                          <path d="m5 12 7-7 7 7M12 5v15" />
                        </svg>
                      </button>
                    </form>
                    <div className="note">
                      仅提供操作指引，无法查询个人数据或代办任务。
                    </div>
                  </footer>
                </>
              )}
            </section>
            <button
              ref={launcher}
              onClick={toggle}
              className="launcher"
              aria-label={open ? "收起 Agent 助手" : "打开 Agent 助手"}
              aria-expanded={open}
              aria-controls="agent-panel"
            >
              <svg viewBox="0 0 24 24">
                <path d="M20 11.5a8.5 8.5 0 0 1-8.5 8.5H4l1-4A8.5 8.5 0 1 1 20 11.5Z" />
                <path d="M8 10h8M8 14h5" />
              </svg>
            </button>
          </>,
          shadow,
        )}
    </div>
  );
}
