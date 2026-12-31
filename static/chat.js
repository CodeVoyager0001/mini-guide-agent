const API = "/api/v1";

const state = {
  token: localStorage.getItem("mini_token") || "",
  sessionId: "",
  attachment: null,
};

const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const response = await fetch(API + path, { ...options, headers });
  if (response.status === 401) {
    logout();
    throw new Error("登录已失效");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.message || "请求失败");
  return body;
}

function elem(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/* ---------- 登录 / 会话 ---------- */

async function login() {
  $("login-error").textContent = "";
  try {
    const body = await api("/auth/login", {
      method: "POST",
      body: JSON.stringify({
        username: $("login-username").value.trim(),
        password: $("login-password").value,
      }),
    });
    state.token = body.token;
    if (body.account.role !== "user") {
      await api("/auth/logout", {method:"POST"});
      state.token = "";
      throw new Error("商家与管理员请使用 /ops/ 运营端登录");
    }
    localStorage.setItem("mini_token", body.token);
    $("who").textContent = body.account.display_name;
    $("login").classList.add("hidden");
    $("shell").classList.remove("hidden");
    await loadSessions();
  } catch (error) {
    $("login-error").textContent = error.message;
  }
}

function logout() {
  if (state.token) fetch(API + "/auth/logout", { method: "POST", keepalive: true, headers: { Authorization: "Bearer " + state.token } }).catch(() => {});
  localStorage.removeItem("mini_token");
  state.token = "";
  location.reload();
}

async function loadSessions() {
  const query = $("find-session").value.trim();
  const body = await api("/agent/sessions?q=" + encodeURIComponent(query));
  if ($("find-session").value.trim() !== query) return;
  const list = $("session-list");
  list.innerHTML = "";
  for (const session of body.items) {
    const button = elem("button", "session-item", (session.pinned_at ? "置顶 · " : "") + (session.title || session.session_id));
    if (session.session_id === state.sessionId) button.classList.add("active");
    button.onclick = () => selectSession(session.session_id, session.title);
    list.appendChild(button);
  }
  if (!state.sessionId && body.items.length) {
    await selectSession(body.items[0].session_id, body.items[0].title);
  }
  if (!query && !body.items.length) await newSession();
}

async function newSession() {
  if ($("send").disabled) return;
  $("find-session").value = "";
  const body = await api("/agent/sessions", {
    method: "POST",
    body: JSON.stringify({ title: "导购会话 " + new Date().toLocaleTimeString() }),
  });
  await selectSession(body.session_id, body.title);
}

async function selectSession(sessionId, title) {
  if ($("send").disabled) return;
  document.querySelector(".sidebar").classList.remove("expanded");
  clearAttachment();
  state.sessionId = sessionId;
  $("session-title").textContent = title || sessionId;
  $("messages").innerHTML = "";
  document.querySelectorAll(".session-item").forEach((node) => node.classList.remove("active"));
  const result = await api("/agent/sessions/" + sessionId);
  if (state.sessionId !== sessionId) return;
  state.pinned = !!result.session.pinned_at;
  $("pin").textContent = state.pinned ? "取消置顶" : "置顶";
  const replies = new Map(result.runs.map(r => [r.run_id, r]));
  for (const message of result.messages) {
    const node = addMessage("user", message.content);
    for (const attachment of message.attachments || []) {
      if (!attachment.file_id) continue;
      fetch(API + "/files/" + encodeURIComponent(attachment.file_id), {headers: {Authorization: "Bearer " + state.token}})
        .then(res => res.ok ? res.blob() : null).then(blob => { if (blob) showThumb(node, blob); }).catch(() => {});
    }
    const run = replies.get(message.run_id);
    if (!run) continue;
    const reply = addMessage("assistant", run.content || "处理中");
    for (const block of run.blocks) renderCards(reply, block);
    renderFollowups(reply, run.followups);
  }
  if (!result.messages.length) {
    const welcome = addMessage("assistant", "想找什么商品？可以告诉我预算、用途，或上传一张图片。");
    renderFollowups(welcome, ["500 元内的通勤跑鞋", "对比两款手机", "有哪些优惠券"]);
  }
  $("messages").scrollTop = $("messages").scrollHeight;
  loadSessions().catch(() => {});
}

/* ---------- SSE 对话 ---------- */

function addMessage(role, text) {
  const node = elem("div", `msg ${role}`);
  node.appendChild(elem("div", "body", text || ""));
  $("messages").appendChild(node);
  $("messages").scrollTop = $("messages").scrollHeight;
  return node;
}

function renderCards(container, block) {
  if (block.type !== "product_cards") {
    const target = block.action?.target || ({cart_state:"cart", order_summary:"orders"})[block.type];
    if (target && pages[target]) container.append(action(block.action?.label || pages[target], () => showPage(target)));
    return;
  }
  if (block.subject) container.appendChild(elem("h4", "", block.subject + "的推荐"));
  const grid = elem("div", "cards");
  for (const item of block.items || []) {
    const card = elem("div", "card");
    const image = document.createElement("img");
    image.src = item.image_url;
    image.alt = item.name;
    image.loading = "lazy";
    const meta = elem("div", "meta");
    meta.appendChild(elem("div", "", item.name));
    meta.appendChild(elem("div", "price", `¥${item.price}`));
    if (item.matched_spec) {
      meta.appendChild(elem("div", "", item.matched_spec + " · 剩 " + item.stock + " 件"));
    }
    if (item.color_unverified) meta.appendChild(elem("div", "", "配色待确认"));
    meta.append(action("选择规格", () => showPage("detail", item.product_id, item.matched_spec ? item : null)));
    card.appendChild(image);
    card.appendChild(meta);
    grid.appendChild(card);
  }
  container.appendChild(grid);
}

function renderFollowups(container, followups) {
  if (!followups || !followups.length) return;
  const row = elem("div", "followups");
  for (const text of followups) {
    const button = elem("button", "", text);
    button.onclick = () => {
      $("input").value = text;
      send();
    };
    row.appendChild(button);
  }
  container.appendChild(row);
}

function parseSseBlock(block) {
  let event = "message";
  const dataLines = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event: ")) event = line.slice(7).trim();
    else if (line.startsWith("data: ")) dataLines.push(line.slice(6));
  }
  if (!dataLines.length) return null;
  try {
    return { event, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return null;
  }
}

function showThumb(node, blob) {
  const image = elem("img", "thumb");
  const url = URL.createObjectURL(blob);
  image.onload = image.onerror = () => URL.revokeObjectURL(url);
  image.src = url;
  node.append(image);
}

async function send() {
  if ($("send").disabled) return;
  const input = $("input");
  const content = input.value.trim();
  if (!content && !state.attachment) return;
  if (!state.sessionId) await newSession();

  const attachments = state.attachment ? [{ file_id: state.attachment.file_id }] : [];
  const userNode = addMessage("user", content || "（图片）帮我找同款");
  if (state.attachment) showThumb(userNode, state.attachment.preview);

  input.value = "";
  $("send").disabled = true;
  $("status").textContent = "思考中…";
  clearAttachment();

  const assistant = addMessage("assistant", "");
  const bodyNode = assistant.querySelector(".body");
  const steps = elem("div", "steps");
  assistant.insertBefore(steps, bodyNode);
  const stepNodes = new Map();
  let answer = "";

  try {
    const response = await fetch(`${API}/agent/sessions/${state.sessionId}/messages:stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}` },
      body: JSON.stringify({
        client_message_id: crypto.randomUUID(),
        content: content || "帮我找同款",
        attachments,
      }),
    });
    if (response.status === 401) return logout();
    if (!response.ok || !response.body) throw new Error("流式请求失败");

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index = buffer.indexOf("\n\n");
      while (index >= 0) {
        const frame = parseSseBlock(buffer.slice(0, index));
        buffer = buffer.slice(index + 2);
        index = buffer.indexOf("\n\n");
        if (!frame) continue;
        const { event, data } = frame;
        if (event === "message_start") {
          state.run = data.run_id;
          $("stop").classList.remove("hidden");
        } else if (event === "status") {
          $("status").textContent = data.text || "";
        } else if (event === "thinking_delta") {
          const step = data.step || {};
          let node = stepNodes.get(step.id);
          if (!node) {
            node = elem("div", "step");
            steps.appendChild(node);
            stepNodes.set(step.id, node);
          }
          node.textContent = `${step.title}${step.status === "done" ? " ✓" : "…"}`;
          if (step.status === "done") node.classList.add("done");
          else node.classList.remove("done");
        } else if (event === "text_delta") {
          answer += data.delta || "";
          bodyNode.textContent = answer;
        } else if (event === "block_delta") {
          renderCards(assistant, data.block);
        } else if (event === "message_end") {
          $("status").textContent = "";
          bodyNode.textContent = data.content || answer;
          renderFollowups(assistant, data.followups);
          const actions = elem("div", "msg-actions");
          const speak = elem("button", "", "朗读");
          speak.onclick = () => speakText(data.content || answer);
          actions.appendChild(speak);
          assistant.appendChild(actions);
        }
        $("messages").scrollTop = $("messages").scrollHeight;
      }
    }
  } catch (error) {
    bodyNode.textContent = `出错了：${error.message}`;
    $("status").textContent = "";
  } finally {
    $("send").disabled = false;
    state.run = "";
    $("stop").classList.add("hidden");
    loadSessions().catch(() => {});
  }
}

