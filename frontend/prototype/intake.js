import "./intake.css";

const states = {
  queued: "排队中",
  running: "处理中",
  needs_input: "待补充",
  done: "已处理",
  partial: "部分失败",
  failed: "处理失败",
  cancelled: "已取消",
  applied: "已登记",
  rolled_back: "已撤销",
};
const actions = {
  create: "待新增",
  update: "待补充",
  review: "待核对",
  duplicate: "重复材料",
  skip: "已跳过",
  applied: "已登记",
  rolled_back: "已撤销",
  failed: "处理失败",
};

function client(api, id, signal) {
  let grant;
  const keys = new Map();
  async function call(name, args = {}) {
    signal.throwIfAborted();
    if (!grant) {
      grant = await api("/mcp/tokens", {
        method: "POST",
        signal,
        body: JSON.stringify({
          client_id: "workbench",
          scopes: ["read", "write"],
        }),
      });
    }
    const response = await fetch("/mcp", {
      method: "POST",
      signal,
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + grant.access_token,
      },
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: id(),
        method: "tools/call",
        params: { name, arguments: args },
      }),
    });
    if (response.status === 401) {
      grant = null;
      throw Error("授权已过期，请重试。");
    }
    const { result, error, detail } = await response.json();
    const data = result?.structuredContent;
    if (!response.ok || !data || result.isError) {
      const reason = data?.detail ?? detail ?? error?.message;
      throw Error(
        typeof reason === "string"
          ? reason
          : "材料处理失败，请检查填写内容并重试。",
      );
    }
    return data;
  }
  function write(name, args) {
    const intent = JSON.stringify([name, args]);
    if (!keys.has(intent)) keys.set(intent, id());
    return call(name, { ...args, idempotency_key: keys.get(intent) });
  }
  signal.addEventListener("abort", () => {
    if (grant)
      api("/mcp/tokens/" + grant.token_id, { method: "DELETE" }).catch(
        () => {},
      );
  });
  return { call, write };
}

