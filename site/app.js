/* ============================================================================
 * MODULAR TALENT SIMULATOR ENGINE (app.js)
 * ============================================================================ */
const EMPTY_CONFIG = {
  title: "Talent Simulator",
  subtitle: "Select a preset or load a .json file",
  maxPoints: 30,
  baseStats: {},
  exclusiveGroups: {},
  nodes: [],
  edges: [],
  loadoutSlots: [],

};

const PRESETS_DIR = "presets";
const STORAGE_KEY = "modular_talent_sim_builds_v3";
const DRAFTS_KEY = "modular_talent_sim_drafts_v1";
const HAVOC_STORAGE_KEY = "modular_talent_sim_havoc_v1";
let havocData = null;
let currentHavocRank = localStorage.getItem(HAVOC_STORAGE_KEY) || "";
let curiosData = null;
let curios = [
  { b: 0, p: [0, 0, 0] },
  { b: 0, p: [0, 0, 0] },
  { b: 0, p: [0, 0, 0] },
];

function makeEmptyCurios() {
  const n = curiosData?.slots || 3;
  const p = curiosData?.perksPerSlot || 3;
  return Array.from({ length: n }, () => ({ b: 0, p: Array(p).fill(0) }));
}

function cloneCurios(src = curios) {
  const out = makeEmptyCurios();
  if (!Array.isArray(src)) return out;
  out.forEach((slot, i) => {
    const s = src[i];
    if (!s) return;
    slot.b = Number(s.b || 0);
    for (let j = 0; j < slot.p.length; j++) slot.p[j] = Number(s.p?.[j] || 0);
  });
  return out;
}

function hasAnyCurios(src = curios) {
  return Array.isArray(src) && src.some(c => (c?.b || 0) > 0 || (c?.p || []).some(v => v > 0));
}

function getDraftKey() {
  if (!config.nodes.length) return null;
  return currentPresetId ? `preset:${currentPresetId}` : `custom:${config.title || "untitled"}`;
}

function getAllDrafts() {
  try { return JSON.parse(localStorage.getItem(DRAFTS_KEY) || "{}"); }
  catch { return {}; }
}

function saveCurrentDraft() {
  const key = getDraftKey();
  if (!key) return;
  const compact = {};
  for (const [id, r] of Object.entries(ranks)) {
    if (r > 0 && !nodeMap.get(id)?.autoActive) compact[id] = r;
  }
  const hasGear = Object.keys(loadout).length > 0;
  const hasCur = hasAnyCurios();
  const drafts = getAllDrafts();
  if (Object.keys(compact).length > 0 || hasGear || hasCur) {
    drafts[key] = {
      ranks: compact,
      loadout: { ...loadout },
      ...(hasCur ? { curios: cloneCurios() } : {}),
    };
  } else {
    delete drafts[key];
  }
  try { localStorage.setItem(DRAFTS_KEY, JSON.stringify(drafts)); } catch {}
}

function restoreDraftForCurrent() {
  const key = getDraftKey();
  if (!key) return false;
  const saved = getAllDrafts()[key];
  if (!saved) return false;
  const savedRanks = ("ranks" in saved && typeof saved.ranks === "object") ? saved.ranks : saved;
  ranks = {};
  applyAutoActiveRoots();
  for (const [id, r] of Object.entries(savedRanks || {})) {
    const n = nodeMap.get(id);
    if (n && Number(r) > 0) ranks[id] = Math.min(n.maxRank, Number(r));
  }
  loadout = {};
  for (const slot of (config.loadoutSlots || [])) {
    const v = Number((saved.loadout || {})[slot.id] || 0);
    if (v > 0 && v <= (slot.options?.length || 0)) loadout[slot.id] = v;
  }
  curios = saved.curios ? cloneCurios(saved.curios) : makeEmptyCurios();
  renderLoadoutBar();
  renderCuriosPanel();
  render();
  return true;
}

let presets = [];             // Loaded from presets/index.json
let currentPresetId = null;   // Active preset ID (null if loaded from local file/blank)
let config = structuredClone(EMPTY_CONFIG);
let nodeMap = new Map();
let adjMap = new Map();
let ranks = {};
let loadout = {}; // { [slotId]: 1-based option index }
let mode = "play";            // 'play' | 'edit'
let editorTool = "select";    // 'select' | 'swap' | 'add' | 'edge' | 'conflict'
let inspectedId = null;
let hoveredId = null;
let linkSourceId = null;
let searchTerm = "";
let mobileTapMode = "select"; // 'select' | 'inspect' (mobile only)
let lastTouchDragAt = 0;

function isMobileLayout() {
  return window.matchMedia("(max-width: 900px)").matches;
}

const CELL_W = 136.8;
const CELL_H = 127.2;
const PAD_X = 160;
const PAD_Y = 140;
const view = { x: 0, y: 0, scale: 1 };

function escapeHtml(s = "") {
  return String(s).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.remove("show"), 2600);
}

/* ============================================================================
 * PRESET DIRECTORY LOADER (presets/index.json)
 * ============================================================================ */
async function loadPresetManifest() {
  const select = document.getElementById("preset-select");
  try {
    const res = await fetch(`${PRESETS_DIR}/index.json`, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const list = await res.json();
    if (!Array.isArray(list)) throw new Error("index.json must be an array.");
    presets = list;

    select.innerHTML = `<option value="">-- Select Preset --</option>` +
      presets.map(p => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name || p.file)}</option>`).join("");
  } catch (err) {
    console.error("Failed to load presets/index.json:", err);
    presets = [];
    select.innerHTML = `<option value="">-- Presets (${escapeHtml(err.message)}) --</option>`;
  }
}

async function loadHavocData() {
  const select = document.getElementById("havoc-select");
  if (!select) return;
  try {
    const res = await fetch(`${PRESETS_DIR}/havoc.json`, { cache: "no-store" });
    if (!res.ok) return;
    const parsed = await res.json();
    if (!parsed?.ranks) return;
    havocData = parsed;

    const rankKeys = Object.keys(havocData.ranks).sort((a, b) => Number(a) - Number(b));
    select.innerHTML = `<option value="">Off</option>` +
      rankKeys.map(r => `<option value="${escapeHtml(r)}">Rank ${escapeHtml(r)}</option>`).join("");

    if (currentHavocRank && !havocData.ranks[currentHavocRank]) currentHavocRank = "";
    select.value = currentHavocRank;

    select.addEventListener("change", e => {
      currentHavocRank = e.target.value;
      try {
        if (currentHavocRank) localStorage.setItem(HAVOC_STORAGE_KEY, currentHavocRank);
        else localStorage.removeItem(HAVOC_STORAGE_KEY);
      } catch {}
      renderStatsTable();
    });
    renderStatsTable();
  } catch {
    havocData = null;
  }
}

async function loadCuriosData() {
  try {
    const res = await fetch(`${PRESETS_DIR}/curios.json`, { cache: "no-store" });
    if (!res.ok) return;
    const parsed = await res.json();
    if (!Array.isArray(parsed?.blessings)) return;
    curiosData = parsed;
    curios = cloneCurios(curios);
    renderCuriosPanel();
    renderStatsTable();
  } catch {
    curiosData = null;
  }
}

async function loadPresetById(presetId, silent = false, restoreDraft = true) {
  saveCurrentDraft();
  if (!presetId) {
    currentPresetId = null;
    initConfig(EMPTY_CONFIG, false);
    clearUrlHash();
    return false;
  }

  const entry = presets.find(p => p.id === presetId || p.file.replace(/\.json$/i, "") === presetId);
  if (!entry) {
    if (!silent) showToast(`Preset "${presetId}" not found in presets/index.json.`);
    return false;
  }

  try {
    const res = await fetch(`${PRESETS_DIR}/${entry.file}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const parsed = await res.json();
    if (!Array.isArray(parsed.nodes)) throw new Error("Invalid tree JSON.");

    currentPresetId = entry.id;
    document.getElementById("preset-select").value = entry.id;
    initConfig(parsed, false);
    if (restoreDraft) {
      restoreDraftForCurrent();
      syncUrlHashQuiet();
    }
    fitView(true);
    if (!silent) showToast(`Loaded "${entry.name || entry.file}"`);
    return true;
  } catch (err) {
    showToast(`Failed to load ${entry.file}: ${err.message}`);
    return false;
  }
}

/* ============================================================================
 * COMPACT BIT-PACKED BUILD CODES & SHARE LINKS
 * Format: "<presetId>:<base64url-bitmask>" (e.g. "sn-1.14:AQ8gC4")
 * Uses ceil(log2(maxRank + 1)) bits per non-autoActive node in config order.
 * ============================================================================ */
function encodeBuildCode(state = ranks, presetId = currentPresetId, gear = loadout) {
  if (!config.nodes.length) return "";
  const bytes = [];
  let bitPos = 0;

  for (const n of config.nodes) {
    if (n.autoActive) continue;
    const maxR = n.maxRank || 1;
    const bits = Math.max(1, Math.ceil(Math.log2(maxR + 1)));
    const val = Math.min(maxR, getRank(n.id, state));
    for (let b = 0; b < bits; b++) {
      const byteIdx = bitPos >> 3;
      if (bytes.length <= byteIdx) bytes.push(0);
      if ((val >> b) & 1) bytes[byteIdx] |= (1 << (bitPos & 7));
      bitPos++;
    }
  }
  while (bytes.length > 0 && bytes[bytes.length - 1] === 0) bytes.pop();

  let bin = "";
  for (const byte of bytes) bin += String.fromCharCode(byte);
  const payload = bin
    ? btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")
    : "";

  const gearVals = (config.loadoutSlots || []).map(s => gear[s.id] || 0);
  const gearStr = gearVals.some(v => v > 0)
    ? "~" + gearVals.map(v => v.toString(36)).join(".")
    : "";
  const curioStr = encodeCuriosPayload();
  const prefix = presetId || "custom";
  const body = payload + gearStr + curioStr;
  return body ? `${prefix}:${body}` : prefix;
}

function encodeCuriosPayload(cList = curios) {
  if (!curiosData || !Array.isArray(cList)) return "";
  const parts = cList.map(c => {
    const vals = [c?.b || 0, ...(c?.p || [0, 0, 0]).slice(0, 3)];
    return vals.some(v => v > 0) ? vals.map(v => v.toString(36)).join("") : "";
  });
  while (parts.length > 0 && parts[parts.length - 1] === "") parts.pop();
  return parts.length ? "!" + parts.join(".") : "";
}

