/**
 * Melies streamlined Web UI controller: SSE streaming chat, interactive Paris map updates,
 * slide-over preferences drawer, and Human-in-the-Loop ToolConfirmation modal.
 */

import { ParisMapController } from "/static/map.js";

const messagesEl = document.getElementById("messages");
const chatForm = document.getElementById("chat-form");
const chatInput = document.getElementById("chat-input");
const sendBtn = document.getElementById("btn-send");
const userIdInput = document.getElementById("user-id-input");
const prefBtn = document.getElementById("btn-preferences");
const closeDrawerBtn = document.getElementById("btn-close-drawer");
const drawerEl = document.getElementById("preferences-drawer");
const prefContentEl = document.getElementById("preferences-content");
const newSessionBtn = document.getElementById("btn-new-session");

const hitlModal = document.getElementById("hitl-modal");
const hitlHintEl = document.getElementById("hitl-hint");
const hitlPayloadEl = document.getElementById("hitl-payload");
const approveBtn = document.getElementById("btn-hitl-approve");
const rejectBtn = document.getElementById("btn-hitl-reject");

const mapController = new ParisMapController("paris-map", "map-provider-badge");

let currentSessionId = null;
let pendingConfirmation = null;

function getUserId() {
  return (userIdInput.value || "default").trim() || "default";
}

function renderSimpleMarkdown(text) {
  const escaped = String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
  return escaped
    .replace(/^###\s+(.+)$/gm, "<h3>$1</h3>")
    .replace(/^##\s+(.+)$/gm, "<h3>$1</h3>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*]+)\*/g, "<em>$1</em>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\n/g, "<br/>");
}

function appendMessage(role, initialText = "") {
  const article = document.createElement("article");
  article.className = `msg msg-${role}`;
  const roleLabel = document.createElement("div");
  roleLabel.className = "msg-role";
  roleLabel.textContent = role === "user" ? getUserId() : "Méliès";
  const body = document.createElement("div");
  body.className = "msg-body";
  body.innerHTML = renderSimpleMarkdown(initialText);
  article.append(roleLabel, body);
  messagesEl.appendChild(article);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return { article, body, raw: initialText };
}

function openHitlModal(data) {
  pendingConfirmation = data;
  hitlHintEl.textContent = data.hint || "Please confirm this action.";
  hitlPayloadEl.textContent = JSON.stringify(data.payload || {}, null, 2);
  hitlModal.classList.remove("hidden");
}

function closeHitlModal() {
  hitlModal.classList.add("hidden");
}

async function consumeSSEStream(response, assistantMsg) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const frames = buffer.split(/\r?\n\r?\n/);
    buffer = frames.pop() || "";

    for (const frame of frames) {
      let eventName = "message";
      const dataLines = [];
      for (const line of frame.split(/\r?\n/)) {
        if (line.startsWith("event:")) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trim());
        }
      }
      if (!dataLines.length) continue;
      const data = JSON.parse(dataLines.join("\n"));

      if (eventName === "session_init" && data.session_id) {
        currentSessionId = data.session_id;
      } else if (eventName === "token" && data.text) {
        assistantMsg.raw += data.text;
        assistantMsg.body.innerHTML = renderSimpleMarkdown(assistantMsg.raw);
        messagesEl.scrollTop = messagesEl.scrollHeight;
      } else if (eventName === "map_update") {
        mapController.renderPayload(data);
      } else if (eventName === "confirmation_required") {
        openHitlModal(data);
      } else if (eventName === "outing_created" && data.ics_download_path) {
        const link = document.createElement("a");
        link.className = "ics-pill";
        link.href = data.ics_download_path;
        link.download = `${data.outing_id || "melies-outing"}.ics`;
        link.textContent = "📅 Download Calendar Invite (.ics)";
        assistantMsg.article.appendChild(link);
      } else if (eventName === "error") {
        assistantMsg.raw += `\n\n*Error:* ${data.message || "Request failed."}`;
        assistantMsg.body.innerHTML = renderSimpleMarkdown(assistantMsg.raw);
      }
    }
  }
}

async function sendChatMessage(messageText) {
  const trimmed = messageText.trim();
  if (!trimmed) return;

  appendMessage("user", trimmed);
  const assistantMsg = appendMessage("assistant", "");
  chatInput.value = "";
  sendBtn.disabled = true;

  try {
    const resp = await fetch("/api/v1/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        user_id: getUserId(),
        session_id: currentSessionId,
        message: trimmed,
      }),
    });
    if (!resp.ok) {
      const errText = await resp.text();
      assistantMsg.body.innerHTML = renderSimpleMarkdown(`*HTTP ${resp.status}:* ${errText}`);
      return;
    }
    await consumeSSEStream(resp, assistantMsg);
  } catch (err) {
    assistantMsg.body.innerHTML = renderSimpleMarkdown(`*Connection error:* ${err.message}`);
  } finally {
    sendBtn.disabled = false;
    chatInput.focus();
  }
}

