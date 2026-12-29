/**
 * LocalAgent: saved-workflow restore adapter for ComfyUI Desktop 1.62.3.
 * Only handles the missing local GET /workflows/{uuid}/sidebar-file response.
 * No Cloud authentication, conversation state, or canvas changes.
 */
import { api } from "../../scripts/api.js";

const PATCHED = Symbol.for("local-agent.saved-workflow-restore.v1");
const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]"]);
const SIDEBAR_ROUTE =
  /^\/workflows\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/sidebar-file$/i;

function isLocalApi(client, page, route) {
  try {
    const here = new URL(page);
    const target = new URL(client.apiURL(route), here);
    return (
      (here.protocol === "http:" || here.protocol === "https:") &&
      LOOPBACK.has(here.hostname) &&
      target.origin === here.origin &&
      client.ports?.isCloud !== true
    );
  } catch {
    return false;
  }
}

function safeRelativePath(path) {
  if (typeof path !== "string" || /[\\:\u0000-\u001f\u007f]/.test(path)) return null;
  const parts = path.split("/");
  if (parts.some(part => !part || part === "." || part === "..")) return null;
  return /\.json$/i.test(path) ? path : null;
}

async function findIndexedPath(read, workflowId, signal) {
  let offset = 0;
  // The Desktop server's native /api/workflows index owns the UUID-to-path map.
  // Never derive IDs, search by name, or guess a workflow from the active canvas.
  for (let page = 0; page < 100; page++) {
    const result = await read(`/workflows?limit=100&offset=${offset}`, { method: "GET", signal });
    if (!result.ok) return null;
    const data = await result.json();
    if (!Array.isArray(data?.data)) return null;
    const matches = data.data.filter(item => item?.id === workflowId);
    if (matches.length) {
      return matches.length === 1 ? safeRelativePath(matches[0].path) : null;
    }
    if (data.pagination?.has_more !== true || data.data.length === 0) return null;
    offset += data.data.length;
  }
  return null;
}

async function resolveSidebarFile(read, workflowId, signal) {
  const relative = await findIndexedPath(read, workflowId, signal);
  if (relative === null) return null;

  // This is the same live userdata listing used by workflowStore.syncWorkflows.
  // It verifies that the indexed file actually exists under workflows/.
  const result = await read(
    "/userdata?dir=workflows&recurse=true&split=false&full_info=true",
    { method: "GET", signal },
  );
  if (!result.ok) return null;
  const files = await result.json();
  if (!Array.isArray(files)) return null;
  const matches = files.filter(file => file?.path === relative);
  if (matches.length !== 1) return null;
  const file = matches[0];
  const modified = typeof file.modified === "string"
    ? Date.parse(file.modified)
    : file.modified;
  if (
    typeof modified !== "number" || !Number.isFinite(modified) ||
    !Number.isSafeInteger(Math.trunc(modified)) ||
    !Number.isSafeInteger(file.size) || file.size < 0
  ) return null;

  const data = {
    path: `workflows/${relative}`,
    modified: Math.trunc(modified),
    size: file.size,
  };
  const response = new Response(JSON.stringify(data), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
  // Current generated API schema uses int64/BigInt for "modified".
  // Keep the JSON text ordinary, but expose the actual BigInt to the local
  // REST client's response.json() validator, which consumes only "path".
  Object.defineProperty(response, "json", {
    value: async () => ({ ...data, modified: BigInt(data.modified) }),
  });
  return response;
}

export function installLocalAgentRestore(client, page) {
  if (client[PATCHED] || typeof client.fetchApi !== "function") return false;
  const original = client.fetchApi;
  client.fetchApi = async function (route, init) {
    const match = typeof route === "string" ? SIDEBAR_ROUTE.exec(route) : null;
    const candidate = match &&
      (init?.method ?? "GET").toUpperCase() === "GET" &&
      isLocalApi(this, page, route);

    // Always defer to the native handler first. Never replace successful
    // responses, 401/403, 409 (out of sync), or any other error.
    const response = await original.call(this, route, init);
    if (!candidate || response.status !== 404) return response;

    try {
      const read = (path, options) => original.call(this, path, options);
      const resolved = await resolveSidebarFile(read, match[1], init?.signal);
      if (resolved) {
        console.info("[LocalAgent Restore] Saved workflow restored:", match[1]);
        return resolved;
      }
    } catch (error) {
      if (init?.signal?.aborted) throw error;
      console.warn("[LocalAgent Restore] Could not resolve saved workflow:", error);
    }
    // Unmapped/removed/temporary workflow: retain the genuine 404.
    return response;
  };
  Object.defineProperty(client, PATCHED, { value: true });
  return true;
}

if (LOOPBACK.has(window.location.hostname)) {
  installLocalAgentRestore(api, window.location.href);
}