function decodeBitPayload(payload) {
  if (!payload) return {};
  let b64 = payload.replace(/-/g, "+").replace(/_/g, "/");
  while (b64.length % 4) b64 += "=";
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);

  const out = {};
  let bitPos = 0;
  for (const n of config.nodes) {
    if (n.autoActive) continue;
    const maxR = n.maxRank || 1;
    const bits = Math.max(1, Math.ceil(Math.log2(maxR + 1)));
    let val = 0;
    for (let b = 0; b < bits; b++) {
      const byteIdx = bitPos >> 3;
      if (byteIdx < bytes.length && ((bytes[byteIdx] >> (bitPos & 7)) & 1)) {
        val |= (1 << b);
      }
      bitPos++;
    }
    if (val > 0) out[n.id] = Math.min(maxR, val);
  }
  return out;
}


function decodeGearPayload(gearPayload) {
  const out = {};
  if (!gearPayload || !config.loadoutSlots?.length) return out;
  const parts = gearPayload.split(".");
  config.loadoutSlots.forEach((slot, i) => {
    const idx = parseInt(parts[i] || "0", 36);
    if (!Number.isNaN(idx) && idx > 0 && idx <= (slot.options?.length || 0)) {
      out[slot.id] = idx;
    }
  });
  return out;
}

function decodeCuriosPayload(curioPayload) {
  const out = makeEmptyCurios();
  if (!curioPayload || !curiosData) return out;
  const maxB = curiosData.blessings?.length || 0;
  const maxP = curiosData.perks?.length || 0;
  curioPayload.split(".").slice(0, out.length).forEach((seg, i) => {
    if (!seg) return;
    const b = parseInt(seg[0] || "0", 36);
    if (!Number.isNaN(b) && b > 0 && b <= maxB) out[i].b = b;
    for (let j = 0; j < out[i].p.length; j++) {
      const p = parseInt(seg[j + 1] || "0", 36);
      if (!Number.isNaN(p) && p > 0 && p <= maxP) out[i].p[j] = p;
    }
  });
  return out;
}

async function applyBuildCode(rawInput, toastLabel = "Build loaded from code.") {
  let str = String(rawInput || "").trim();
  if (!str) return false;
  if (str.includes("#")) str = str.slice(str.indexOf("#") + 1);
  if (str.startsWith("b=")) str = str.slice(2);

  const sep = str.indexOf(":");
  const prefix = sep >= 0 ? str.slice(0, sep) : str;
  const rest = sep >= 0 ? str.slice(sep + 1) : "";
  const bang = rest.indexOf("!");
  const beforeCurio = bang >= 0 ? rest.slice(0, bang) : rest;
  const curioPayload = bang >= 0 ? rest.slice(bang + 1) : "";
  const tilde = beforeCurio.indexOf("~");
  const talentPayload = tilde >= 0 ? beforeCurio.slice(0, tilde) : beforeCurio;
  const gearPayload = tilde >= 0 ? beforeCurio.slice(tilde + 1) : "";

  if (prefix && prefix !== "custom" && prefix !== currentPresetId) {
    const ok = await loadPresetById(prefix, true, false);
    if (!ok) {
      if (!config.nodes.length) {
        showToast(`Preset "${prefix}" not found. Load its JSON first.`);
        return false;
      }
    }
  }

  if (!config.nodes.length) {
    showToast("Load a matching tree JSON before importing a custom build code.");
    return false;
  }

  try {
    loadBuildState(
      decodeBitPayload(talentPayload),
      toastLabel,
      decodeGearPayload(gearPayload),
      decodeCuriosPayload(curioPayload)
    );
    return true;
  } catch {
    showToast("Invalid build code.");
    return false;
  }
}

function syncUrlHashQuiet() {
  if (!config.nodes.length) { clearUrlHash(); return; }
  const code = encodeBuildCode();
  try { history.replaceState(null, "", code ? `#${code}` : location.pathname + location.search); } catch {}
}

function clearUrlHash() {
  try { history.replaceState(null, "", location.pathname + location.search); } catch {}
}

/* ============================================================================
 * GRAPH RULES & STATE
 * ============================================================================ */
function getGroupSpec(groupId) {
  const raw = config.exclusiveGroups?.[groupId];
  if (!raw) return { label: groupId, max: 1 };
  if (typeof raw === "string") return { label: raw, max: 1 };
  return { label: raw.label || groupId, max: raw.max ?? 1 };
}

function rebuildIndexes() {
  nodeMap = new Map();
  adjMap = new Map();
  config.edges = config.edges || [];
  config.baseStats = config.baseStats || {};
  config.exclusiveGroups = config.exclusiveGroups || {};

  for (const n of config.nodes) {
    n.cost = n.cost ?? 1;
    n.maxRank = n.maxRank ?? 1;
    n.requiresAny = n.requiresAny ?? [];
    n.requiresAll = n.requiresAll ?? [];
    n.incompatibleWith = n.incompatibleWith ?? [];
    n.minPointsSpent = n.minPointsSpent ?? 0;
    n.stats = n.stats ?? {};
    nodeMap.set(n.id, n);
    adjMap.set(n.id, new Set());
  }

  const seen = new Set();
  const cleanEdges = [];
  for (const [a, b] of config.edges) {
    if (!nodeMap.has(a) || !nodeMap.has(b) || a === b) continue;
    const key = a < b ? `${a}|${b}` : `${b}|${a}`;
    if (seen.has(key)) continue;
    seen.add(key);
    cleanEdges.push([a, b]);
    adjMap.get(a).add(b);
    adjMap.get(b).add(a);
  }
  config.edges = cleanEdges;
}

function applyAutoActiveRoots() {
  for (const n of config.nodes) if (n.autoActive) ranks[n.id] = 1;
}

function initConfig(newCfg, keepRanks = false) {
  config = structuredClone(newCfg);
  rebuildIndexes();
  if (!keepRanks) ranks = {};
  if (!keepRanks) loadout = {};
  if (!keepRanks) curios = makeEmptyCurios();
  for (const id of Object.keys(ranks)) if (!nodeMap.has(id)) delete ranks[id];
  applyAutoActiveRoots();

  inspectedId = null;
  hoveredId = null;
  linkSourceId = null;

  document.title = config.title ? `${config.title} — Talent Simulator` : "Modular Talent Simulator";
  document.getElementById("tree-title").textContent = config.title || "Talent Simulator";
  document.getElementById("tree-subtitle").textContent = config.subtitle || "";
  document.getElementById("points-max").textContent = config.nodes.length ? (config.maxPoints ?? 30) : 0;
  document.getElementById("inspector-body").innerHTML = config.nodes.length
    ? "Hover or click any node to inspect its details."
    : "Load a tree, then hover or click any node to inspect its details.";

  syncTreeEditorFields();
  renderLoadoutBar();
  renderCuriosPanel();
  render();
  renderSavedBuilds();
}

function getRank(id, state = ranks) { return state[id] || 0; }
function getTotalPoints(state = ranks) {
  let sum = 0;
  for (const [id, r] of Object.entries(state)) {
    const n = nodeMap.get(id);
    if (n && r > 0) sum += r * n.cost;
  }
  return sum;
}
function getPointsBelowGate(gate, state = ranks) {
  let sum = 0;
  for (const [id, r] of Object.entries(state)) {
    const n = nodeMap.get(id);
    if (n && r > 0 && (n.minPointsSpent || 0) < gate) sum += r * n.cost;
  }
  return sum;
}

function getPairwiseConflicts(nodeId) {
  const node = nodeMap.get(nodeId);
  const out = new Set();
  if (!node) return out;
  for (const id of node.incompatibleWith) if (nodeMap.has(id) && id !== nodeId) out.add(id);
  for (const other of config.nodes) {
    if (other.id !== nodeId && other.incompatibleWith.includes(nodeId)) out.add(other.id);
  }
  return out;
}

function getAllVisualConflicts(nodeId) {
  const out = getPairwiseConflicts(nodeId);
  const node = nodeMap.get(nodeId);
  if (node?.exclusiveGroup) {
    for (const other of config.nodes) {
      if (other.id !== nodeId && other.exclusiveGroup === node.exclusiveGroup) out.add(other.id);
    }
  }
  return out;
}

function evaluateAdd(nodeId, state = ranks, invalidSet = null) {
  const node = nodeMap.get(nodeId);
  if (!node) return { ok: false, reason: "Unknown node." };

  const curRank = getRank(nodeId, state);
  if (curRank >= node.maxRank) return { ok: false, reason: "Already at maximum rank." };
  if (getTotalPoints(state) + node.cost > config.maxPoints) {
    return { ok: false, reason: `Not enough points (needs ${node.cost}).` };
  }

  if (node.exclusiveGroup && curRank === 0) {
    const spec = getGroupSpec(node.exclusiveGroup);
    const active = config.nodes.filter(
      o => o.id !== node.id && o.exclusiveGroup === node.exclusiveGroup && getRank(o.id, state) > 0
    );
    if (active.length >= spec.max) {
      return { ok: false, blocked: true, reason: `Limit reached for ${spec.label}: ${active.map(o => o.name).join(", ")}.` };
    }
  }

  for (const cid of getPairwiseConflicts(nodeId)) {
    if (getRank(cid, state) > 0) {
      return { ok: false, blocked: true, reason: `Incompatible with "${nodeMap.get(cid).name}".` };
    }
  }

  if (node.minPointsSpent > 0 && getPointsBelowGate(node.minPointsSpent, state) < node.minPointsSpent) {
    return { ok: false, reason: `Requires ${node.minPointsSpent} points spent in earlier tiers.` };
  }

  const invalid = invalidSet || findInvalidNodes(state);
  const isConnected = id => getRank(id, state) > 0 && !invalid.has(id);

  if (node.requiresAll.length > 0) {
    const missing = node.requiresAll.filter(id => !isConnected(id));
    if (missing.length > 0) {
      return { ok: false, reason: `Requires: ${missing.map(id => nodeMap.get(id)?.name || id).join(", ")}.` };
    }
  }

  if (node.requiresAny.length > 0 && !node.requiresAny.some(id => isConnected(id))) {
    return { ok: false, reason: `Requires one of: ${node.requiresAny.map(id => nodeMap.get(id)?.name || id).join(" or ")}.` };
  }

  const neighbors = adjMap.get(nodeId);
  if (!node.isRoot && neighbors && neighbors.size > 0) {
    if (![...neighbors].some(nb => isConnected(nb))) {
      return { ok: false, reason: "Must connect to an active connected node." };
    }
  }

  return { ok: true, reason: "Available to select." };
}

