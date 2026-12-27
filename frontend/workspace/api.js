export function workspaceClient(api, sessionSignal, randomId) {
  const writeKeys = new Map();

  async function call(name, args = {}, signal = sessionSignal) {
    sessionSignal.throwIfAborted();
    const result = await api("/workspace/mcp", {
      method: "POST",
      body: JSON.stringify({ name, arguments: args }),
      signal,
    });
    sessionSignal.throwIfAborted();
    if (!result || result.detail || Array.isArray(result))
      throw new Error("暂时无法读取工作台数据，请刷新后重试。");
    if (
      ["list_jobs", "list_review_operations"].includes(name) &&
      !Array.isArray(result.items)
    )
      throw new Error("未收到任务列表，请刷新后重试。");
    if (name === "get_upload" && !Array.isArray(result.files))
      throw new Error("未收到文件清单，请重试。");
    if (
      name === "get_job" &&
      (result.job_id !== args.job_id || !Array.isArray(result.items))
    )
      throw new Error("未收到任务详情，请刷新后重试。");
    if (name === "prepare_upload" && !result.upload_id)
      throw new Error("未收到收件编号，请重试。");
    if (name === "start_intake" && !result.job_id)
      throw new Error("未收到任务编号，请重试。");
    return result;
  }

  async function write(name, args = {}, operation = JSON.stringify(args)) {
    const key = `${name}:${operation}`;
    if (!writeKeys.has(key)) writeKeys.set(key, randomId());
    try {
      const result = await call(name, {
        ...args,
        idempotency_key: writeKeys.get(key),
      });
      writeKeys.delete(key);
      return result;
    } catch (error) {
      // An ambiguous delivery should be replayed with the same key.
      if (error.status && error.status < 500 && error.status !== 429)
        writeKeys.delete(key);
      throw error;
    }
  }

  function upload(uploadId, file, key) {
    const body = new FormData();
    // Directory inputs can otherwise send a path as the multipart filename.
    body.append("file", file, file.name);
    return api(`/intake/${encodeURIComponent(uploadId)}/files`, {
      method: "POST",
      body,
      key,
      signal: sessionSignal,
    });
  }

  return { call, write, upload, randomId };
}