/* ---------- 图片上传 / 语音 ---------- */

async function uploadImage(file) {
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(`${API}/files`, {
    method: "POST",
    headers: { Authorization: `Bearer ${state.token}` },
    body: form,
  });
  const body = await response.json();
  if (!response.ok) throw new Error(body.message || "上传失败");
  state.attachment = { ...body, preview: file };
  const chip = $("attachment-chip");
  chip.classList.remove("hidden");
  chip.textContent = `已选择图片：${file.name}（发送后将走以图找同款）  `;
  const remove = elem("button", "", "移除");
  remove.onclick = clearAttachment;
  chip.appendChild(remove);
}

function clearAttachment() {
  state.attachment = null;
  $("attachment-chip").classList.add("hidden");
  $("attachment-chip").textContent = "";
  $("file-input").value = "";
}

function speakText(text) {
  if (!window.speechSynthesis || !text) return;
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "zh-CN";
  speechSynthesis.cancel();
  speechSynthesis.speak(utterance);
}

function startVoiceInput() {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) {
    $("status").textContent = "当前浏览器不支持语音识别";
    return;
  }
  const recognition = new Recognition();
  recognition.lang = "zh-CN";
  recognition.interimResults = false;
  $("status").textContent = "正在听…";
  recognition.onresult = (event) => {
    $("input").value = event.results[0][0].transcript;
    $("status").textContent = "";
  };
  recognition.onerror = () => { $("status").textContent = "语音识别失败"; };
  recognition.start();
}