function findInvalidNodes(simState) {
  const activeIds = Object.keys(simState).filter(id => simState[id] > 0 && nodeMap.has(id));
  const reachable = new Set();

  for (const id of activeIds) {
    const n = nodeMap.get(id);
    const hasEdges = (adjMap.get(id)?.size || 0) > 0;
    if (n.isRoot || (!hasEdges && n.requiresAny.length === 0 && n.requiresAll.length === 0)) reachable.add(id);
  }

  let changed = true;
  while (changed) {
    changed = false;
    for (const id of activeIds) {
      if (reachable.has(id)) continue;
      const n = nodeMap.get(id);
      const nbs = adjMap.get(id);
      const edgeOk = !nbs || nbs.size === 0 || [...nbs].some(nb => reachable.has(nb));
      const anyOk = n.requiresAny.length === 0 || n.requiresAny.some(p => reachable.has(p));
      const allOk = n.requiresAll.length === 0 || n.requiresAll.every(p => reachable.has(p));
      if (edgeOk && anyOk && allOk) { reachable.add(id); changed = true; }
    }
  }

  const invalid = new Set();
  for (const id of activeIds) {
    const n = nodeMap.get(id);
    if (!reachable.has(id)) invalid.add(id);
    else if (n.minPointsSpent > 0 && getPointsBelowGate(n.minPointsSpent, simState) < n.minPointsSpent) invalid.add(id);
  }
  return invalid;
}

window.tryAddRank = function tryAddRank(nodeId) {
  const prevBroken = findInvalidNodes(ranks);
  const check = evaluateAdd(nodeId, ranks, prevBroken);
  if (!check.ok) { showToast(check.reason); return; }
  ranks[nodeId] = getRank(nodeId) + 1;
  const nextBroken = findInvalidNodes(ranks);
  const reconnected = [...prevBroken].filter(id => !nextBroken.has(id)).length;
  if (reconnected > 0) {
    showToast(`Reconnected ${reconnected} node${reconnected === 1 ? "" : "s"}.`);
  }
  saveCurrentDraft();
  syncUrlHashQuiet();
  render();
};

window.tryRemoveRank = function tryRemoveRank(nodeId, cascade = false) {
  const node = nodeMap.get(nodeId);
  if (!node || node.autoActive) { showToast("Core hub node is always active."); return; }
  const cur = getRank(nodeId);
  if (cur <= 0) return;

  const prevBroken = findInvalidNodes(ranks);
  const sim = { ...ranks, [nodeId]: cur - 1 };
  if (sim[nodeId] === 0) delete sim[nodeId];

  if (!cascade) {
    ranks = sim;
    const broken = findInvalidNodes(ranks);
    const newlyBroken = [...broken].filter(id => !prevBroken.has(id)).length;
    if (newlyBroken > 0) {
      showToast(`${newlyBroken} node${newlyBroken === 1 ? "" : "s"} disconnected (highlighted red). Reconnect or Shift+Click to cascade.`);
    }
  } else {
    let broken = findInvalidNodes(sim);
    let toDrop = [...broken].filter(id => !prevBroken.has(id));
    while (toDrop.length > 0) {
      for (const id of toDrop) delete sim[id];
      broken = findInvalidNodes(sim);
      toDrop = [...broken].filter(id => !prevBroken.has(id));
    }
    ranks = sim;
  }
  saveCurrentDraft();
  syncUrlHashQuiet();
  render();
};

window.pruneDisconnected = function pruneDisconnected() {
  const broken = findInvalidNodes(ranks);
  if (!broken.size) return;
  for (const id of broken) delete ranks[id];
  saveCurrentDraft();
  syncUrlHashQuiet();
  render();
  showToast(`Removed ${broken.size} disconnected node${broken.size === 1 ? "" : "s"}.`);
};

window.focusFirstDisconnected = function focusFirstDisconnected() {
  const broken = findInvalidNodes(ranks);
  const first = broken.values().next().value;
  if (first) window.focusNode(first);
};

/* ============================================================================
 * VIEWPORT (PAN & ZOOM)
 * ============================================================================ */
function getCoords(node) { return { px: PAD_X + node.x * CELL_W, py: PAD_Y + node.y * CELL_H }; }

function applyTransform() {
  document.getElementById("tree-stage").style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
  document.getElementById("zoom-readout").textContent = `${Math.round(view.scale * 100)}%`;
}

function zoomAt(clientX, clientY, factor) {
  const rect = document.getElementById("canvas-wrapper").getBoundingClientRect();
  const mx = clientX - rect.left, my = clientY - rect.top;
  const wx = (mx - view.x) / view.scale, wy = (my - view.y) / view.scale;
  const minScale = isMobileLayout() ? 0.16 : 0.28;
  const nextScale = Math.min(2.4, Math.max(minScale, view.scale * factor));
  view.x = mx - wx * nextScale;
  view.y = my - wy * nextScale;
  view.scale = nextScale;
  applyTransform();
}

function fitView(align = "fit") {
  if (align === true) align = "top";
  if (align === false) align = "fit";
  if (!config.nodes.length) {
    view.x = 0; view.y = 0; view.scale = 1;
    applyTransform();
    return;
  }
  const rect = document.getElementById("canvas-wrapper").getBoundingClientRect();
  const xs = config.nodes.map(n => getCoords(n).px);
  const ys = config.nodes.map(n => getCoords(n).py);
  const minX = Math.min(...xs) - 105, maxX = Math.max(...xs) + 105;
  const minY = Math.min(...ys) - 85,  maxY = Math.max(...ys) + 115;
  const w = maxX - minX, h = maxY - minY;

  const mobile = isMobileLayout();
  if (align === "top" || align === "bottom") {
    const scale = Math.min(1.0, Math.max(mobile ? 0.34 : 0.55, (rect.width - 40) / w));
    view.scale = scale;
    view.x = (rect.width - w * scale) / 2 - minX * scale;
    view.y = align === "top"
      ? 24 - minY * scale
      : (rect.height - (mobile ? 116 : 68)) - maxY * scale;
  } else {
    const scale = Math.min(1.2, Math.max(mobile ? 0.16 : 0.25, Math.min((rect.width - 40) / w, (rect.height - (mobile ? 130 : 80)) / h)));
    view.scale = scale;
    view.x = (rect.width - w * scale) / 2 - minX * scale;
    view.y = ((mobile ? rect.height - 60 : rect.height) - h * scale) / 2 - minY * scale;
  }
  applyTransform();
}

function setZoom100() {
  const rect = document.getElementById("canvas-wrapper").getBoundingClientRect();
  const cx = rect.width / 2, cy = rect.height / 2;
  const wx = (cx - view.x) / view.scale;
  const wy = (cy - view.y) / view.scale;
  view.scale = 1.0;
  view.x = cx - wx;
  view.y = cy - wy;
  applyTransform();
}

/* ============================================================================
 * RENDERING
 * ============================================================================ */
function nodeMatchesSearch(node, q) {
  if (!q) return false;
  const hay = `${node.name} ${node.description || ""} ${node.notes || ""} ${Object.keys(node.stats || {}).join(" ")}`.toLowerCase();
  return hay.includes(q);
}

function render() {
  const svg = document.getElementById("edges-svg");
  const nodesLayer = document.getElementById("nodes-layer");
  const emptyEl = document.getElementById("empty-state");
  emptyEl.classList.toggle("hidden", config.nodes.length > 0 || mode === "edit");

  const q = searchTerm.trim().toLowerCase();
  const invalidNodes = findInvalidNodes(ranks);

  let svgHtml = "";
  for (const [aId, bId] of config.edges) {
    const a = nodeMap.get(aId), b = nodeMap.get(bId);
    if (!a || !b) continue;
    const pa = getCoords(a), pb = getCoords(b);
    const aAct = getRank(aId) > 0, bAct = getRank(bId) > 0;
    const aInv = invalidNodes.has(aId), bInv = invalidNodes.has(bId);

    let stroke = "#2e2d2b", sw = 2.0;   // Unreachable (subdued neutral dark grey)
    if (aAct && bAct) {
      if (aInv || bInv) {
        stroke = "#e05a5a";             // Disconnected active path
        sw = 3.2;
      } else {
        const isGold = ["act", "ability", "blitz", "subnode"].includes(a.type) || ["act", "ability", "blitz", "subnode"].includes(b.type);
        const isAura = a.type === "aura" || b.type === "aura";
        const isPurple = a.type === "keystone" || b.type === "keystone" || a.type === "keystone_mod" || b.type === "keystone_mod";
        stroke = isAura ? "#59c98d" : (isGold ? "#dfb647" : (isPurple ? "#b56bff" : "#5bc0eb"));
        sw = 3.5;
      }
    } else if ((aAct && !aInv) || (bAct && !bInv)) {
      stroke = "#5e5c57";               // Reachable from connected tree
      sw = 2.4;
    }
    svgHtml += `<line x1="${pa.px}" y1="${pa.py}" x2="${pb.px}" y2="${pb.py}" stroke="${stroke}" stroke-width="${sw}" stroke-linecap="round" />`;
  }
  svg.innerHTML = svgHtml;
  renderConflictOverlay();

  nodesLayer.innerHTML = "";
  for (const node of config.nodes) {
    const { px, py } = getCoords(node);
    const r = getRank(node.id);
    const isOrphan = r > 0 && invalidNodes.has(node.id);
    const addCheck = evaluateAdd(node.id, ranks, invalidNodes);

    const div = document.createElement("div");
    div.className = `node type-${node.type || "talent"}`;
    if (r > 0) {
      div.classList.add("active");
      if (isOrphan) div.classList.add("orphaned");
    }
    else if (addCheck.ok) div.classList.add("available");
    else if (addCheck.blocked) div.classList.add("blocked");

    if (q) {
      if (nodeMatchesSearch(node, q)) div.classList.add("search-match");
      else div.classList.add("search-dim");
    }
    if (mode === "edit" && inspectedId === node.id) div.classList.add("editor-selected");
    if (mode === "edit" && linkSourceId === node.id) div.classList.add("link-source");

    div.style.left = `${px}px`;
    div.style.top = `${py}px`;
    div.dataset.id = node.id;

    const pill = node.maxRank > 1
      ? `<span class="node-rank-pill">${r}/${node.maxRank}</span>`
      : (node.cost > 1 ? `<span class="node-rank-pill">${node.cost}pt</span>` : "");

    const mediaHtml = node.img
      ? `<img class="node-img" src="${escapeHtml(node.img)}" alt="" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='inline'" /><span class="node-glyph" style="display:none">${escapeHtml(node.icon || "•")}</span>`
      : `<span class="node-glyph">${escapeHtml(node.icon || "•")}</span>`;

    div.innerHTML = `${mediaHtml}<span class="node-label">${escapeHtml(node.name)}</span>${pill}`;
    attachNodeEvents(div, node);
    nodesLayer.appendChild(div);
  }

  document.getElementById("points-spent").textContent = getTotalPoints();
  renderInvalidBanner(invalidNodes);
  renderSummary(invalidNodes);
  renderStatsTable(invalidNodes);
  if (mode === "play" && (hoveredId || inspectedId)) renderInspector(hoveredId || inspectedId);
  else if (mode === "edit") populateNodeEditor(inspectedId);
}