async function submitHitlDecision(approved) {
  if (!pendingConfirmation) return;
  const conf = pendingConfirmation;
  pendingConfirmation = null;
  closeHitlModal();

  const assistantMsg = appendMessage("assistant", "");
  try {
    const resp = await fetch("/api/v1/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        user_id: getUserId(),
        session_id: conf.session_id || currentSessionId,
        confirmation_id: conf.confirmation_id,
        approved,
        payload: {},
      }),
    });
    await consumeSSEStream(resp, assistantMsg);
  } catch (err) {
    assistantMsg.body.innerHTML = renderSimpleMarkdown(`*Confirmation error:* ${err.message}`);
  }
}

async function loadPreferences() {
  prefContentEl.innerHTML = '<p class="muted">Loading profile...</p>';
  try {
    const resp = await fetch(`/api/v1/profiles/${encodeURIComponent(getUserId())}`);
    const data = await resp.json();
    const p = data.profile || {};
    const listOrNone = (arr) => (arr && arr.length ? arr.join(", ") : "None saved yet");

    const outingsHtml = (data.saved_outings || []).length
      ? data.saved_outings
          .map(
            (o) =>
              `<div style="margin-bottom:0.5rem;">
                <strong>${o.movies.map((m) => m.movie_title).join(" + ")}</strong><br/>
                <small class="muted">${o.movies[0].cinema_name} · €${o.estimated_total_eur.toFixed(2)}</small><br/>
                <a class="ics-pill" href="${o.ics_download_path}" download>Download .ics</a>
              </div>`
          )
          .join("")
      : '<span class="muted">No finalized outings yet.</span>';

    prefContentEl.innerHTML = `
      <div class="pref-group"><h3>Profile</h3><div><strong>${p.user_id || getUserId()}</strong> · Version: ${p.preferred_version || "VOSTFR"}</div></div>
      <div class="pref-group"><h3>Fidelity Passes</h3><div>${listOrNone(p.fidelity_passes)}</div></div>
      <div class="pref-group"><h3>Home Area</h3><div>${p.home_arrondissement ? `${p.home_arrondissement}e` : "Not set"}${p.home_metro ? ` (${p.home_metro})` : ""}</div></div>
      <div class="pref-group"><h3>Favorite Directors</h3><div>${listOrNone(p.favorite_directors)}</div></div>
      <div class="pref-group"><h3>Favorite Actors</h3><div>${listOrNone(p.favorite_actors)}</div></div>
      <div class="pref-group"><h3>Preferred Cinemas</h3><div>${listOrNone(p.favorite_cinemas)}</div></div>
      <div class="pref-group"><h3>Preferred Arrondissements</h3><div>${listOrNone((p.preferred_arrondissements || []).map((a) => `${a}e`))}</div></div>
      <div class="pref-group"><h3>Saved Outings</h3><div>${outingsHtml}</div></div>
    `;
  } catch (err) {
    prefContentEl.innerHTML = `<p class="muted">Failed to load preferences: ${err.message}</p>`;
  }
}

// Wire events
const savedProfile = localStorage.getItem("melies_user_id");
if (savedProfile) userIdInput.value = savedProfile;
userIdInput.addEventListener("change", () => {
  localStorage.setItem("melies_user_id", getUserId());
  currentSessionId = null;
});

chatForm.addEventListener("submit", (e) => {
  e.preventDefault();
  sendChatMessage(chatInput.value);
});

chatInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendChatMessage(chatInput.value);
  }
});

document.querySelectorAll(".chip").forEach((btn) => {
  btn.addEventListener("click", () => sendChatMessage(btn.dataset.prompt || ""));
});

prefBtn.addEventListener("click", () => {
  drawerEl.classList.remove("hidden");
  loadPreferences();
});
closeDrawerBtn.addEventListener("click", () => drawerEl.classList.add("hidden"));

newSessionBtn.addEventListener("click", () => {
  currentSessionId = null;
  messagesEl.innerHTML = "";
  appendMessage("assistant", "New session started. What movie or Paris cinema shall we explore?");
});

approveBtn.addEventListener("click", () => submitHitlDecision(true));
rejectBtn.addEventListener("click", () => submitHitlDecision(false));

// Bootstrap client config & interactive Paris map
(async function bootstrap() {
  try {
    const resp = await fetch("/api/v1/config");
    const cfg = await resp.json();
    await mapController.init(cfg);
  } catch {
    await mapController.init({ maps_provider: "leaflet", google_maps_js_api_key: null });
  }
})();