/* ---------- 事件绑定 / 启动 ---------- */

$("menu").onclick = () => document.querySelector(".sidebar").classList.toggle("expanded");
$("find-session").oninput = () => loadSessions().catch(() => {});
$("stop").onclick = () => state.run && api("/agent/runs/" + state.run + ":cancel", {method: "POST"});
$("pin").onclick = async () => {
  if (!state.sessionId || $("send").disabled) return;
  await api("/agent/sessions/" + state.sessionId + ":pin", {method:"POST",body:JSON.stringify({pinned:!state.pinned})});
  state.pinned = !state.pinned;
  $("pin").textContent = state.pinned ? "取消置顶" : "置顶";
  await loadSessions();
};
$("delete-session").onclick = async () => {
  if (!state.sessionId || $("send").disabled || !confirm("确定删除当前会话？")) return;
  await api("/agent/sessions/" + state.sessionId, {method: "DELETE"});
  state.sessionId = "";
  $("find-session").value = "";
  await loadSessions();
};
$("login-btn").onclick = login;
$("login-password").addEventListener("keydown", (event) => { if (event.key === "Enter") login(); });
$("new-session").onclick = newSession;
$("logout").onclick = logout;
$("send").onclick = send;
$("mic").onclick = startVoiceInput;
$("input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    send();
  }
});
$("file-input").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  try { await uploadImage(file); } catch (error) { $("status").textContent = error.message; }
});

(async function boot() {
  if (!state.token) return;
  try {
    const me = await api("/auth/me");
    $("who").textContent = me.account.display_name;
    $("login").classList.add("hidden");
    $("shell").classList.remove("hidden");
    await loadSessions();
  } catch {
    /* 401 已在 api() 内处理 */
  }
})();
