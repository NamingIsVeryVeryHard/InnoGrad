import React, { useRef, useState } from "react";
import { droppedFiles, pickedFiles } from "./files.js";
import { batchLimit, useIntakeBatch } from "./useIntakeBatch.js";

const purposes = {
  auto: "自动识别",
  student_records: "整理学生档案",
  paper: "创建或补充论文草稿",
  preview: "仅预览材料",
};

function inferPurpose(text, role) {
  if (/预览|看看|不要|别入库|只分析|不入库|仅分析/.test(text)) return "preview";
  if (role === "student" && /论文|稿件/.test(text)) return "paper";
  if (role === "manager" && /档案|建档|名单/.test(text))
    return "student_records";
  return "auto";
}

function FilePicker({ locked, addFiles, setReading, setError }) {
  const [dragging, setDragging] = useState(false);
  const filePicker = useRef(null);
  const folderPicker = useRef(null);

  function choose(event) {
    addFiles(pickedFiles(event.currentTarget.files));
    event.currentTarget.value = "";
  }

  async function drop(event) {
    event.preventDefault();
    setDragging(false);
    if (locked) return;
    setReading(true);
    try {
      const files = await droppedFiles(event.dataTransfer);
      if (files.length) addFiles(files);
      else setError("没有读到文件，请重新选择。");
    } catch {
      setError("无法读取拖入的材料，请使用选择文件或文件夹。");
    } finally {
      setReading(false);
    }
  }

  return (
    <div
      className={`mcp-workspace__drop${dragging ? " is-dragging" : ""}`}
      onDragOver={(event) => {
        if (!Array.from(event.dataTransfer.types).includes("Files")) return;
        event.preventDefault();
        if (!locked) setDragging(true);
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget))
          setDragging(false);
      }}
      onDrop={drop}
    >
      <p>拖入文件或文件夹，也可以粘贴图片</p>
      <input
        ref={filePicker}
        aria-label="上传文件"
        type="file"
        multiple
        hidden
        onChange={choose}
        disabled={locked}
      />
      <input
        ref={folderPicker}
        aria-label="上传文件夹"
        type="file"
        multiple
        webkitdirectory=""
        hidden
        onChange={choose}
        disabled={locked}
      />
      <div className="mcp-workspace__actions">
        <button
          type="button"
          disabled={locked}
          onClick={() => filePicker.current.click()}
        >
          选择文件
        </button>
        <button
          type="button"
          disabled={locked}
          onClick={() => folderPicker.current.click()}
        >
          选择文件夹
        </button>
      </div>
      <small>支持 Excel、CSV、PDF、DOCX、JPG、PNG</small>
    </div>
  );
}

export function IntakeComposer({ client, role, onStarted, onStatusRequest }) {
  const [purpose, setPurpose] = useState("auto");
  const [instructions, setInstructions] = useState("");
  const [reading, setReading] = useState(false);
  const {
    entries,
    busy,
    error,
    message,
    delivered,
    retryOnly,
    addFiles,
    remove,
    send,
    setError,
    setMessage,
  } = useIntakeBatch(client, (result, remaining) => {
    if (!remaining) setInstructions("");
    onStarted(result, remaining);
  });
  const selectedPurpose =
    purpose === "auto" ? inferPurpose(instructions, role) : purpose;
  const locked = busy || reading;

  function submit(event) {
    event.preventDefault();
    if (locked) return;
    if (entries.length) return void send(selectedPurpose);
    if (/待办|待处理|进度|任务/.test(instructions)) {
      onStatusRequest(/待办|待处理/.test(instructions));
      setMessage("已切换到任务列表。");
    } else {
      setMessage("请添加材料，或打开未完成的任务回复问题。");
    }
  }

  function submitLabel() {
    if (reading) return "正在读取文件…";
    if (busy) return "正在投递…";
    if (retryOnly) return "重试上传";
    if (entries.length > batchLimit) return `投递前 ${batchLimit} 个文件`;
    if (!entries.length && instructions.trim()) return "发送说明";
    return "投递材料";
  }

  return (
    <section className="mcp-workspace__composer" aria-labelledby="mcp-receive">
      <h3 id="mcp-receive" tabIndex={-1}>
        交给 Agent
      </h3>
      <form
        onSubmit={submit}
        onPaste={(event) => {
          if (!locked && event.clipboardData.files.length) {
            event.preventDefault();
            addFiles(pickedFiles(event.clipboardData.files));
          }
        }}
      >
        <FilePicker
          locked={locked}
          addFiles={addFiles}
          setReading={setReading}
          setError={setError}
        />

        {!!entries.length && (
          <div className="mcp-workspace__staged">
            <p>
              {entries.length} 个文件 · 已上传 {delivered} 个
            </p>
            {entries.length > batchLimit && (
              <p>每批最多投递 {batchLimit} 个文件，其余文件将保留在这里。</p>
            )}
            {busy && (
              <progress
                aria-label="文件上传进度"
                max={Math.min(entries.length, batchLimit)}
                value={delivered}
              />
            )}
            <ul>
              {entries.map(({ path, key, uploading, fileId, error: issue }) => (
                <li key={key}>
                  <div>
                    <strong>{path}</strong>
                    <small className={issue ? "mcp-workspace__error" : ""}>
                      {issue ||
                        (uploading ? "正在上传" : fileId ? "已上传" : "待上传")}
                    </small>
                  </div>
                  <button
                    type="button"
                    aria-label={`移除 ${path}`}
                    disabled={locked}
                    onClick={() => remove(key)}
                  >
                    移除
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
        <label className="mcp-workspace__field">
          处理方式
          <select
            value={purpose}
            disabled={busy}
            onChange={(event) => setPurpose(event.target.value)}
          >
            <option value="auto">{purposes.auto}</option>
            {role === "manager" && (
              <option value="student_records">
                {purposes.student_records}
              </option>
            )}
            {role === "student" && (
              <option value="paper">{purposes.paper}</option>
            )}
            <option value="preview">{purposes.preview}</option>
          </select>
        </label>
        <label className="mcp-workspace__field">
          一句话说明（用于自动选择处理方式）
          <textarea
            rows={2}
            value={instructions}
            disabled={busy}
            maxLength={500}
            onChange={(event) => setInstructions(event.target.value)}
            placeholder={
              role === "student"
                ? "例如：帮我看看这篇论文"
                : "例如：仅预览这批材料"
            }
          />
        </label>
        {purpose === "auto" && selectedPurpose !== "auto" && (
          <p className="mcp-workspace__muted">
            按说明选择了「{purposes[selectedPurpose]}」。
          </p>
        )}
        <div className="mcp-workspace__actions">
          <button
            className="mcp-workspace__primary"
            type="submit"
            disabled={locked || (!entries.length && !instructions.trim())}
          >
            {submitLabel()}
          </button>
          {retryOnly && delivered > 0 && (
            <button
              type="button"
              disabled={locked}
              onClick={() => void send(selectedPurpose, true)}
            >
              先处理已上传文件
            </button>
          )}
        </div>
        <p className="mcp-workspace__feedback" role="status">
          {message}
        </p>
        {error && (
          <p className="mcp-workspace__error" role="alert">
            {error}
          </p>
        )}
      </form>
    </section>
  );
}