function renderConflictOverlay() {
  const svg = document.getElementById("edges-svg");
  svg.querySelectorAll(".conflict-line").forEach(el => el.remove());

  const drawn = new Set();
  const drawConflict = (idA, idB, opacity) => {
    const k = idA < idB ? `${idA}|${idB}` : `${idB}|${idA}`;
    if (drawn.has(k)) return;
    drawn.add(k);
    const pa = getCoords(nodeMap.get(idA)), pb = getCoords(nodeMap.get(idB));
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.setAttribute("class", "conflict-line");
    line.setAttribute("x1", pa.px); line.setAttribute("y1", pa.py);
    line.setAttribute("x2", pb.px); line.setAttribute("y2", pb.py);
    line.setAttribute("stroke", "#e05a5a");
    line.setAttribute("stroke-width", "2");
    line.setAttribute("stroke-dasharray", "5,4");
    line.setAttribute("opacity", String(opacity));
    svg.appendChild(line);
  };

  if (mode === "edit") {
    for (const n of config.nodes) for (const cid of getPairwiseConflicts(n.id)) drawConflict(n.id, cid, 0.72);
  } else {
    const focusId = hoveredId || inspectedId;
    if (focusId && nodeMap.has(focusId)) {
      for (const cid of getAllVisualConflicts(focusId)) drawConflict(focusId, cid, 0.75);
    }
  }
}

function attachNodeEvents(div, node) {
  div.addEventListener("mouseenter", () => {
    if (mode !== "play" || isMobileLayout()) return;
    hoveredId = node.id;
    renderInspector(node.id);
    renderConflictOverlay();
  });
  div.addEventListener("mouseleave", () => {
    if (mode !== "play" || isMobileLayout()) return;
    hoveredId = null;
    if (inspectedId) renderInspector(inspectedId);
    renderConflictOverlay();
  });

  div.addEventListener("mousedown", (e) => {
    if (e.button === 0 && mode === "edit" && editorTool === "select") {
      e.stopPropagation();
      startNodeDrag(e, node);
    }
  });

  div.addEventListener("click", (e) => {
    e.stopPropagation();
    if (div._justDragged) { div._justDragged = false; return; }
    if (Date.now() - lastTouchDragAt < 350) return;
    if (mode === "play") {
      inspectedId = node.id;
      if (isMobileLayout() && mobileTapMode === "inspect") {
        renderInspector(node.id);
        openMobileDrawer("inspector");
        return;
      }
      const r = getRank(node.id);
      if (e.shiftKey && r > 0) tryRemoveRank(node.id, true);
      else if (node.maxRank === 1 && r > 0) tryRemoveRank(node.id, false);
      else tryAddRank(node.id);
      renderInspector(node.id);
      if (isMobileLayout()) updateMobileSelectionBar(node.id);
    } else {
      handleEditorNodeClick(node.id);
    }
  });

  div.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (mode === "play") {
      inspectedId = node.id;
      tryRemoveRank(node.id, e.shiftKey);
      renderInspector(node.id);
    }
  });
}

function renderInvalidBanner(invalidNodes = findInvalidNodes(ranks)) {
  const wrap = document.getElementById("canvas-wrapper");
  if (!wrap) return;
  let banner = document.getElementById("invalid-banner");
  if (!banner) {
    banner = document.createElement("div");
    banner.id = "invalid-banner";
    banner.className = "invalid-banner hidden";
    wrap.appendChild(banner);
  }
  const show = mode === "play" && invalidNodes.size > 0;
  banner.classList.toggle("hidden", !show);
  if (!show) return;
  banner.innerHTML = `
    <span>&#9888; <strong>${invalidNodes.size}</strong> disconnected node${invalidNodes.size === 1 ? "" : "s"}</span>
    <button type="button" onclick="focusFirstDisconnected()">Jump</button>
    <button type="button" class="danger" onclick="pruneDisconnected()">Remove All</button>
  `;
}

function renderInspector(nodeId) {
  const node = nodeMap.get(nodeId);
  const body = document.getElementById("inspector-body");
  if (!node) return;

  const invalidNodes = findInvalidNodes(ranks);
  const r = getRank(node.id);
  const isOrphan = r > 0 && invalidNodes.has(node.id);
  const check = evaluateAdd(node.id, ranks, invalidNodes);
  const pairConflicts = [...getPairwiseConflicts(node.id)].map(id => nodeMap.get(id).name);
  const statEntries = Object.entries(node.stats || {});

  const statusClass = isOrphan ? "error" : ((r > 0 || check.ok) ? "ok" : "error");
  const statusText = node.autoActive
    ? "Always Active (Core Hub)"
    : (isOrphan
      ? "Disconnected — reconnect to the tree or click to remove."
      : (r >= node.maxRank ? "Active" : (r > 0 ? `Rank ${r}/${node.maxRank} — ${check.reason}` : check.reason)));

  const groupHtml = node.exclusiveGroup ? `<br/>Group: <strong>${escapeHtml(getGroupSpec(node.exclusiveGroup).label)}</strong>` : "";
  const conflictHtml = pairConflicts.length ? `<br/>Mutually exclusive with: <span style="color:#ff9c99">${escapeHtml(pairConflicts.join(", "))}</span>` : "";
  const statsHtml = statEntries.length
    ? `<div class="insp-stats">${statEntries.map(([k, v]) => `<span class="stat-chip">${v > 0 ? "+" : ""}${v} ${escapeHtml(k)}</span>`).join("")}</div>` : "";
  const notesHtml = node.notes
    ? `<details class="insp-notes" open><summary>Mechanics &amp; Notes</summary>${escapeHtml(node.notes)}</details>` : "";
  const iconHtml = node.img ? `<img class="insp-icon" src="${escapeHtml(node.img)}" alt="" onerror="this.style.display='none'" />` : "";

  body.innerHTML = `
    <div class="insp-header">
      ${iconHtml}
      <div>
        <div class="insp-title">${escapeHtml(node.name)}</div>
        <div class="insp-meta">
          Slot: <code>${escapeHtml(node.id)}</code> &bull; Type: <strong>${escapeHtml(node.type)}</strong> &bull; Cost: <strong>${node.cost}</strong>
          ${groupHtml}${conflictHtml}
        </div>
      </div>
    </div>
    ${statsHtml}
    <div class="insp-desc">${escapeHtml(node.description || "No tooltip set.")}</div>
    ${notesHtml}
    <div class="insp-status ${statusClass}">${escapeHtml(statusText)}</div>
    <div class="insp-actions">
      <button onclick="tryAddRank('${node.id}')" ${check.ok ? "" : "disabled"}>+ Select</button>
      <button onclick="tryRemoveRank('${node.id}', false)" ${r > 0 && !node.autoActive ? "" : "disabled"}>- Remove</button>
      <button class="danger" onclick="tryRemoveRank('${node.id}', true)" ${r > 0 && !node.autoActive ? "" : "disabled"}>Cascade</button>
    </div>
  `;
}

function renderSummary(invalidNodes = findInvalidNodes(ranks)) {
  const ul = document.getElementById("summary-list");
  const picked = config.nodes.filter(n => getRank(n.id) > 0 && !n.autoActive);
  document.getElementById("selected-count").textContent = picked.length;
  if (!picked.length) {
    ul.innerHTML = `<li style="border-left-color:var(--locked); color:var(--muted); cursor:default;">No talents allocated yet.</li>`;
    return;
  }
  ul.innerHTML = picked.map(n => {
    const r = getRank(n.id);
    const rk = n.maxRank > 1 ? ` (${r}/${n.maxRank})` : "";
    const orphan = invalidNodes.has(n.id);
    return `<li class="cat-${escapeHtml(n.type)}${orphan ? " orphaned-item" : ""}" onclick="focusNode('${n.id}')">
      <span><strong>${escapeHtml(n.name)}</strong>${rk}</span>
      <span style="color:${orphan ? "#ff9c99" : "var(--muted)"}; font-size:0.7rem;">${orphan ? "disconnected" : escapeHtml(n.type)}</span>
    </li>`;
  }).join("");
}

function renderLoadoutBar() {
  const bar = document.getElementById("loadout-bar");
  if (!bar) return;
  const slots = config.loadoutSlots || [];
  if (!slots.length || mode !== "play") {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }

  bar.classList.remove("hidden");
  bar.innerHTML = slots.map(slot => {
    const cur = loadout[slot.id] || 0;
    const opts = (slot.options || []).map((name, i) =>
      `<option value="${i + 1}"${cur === i + 1 ? " selected" : ""}>${escapeHtml(name)}</option>`
    ).join("");
    return `<div class="loadout-slot">
      <label for="lo-${escapeHtml(slot.id)}">${escapeHtml(slot.label || slot.id)}</label>
      <select id="lo-${escapeHtml(slot.id)}" data-slot="${escapeHtml(slot.id)}">
        <option value="0">-- Any --</option>
        ${opts}
      </select>
    </div>`;
  }).join("");

  bar.querySelectorAll("select").forEach(sel => {
    sel.addEventListener("change", e => {
      const slotId = e.target.dataset.slot;
      const val = parseInt(e.target.value, 10) || 0;
      if (val > 0) loadout[slotId] = val;
      else delete loadout[slotId];
      saveCurrentDraft();
      syncUrlHashQuiet();
    });
  });
}

function getLoadoutSummary(gear = loadout) {
  const picked = [];
  for (const slot of (config.loadoutSlots || [])) {
    const idx = gear[slot.id] || 0;
    if (idx > 0 && slot.options?.[idx - 1]) picked.push(slot.options[idx - 1]);
  }
  return picked.join(" • ");
}

window.focusNode = (id) => {
  const n = nodeMap.get(id);
  if (!n) return;
  inspectedId = id;
  if (isMobileLayout()) closeMobileDrawer();
  const rect = document.getElementById("canvas-wrapper").getBoundingClientRect();
  const { px, py } = getCoords(n);
  view.x = rect.width / 2 - px * view.scale;
  view.y = rect.height / 2 - py * view.scale;
  applyTransform();
  renderInspector(id);
};

