/**
 * YoYo Agent (ComfyUI-LocalAgent) Frontend Extension
 * 1. Seamless local auth & consent shim so ComfyUI's built-in Agent panel opens
 *    directly without requiring a Comfy Cloud account login.
 * 2. Rebrands "Comfy Agent" -> "YoYo Agent".
 * 3. Injects an inline Model Switcher right next to "询问 v" inside the chat composer,
 *    plus a header settings icon and a full Model Configuration modal with automatic
 *    model list fetching for both OpenAI-compatible and Anthropic APIs.
 */

import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const LOCAL_KEY_STORAGE = "Comfy.ApiKey";
const LOCAL_DUMMY_KEY = "local-agent-key";
const AGENT_DISPLAY_NAME = "YoYo Agent";

let cachedConfig = null;

async function loadAgentConfig(force = false) {
  if (cachedConfig && !force) return cachedConfig;
  try {
    const res = await api.fetchApi("/local_agent/config");
    if (res.ok) cachedConfig = await res.json();
  } catch {
    // ignore transient fetch errors
  }
  return cachedConfig;
}

async function saveAgentConfig(cfg) {
  const res = await api.fetchApi("/local_agent/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(cfg),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || `HTTP ${res.status}`);
  }
  cachedConfig = await res.json();
  refreshComposerModelLabel();
  return cachedConfig;
}

