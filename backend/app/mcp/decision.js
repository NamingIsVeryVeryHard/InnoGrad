const page = document.querySelector("main");
const buttons = page.querySelectorAll("button");
const statusLine = page.querySelector('[role="status"]');

async function decide(event) {
  const decision = event.currentTarget.value;
  for (const button of buttons) button.disabled = true;
  statusLine.textContent = "正在处理…";
  try {
    const response = await fetch("/api/v1/mcp/confirmations/" + page.dataset.id, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": page.dataset.csrf },
      body: JSON.stringify({ decision }),
    });
    const result = await response.json();
    if (!response.ok) {
      statusLine.textContent = typeof result.detail === "string" ? result.detail : "操作失败，请刷新后核对记录。";
      return;
    }
    page.querySelector("pre").textContent = JSON.stringify(result, null, 2);
    statusLine.textContent = { approved: "已执行", declined: "已拒绝", expired: "确认请求已过期" }[result.status];
  } catch {
    statusLine.textContent = "连接中断，请刷新页面查看最新结果。";
  }
}

for (const button of buttons) button.addEventListener("click", decide);