export function openIntake({ api, modal, esc, id, refresh }) {
  modal(
    "批量登记材料",
    `
    <div class="intake">
      <div class="actions"><button class="btn" data-history>历史任务</button></div>
      <p role="status"></p>
      <div data-view></div>
    </div>`,
  );
  const dialog = document.querySelector("#dialog");
  const root = dialog.querySelector(".intake");
  const view = root.querySelector("[data-view]");
  const status = root.querySelector("[role=status]");
  const controller = new AbortController();
  const { signal } = controller;
  const { call, write } = client(api, id, signal);
  const filenames = new Map();
  const purpose = "portfolio";
  let timer;
  let busy = false;
  function close() {
    clearTimeout(timer);
    controller.abort();
  }
  dialog.addEventListener("close", close, { once: true });

  async function run(operation) {
    if (busy || signal.aborted) return;
    busy = true;
    clearTimeout(timer);
    status.textContent = "正在读取…";
    root.setAttribute("aria-busy", "true");
    try {
      await operation();
      status.textContent = "";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      busy = false;
      root.removeAttribute("aria-busy");
    }
  }

  function button(parent, label, handler, primary = false) {
    const b = document.createElement("button");
    b.className = primary ? "btn primary" : "btn";
    b.type = "button";
    b.textContent = label;
    b.onclick = () => run(handler);
    parent.append(b);
  }

  function pages(offset, next, load) {
    const nav = document.createElement("div");
    nav.className = "actions";
    if (offset) button(nav, "上一页", () => load(offset - 20));
    if (next != null) button(nav, "下一页", () => load(next));
    view.append(nav);
  }

  async function history(offset = 0) {
    const page = await call("get_import_history", {
      offset,
      limit: 20,
    });
    view.innerHTML = `<form>
      <label>学生材料（PDF、Word、图片或表格）
        <input type="file" required multiple accept=".pdf,.docx,.png,.jpg,.jpeg,.xlsx,.csv">
      </label>
      <button class="btn primary">上传并预览</button>
    </form><h3>历史任务</h3>`;
    const form = view.querySelector("form");
    const input = form.querySelector("input");
    let uploadKey = id();
    input.onchange = () => {
      uploadKey = id();
    };
    form.onsubmit = (event) => {
      event.preventDefault();
      run(async () => {
        const files = Array.from(input.files);
        const { upload_id } = await call("prepare_upload", {
          idempotency_key: uploadKey,
        });
        const file_ids = [];
        for (const file of files) {
          status.textContent = "正在上传 " + file.name;
          const body = new FormData();
          body.append("file", file);
          const uploaded = await api("/intake/" + upload_id + "/files", {
            method: "POST",
            body,
            signal,
          });
          file_ids.push(uploaded.file_id);
        }
        const job = await write("start_intake", {
          upload_id,
          file_ids,
          purpose,
        });
        await detail(job.job_id);
      });
    };
    const entries = page.items.filter((job) => job.purpose === purpose);
    if (!entries.length)
      view.insertAdjacentHTML(
        "beforeend",
        "<p class='muted'>本页暂无相关任务。</p>",
      );
    for (const job of entries) {
      const date = new Date(job.created_at).toLocaleString("zh-CN");
      button(
        view,
        `${date} · ${job.file_count} 份 · ${states[job.status] || "等待处理"}`,
        () => detail(job.job_id),
      );
    }
    pages(offset, page.next_offset, history);
  }

  async function detail(job_id, offset = 0) {
    const job = await call("preview_import", {
      job_id,
      offset,
      limit: 20,
    });
    const pending = ["queued", "running"].includes(job.status);
    if (!pending && !filenames.has(job.upload_id)) {
      const upload = await call("get_upload", { upload_id: job.upload_id });
      filenames.set(
        job.upload_id,
        new Map(upload.files.map((f) => [f.file_id, f.name])),
      );
    }
    view.innerHTML = `<h3>${states[job.status] || "等待处理"} · ${job.processed_files} / ${job.file_count} 份</h3>`;
    button(view, "刷新进度", () => detail(job_id, offset));
    if (pending) {
      if (signal.aborted) return;
      timer = setTimeout(() => run(() => detail(job_id, offset)), 1500);
      return;
    }
    const change = { job_id, expected_version: job.version };
    async function update(name, args = {}) {
      await write(name, { ...change, ...args });
      await detail(job_id, offset);
    }
    if (
      job.next_action === "retry_items" ||
      (job.counts.failed && job.status === "needs_input")
    )
      button(view, "重试失败项", () => update("retry_items"));
    for (const item of job.items) {
      const section = document.createElement("section");
      view.append(section);
      material(section, item, update, filenames.get(job.upload_id));
    }
    pages(offset, job.next_offset, (cursor) => detail(job_id, cursor));
    const {
      create = 0,
      update: edits = 0,
      review = 0,
      duplicate = 0,
    } = job.counts;
    view.insertAdjacentHTML(
      "beforeend",
      `<p>新增 ${create} · 补充 ${edits} · 待核对 ${review} · 重复 ${duplicate}</p>`,
    );
    if (create + edits > 0 && !review)
      button(
        view,
        `确认登记 ${create + edits} 项`,
        async () => {
          await update("apply_import");
          await refresh();
        },
        true,
      );
  }

  function material(section, item, update, names) {
    const owners = (item.students || []).map(
      (s) => s.name + " · " + s.student_number,
    );
    const source = names.get(item.file_id || item.file_ids?.[0]);
    section.innerHTML = `<strong>${esc(item.title || source || "未识别材料")}</strong>
      ${source && item.title ? "<small>" + esc(source) + "</small>" : ""}
      <p>${actions[item.action]} ${esc(owners.join("、"))}</p>
      <p class="muted">${esc(item.reason || item.problem || "")}</p>`;
    if (item.evidence?.length) {
      const evidence = document.createElement("details");
      evidence.innerHTML = "<summary>原文依据</summary>";
      for (const citation of item.evidence) {
        const line = document.createElement("p");
        line.textContent = citation.quote;
        evidence.append(line);
      }
      section.append(evidence);
    }
    if (item.action !== "review") return;
    function resolve(change) {
      return update("resolve_conflicts", {
        resolutions: [{ key: item.key, ...change }],
      });
    }
    section.insertAdjacentHTML(
      "beforeend",
      `<form>
      <label>归属学号（合著请用逗号分隔）<input required name="numbers"></label>
      <button class="btn">确认归属</button></form>`,
    );
    const form = section.querySelector("form");
    for (const student of item.candidates) {
      button(section, student.name + " · " + student.student_number, () =>
        resolve({ student_numbers: [student.student_number] }),
      );
    }
    form.onsubmit = (event) => {
      event.preventDefault();
      const student_numbers = form.elements.numbers.value
        .trim()
        .split(/[,，、\s]+/);
      run(() => resolve({ student_numbers }));
    };
    button(section, "跳过此项", () => resolve({ skip: true }));
  }

  root.querySelector("[data-history]").onclick = () => run(() => history());
  return run(() => history());
}
