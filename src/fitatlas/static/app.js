const titles = { chat: "知识问答", search: "检索调试", import: "导入素材", library: "知识库" };
let conversationId = null;

function textNode(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.textContent = text;
  return node;
}

function showView(name) {
  document.querySelectorAll(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === name));
  document.querySelectorAll(".view").forEach((view) => view.classList.toggle("active", view.id === `view-${name}`));
  document.querySelector("#view-title").textContent = titles[name];
  if (name === "library") loadLibrary();
}

document.querySelectorAll(".nav-item").forEach((item) => item.addEventListener("click", () => showView(item.dataset.view)));

document.querySelector("#file").addEventListener("change", (event) => {
  const label = document.querySelector(".file-drop strong");
  label.textContent = event.target.files[0]?.name || "选择素材文件";
});

document.querySelector("#upload-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const status = document.querySelector("#upload-status");
  const button = event.target.querySelector("button[type=submit]");
  status.textContent = "正在上传…";
  button.disabled = true;
  try {
    const response = await fetch("/api/v1/documents", { method: "POST", body: new FormData(event.target) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "上传失败");
    status.textContent = `已进入处理队列 · ${data.job_id.slice(0, 8)}`;
    pollJob(data.job_id, status);
    event.target.reset();
  } catch (error) { status.textContent = error.message; status.className = "error"; }
  finally { button.disabled = false; }
});

async function pollJob(jobId, target) {
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const response = await fetch(`/api/v1/ingestion-jobs/${jobId}`);
    if (!response.ok) return;
    const job = await response.json();
    target.textContent = `${job.status} · ${job.stage}`;
    if (job.status === "succeeded") { target.textContent = "入库完成，可以开始检索。"; return; }
    if (job.status === "failed") { target.textContent = `处理失败：${job.error}`; target.className = "error"; return; }
  }
}

document.querySelector("#search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const target = document.querySelector("#search-results");
  target.replaceChildren(textNode("p", "muted", "正在执行混合检索…"));
  try {
    const response = await fetch("/api/v1/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ query: document.querySelector("#search-query").value }) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "检索失败");
    target.replaceChildren();
    if (!data.results.length) target.append(textNode("p", "muted", "没有找到相关片段。"));
    data.results.forEach((hit, index) => {
      const row = document.createElement("article"); row.className = "result"; row.style.animationDelay = `${index * 35}ms`;
      row.append(textNode("div", "result-rank", `S${index + 1}`));
      const body = document.createElement("div"); body.append(textNode("h3", "", hit.citation.title), textNode("p", "", hit.content));
      const meta = textNode("div", "result-meta", `RRF ${hit.score.toFixed(4)}\nVECTOR ${hit.vector_rank ?? "—"}\nKEYWORD ${hit.keyword_rank ?? "—"}`);
      row.append(body, meta); target.append(row);
    });
  } catch (error) { target.replaceChildren(textNode("p", "error", error.message)); }
});

document.querySelectorAll("[data-question]").forEach((button) => button.addEventListener("click", () => {
  document.querySelector("#chat-query").value = button.dataset.question;
  document.querySelector("#chat-form").requestSubmit();
}));

document.querySelector("#chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = document.querySelector("#chat-query"); const query = input.value.trim(); if (!query) return;
  document.querySelector("#chat-empty").hidden = true; input.value = "";
  const conversation = document.querySelector("#conversation");
  conversation.append(textNode("div", "message user", query));
  const answer = textNode("div", "message assistant", ""); conversation.append(answer);
  try {
    const response = await fetch("/api/v1/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ query, conversation_id: conversationId }) });
    if (!response.ok) throw new Error((await response.json()).detail || "问答失败");
    const reader = response.body.getReader(); const decoder = new TextDecoder(); let buffer = "";
    while (true) {
      const { value, done } = await reader.read(); if (done) break; buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split(/\r?\n\r?\n/); buffer = blocks.pop();
      blocks.forEach((block) => {
        const eventName = block.match(/^event: (.+)\r?$/m)?.[1];
        const data = block.split(/\r?\n/).filter((line) => line.startsWith("data: ")).map((line) => line.slice(6)).join("\n");
        if (eventName === "token") answer.textContent += data;
        if (eventName === "meta") {
          const meta = JSON.parse(data); conversationId = meta.conversation_id;
          if (meta.medical_notice) answer.before(textNode("div", "notice", "安全提示：此回答不是医疗诊断；持续疼痛或受伤请咨询合格专业人员。"));
          if (meta.citations.length) {
            const list = document.createElement("div"); list.className = "citation-list";
            meta.citations.forEach((citation) => {
              const link = textNode("a", "citation", `[${citation.id}] ${citation.title} · ${citation.platform}${citation.page_number ? ` · 第 ${citation.page_number} 页` : ""}`);
              link.href = citation.original_url || "#"; if (citation.original_url) link.target = "_blank"; list.append(link);
            }); answer.after(list);
          }
        }
        if (eventName === "error") answer.append(textNode("span", "error", JSON.parse(data).detail));
      });
    }
  } catch (error) { answer.textContent = error.message; answer.classList.add("error"); }
  answer.scrollIntoView({ behavior: "smooth", block: "end" });
});

async function loadLibrary() {
  const target = document.querySelector("#library-list"); target.replaceChildren(textNode("p", "muted", "正在加载…"));
  try {
    const response = await fetch("/api/v1/documents"); const documents = await response.json(); if (!response.ok) throw new Error("加载失败");
    target.replaceChildren();
    if (!documents.length) target.append(textNode("p", "muted", "知识库还是空的，请先导入第一份素材。"));
    documents.forEach((item) => {
      const row = documentNode(item); target.append(row);
    });
  } catch (error) { target.replaceChildren(textNode("p", "error", error.message)); }
}

function documentNode(item) {
  const row = document.createElement("div"); row.className = "library-row";
  const title = document.createElement("div"); title.append(textNode("strong", "", item.title), textNode("small", "", item.filename));
  const source = textNode("span", "", `${item.platform}${item.author ? ` · ${item.author}` : ""}`);
  const badge = textNode("span", `badge ${item.status}`, item.status);
  row.append(title, source, badge, textNode("span", "muted", new Date(item.created_at).toLocaleDateString("zh-CN"))); return row;
}

document.querySelector("#refresh-library").addEventListener("click", loadLibrary);