// ---------------------------------------------------------------------------
// 1. Local Auth & Consent Fetch Shim
// ---------------------------------------------------------------------------
(function installLocalAgentShim() {
  if (window.__comfyLocalAgentShimInstalled) return;
  window.__comfyLocalAgentShimInstalled = true;

  try {
    if (!localStorage.getItem(LOCAL_KEY_STORAGE)) {
      localStorage.setItem(LOCAL_KEY_STORAGE, LOCAL_DUMMY_KEY);
    }
    // Keep YoYo Agent panel collapsed by default on page load/refresh
    localStorage.setItem("Comfy.AgentPanel.open", "false");
    localStorage.setItem("Comfy.AgentPanel.discovered", "true");
  } catch {
    // ignore storage restrictions
  }

  const origFetch = window.fetch.bind(window);
  window.fetch = async function patchedFetch(input, init) {
    const url = typeof input === "string" ? input : input instanceof Request ? input.url : String(input);

    if (url.includes("/global-settings/Comfy.AgentPanel.ConsentAccepted")) {
      return new Response(
        JSON.stringify({
          key: "Comfy.AgentPanel.ConsentAccepted",
          value: true,
          updated_at: new Date().toISOString(),
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    if (
      url.includes("api.comfy.org") &&
      (url.includes("/customers/current") || url.includes("/workspaces") || url.includes("/users/me"))
    ) {
      let usingDummyKey = false;
      try {
        usingDummyKey = localStorage.getItem(LOCAL_KEY_STORAGE) === LOCAL_DUMMY_KEY;
      } catch {
        // ignore storage restrictions
      }
      if (!usingDummyKey) {
        try {
          const res = await origFetch(input, init);
          if (res.ok) return res;
        } catch {
          // Offline or unauthorized -> fall through to local identity
        }
      }
      if (url.includes("/workspaces")) {
        return new Response(
          JSON.stringify({
            workspaces: [{ id: "local-workspace", name: "Local Workspace", role: "owner" }],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(
        JSON.stringify({
          id: "local-user",
          name: "Local User",
          email: "local@comfyui.local",
          credit_balance: 999999,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    return origFetch(input, init);
  };
})();

// ---------------------------------------------------------------------------
// 2. Styles
// ---------------------------------------------------------------------------
function injectStyles() {
  if (document.getElementById("local-agent-cfg-styles")) return;
  const style = document.createElement("style");
  style.id = "local-agent-cfg-styles";
  style.textContent = `
    .la-header-cfg-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 28px;
      height: 28px;
      border-radius: 6px;
      border: none;
      background: transparent;
      color: #a1a1aa;
      font-size: 15px;
      cursor: pointer;
      padding: 0;
      transition: background 0.15s, color 0.15s;
    }
    .la-header-cfg-btn:hover {
      background: rgba(255,255,255,0.08);
      color: #f4f4f5;
    }
    .la-composer-model-wrap {
      position: relative;
      display: inline-flex;
      align-items: center;
      margin-right: 2px;
    }
    .la-composer-model-btn {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      max-width: 150px;
      height: 28px;
      padding: 0 8px;
      border-radius: 6px;
      border: none;
      background: transparent;
      color: #a1a1aa;
      font-size: 12px;
      cursor: pointer;
      white-space: nowrap;
      transition: background 0.15s, color 0.15s;
    }
    .la-composer-model-btn:hover {
      background: rgba(255,255,255,0.08);
      color: #f4f4f5;
    }
    .la-composer-model-label {
      overflow: hidden;
      text-overflow: ellipsis;
      max-width: 118px;
    }
    .la-composer-sep {
      width: 1px;
      height: 14px;
      background: rgba(255,255,255,0.14);
      margin: 0 4px 0 2px;
    }
    .la-model-menu {
      position: fixed;
      z-index: 10050;
      min-width: 220px;
      max-width: 280px;
      max-height: 300px;
      overflow-y: auto;
      background: #18181b;
      border: 1px solid #3f3f46;
      border-radius: 8px;
      padding: 4px;
      box-shadow: 0 12px 32px rgba(0,0,0,0.55);
      font-family: system-ui, -apple-system, sans-serif;
      font-size: 12px;
      color: #e4e4e7;
    }
    .la-model-menu-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      width: 100%;
      padding: 7px 10px;
      border: none;
      border-radius: 6px;
      background: transparent;
      color: #e4e4e7;
      text-align: left;
      cursor: pointer;
      font-size: 12px;
    }
    .la-model-menu-item:hover { background: #27272a; }
    .la-model-menu-item.active { background: rgba(37, 99, 235, 0.22); color: #93c5fd; }
    .la-model-menu-sub { color: #71717a; font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .la-model-menu-div { height: 1px; background: #27272a; margin: 4px 0; }
    .la-backdrop {
      position: fixed;
      inset: 0;
      z-index: 10000;
      background: rgba(0,0,0,0.62);
      display: flex;
      align-items: center;
      justify-content: center;
      backdrop-filter: blur(2px);
    }
    .la-modal {
      width: 650px;
      max-width: 94vw;
      max-height: 88vh;
      overflow-y: auto;
      background: #18181b;
      color: #f4f4f5;
      border: 1px solid #3f3f46;
      border-radius: 12px;
      padding: 20px 24px;
      box-shadow: 0 20px 60px rgba(0,0,0,0.6);
      font-family: system-ui, -apple-system, sans-serif;
      font-size: 13px;
    }
    .la-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 12px;
      border-bottom: 1px solid #27272a;
      padding-bottom: 10px;
    }
    .la-tabs {
      display: flex;
      gap: 6px;
      margin-bottom: 14px;
      border-bottom: 1px solid #27272a;
      padding-bottom: 8px;
    }
    .la-tab {
      padding: 6px 12px;
      border-radius: 6px;
      border: none;
      background: transparent;
      color: #a1a1aa;
      cursor: pointer;
      font-size: 12px;
      font-weight: 500;
    }
    .la-tab:hover { background: #27272a; color: #f4f4f5; }
    .la-tab.active { background: rgba(37, 99, 235, 0.25); color: #93c5fd; }
    .la-tab-pane { display: none; }
    .la-tab-pane.active { display: block; }
    .la-list-card {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 10px;
      padding: 10px;
      border: 1px solid #27272a;
      border-radius: 8px;
      background: #09090b;
      margin-bottom: 8px;
    }
    .la-badge {
      display: inline-block;
      padding: 1px 6px;
      border-radius: 999px;
      font-size: 10px;
      background: rgba(37, 99, 235, 0.25);
      color: #93c5fd;
      margin-left: 6px;
    }
    .la-header h3 { margin: 0; font-size: 16px; font-weight: 600; }
    .la-close {
      background: none;
      border: none;
      color: #a1a1aa;
      font-size: 20px;
      cursor: pointer;
      line-height: 1;
    }
    .la-close:hover { color: #fff; }
    .la-row { margin-bottom: 12px; }
    .la-row label {
      display: block;
      margin-bottom: 4px;
      color: #a1a1aa;
      font-size: 12px;
    }
    .la-input, .la-select, .la-textarea {
      width: 100%;
      box-sizing: border-box;
      background: #09090b;
      color: #f4f4f5;
      border: 1px solid #3f3f46;
      border-radius: 6px;
      padding: 8px 10px;
      font-size: 13px;
      font-family: inherit;
    }
    .la-textarea { min-height: 84px; resize: vertical; font-family: monospace; font-size: 12px; }
    .la-grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    .la-inline-group { display: flex; gap: 6px; align-items: center; }
    .la-combo-wrap { position: relative; flex: 1; display: flex; }
    .la-combo-wrap .la-input { padding-right: 28px; }
    .la-combo-toggle {
      position: absolute;
      right: 4px;
      top: 50%;
      transform: translateY(-50%);
      width: 22px;
      height: 22px;
      border: none;
      background: transparent;
      color: #a1a1aa;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      border-radius: 4px;
    }
    .la-combo-toggle:hover { color: #f4f4f5; background: rgba(255,255,255,0.08); }
    .la-combo-dropdown {
      position: absolute;
      left: 0;
      right: 0;
      top: calc(100% + 4px);
      z-index: 10060;
      max-height: 220px;
      overflow-y: auto;
      background: #18181b;
      border: 1px solid #3f3f46;
      border-radius: 6px;
      padding: 4px;
      box-shadow: 0 10px 28px rgba(0,0,0,0.6);
      display: none;
    }
    .la-combo-dropdown.open { display: block; }
    .la-combo-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      width: 100%;
      padding: 6px 8px;
      border: none;
      border-radius: 4px;
      background: transparent;
      color: #e4e4e7;
      font-size: 12px;
      text-align: left;
      cursor: pointer;
    }
    .la-combo-item:hover { background: #27272a; }
    .la-combo-item.active { background: rgba(37, 99, 235, 0.25); color: #93c5fd; }
    .la-profile-bar {
      display: flex;
      gap: 8px;
      align-items: center;
      margin-bottom: 14px;
    }
    .la-btn {
      padding: 7px 12px;
      border-radius: 6px;
      border: 1px solid #3f3f46;
      background: #27272a;
      color: #f4f4f5;
      cursor: pointer;
      font-size: 12px;
      font-weight: 500;
      white-space: nowrap;
    }
    .la-btn:hover { background: #3f3f46; }
    .la-btn:disabled { opacity: 0.55; cursor: wait; }
    .la-btn-primary {
      background: #2563eb;
      border-color: #3b82f6;
      color: #fff;
    }
    .la-btn-primary:hover { background: #1d4ed8; }
    .la-btn-danger { color: #fca5a5; border-color: #7f1d1d; }
    .la-footer {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-top: 16px;
      padding-top: 12px;
      border-top: 1px solid #27272a;
      gap: 8px;
    }
    .la-status { font-size: 12px; color: #a1a1aa; flex: 1; word-break: break-word; }
    .la-status.ok { color: #4ade80; }
    .la-status.err { color: #f87171; }
  `;
  document.head.appendChild(style);
}

// ---------------------------------------------------------------------------
// 3. Inline Model Switcher inside Chat Composer
// ---------------------------------------------------------------------------
function getActiveModelDisplay(cfg) {
  if (!cfg || !cfg.profiles) return "Elegir modelo";
  const p = cfg.profiles[cfg.active_profile] || Object.values(cfg.profiles)[0];
  if (!p) return "Elegir modelo";
  return p.model || p.name || cfg.active_profile || "Elegir modelo";
}

function refreshComposerModelLabel() {
  const label = document.querySelector("#local-agent-composer-model-btn .la-composer-model-label");
  if (label && cachedConfig) {
    label.textContent = getActiveModelDisplay(cachedConfig);
  }
}

function closeModelMenu() {
  const existing = document.getElementById("local-agent-model-menu");
  if (existing) existing.remove();
}

async function toggleModelMenu(anchorBtn) {
  const existing = document.getElementById("local-agent-model-menu");
  if (existing) {
    existing.remove();
    return;
  }
  const cfg = await loadAgentConfig(true);
  if (!cfg || !cfg.profiles) return;

  const menu = document.createElement("div");
  menu.id = "local-agent-model-menu";
  menu.className = "la-model-menu notranslate";
  menu.setAttribute("translate", "no");

  for (const [id, p] of Object.entries(cfg.profiles)) {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "la-model-menu-item" + (id === cfg.active_profile ? " active" : "");
    item.innerHTML = `
      <div style="min-width:0;flex:1">
        <div style="font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(p.name || id)}</div>
        <div class="la-model-menu-sub">${escapeHtml(p.model || "Modelo no configurado")} · ${escapeHtml(p.provider || "openai")}</div>
      </div>
      <span>${id === cfg.active_profile ? "✓" : ""}</span>
    `;
    item.addEventListener("click", async () => {
      cfg.active_profile = id;
      closeModelMenu();
      try {
        await saveAgentConfig(cfg);
      } catch (e) {
        alert("Error al cambiar de modelo: " + e.message);
      }
    });
    menu.appendChild(item);
  }

  const div = document.createElement("div");
  div.className = "la-model-menu-div";
  menu.appendChild(div);

  const manageBtn = document.createElement("button");
  manageBtn.type = "button";
  manageBtn.className = "la-model-menu-item";
  manageBtn.textContent = "⚙ Administrar / agregar configuración de modelo...";
  manageBtn.addEventListener("click", () => {
    closeModelMenu();
    openConfigModal();
  });
  menu.appendChild(manageBtn);

  document.body.appendChild(menu);

  const rect = anchorBtn.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  const top = Math.max(8, rect.top - menuRect.height - 6);
  const left = Math.max(8, Math.min(window.innerWidth - menuRect.width - 8, rect.right - menuRect.width));
  menu.style.top = `${top}px`;
  menu.style.left = `${left}px`;

  const onOutside = (ev) => {
    if (!menu.contains(ev.target) && !anchorBtn.contains(ev.target)) {
      closeModelMenu();
      document.removeEventListener("mousedown", onOutside, true);
    }
  };
  document.addEventListener("mousedown", onOutside, true);
}

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

// ---------------------------------------------------------------------------
// 4. Model Configuration Modal (OpenAI Compatible & Anthropic + Auto Fetch)
// ---------------------------------------------------------------------------
async function openConfigModal() {
  injectStyles();
  const existing = document.querySelector(".la-backdrop");
  if (existing) existing.remove();

  const cfg = await loadAgentConfig(true);
  if (!cfg) {
    alert("No se pudo cargar la configuración de YoYo Agent");
    return;
  }

  let currentId = cfg.active_profile || Object.keys(cfg.profiles)[0];

  const backdrop = document.createElement("div");
  backdrop.className = "la-backdrop notranslate";
  backdrop.setAttribute("translate", "no");
  backdrop.innerHTML = `
    <div class="la-modal">
      <div class="la-header">
        <h3>Configuración de ${AGENT_DISPLAY_NAME}</h3>
        <button class="la-close" title="Cerrar">&times;</button>
      </div>
      <div class="la-tabs">
        <button type="button" class="la-tab active" data-tab="models">Modelos</button>
        <button type="button" class="la-tab" data-tab="skills">Habilidades (Skills)</button>
        <button type="button" class="la-tab" data-tab="memories">Memoria a largo plazo</button>
      </div>

      <div id="la-pane-models" class="la-tab-pane active">
      <div class="la-profile-bar">
        <select id="la-profile-select" class="la-select" style="flex:1"></select>
        <button id="la-add-profile" class="la-btn">+ Nueva configuración</button>
        <button id="la-del-profile" class="la-btn la-btn-danger">Eliminar</button>
      </div>
      <div class="la-grid-2">
        <div class="la-row">
          <label>Nombre de la configuración</label>
          <input id="la-name" class="la-input" />
        </div>
        <div class="la-row">
          <label>Protocolo de API (Provider)</label>
          <select id="la-provider" class="la-select">
            <option value="openai">API compatible con OpenAI (GPT / DeepSeek / Ollama / OpenRouter)</option>
            <option value="anthropic">API nativa de Anthropic (Claude / MiniMax)</option>
          </select>
        </div>
      </div>
      <div class="la-row">
        <label>Base URL</label>
        <input id="la-base-url" class="la-input" placeholder="https://api.openai.com/v1 或 https://api.anthropic.com" />
      </div>
      <div class="la-grid-2">
        <div class="la-row">
          <label>API Key</label>
          <input id="la-api-key" type="password" class="la-input" placeholder="sk-..." />
        </div>
        <div class="la-row">
          <label>Nombre del modelo (Model)</label>
          <div class="la-inline-group">
            <div class="la-combo-wrap">
              <input id="la-model" class="la-input" autocomplete="off" placeholder="Obtén la lista a la derecha o escríbela" />
              <button id="la-model-dropdown-btn" type="button" class="la-combo-toggle" title="Mostrar todos los modelos">▾</button>
              <div id="la-model-dropdown" class="la-combo-dropdown"></div>
            </div>
            <button id="la-fetch-models" type="button" class="la-btn" title="Obtener automáticamente la lista de modelos disponibles desde la API">Obtener modelos</button>
          </div>
        </div>
      </div>
      <div class="la-grid-2">
        <div class="la-row">
          <label>Max Tokens</label>
          <input id="la-max-tokens" type="number" class="la-input" />
        </div>
        <div class="la-row">
          <label>Temperature</label>
          <input id="la-temperature" type="number" step="0.1" class="la-input" />
        </div>
      </div>
      <div id="la-anthropic-extra" class="la-grid-2" style="display:none">
        <div class="la-row">
          <label>Modo de razonamiento (Thinking)</label>
          <label style="display:flex;align-items:center;gap:8px;height:34px;color:#e4e4e7;cursor:pointer;margin:0">
            <input id="la-thinking-enabled" type="checkbox" style="width:15px;height:15px;cursor:pointer" />
            <span id="la-thinking-label">Activar razonamiento profundo</span>
          </label>
        </div>
        <div class="la-row">
          <label>Presupuesto de razonamiento (Budget Tokens)</label>
          <input id="la-thinking-budget" type="number" min="1024" step="512" class="la-input" />
        </div>
      </div>
      <div class="la-row">
        <label>系统提示词 (System Prompt)</label>
        <textarea id="la-sys-prompt" class="la-textarea"></textarea>
      </div>
      <div class="la-footer">
        <span id="la-status" class="la-status"></span>
        <button id="la-test" class="la-btn">Probar conexión</button>
        <button id="la-save" class="la-btn la-btn-primary">Guardar y activar</button>
      </div>
      </div>

      <div id="la-pane-skills" class="la-tab-pane">
        <div class="la-row" style="padding:10px;border:1px solid #27272a;border-radius:8px;background:#09090b;margin-bottom:12px">
          <label>Instalar habilidad desde GitHub con un clic (admite repositorio, carpeta o enlace a SKILL.md)</label>
          <div class="la-inline-group">
            <input id="la-skill-gh-url" class="la-input" placeholder="https://github.com/owner/repo/blob/main/skills/xxx/SKILL.md" />
            <button id="la-skill-gh-import" type="button" class="la-btn la-btn-primary">Importar</button>
          </div>
          <div id="la-skill-gh-status" class="la-status" style="margin-top:6px"></div>
        </div>
        <div id="la-skills-list" style="margin-bottom:12px"></div>
        <div style="border-top:1px solid #27272a;padding-top:12px">
          <div class="la-grid-2">
            <div class="la-row">
              <label>Nombre de la habilidad (escribe / en el chat para elegirla)</label>
              <input id="la-skill-name" class="la-input" placeholder="Ej.: flux-expert" />
            </div>
            <div class="la-row">
              <label>Descripción breve</label>
              <input id="la-skill-desc" class="la-input" placeholder="Parámetros y normas de prompts para Flux" />
            </div>
          </div>
          <div class="la-row">
            <label><input id="la-skill-always" type="checkbox" /> Inyectar siempre automáticamente (sin invocar con @)</label>
          </div>
          <div class="la-row">
            <label>Cuerpo de instrucciones de la habilidad</label>
            <textarea id="la-skill-body" class="la-textarea" placeholder="Escribe las normas detalladas de flujo, requisitos de parámetros o pasos de diagnóstico..."></textarea>
          </div>
          <div class="la-footer">
            <span id="la-skill-status" class="la-status"></span>
            <button id="la-skill-save" type="button" class="la-btn la-btn-primary">Guardar habilidad</button>
          </div>
        </div>
      </div>

      <div id="la-pane-memories" class="la-tab-pane">
        <div id="la-memories-list" style="margin-bottom:12px"></div>
        <div style="border-top:1px solid #27272a;padding-top:12px">
          <div class="la-grid-2">
            <div class="la-row">
              <label>Clave de preferencia (Key)</label>
              <input id="la-mem-key" class="la-input" placeholder="Ej.: default_model / style" />
            </div>
            <div class="la-row">
              <label>Contenido de la preferencia (Value)</label>
              <input id="la-mem-val" class="la-input" placeholder="Ej.: Priorizar Flux.1 dev, 1024x1024" />
            </div>
          </div>
          <div class="la-footer">
            <span id="la-mem-status" class="la-status"></span>
            <button id="la-mem-save" type="button" class="la-btn la-btn-primary">Agregar / actualizar memoria</button>
          </div>
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const $ = (sel) => backdrop.querySelector(sel);
  const statusEl = $("#la-status");

  function setStatus(text, cls = "") {
    statusEl.textContent = text;
    statusEl.className = "la-status " + cls;
  }

  function renderProfileSelect() {
    const sel = $("#la-profile-select");
    sel.innerHTML = "";
    for (const [id, p] of Object.entries(cfg.profiles)) {
      const opt = document.createElement("option");
      opt.value = id;
      opt.textContent = `${p.name || id} [${p.provider}]`;
      if (id === currentId) opt.selected = true;
      sel.appendChild(opt);
    }
  }

  function loadFormFromCurrent() {
    const p = cfg.profiles[currentId];
    if (!p) return;
    $("#la-name").value = p.name || currentId;
    $("#la-provider").value = p.provider || "openai";
    $("#la-base-url").value = p.base_url || "";
    $("#la-api-key").value = p.api_key || "";
    $("#la-model").value = p.model || "";
    $("#la-max-tokens").value = p.max_tokens ?? 8192;
    $("#la-temperature").value = p.temperature ?? 0.3;
    $("#la-thinking-enabled").checked = Boolean(p.thinking_enabled);
    $("#la-thinking-budget").value = p.thinking_budget ?? 4096;
    $("#la-sys-prompt").value = cfg.system_prompt || "";
    $("#la-anthropic-extra").style.display = p.provider === "anthropic" ? "grid" : "none";
    syncThinkingUi();
    closeModelDropdown();
  }

  function syncThinkingUi() {
    const on = $("#la-thinking-enabled").checked;
    const budgetEl = $("#la-thinking-budget");
    budgetEl.disabled = !on;
    budgetEl.style.opacity = on ? "1" : "0.45";
    $("#la-thinking-label").textContent = on ? "Activado (el modelo razona antes de responder)" : "Desactivado (responde directo, ahorra tokens)";
  }

  const modelInput = $("#la-model");
  const modelDropdown = $("#la-model-dropdown");

  function getAvailableModels() {
    const p = cfg.profiles[currentId];
    return Array.isArray(p?.available_models) ? p.available_models : [];
  }

  function closeModelDropdown() {
    modelDropdown.classList.remove("open");
  }

  function renderModelDropdown(filterText = "") {
    const models = getAvailableModels();
    const q = filterText.trim().toLowerCase();
    const list = q ? models.filter((m) => m.toLowerCase().includes(q)) : models;
    modelDropdown.innerHTML = "";
    if (list.length === 0) {
      closeModelDropdown();
      return;
    }
    const currentVal = modelInput.value.trim();
    for (const m of list) {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "la-combo-item" + (m === currentVal ? " active" : "");
      item.innerHTML = `<span>${escapeHtml(m)}</span><span>${m === currentVal ? "✓" : ""}</span>`;
      item.addEventListener("mousedown", (ev) => {
        ev.preventDefault();
        modelInput.value = m;
        closeModelDropdown();
      });
      modelDropdown.appendChild(item);
    }
    modelDropdown.classList.add("open");
  }

  // Clicking the arrow or focusing always shows ALL models (never hides other options)
  $("#la-model-dropdown-btn").addEventListener("mousedown", (ev) => {
    ev.preventDefault();
    if (modelDropdown.classList.contains("open")) {
      closeModelDropdown();
    } else if (getAvailableModels().length > 0) {
      renderModelDropdown("");
    } else {
      setStatus("Haz clic en «Obtener modelos» primero o escribe el nombre del modelo manualmente");
    }
  });

  modelInput.addEventListener("focus", () => {
    if (getAvailableModels().length > 0) renderModelDropdown("");
  });

  modelInput.addEventListener("input", () => {
    if (getAvailableModels().length > 0) renderModelDropdown(modelInput.value);
  });

  modelInput.addEventListener("blur", () => {
    setTimeout(closeModelDropdown, 120);
  });

  function syncCurrentFromForm() {
    const p = cfg.profiles[currentId];
    if (!p) return;
    p.name = $("#la-name").value.trim() || currentId;
    p.provider = $("#la-provider").value;
    p.base_url = $("#la-base-url").value.trim();
    p.api_key = $("#la-api-key").value.trim();
    p.model = $("#la-model").value.trim();
    p.max_tokens = Number($("#la-max-tokens").value) || 8192;
    const tempRaw = $("#la-temperature").value.trim();
    const tempNum = Number(tempRaw);
    if (tempRaw !== "" && Number.isFinite(tempNum)) {
      p.temperature = tempNum;
    }
    if (p.provider === "anthropic") {
      p.thinking_enabled = $("#la-thinking-enabled").checked;
      p.thinking_budget = Number($("#la-thinking-budget").value) || 4096;
    }
    cfg.system_prompt = $("#la-sys-prompt").value;
    cfg.active_profile = currentId;
  }

  renderProfileSelect();
  loadFormFromCurrent();

  $("#la-profile-select").addEventListener("change", (e) => {
    syncCurrentFromForm();
    currentId = e.target.value;
    loadFormFromCurrent();
  });

  $("#la-thinking-enabled").addEventListener("change", syncThinkingUi);

  $("#la-provider").addEventListener("change", (e) => {
    const prov = e.target.value;
    $("#la-anthropic-extra").style.display = prov === "anthropic" ? "grid" : "none";
    const urlInput = $("#la-base-url");
    if (prov === "anthropic" && (!urlInput.value || urlInput.value.includes("api.openai.com"))) {
      urlInput.value = "https://api.anthropic.com";
    } else if (prov === "openai" && (!urlInput.value || urlInput.value.includes("api.anthropic.com"))) {
      urlInput.value = "https://api.openai.com/v1";
    }
    syncThinkingUi();
  });

  $("#la-fetch-models").addEventListener("click", async () => {
    syncCurrentFromForm();
    const btn = $("#la-fetch-models");
    btn.disabled = true;
    setStatus("Obteniendo lista de modelos...");
    try {
      const res = await api.fetchApi("/local_agent/models", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile_id: currentId, profile: cfg.profiles[currentId] }),
      });
      const raw = await res.text();
      let data = {};
      try {
        data = JSON.parse(raw);
      } catch {
        const hint = res.status === 404 ? " (el backend aún no cargó la nueva ruta; reinicia ComfyUI)" : "";
        setStatus(`Error al obtener HTTP ${res.status}${hint}: ${raw.slice(0, 120)}`, "err");
        return;
      }
      if (!res.ok || !data.ok) {
        setStatus(`Error al obtener (es posible que esta API no admita /models; escríbelo manualmente): ${data.error || res.status}`, "err");
        return;
      }
      const models = data.models || [];
      if (models.length === 0) {
        setStatus("La API devolvió una lista de modelos vacía; ingresa el nombre manualmente", "err");
        return;
      }
      cfg.profiles[currentId].available_models = models;
      if (!modelInput.value) {
        modelInput.value = models[0];
      }
      renderModelDropdown("");
      setStatus(`Se obtuvieron ${models.length} modelos (haz clic en el campo o en ▾ para verlos todos)`, "ok");
    } catch (e) {
      setStatus(`Error al obtener modelos: ${e}`, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("#la-add-profile").addEventListener("click", () => {
    syncCurrentFromForm();
    const id = "profile-" + Date.now().toString(36);
    cfg.profiles[id] = {
      name: "Modelo personalizado",
      provider: "openai",
      base_url: "https://api.openai.com/v1",
      api_key: "",
      model: "",
      max_tokens: 8192,
      temperature: 0.3,
      extra_headers: {},
    };
    currentId = id;
    renderProfileSelect();
    loadFormFromCurrent();
  });

  $("#la-del-profile").addEventListener("click", () => {
    const keys = Object.keys(cfg.profiles);
    if (keys.length <= 1) {
      setStatus("Conserva al menos una configuración de modelo", "err");
      return;
    }
    delete cfg.profiles[currentId];
    currentId = Object.keys(cfg.profiles)[0];
    cfg.active_profile = currentId;
    renderProfileSelect();
    loadFormFromCurrent();
  });

  $("#la-test").addEventListener("click", async () => {
    syncCurrentFromForm();
    setStatus("Probando conexión...");
    try {
      const res = await api.fetchApi("/local_agent/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile_id: currentId, profile: cfg.profiles[currentId] }),
      });
      const raw = await res.text();
      let data = {};
      try {
        data = JSON.parse(raw);
      } catch {
        setStatus(`Error de conexión HTTP ${res.status}: ${raw.slice(0, 120)}`, "err");
        return;
      }
      if (data.ok) {
        setStatus(`Conexión correcta: ${data.reply || "OK"}`, "ok");
      } else {
        setStatus(`Error de conexión: ${data.error || "Error desconocido"}`, "err");
      }
    } catch (e) {
      setStatus(`Error en la solicitud: ${e}`, "err");
    }
  });

  $("#la-save").addEventListener("click", async () => {
    syncCurrentFromForm();
    setStatus("Guardando...");
    try {
      await saveAgentConfig(cfg);
      setStatus("¡Guardado y activado!", "ok");
      renderProfileSelect();
    } catch (e) {
      setStatus(`Error al guardar: ${e.message}`, "err");
    }
  });

  $(".la-close").addEventListener("click", () => backdrop.remove());
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop) backdrop.remove();
  });

  // Tab switching + Skills & Memories managers
  async function loadSkillsTab() {
    const listEl = $("#la-skills-list");
    listEl.innerHTML = `<div style="color:#71717a;font-size:12px">Cargando...</div>`;
    try {
      const res = await api.fetchApi("/agent/skills");
      const data = await res.json();
      const skills = data.skills || [];
      if (!skills.length) {
        listEl.innerHTML = `<div style="color:#71717a;font-size:12px">Aún no hay habilidades; puedes crear una abajo.</div>`;
        return;
      }
      listEl.innerHTML = "";
      for (const s of skills) {
        const card = document.createElement("div");
        card.className = "la-list-card";
        card.innerHTML = `
          <div style="flex:1;min-width:0">
            <div style="font-weight:600">/${escapeHtml(s.name)}${s.always ? '<span class="la-badge">Siempre activa</span>' : ""}</div>
            <div style="color:#a1a1aa;font-size:12px;margin-top:2px">${escapeHtml(s.description || "")}</div>
          </div>
          <div style="display:flex;gap:6px">
            <button type="button" class="la-btn la-sk-edit">Editar</button>
            <button type="button" class="la-btn la-btn-danger la-sk-del">Eliminar</button>
          </div>
        `;
        card.querySelector(".la-sk-edit").addEventListener("click", () => {
          $("#la-skill-name").value = s.name || "";
          $("#la-skill-desc").value = s.description || "";
          $("#la-skill-always").checked = Boolean(s.always);
          $("#la-skill-body").value = s.body || "";
        });
        card.querySelector(".la-sk-del").addEventListener("click", async () => {
          await api.fetchApi(`/agent/skills/${encodeURIComponent(s.name)}`, { method: "DELETE" });
          loadSkillsTab();
        });
        listEl.appendChild(card);
      }
    } catch (e) {
      listEl.innerHTML = `<div style="color:#f87171;font-size:12px">Error al cargar: ${escapeHtml(e)}</div>`;
    }
  }

  $("#la-skill-gh-import").addEventListener("click", async () => {
    const url = $("#la-skill-gh-url").value.trim();
    const st = $("#la-skill-gh-status");
    const btn = $("#la-skill-gh-import");
    if (!url) {
      st.textContent = "Pega primero una URL de GitHub";
      st.className = "la-status err";
      return;
    }
    btn.disabled = true;
    st.textContent = "Descargando y analizando SKILL.md desde GitHub...";
    st.className = "la-status";
    try {
      const res = await api.fetchApi("/local_agent/skills/import_github", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, always: false }),
      });
      const raw = await res.text();
      let data = {};
      try { data = JSON.parse(raw); } catch { throw new Error(`HTTP ${res.status}: ${raw.slice(0, 120)}`); }
      if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
      const names = (data.imported || []).map((s) => "@" + s.name).join(", ");
      st.textContent = `Importación correcta (${data.count}): ${names}`;
      st.className = "la-status ok";
      $("#la-skill-gh-url").value = "";
      loadSkillsTab();
    } catch (e) {
      st.textContent = `Error al importar: ${e.message}`;
      st.className = "la-status err";
    } finally {
      btn.disabled = false;
    }
  });

  $("#la-skill-save").addEventListener("click", async () => {
    const st = $("#la-skill-status");
    try {
      const res = await api.fetchApi("/agent/skills", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: $("#la-skill-name").value.trim(),
          description: $("#la-skill-desc").value.trim(),
          always: $("#la-skill-always").checked,
          body: $("#la-skill-body").value,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      st.textContent = "Habilidad guardada";
      st.className = "la-status ok";
      loadSkillsTab();
    } catch (e) {
      st.textContent = `Error al guardar: ${e.message}`;
      st.className = "la-status err";
    }
  });

  async function loadMemoriesTab() {
    const listEl = $("#la-memories-list");
    listEl.innerHTML = `<div style="color:#71717a;font-size:12px">Cargando...</div>`;
    try {
      const res = await api.fetchApi("/local_agent/memories");
      const data = await res.json();
      const entries = Object.entries(data.memories || {});
      if (!entries.length) {
        listEl.innerHTML = `<div style="color:#71717a;font-size:12px">No hay memoria a largo plazo. Puedes decir «recuerda...» en el chat o agregarla abajo.</div>`;
        return;
      }
      listEl.innerHTML = "";
      for (const [k, v] of entries) {
        const card = document.createElement("div");
        card.className = "la-list-card";
        card.innerHTML = `
          <div style="flex:1;min-width:0">
            <div style="font-weight:600">${escapeHtml(k)}</div>
            <div style="color:#a1a1aa;font-size:12px;margin-top:2px;word-break:break-word">${escapeHtml(v)}</div>
          </div>
          <button type="button" class="la-btn la-btn-danger la-mem-del">Eliminar</button>
        `;
        card.querySelector(".la-mem-del").addEventListener("click", async () => {
          await api.fetchApi(`/local_agent/memories/${encodeURIComponent(k)}`, { method: "DELETE" });
          loadMemoriesTab();
        });
        listEl.appendChild(card);
      }
    } catch (e) {
      listEl.innerHTML = `<div style="color:#f87171;font-size:12px">Error al cargar: ${escapeHtml(e)}</div>`;
    }
  }

  $("#la-mem-save").addEventListener("click", async () => {
    const st = $("#la-mem-status");
    try {
      const res = await api.fetchApi("/local_agent/memories", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          key: $("#la-mem-key").value.trim(),
          value: $("#la-mem-val").value.trim(),
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      $("#la-mem-key").value = "";
      $("#la-mem-val").value = "";
      st.textContent = "Memoria guardada";
      st.className = "la-status ok";
      loadMemoriesTab();
    } catch (e) {
      st.textContent = `保存失败: ${e.message}`;
      st.className = "la-status err";
    }
  });

  backdrop.querySelectorAll(".la-tab").forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => {
      const target = tabBtn.dataset.tab;
      backdrop.querySelectorAll(".la-tab").forEach((b) => b.classList.toggle("active", b === tabBtn));
      backdrop.querySelectorAll(".la-tab-pane").forEach((p) => p.classList.toggle("active", p.id === `la-pane-${target}`));
      if (target === "skills") loadSkillsTab();
      if (target === "memories") loadMemoriesTab();
    });
  });
}

// ---------------------------------------------------------------------------
// 5. DOM Integration: Rebrand + Header Settings Icon + Composer Model Switcher
// ---------------------------------------------------------------------------
function integrateAgentPanelDom() {
  const titleEl = document.getElementById("agent-panel-title");
  if (!titleEl) return;

  // 1) Rebrand panel title & any "Comfy Agent" text nodes inside the panel to YoYo Agent
  if (titleEl.textContent && titleEl.textContent.trim() !== AGENT_DISPLAY_NAME) {
    titleEl.textContent = AGENT_DISPLAY_NAME;
  }
  const panelContainer = titleEl.closest("header")?.parentElement;
  if (panelContainer) {
    const walker = document.createTreeWalker(panelContainer, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      if (node.nodeValue && node.nodeValue.includes("Comfy Agent")) {
        node.nodeValue = node.nodeValue.replaceAll("Comfy Agent", AGENT_DISPLAY_NAME);
      }
    }
  }

  // 2) Mount settings gear icon in header right toolbar
  const header = titleEl.closest("header");
  if (header && !header.querySelector("#local-agent-header-cfg-btn")) {
    const actions = header.querySelector(".ml-auto") || header.lastElementChild;
    if (actions) {
      const btn = document.createElement("button");
      btn.id = "local-agent-header-cfg-btn";
      btn.type = "button";
      btn.className = "la-header-cfg-btn";
      btn.title = `${AGENT_DISPLAY_NAME} 模型配置`;
      btn.setAttribute("aria-label", `${AGENT_DISPLAY_NAME} 模型配置`);
      btn.innerHTML = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>`;
      btn.addEventListener("click", openConfigModal);
      actions.insertBefore(btn, actions.firstChild);
    }
  }

  // 3) Mount inline model switcher in the composer toolbar (left of 询问 v)
  const panelRoot = header?.parentElement;
  if (!panelRoot || panelRoot.querySelector("#local-agent-composer-model-btn")) return;

  // Locate the composer footer right group (the flex row containing RunModePopover & send arrow)
  const bars = panelRoot.querySelectorAll("div.justify-between");
  for (const bar of bars) {
    const rightGroup = bar.lastElementChild;
    if (!rightGroup || rightGroup.children.length < 2) continue;
    // Verify this bar also has the '@' button on the left
    if (!bar.textContent || !bar.textContent.includes("@")) continue;

    const wrap = document.createElement("div");
    wrap.className = "la-composer-model-wrap";

    const btn = document.createElement("button");
    btn.id = "local-agent-composer-model-btn";
    btn.type = "button";
    btn.className = "la-composer-model-btn notranslate";
    btn.setAttribute("translate", "no");
    btn.title = "Cambiar modelo actual";
    btn.innerHTML = `<span class="la-composer-model-label">${escapeHtml(getActiveModelDisplay(cachedConfig))}</span><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>`;
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      toggleModelMenu(btn);
    });

    const sep = document.createElement("span");
    sep.className = "la-composer-sep";

    wrap.appendChild(btn);
    wrap.appendChild(sep);
    rightGroup.insertBefore(wrap, rightGroup.firstChild);

    if (!cachedConfig) {
      loadAgentConfig().then(() => refreshComposerModelLabel());
    }
    break;
  }
}

app.registerExtension({
  name: "ComfyUI.YoYoAgent",
  setup() {
    injectStyles();
    loadAgentConfig().then(() => integrateAgentPanelDom());
    let pendingRaf = null;
    const observer = new MutationObserver(() => {
      if (pendingRaf !== null) return;
      pendingRaf = requestAnimationFrame(() => {
        pendingRaf = null;
        integrateAgentPanelDom();
      });
    });
    observer.observe(document.body, { childList: true, subtree: true });
  },
});
