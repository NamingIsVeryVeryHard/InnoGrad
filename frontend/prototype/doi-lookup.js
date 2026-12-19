export function bindDoiLookup(form) {
  const doi = form.querySelector('input[name="doi"]');
  if (!doi || form.querySelector("[data-doi-lookup]")) return;

  const row = document.createElement("div");
  row.className = "full";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "linkbtn";
  button.dataset.doiLookup = "";
  button.textContent = "用 Crossref 核对 DOI";
  const status = document.createElement("div");
  status.setAttribute("role", "status");
  row.append(button, status);
  const anchor = form.querySelector('input[name="article_url"]') || doi;
  (anchor.closest("label") || anchor).after(row);

  let request;
  doi.addEventListener("input", () => {
    request?.abort();
    request = null;
    button.disabled = false;
    status.textContent = "";
  });

  button.addEventListener("click", async () => {
    const value = doi.value.trim();
    if (!value) {
      status.textContent = "请先填写 DOI。";
      return;
    }
    const controller = new AbortController();
    request = controller;
    const timer = setTimeout(() => controller.abort(), 8000);
    button.disabled = true;
    status.textContent = "正在查询 Crossref…";
    let message = "暂未查到题目，可继续填写并提交。";
    try {
      const response = await fetch(
        "/api/v1/doi-lookup?" + new URLSearchParams({ doi: value }),
        {
          signal: controller.signal,
          cache: "no-store",
          credentials: "same-origin",
        },
      );
      if (response.status === 422) {
        message = "请检查 DOI 格式，例如 10.1038/nature12373。";
      } else if (response.ok) {
        const { title } = await response.json();
        if (title) message = "Crossref 收录题目：" + title;
      }
    } catch {
      message = "查询暂时不可用，可继续填写并提交。";
    } finally {
      clearTimeout(timer);
      if (controller === request) {
        request = null;
        button.disabled = false;
        status.textContent = doi.value.trim() === value ? message : "";
      }
    }
  });
}