function updateCuriosSummaryTag() {
  const tag = document.getElementById("curios-summary-tag");
  if (!tag || !curiosData) return;
  const labels = curios
    .map(c => (c.b > 0 ? curiosData.blessings[c.b - 1]?.label : null))
    .filter(Boolean);
  if (labels.length) {
    tag.textContent = labels.join(" • ");
  } else if (hasAnyCurios()) {
    tag.textContent = "Perks only";
  } else {
    tag.textContent = "None";
  }
}

function renderCuriosPanel() {
  const panel = document.getElementById("curios-panel");
  const body = document.getElementById("curios-body");
  if (!panel || !body) return;

  const canUse = !!(curiosData && config.nodes.length && config.disableCurios !== true);
  panel.classList.toggle("hidden", !canUse);
  if (!canUse) {
    body.innerHTML = "";
    return;
  }

  const bOpts = (curiosData.blessings || []).map((item, i) =>
    `<option value="${i + 1}">${escapeHtml(item.label)}</option>`
  ).join("");
  const pOpts = (curiosData.perks || []).map((item, i) =>
    `<option value="${i + 1}">${escapeHtml(item.label)}</option>`
  ).join("");

  body.innerHTML = curios.map((c, idx) => `
    <div class="curio-card" data-cidx="${idx}">
      <div class="curio-card-title">Curio ${idx + 1}</div>
      <select class="curio-main" data-cidx="${idx}" data-role="b">
        <option value="0">-- Main Stat --</option>
        ${bOpts}
      </select>
      ${c.p.map((_, pidx) => `
        <select data-cidx="${idx}" data-role="p" data-pidx="${pidx}">
          <option value="0">-- Perk ${pidx + 1} --</option>
          ${pOpts}
        </select>
      `).join("")}
    </div>
  `).join("") + `<div class="curios-footer"><button type="button" id="btn-clear-curios">Clear Curios</button></div>`;

  body.querySelectorAll("select").forEach(sel => {
    const cidx = Number(sel.dataset.cidx);
    if (sel.dataset.role === "b") sel.value = String(curios[cidx]?.b || 0);
    else sel.value = String(curios[cidx]?.p?.[Number(sel.dataset.pidx)] || 0);

    sel.addEventListener("change", e => {
      const val = parseInt(e.target.value, 10) || 0;
      if (e.target.dataset.role === "b") curios[cidx].b = val;
      else curios[cidx].p[Number(e.target.dataset.pidx)] = val;
      updateCuriosSummaryTag();
      saveCurrentDraft();
      syncUrlHashQuiet();
      renderStatsTable();
    });
  });

  document.getElementById("btn-clear-curios")?.addEventListener("click", () => {
    curios = makeEmptyCurios();
    renderCuriosPanel();
    saveCurrentDraft();
    syncUrlHashQuiet();
    renderStatsTable();
  });

  updateCuriosSummaryTag();
}

function computeCurioStats() {
  const out = { hasAny: false, flat: {}, pct: {}, mult: {} };
  if (!curiosData || config.disableCurios === true) return out;

  const applyItem = (item) => {
    if (!item?.stat) return;
    out.hasAny = true;
    if (item.pct != null) {
      out.pct[item.stat] = (out.pct[item.stat] || 0) + Number(item.pct);
    } else if (item.stack === "mult") {
      out.mult[item.stat] = (out.mult[item.stat] ?? 1) * (1 - Number(item.flat) / 100);
    } else if (item.flat != null) {
      out.flat[item.stat] = (out.flat[item.stat] || 0) + Number(item.flat);
    }
  };

  for (const c of curios) {
    if (c.b > 0) applyItem(curiosData.blessings[c.b - 1]);
    for (const pidx of (c.p || [])) {
      if (pidx > 0) applyItem(curiosData.perks[pidx - 1]);
    }
  }
  return out;
}

function renderStatsTable(invalidNodes = findInvalidNodes(ranks)) {
  const tbody = document.getElementById("stats-tbody");
  const havocControl = document.getElementById("havoc-control");
  const havocSummary = document.getElementById("havoc-summary");
  const havocTh = document.getElementById("stats-th-havoc");
  const curiosTh = document.getElementById("stats-th-curios");

  const canUseHavoc = !!(havocData && config.nodes.length && config.disableHavoc !== true);
  if (havocControl) havocControl.classList.toggle("hidden", !canUseHavoc);

  const activeHavoc = (canUseHavoc && currentHavocRank) ? havocData.ranks[currentHavocRank] : null;
  if (havocTh) havocTh.classList.toggle("hidden", !activeHavoc);

  const curioStats = computeCurioStats();
  if (curiosTh) curiosTh.classList.toggle("hidden", !curioStats.hasAny);

  if (havocSummary) {
    if (activeHavoc) {
      const notesHtml = (activeHavoc.notes || []).length
        ? `<ul>${activeHavoc.notes.map(n => `<li>${escapeHtml(n)}</li>`).join("")}</ul>`
        : "";
      havocSummary.innerHTML = `<strong>${escapeHtml(activeHavoc.label || `Havoc ${currentHavocRank}`)}</strong>${notesHtml}`;
      havocSummary.classList.remove("hidden");
    } else {
      havocSummary.classList.add("hidden");
      havocSummary.innerHTML = "";
    }
  }

  const keys = new Set(Object.keys(config.baseStats || {}));
  const bonus = {};

  for (const n of config.nodes) {
    const r = getRank(n.id);
    if (r <= 0 || !n.stats || invalidNodes.has(n.id)) continue;
    for (const [k, v] of Object.entries(n.stats)) {
      const num = Number(v);
      if (Number.isNaN(num)) continue;
      keys.add(k);
      bonus[k] = (bonus[k] || 0) + num * r;
    }
  }
  for (const k of [...Object.keys(curioStats.flat), ...Object.keys(curioStats.pct), ...Object.keys(curioStats.mult)]) {
    keys.add(k);
  }

  const colSpan = 4 + (curioStats.hasAny ? 1 : 0) + (activeHavoc ? 1 : 0);
  if (!keys.size) {
    tbody.innerHTML = `<tr><td colspan="${colSpan}" style="color:var(--muted);">No stats defined for this tree.</td></tr>`;
    return;
  }

  tbody.innerHTML = [...keys].map(k => {
    const base = Number(config.baseStats?.[k] || 0);
    const add = Number(bonus[k] || 0);
    const mod = activeHavoc?.modifiers?.[k];

    let havocDelta = 0;
    let havocLabel = "—";
    let havocCls = "";
    if (mod) {
      if (mod.flat != null) {
        havocDelta = Number(mod.flat);
        havocLabel = `${havocDelta > 0 ? "+" : ""}${havocDelta}`;
      } else if (mod.pct != null) {
        const pct = Number(mod.pct);
        havocDelta = +(base * (pct / 100)).toFixed(2);
        havocLabel = `${pct > 0 ? "+" : ""}${pct}%`;
      }
      havocCls = havocDelta > 0 ? "bonus-pos" : (havocDelta < 0 ? "bonus-neg" : "");
    }

    let curioDelta = 0;
    let curioLabel = "—";
    let curioTitle = "";
    let curioCls = "";
    if (curioStats.pct[k]) {
      const pctVal = curioStats.pct[k];
      const pool = (k === "Toughness") ? Math.max(0, base + add + havocDelta) : base;
      curioDelta = +(pool * (pctVal / 100)).toFixed(2);
      curioLabel = `${curioDelta > 0 ? "+" : ""}${curioDelta}`;
      curioTitle = ` title="${pctVal > 0 ? "+" : ""}${pctVal}% from curios"`;
      curioCls = curioDelta > 0 ? "bonus-pos" : (curioDelta < 0 ? "bonus-neg" : "");
    } else if (curioStats.mult[k] != null) {
      curioDelta = +((1 - curioStats.mult[k]) * 100).toFixed(1);
      curioLabel = `+${curioDelta}`;
      curioTitle = ` title="Stacks multiplicatively"`;
      curioCls = "bonus-pos";
    } else if (curioStats.flat[k]) {
      curioDelta = +curioStats.flat[k].toFixed(2);
      curioLabel = `${curioDelta > 0 ? "+" : ""}${curioDelta}`;
      curioCls = curioDelta > 0 ? "bonus-pos" : (curioDelta < 0 ? "bonus-neg" : "");
    }

    const total = +(base + add + curioDelta + havocDelta).toFixed(2);
    const cls = add > 0 ? "bonus-pos" : (add < 0 ? "bonus-neg" : "");
    const addStr = add === 0 ? "—" : `${add > 0 ? "+" : ""}${+add.toFixed(2)}`;
    const curioTd = curioStats.hasAny ? `<td class="num ${curioCls}"${curioTitle}>${curioLabel}</td>` : "";
    const havocTd = activeHavoc ? `<td class="num ${havocCls}">${havocLabel}</td>` : "";

    return `<tr>
      <td>${escapeHtml(k)}</td>
      <td class="num">${base}</td>
      <td class="num ${cls}">${addStr}</td>
      ${curioTd}
      ${havocTd}
      <td class="num"><strong>${total}</strong></td>
    </tr>`;
  }).join("");
}

/* ============================================================================
 * VISUAL EDITOR
 * ============================================================================ */
function setMode(nextMode) {
  mode = nextMode;
  linkSourceId = null;
  document.getElementById("mode-play").classList.toggle("active", mode === "play");
  document.getElementById("mode-edit").classList.toggle("active", mode === "edit");
  document.getElementById("editor-hud").classList.toggle("visible", mode === "edit");
  document.getElementById("play-tabs").style.display = mode === "play" ? "flex" : "none";

  document.querySelectorAll(".tab-pane").forEach(p => p.classList.remove("active"));
  if (mode === "edit") {
    document.getElementById("editor-pane").classList.add("active");
    syncTreeEditorFields();
    populateNodeEditor(inspectedId);
  } else {
    const activeTab = document.querySelector("#play-tabs button.active")?.dataset.tab || "inspector";
    document.getElementById(`tab-${activeTab}`).classList.add("active");
    document.getElementById("canvas-wrapper").classList.remove("tool-add");
  }
  updateEditorHint();
  renderLoadoutBar();
  render();
}

function setEditorTool(tool) {
  editorTool = tool;
  linkSourceId = null;
  document.querySelectorAll("#editor-hud button[data-tool]").forEach(b => b.classList.toggle("tool-active", b.dataset.tool === tool));
  document.getElementById("canvas-wrapper").classList.toggle("tool-add", tool === "add");
  updateEditorHint();
  render();
}

function updateEditorHint() {
  const el = document.getElementById("editor-tool-hint");
  if (editorTool === "select") el.textContent = "Click to edit, drag to reposition.";
  else if (editorTool === "swap") el.textContent = linkSourceId ? `Click 2nd node to swap talent data with "${nodeMap.get(linkSourceId)?.name}"` : "Click 2 nodes to swap their talent data (keeps edges/coords).";
  else if (editorTool === "add") el.textContent = "Click empty canvas to add a node.";
  else if (editorTool === "edge") el.textContent = linkSourceId ? `Pick target node to toggle edge with "${linkSourceId}"` : "Click 2 nodes to link/unlink an edge.";
  else if (editorTool === "conflict") el.textContent = linkSourceId ? `Pick node incompatible with "${linkSourceId}"` : "Click 2 nodes to toggle X-not-Y rule.";
}

function handleEditorNodeClick(nodeId) {
  if (editorTool === "select") {
    inspectedId = nodeId;
    populateNodeEditor(nodeId);
    render();
    return;
  }

  if (!linkSourceId) {
    linkSourceId = nodeId;
    inspectedId = nodeId;
    updateEditorHint();
    render();
    return;
  }
  if (linkSourceId === nodeId) {
    linkSourceId = null;
    updateEditorHint();
    render();
    return;
  }

  if (editorTool === "swap") {
    const a = nodeMap.get(linkSourceId), b = nodeMap.get(nodeId);
    for (const key of ["name", "icon", "img", "description", "notes", "stats"]) {
      const tmp = a[key]; a[key] = b[key]; b[key] = tmp;
    }
    showToast(`Swapped "${b.name}" ↔ "${a.name}"`);
  } else if (editorTool === "edge") {
    const idx = config.edges.findIndex(([x, y]) => (x === linkSourceId && y === nodeId) || (x === nodeId && y === linkSourceId));
    if (idx >= 0) { config.edges.splice(idx, 1); showToast(`Removed edge ${linkSourceId} ↔ ${nodeId}`); }
    else { config.edges.push([linkSourceId, nodeId]); showToast(`Added edge ${linkSourceId} ↔ ${nodeId}`); }
    rebuildIndexes();
  } else if (editorTool === "conflict") {
    const a = nodeMap.get(linkSourceId), b = nodeMap.get(nodeId);
    const exists = a.incompatibleWith.includes(nodeId) || b.incompatibleWith.includes(linkSourceId);
    if (exists) {
      a.incompatibleWith = a.incompatibleWith.filter(x => x !== nodeId);
      b.incompatibleWith = b.incompatibleWith.filter(x => x !== linkSourceId);
      showToast(`Removed X-not-Y: ${a.name} ✕ ${b.name}`);
    } else {
      a.incompatibleWith.push(nodeId); b.incompatibleWith.push(linkSourceId);
      showToast(`Linked X-not-Y: ${a.name} ✕ ${b.name}`);
    }
  }
  linkSourceId = null;
  updateEditorHint();
  render();
}

function startNodeDrag(downEvent, node) {
  const sx = downEvent.clientX, sy = downEvent.clientY;
  const ox = node.x, oy = node.y;
  const snap = document.getElementById("chk-snap").checked;
  const div = downEvent.currentTarget;
  let moved = false;

  const onMove = (e) => {
    const dx = e.clientX - sx, dy = e.clientY - sy;
    if (!moved && Math.hypot(dx, dy) < 4) return;
    moved = true;
    let nx = ox + dx / (view.scale * CELL_W);
    let ny = oy + dy / (view.scale * CELL_H);
    node.x = snap ? Math.round(nx * 5) / 5 : +nx.toFixed(2);
    node.y = snap ? Math.round(ny * 5) / 5 : +ny.toFixed(2);
    inspectedId = node.id;
    render();
  };
  const onUp = () => {
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
    if (moved) div._justDragged = true;
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
}

function syncTreeEditorFields() {
  document.getElementById("ed-tree-title").value = config.title || "";
  document.getElementById("ed-tree-maxpts").value = config.maxPoints || 30;
}

function populateNodeEditor(nodeId) {
  const n = nodeMap.get(nodeId);
  document.getElementById("ed-no-selection").style.display = n ? "none" : "block";
  document.getElementById("ed-node-form").style.display = n ? "block" : "none";
  if (!n) return;

  document.getElementById("ed-id").value = n.id;
  document.getElementById("ed-type").value = n.type || "talent";
  document.getElementById("ed-name").value = n.name || "";
  document.getElementById("ed-icon").value = n.icon || "";
  document.getElementById("ed-img").value = n.img || "";
  document.getElementById("ed-x").value = n.x;
  document.getElementById("ed-y").value = n.y;
  document.getElementById("ed-cost").value = n.cost;
  document.getElementById("ed-maxrank").value = n.maxRank;
  document.getElementById("ed-group").value = n.exclusiveGroup || "";
  document.getElementById("ed-mingate").value = n.minPointsSpent || 0;
  document.getElementById("ed-root").checked = !!n.isRoot;
  document.getElementById("ed-auto").checked = !!n.autoActive;
  document.getElementById("ed-reqall").value = (n.requiresAll || []).join(", ");
  document.getElementById("ed-incompat").value = (n.incompatibleWith || []).join(", ");
  document.getElementById("ed-stats").value = Object.entries(n.stats || {}).map(([k, v]) => `${k}: ${v}`).join("\n");
  document.getElementById("ed-desc").value = n.description || "";
  document.getElementById("ed-notes").value = n.notes || "";
}

function renameNodeId(oldId, newId) {
  if (oldId === newId) return true;
  if (!newId || nodeMap.has(newId)) { showToast("ID must be non-empty and unique."); return false; }
  for (const e of config.edges) { if (e[0] === oldId) e[0] = newId; if (e[1] === oldId) e[1] = newId; }
  for (const n of config.nodes) {
    n.requiresAll = (n.requiresAll || []).map(x => x === oldId ? newId : x);
    n.requiresAny = (n.requiresAny || []).map(x => x === oldId ? newId : x);
    n.incompatibleWith = (n.incompatibleWith || []).map(x => x === oldId ? newId : x);
  }
  if (ranks[oldId]) { ranks[newId] = ranks[oldId]; delete ranks[oldId]; }
  return true;
}

/* ============================================================================
 * JSON EXPORT & SAVED BUILDS
 * ============================================================================ */
function serializeCleanConfig() {
  const cleanNodes = config.nodes.map(n => {
    const o = { id: n.id, name: n.name, type: n.type, x: n.x, y: n.y };
    if (n.img) o.img = n.img;
    if (n.icon && n.icon !== "•") o.icon = n.icon;
    if (n.cost !== 1) o.cost = n.cost;
    if (n.maxRank !== 1) o.maxRank = n.maxRank;
    if (n.isRoot) o.isRoot = true;
    if (n.autoActive) o.autoActive = true;
    if (n.exclusiveGroup) o.exclusiveGroup = n.exclusiveGroup;
    if (n.minPointsSpent > 0) o.minPointsSpent = n.minPointsSpent;
    if (n.requiresAll?.length) o.requiresAll = n.requiresAll;
    if (n.requiresAny?.length) o.requiresAny = n.requiresAny;
    if (n.incompatibleWith?.length) o.incompatibleWith = n.incompatibleWith;
    if (n.stats && Object.keys(n.stats).length) o.stats = n.stats;
    if (n.description) o.description = n.description;
    if (n.notes) o.notes = n.notes;
    return o;
  });
  return {
    title: config.title, subtitle: config.subtitle, maxPoints: config.maxPoints,
    ...(config.loadoutSlots?.length ? { loadoutSlots: config.loadoutSlots } : {}),
    baseStats: config.baseStats, exclusiveGroups: config.exclusiveGroups,
    nodes: cleanNodes, edges: config.edges
  };
}

function loadBuildState(sel, msg, gearSel = {}, curioSel = null) {
  ranks = {};
  applyAutoActiveRoots();
  for (const [id, r] of Object.entries(sel || {})) {
    const n = nodeMap.get(id);
    if (n && Number(r) > 0) ranks[id] = Math.min(n.maxRank, Number(r));
  }
  loadout = {};
  for (const slot of (config.loadoutSlots || [])) {
    const v = Number((gearSel || {})[slot.id] || 0);
    if (v > 0 && v <= (slot.options?.length || 0)) loadout[slot.id] = v;
  }
  curios = curioSel ? cloneCurios(curioSel) : makeEmptyCurios();
  renderLoadoutBar();
  renderCuriosPanel();
  saveCurrentDraft();
  syncUrlHashQuiet();
  render();
  if (msg) showToast(msg);
}

function getAllSavedBuilds() { try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]"); } catch { return []; } }
function setAllSavedBuilds(list) { localStorage.setItem(STORAGE_KEY, JSON.stringify(list)); }

function renderSavedBuilds() {
  const container = document.getElementById("saved-builds-list");
  const list = getAllSavedBuilds();
  if (!list.length) {
    container.innerHTML = `<div style="font-size:0.77rem; color:var(--muted);">No saved builds yet.</div>`;
    return;
  }
  container.innerHTML = list.map((b, i) => `
    <div class="build-card">
      <div class="build-card-top">
        <span class="build-card-name">${escapeHtml(b.name)}</span>
        <span class="build-card-meta">${b.points} pts &bull; ${escapeHtml(b.date)}</span>
      </div>
      <div class="build-card-meta">${escapeHtml(b.treeTitle || "")}</div>
      ${b.gear ? `<div class="build-card-gear">${escapeHtml(b.gear)}</div>` : ""}
      <div class="build-card-actions">
        <button onclick="loadSavedBuild(${i})">Load</button>
        <button onclick="copySavedCode(${i})">Copy Code</button>
        <button onclick="copySavedUrl(${i})">Copy Link</button>
        <button class="danger" onclick="deleteSavedBuild(${i})">Delete</button>
      </div>
    </div>
  `).join("");
}

window.loadSavedBuild = async i => {
  const b = getAllSavedBuilds()[i];
  if (!b) return;
  if (b.code) await applyBuildCode(b.code, `Loaded "${b.name}"`);
  else loadBuildState(b.selected, `Loaded "${b.name}"`);
};

window.copySavedCode = async i => {
  const b = getAllSavedBuilds()[i];
  if (!b?.code) { showToast("No build code saved for this entry."); return; }
  await navigator.clipboard.writeText(b.code);
  showToast(`Code copied for "${b.name}"`);
};

window.copySavedUrl = async i => {
  const b = getAllSavedBuilds()[i];
  if (!b?.code) { showToast("No build code saved for this entry."); return; }
  await navigator.clipboard.writeText(`${location.href.split("#")[0]}#${b.code}`);
  showToast(`Link copied for "${b.name}"`);
};

window.deleteSavedBuild = i => {
  const list = getAllSavedBuilds();
  const [rem] = list.splice(i, 1);
  setAllSavedBuilds(list);
  renderSavedBuilds();
  showToast(`Deleted "${rem?.name || "build"}"`);
};

async function copyCurrentCode() {
  if (!config.nodes.length) { showToast("Load a tree first."); return; }
  const code = encodeBuildCode();
  const bad = findInvalidNodes(ranks).size;
  document.getElementById("build-code-input").value = code;
  await navigator.clipboard.writeText(code);
  showToast(`Copied code: ${code}${bad ? ` (⚠ ${bad} disconnected)` : ""}`);
}

async function copyCurrentUrl() {
  if (!config.nodes.length) { showToast("Load a tree first."); return; }
  syncUrlHashQuiet();
  const bad = findInvalidNodes(ranks).size;
  const url = `${location.href.split("#")[0]}#${encodeBuildCode()}`;
  await navigator.clipboard.writeText(url);
  showToast(`Shareable build link copied.${bad ? ` (⚠ ${bad} disconnected)` : ""}`);
}

/* ============================================================================
 * EVENT WIRING
 * ============================================================================ */
const wrapper = document.getElementById("canvas-wrapper");

wrapper.addEventListener("wheel", e => {
  e.preventDefault();
  zoomAt(e.clientX, e.clientY, e.deltaY < 0 ? 1.12 : 1 / 1.12);
}, { passive: false });

wrapper.addEventListener("mousedown", e => {
  if (mode === "edit" && editorTool === "add" && e.button === 0 && e.target === wrapper) {
    const rect = wrapper.getBoundingClientRect();
    const wx = (e.clientX - rect.left - view.x) / view.scale;
    const wy = (e.clientY - rect.top - view.y) / view.scale;
    let gx = (wx - PAD_X) / CELL_W, gy = (wy - PAD_Y) / CELL_H;
    const snap = document.getElementById("chk-snap").checked;
    gx = snap ? Math.round(gx * 5) / 5 : +gx.toFixed(2);
    gy = snap ? Math.round(gy * 5) / 5 : +gy.toFixed(2);
    let idx = config.nodes.length + 1;
    while (nodeMap.has(`node_${idx}`)) idx++;
    const nn = { id: `node_${idx}`, name: `New Talent ${idx}`, icon: "•", type: "talent", x: gx, y: gy, cost: 1, maxRank: 1, description: "" };
    config.nodes.push(nn);
    rebuildIndexes();
    inspectedId = nn.id;
    document.getElementById("points-max").textContent = config.maxPoints ?? 30;
    render();
    showToast(`Added ${nn.id}`);
    return;
  }

  if (e.button === 1 || (e.button === 0 && (e.target === wrapper || e.target.id === "tree-stage"))) {
    e.preventDefault();
    const sx = e.clientX, sy = e.clientY, ox = view.x, oy = view.y;
    wrapper.classList.add("panning");
    const onMove = me => { view.x = ox + (me.clientX - sx); view.y = oy + (me.clientY - sy); applyTransform(); };
    const onUp = () => {
      wrapper.classList.remove("panning");
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }
});

document.getElementById("preset-select").addEventListener("change", e => loadPresetById(e.target.value));
document.getElementById("search-box").addEventListener("input", e => { searchTerm = e.target.value; render(); });
document.getElementById("mode-play").addEventListener("click", () => setMode("play"));
document.getElementById("mode-edit").addEventListener("click", () => setMode("edit"));
document.querySelectorAll("#editor-hud button[data-tool]").forEach(b => b.addEventListener("click", () => setEditorTool(b.dataset.tool)));

document.querySelectorAll("#play-tabs button").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#play-tabs button").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    document.querySelectorAll(".tab-pane").forEach(p => p.classList.remove("active"));
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

document.getElementById("btn-zoom-in").addEventListener("click", () => { const r = wrapper.getBoundingClientRect(); zoomAt(r.left + r.width / 2, r.top + r.height / 2, 1.2); });
document.getElementById("btn-zoom-out").addEventListener("click", () => { const r = wrapper.getBoundingClientRect(); zoomAt(r.left + r.width / 2, r.top + r.height / 2, 1 / 1.2); });
document.getElementById("btn-zoom-100").addEventListener("click", setZoom100);
document.getElementById("btn-fit").addEventListener("click", () => fitView("fit"));
document.getElementById("btn-top-view").addEventListener("click", () => fitView("top"));
document.getElementById("btn-bottom-view").addEventListener("click", () => fitView("bottom"));
document.getElementById("chk-labels").addEventListener("change", e => document.body.classList.toggle("hide-labels", !e.target.checked));

document.getElementById("btn-copy-code").addEventListener("click", copyCurrentCode);
document.getElementById("btn-copy-code-2").addEventListener("click", copyCurrentCode);
document.getElementById("btn-share-url").addEventListener("click", copyCurrentUrl);
document.getElementById("btn-copy-url-2").addEventListener("click", copyCurrentUrl);

document.getElementById("btn-load-code").addEventListener("click", () => {
  applyBuildCode(document.getElementById("build-code-input").value);
});

document.getElementById("btn-save-build").addEventListener("click", () => {
  if (!config.nodes.length) { showToast("Load a tree first."); return; }
  const input = document.getElementById("input-build-name");
  const name = input.value.trim() || `Build ${getAllSavedBuilds().length + 1}`;
  const selected = {};
  for (const [id, r] of Object.entries(ranks)) if (r > 0 && !nodeMap.get(id)?.autoActive) selected[id] = r;
  const list = getAllSavedBuilds();
  const entry = {
    name,
    presetId: currentPresetId,
    treeTitle: config.title,
    gear: getLoadoutSummary(),
    points: getTotalPoints(),
    date: new Date().toLocaleDateString(),
    code: encodeBuildCode(),
    selected
  };
  const idx = list.findIndex(x => x.name === name);
  if (idx >= 0) list[idx] = entry; else list.unshift(entry);
  setAllSavedBuilds(list);
  input.value = "";
  renderSavedBuilds();
  showToast(`Saved "${name}"`);
});

document.getElementById("btn-reset").addEventListener("click", () => {
  ranks = {};
  loadout = {};
  curios = makeEmptyCurios();
  applyAutoActiveRoots();
  renderLoadoutBar();
  renderCuriosPanel();
  saveCurrentDraft();
  syncUrlHashQuiet();
  render();
  showToast("Build reset.");
});

document.getElementById("btn-new-blank").addEventListener("click", () => {
  saveCurrentDraft();
  currentPresetId = null;
  document.getElementById("preset-select").value = "";
  initConfig({ ...EMPTY_CONFIG, title: "Untitled Tree", subtitle: "Custom tree" }, false);
  clearUrlHash();
  showToast("Started a blank tree.");
});

document.getElementById("btn-ed-apply").addEventListener("click", () => {
  const n = nodeMap.get(inspectedId);
  if (!n) return;
  const newId = document.getElementById("ed-id").value.trim();
  if (!renameNodeId(n.id, newId)) return;

  n.id = newId;
  n.type = document.getElementById("ed-type").value;
  n.name = document.getElementById("ed-name").value.trim() || newId;
  n.icon = document.getElementById("ed-icon").value.trim() || "•";
  n.img = document.getElementById("ed-img").value.trim() || undefined;
  n.x = parseFloat(document.getElementById("ed-x").value) || 0;
  n.y = parseFloat(document.getElementById("ed-y").value) || 0;
  n.cost = Math.max(0, parseInt(document.getElementById("ed-cost").value, 10) || 0);
  n.maxRank = Math.max(1, parseInt(document.getElementById("ed-maxrank").value, 10) || 1);
  n.exclusiveGroup = document.getElementById("ed-group").value.trim() || undefined;
  n.minPointsSpent = Math.max(0, parseInt(document.getElementById("ed-mingate").value, 10) || 0);
  n.isRoot = document.getElementById("ed-root").checked;
  n.autoActive = document.getElementById("ed-auto").checked;

  const parseCsv = s => s.split(",").map(x => x.trim()).filter(Boolean);
  n.requiresAll = parseCsv(document.getElementById("ed-reqall").value);
  n.incompatibleWith = parseCsv(document.getElementById("ed-incompat").value);

  const statsObj = {};
  for (const line of document.getElementById("ed-stats").value.split("\n")) {
    const idx = line.indexOf(":");
    if (idx > 0) {
      const k = line.slice(0, idx).trim(), v = Number(line.slice(idx + 1).trim());
      if (k && !Number.isNaN(v)) statsObj[k] = v;
    }
  }
  n.stats = statsObj;
  n.description = document.getElementById("ed-desc").value.trim();
  n.notes = document.getElementById("ed-notes").value.trim() || undefined;

  inspectedId = n.id;
  rebuildIndexes();
  applyAutoActiveRoots();
  render();
  showToast(`Updated "${n.name}"`);
});

document.getElementById("btn-ed-delete").addEventListener("click", () => {
  if (!inspectedId) return;
  const delId = inspectedId;
  config.nodes = config.nodes.filter(n => n.id !== delId);
  config.edges = config.edges.filter(([a, b]) => a !== delId && b !== delId);
  for (const n of config.nodes) {
    n.requiresAll = (n.requiresAll || []).filter(x => x !== delId);
    n.requiresAny = (n.requiresAny || []).filter(x => x !== delId);
    n.incompatibleWith = (n.incompatibleWith || []).filter(x => x !== delId);
  }
  delete ranks[delId];
  inspectedId = null;
  rebuildIndexes();
  render();
  showToast(`Deleted "${delId}"`);
});

document.getElementById("ed-tree-title").addEventListener("input", e => {
  config.title = e.target.value;
  document.getElementById("tree-title").textContent = config.title || "Talent Simulator";
});
document.getElementById("ed-tree-maxpts").addEventListener("input", e => {
  config.maxPoints = Math.max(1, parseInt(e.target.value, 10) || 1);
  document.getElementById("points-max").textContent = config.maxPoints;
});

// JSON Config Modal & Local File Picker
const modal = document.getElementById("config-modal");
const textarea = document.getElementById("config-textarea");
const errEl = document.getElementById("config-error");

document.getElementById("btn-edit-config").addEventListener("click", () => {
  textarea.value = JSON.stringify(serializeCleanConfig(), null, 2);
  errEl.textContent = "";
  modal.showModal();
});
document.getElementById("btn-close-modal").addEventListener("click", () => modal.close());
document.getElementById("btn-copy-config").addEventListener("click", async () => {
  await navigator.clipboard.writeText(textarea.value);
  showToast("JSON copied.");
});
document.getElementById("btn-download-config").addEventListener("click", () => {
  const slug = (config.title || "talent-tree").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  const blob = new Blob([textarea.value], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${slug || "talent-tree"}.json`;
  a.click();
  URL.revokeObjectURL(a.href);
});
document.getElementById("btn-apply-config").addEventListener("click", () => {
  try {
    const parsed = JSON.parse(textarea.value);
    if (!Array.isArray(parsed.nodes)) throw new Error("Config must contain a 'nodes' array.");
    initConfig(parsed, false);
    modal.close();
    fitView(true);
    showToast("Config applied.");
  } catch (err) { errEl.textContent = err.message; }
});

document.getElementById("file-load-config").addEventListener("change", e => {
  const f = e.target.files[0]; if (!f) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      const parsed = JSON.parse(reader.result);
      if (!Array.isArray(parsed.nodes)) throw new Error("Invalid tree JSON.");
      saveCurrentDraft();
      currentPresetId = null;
      document.getElementById("preset-select").value = "";
      initConfig(parsed, false);
      fitView(true);
      clearUrlHash();
      showToast(`Loaded "${parsed.title || f.name}"`);
    } catch (err) { showToast("Error: " + err.message); }
  };
  reader.readAsText(f);
  e.target.value = "";
});

window.addEventListener("keydown", e => {
  if (mode !== "edit" || ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
  const k = e.key.toLowerCase();
  if (k === "v") setEditorTool("select");
  else if (k === "s") setEditorTool("swap");
  else if (k === "a") setEditorTool("add");
  else if (k === "e") setEditorTool("edge");
  else if (k === "x") setEditorTool("conflict");
});

window.addEventListener("hashchange", () => {
  if (location.hash.length > 1) applyBuildCode(location.hash, "Build loaded from URL.");
});

/* ============================================================================
 * BOOT (STARTS BLANK UNLESS URL HAS A BUILD CODE)
 * ============================================================================ */
(async function boot() {
  initConfig(EMPTY_CONFIG, false);
  await Promise.all([loadPresetManifest(), loadHavocData(), loadCuriosData()]);
  if (location.hash.length > 1) {
    await applyBuildCode(location.hash, "Loaded build from link.");
  }
})();
document.getElementById("btn-apply-code").addEventListener("click", () => {
  const code = prompt("Paste a build code or share link:");
  if (code) applyBuildCode(code);
});
/* ============================================================================
 * MOBILE DRAWER & TOUCH PAN / PINCH-TO-ZOOM
 * ============================================================================ */
function openMobileDrawer(tabName) {
  const aside = document.querySelector("aside");
  const backdrop = document.getElementById("mobile-backdrop");
  if (!aside) return;
  if (tabName && mode === "play") {
    document.querySelector(`#play-tabs button[data-tab="${tabName}"]`)?.click();
  }
  aside.classList.add("mobile-open");
  backdrop?.classList.add("show");
}

function closeMobileDrawer() {
  document.querySelector("aside")?.classList.remove("mobile-open");
  document.getElementById("mobile-backdrop")?.classList.remove("show");
}

function updateMobileSelectionBar(nodeId) {
  const bar = document.getElementById("mobile-sel-bar");
  const node = nodeMap.get(nodeId);
  if (!bar || !node) return;
  const r = getRank(node.id);
  const status = r > 0 ? (findInvalidNodes(ranks).has(node.id) ? "Disconnected" : "Active") : "Inactive";
  bar.innerHTML = `
    <span class="mobile-sel-name"><strong>${escapeHtml(node.name)}</strong> <span class="mobile-sel-state">(${status})</span></span>
    <button type="button" onclick="openMobileDrawer('inspector')">Details &rsaquo;</button>
  `;
  bar.classList.remove("hidden");
}

window.openMobileDrawer = openMobileDrawer;
window.closeMobileDrawer = closeMobileDrawer;

(function initMobileUI() {
  // 1. Tag header & zoom bar dynamically so index.html needs no edits
  const presetEl = document.getElementById("preset-select");
  const topbar = presetEl?.closest("header, .topbar, .header");
  if (topbar) {
    topbar.classList.add("mobile-topbar");
    const toolsBtn = document.createElement("button");
    toolsBtn.type = "button";
    toolsBtn.id = "btn-mobile-tools";
    toolsBtn.className = "mobile-only mobile-tools-btn";
    toolsBtn.textContent = "Tools ▾";
    toolsBtn.addEventListener("click", () => {
      const open = topbar.classList.toggle("mobile-tools-open");
      toolsBtn.textContent = open ? "Tools ▴" : "Tools ▾";
    });
    presetEl.insertAdjacentElement("afterend", toolsBtn);
  }

  const zoomBar = document.getElementById("btn-fit")?.parentElement;
  if (zoomBar && zoomBar !== wrapper) zoomBar.classList.add("mobile-zoom-bar");

  // 2. Drawer close bar + dimmed backdrop
  const aside = document.querySelector("aside");
  if (aside) {
    const header = document.createElement("div");
    header.className = "mobile-only mobile-drawer-header";
    header.innerHTML = `<span style="width:52px"></span><div class="mobile-drawer-pill"></div><button type="button" class="mobile-drawer-close">✕ Close</button>`;
    header.querySelector(".mobile-drawer-close").addEventListener("click", closeMobileDrawer);
    aside.prepend(header);
  }

  const backdrop = document.createElement("div");
  backdrop.id = "mobile-backdrop";
  backdrop.className = "mobile-only mobile-backdrop";
  backdrop.addEventListener("click", closeMobileDrawer);
  document.body.appendChild(backdrop);

  // 3. Floating bottom dock inside canvas
  const dock = document.createElement("div");
  dock.id = "mobile-dock";
  dock.className = "mobile-only mobile-dock";
  dock.innerHTML = `
    <div id="mobile-sel-bar" class="mobile-sel-bar hidden"></div>
    <div class="mobile-dock-row">
      <button type="button" id="btn-mobile-tapmode" title="Switch tap action">Tap: Pick</button>
      <button type="button" data-mobile-tab="inspector">Inspector</button>
      <button type="button" data-mobile-tab="stats">Stats</button>
      <button type="button" data-mobile-tab="builds">Builds</button>
    </div>
  `;
  wrapper.appendChild(dock);

  const tapBtn = dock.querySelector("#btn-mobile-tapmode");
  tapBtn.addEventListener("click", () => {
    mobileTapMode = mobileTapMode === "select" ? "inspect" : "select";
    tapBtn.textContent = mobileTapMode === "inspect" ? "Tap: Info" : "Tap: Pick";
    tapBtn.classList.toggle("tap-inspect", mobileTapMode === "inspect");
    showToast(mobileTapMode === "inspect" ? "Tap any node to inspect details." : "Tap any node to select/remove.");
  });

  dock.querySelectorAll("button[data-mobile-tab]").forEach(btn => {
    btn.addEventListener("click", () => openMobileDrawer(btn.dataset.mobileTab));
  });

  presetEl?.addEventListener("change", () => {
    document.getElementById("mobile-sel-bar")?.classList.add("hidden");
    topbar?.classList.remove("mobile-tools-open");
    const tb = document.getElementById("btn-mobile-tools");
    if (tb) tb.textContent = "Tools ▾";
  });

  document.getElementById("btn-reset")?.addEventListener("click", () => {
    document.getElementById("mobile-sel-bar")?.classList.add("hidden");
  });

  window.addEventListener("resize", () => {
    if (!isMobileLayout()) closeMobileDrawer();
  });

  // 4. Touch pan & 2-finger pinch-to-zoom on canvas
  let touchState = null;

  wrapper.addEventListener("touchstart", e => {
    if (e.target.closest(".mobile-dock, .mobile-zoom-bar, #invalid-banner, #editor-hud, button, select, input, label")) {
      touchState = null;
      return;
    }
    if (e.touches.length === 1) {
      const t = e.touches[0];
      touchState = { kind: "pan", sx: t.clientX, sy: t.clientY, ox: view.x, oy: view.y, moved: false };
    } else if (e.touches.length === 2) {
      const [t1, t2] = [e.touches[0], e.touches[1]];
      touchState = {
        kind: "pinch",
        dist: Math.hypot(t2.clientX - t1.clientX, t2.clientY - t1.clientY) || 1,
        mx: (t1.clientX + t2.clientX) / 2,
        my: (t1.clientY + t2.clientY) / 2,
      };
      lastTouchDragAt = Date.now();
    }
  }, { passive: true });

  wrapper.addEventListener("touchmove", e => {
    if (!touchState) return;
    if (touchState.kind === "pan" && e.touches.length === 1) {
      const t = e.touches[0];
      const dx = t.clientX - touchState.sx;
      const dy = t.clientY - touchState.sy;
      if (!touchState.moved && Math.hypot(dx, dy) < 8) return;
      touchState.moved = true;
      lastTouchDragAt = Date.now();
      e.preventDefault();
      view.x = touchState.ox + dx;
      view.y = touchState.oy + dy;
      applyTransform();
    } else if (e.touches.length === 2) {
      e.preventDefault();
      const [t1, t2] = [e.touches[0], e.touches[1]];
      const dist = Math.hypot(t2.clientX - t1.clientX, t2.clientY - t1.clientY) || 1;
      const mx = (t1.clientX + t2.clientX) / 2;
      const my = (t1.clientY + t2.clientY) / 2;
      if (touchState.kind !== "pinch") {
        touchState = { kind: "pinch", dist, mx, my };
        return;
      }
      view.x += mx - touchState.mx;
      view.y += my - touchState.my;
      zoomAt(mx, my, dist / touchState.dist);
      touchState.dist = dist;
      touchState.mx = mx;
      touchState.my = my;
      lastTouchDragAt = Date.now();
    }
  }, { passive: false });

  wrapper.addEventListener("touchend", e => {
    if (e.touches.length === 1 && touchState?.kind === "pinch") {
      const t = e.touches[0];
      touchState = { kind: "pan", sx: t.clientX, sy: t.clientY, ox: view.x, oy: view.y, moved: true };
      lastTouchDragAt = Date.now();
    } else if (e.touches.length === 0) {
      touchState = null;
    }
  }, { passive: true });

  wrapper.addEventListener("touchcancel", () => { touchState = null; }, { passive: true });
})();
