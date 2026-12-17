// Main UI & Pyodide Web Worker Pool controller for the static browser Web Builder.

import {
  FileListGameSource,
  buildStoredZipBlob,
  formatBytes,
  hasDirectoryPicker,
  pickExternalForzaDirectory,
  pickGameDirectory,
  probePickedForzaFiles,
  readStoredZip,
  triggerDownload,
} from "./fs-bridge.js";
import {
  buildTextRuntimeFiles,
  checkGameRuntime,
  installTextRuntimeFiles,
} from "./runtime-check.js";

const LIGHTWEIGHT_CAR_FILES = new Set(["car.json", "picture.dds", "badge.png", "plate.png", "emblem.dds"]);

// --- Worker RPC wrapper ---------------------------------------------------------------------

class PyodideWorkerClient {
  constructor(slotIndex, onLog, onProgress) {
    this.slotIndex = slotIndex;
    this.worker = new Worker(new URL("./worker.js", import.meta.url), { type: "module" });
    this.nextId = 1;
    this.pending = new Map();
    this.initialized = false;
    this.onLog = onLog;
    this.onProgress = onProgress;

    this.worker.onmessage = (event) => {
      const msg = event.data || {};
      if (msg.type === "log") {
        this.onLog?.(this.slotIndex, msg.line, msg.stream);
        return;
      }
      if (msg.type === "progress") {
        this.onProgress?.(this.slotIndex, msg.stage, msg.detail);
        return;
      }
      const entry = this.pending.get(msg.id);
      if (!entry) return;
      this.pending.delete(msg.id);
      if (msg.type === "error") {
        const err = new Error(msg.error || "Worker error");
        err.stack = msg.stack || err.stack;
        entry.reject(err);
      } else {
        entry.resolve(msg.result);
      }
    };

    this.worker.onerror = (err) => {
      for (const { reject } of this.pending.values()) {
        reject(new Error(err?.message || "Web Worker crashed"));
      }
      this.pending.clear();
    };
  }

  call(type, payload, transfer = []) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.worker.postMessage({ id, type, payload }, transfer);
    });
  }

  async ensureInit(manifest) {
    if (this.initialized) return;
    const baseUrl = new URL("./", window.location.href).href;
    const res = await this.call("init", { manifest, baseUrl });
    this.initialized = true;
    return res;
  }

  terminate() {
    for (const { reject } of this.pending.values()) {
      reject(new Error("Worker terminated"));
    }
    this.pending.clear();
    this.worker.terminate();
  }
}

// --- Application state ----------------------------------------------------------------------

const state = {
  manifest: null,
  gameSource: null,
  autoForza: [], // discovered inside game folder
  externalForza: [], // user-added external folder/files
  checklist: null,
  roster: [],
  filteredRoster: [],
  selectedKeys: new Set(),
  currentBuilder: null,
  discoveryWorker: null,
  discovering: false,
  building: false,
  cancelRequested: false,
  activeBuildWorkers: [],
  wakeLock: null,
  overlayBlob: null,
  lastBuiltReadonlyPackages: new Map(), // key -> Uint8Array (read-only mode)
  thumbUrls: [],
  logLines: [],
  recheckBusy: false,
};

// --- DOM refs -------------------------------------------------------------------------------

const $ = (id) => document.getElementById(id);

const dom = {
  pillBuilder: $("pill-builder"),
  pillPyodide: $("pill-pyodide"),
  pillAccel: $("pill-accel"),
  pillXma: $("pill-xma"),
  btnClearCache: $("btn-clear-cache"),
  globalBanner: $("global-banner"),

  btnOpenGame: $("btn-open-game"),
  inputReadonlyGame: $("input-readonly-game"),
  btnAddForzaDir: $("btn-add-forza-dir"),
  inputForzaFiles: $("input-forza-files"),
  btnRescan: $("btn-rescan"),
  btnClearForza: $("btn-clear-forza"),
  modeBadge: $("mode-badge"),
  pickerFallback: $("picker-fallback"),
  gameFolderSummary: $("game-folder-summary"),
  forzaCount: $("forza-count"),
  forzaList: $("forza-list"),

  sectionChecklist: $("section-checklist"),
  checklistGrid: $("checklist-grid"),
  btnInstallTextRuntime: $("btn-install-text-runtime"),
  btnRecheck: $("btn-recheck"),

  sectionRoster: $("section-roster"),
  rosterStats: $("roster-stats"),
  filterSearch: $("filter-search"),
  filterMake: $("filter-make"),
  filterSource: $("filter-source"),
  filterStatus: $("filter-status"),
  btnSelAll: $("btn-sel-all"),
  btnSelUpdates: $("btn-sel-updates"),
  btnSelFiltered: $("btn-sel-filtered"),
  btnSelClear: $("btn-sel-clear"),
  selectedCount: $("selected-count"),
  workerCount: $("worker-count"),
  workerCountVal: $("worker-count-val"),
  btnBuild: $("btn-build"),
  discoverProgress: $("discover-progress"),
  discoverProgressText: $("discover-progress-text"),
  chkHead: $("chk-head"),
  rosterTbody: $("roster-tbody"),

  sectionBuild: $("section-build"),
  pillWakelock: $("pill-wakelock"),
  btnDownloadOverlay: $("btn-download-overlay"),
  btnCancelBuild: $("btn-cancel-build"),
  buildSummaryText: $("build-summary-text"),
  buildEtaText: $("build-eta-text"),
  buildProgressFill: $("build-progress-fill"),
  workerSlots: $("worker-slots"),
  buildFeed: $("build-feed"),
  logCount: $("log-count"),
  buildLog: $("build-log"),
};

// --- Helpers --------------------------------------------------------------------------------

function appendLog(line) {
  const ts = new Date().toLocaleTimeString();
  state.logLines.push(`[${ts}] ${line}`);
  if (state.logLines.length > 2000) {
    state.logLines.splice(0, state.logLines.length - 2000);
  }
  dom.logCount.textContent = String(state.logLines.length);
  dom.buildLog.textContent = state.logLines.join("\n");
  dom.buildLog.scrollTop = dom.buildLog.scrollHeight;
}

function showBanner(el, message, kind = "info") {
  if (!message) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.className = `banner ${kind === "err" ? "banner-err" : kind === "warn" ? "banner-warn" : kind === "ok" ? "banner-ok" : ""}`;
  el.textContent = message;
  el.classList.remove("hidden");
}

function allForzaFiles() {
  const merged = [];
  const seen = new Set();
  for (const item of [...state.autoForza, ...state.externalForza]) {
    const key = `${item.name.toLowerCase()}|${item.size}|${item.file.lastModified}`;
    if (seen.has(key)) continue;
    seen.add(key);
    merged.push(item);
  }
  return merged;
}

function formatDuration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (h > 0) return `${h}h ${m}m ${rem}s`;
  if (m > 0) return `${m}m ${rem}s`;
  return `${rem}s`;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function updateRuntimePills(runtime) {
  if (!runtime) return;
  dom.pillPyodide.textContent = `Pyodide: ${runtime.pyodideVersion || "ready"}`;
  dom.pillPyodide.className = "pill pill-ok";

  const accelActive = runtime.accel === "loaded";
  dom.pillAccel.textContent = `Accel: ${accelActive ? "WASM active" : runtime.accel || "pure NumPy"}`;
  dom.pillAccel.className = `pill ${accelActive ? "pill-ok" : "pill-muted"}`;

  dom.pillXma.textContent = `XMA2: ${runtime.xmaWasm ? "WASM active" : "host fallback"}`;
  dom.pillXma.className = `pill ${runtime.xmaWasm ? "pill-ok" : "pill-warn"}`;
}

// --- Wake Lock ------------------------------------------------------------------------------

async function acquireWakeLock() {
  if (!("wakeLock" in navigator) || !navigator.wakeLock) return;
  try {
    state.wakeLock = await navigator.wakeLock.request("screen");
    dom.pillWakelock.textContent = "Wake Lock: active";
    dom.pillWakelock.className = "pill pill-ok";
    dom.pillWakelock.classList.remove("hidden");
    state.wakeLock.addEventListener("release", () => {
      dom.pillWakelock.textContent = "Wake Lock: released";
      dom.pillWakelock.className = "pill pill-muted";
    });
  } catch {
    dom.pillWakelock.classList.add("hidden");
  }
}

async function releaseWakeLock() {
  if (state.wakeLock) {
    try {
      await state.wakeLock.release();
    } catch {
      // Ignore.
    }
    state.wakeLock = null;
  }
  dom.pillWakelock.classList.add("hidden");
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && state.building && !state.wakeLock) {
    acquireWakeLock();
  }
});

// --- Manifest bootstrap ---------------------------------------------------------------------

async function loadManifest() {
  try {
    const res = await fetch("./manifest.json", { cache: "no-cache" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    state.manifest = await res.json();
    state.currentBuilder = state.manifest.builder || state.manifest.version || null;
    dom.pillBuilder.textContent = `Builder: ${state.currentBuilder || "dev"}`;
    dom.pillBuilder.className = "pill pill-info";
  } catch (err) {
    showBanner(
      dom.globalBanner,
      `Could not load manifest.json (${err.message}). Run tools/web-builder/bundle.py to generate the static bundle before serving web/.`,
      "err",
    );
    dom.pillBuilder.textContent = "Builder: missing manifest.json";
    dom.pillBuilder.className = "pill pill-err";
  }
}

// --- Discovery worker lifecycle -------------------------------------------------------------

async function getDiscoveryWorker() {
  if (!state.manifest) throw new Error("manifest.json is not loaded");
  if (!state.discoveryWorker) {
    state.discoveryWorker = new PyodideWorkerClient(
      0,
      (_slot, line) => appendLog(`[worker 0] ${line}`),
      (_slot, _stage, detail) => {
        if (detail) dom.discoverProgressText.textContent = detail;
      },
    );
  }
  if (!state.discoveryWorker.initialized) {
    dom.pillPyodide.textContent = "Pyodide: loading...";
    dom.pillPyodide.className = "pill pill-info";
    const initRes = await state.discoveryWorker.ensureInit(state.manifest);
    updateRuntimePills(initRes?.runtime);
  }
  return state.discoveryWorker;
}

// --- Step 1: Game folder & Forza sources ----------------------------------------------------

function renderSources() {
  const gs = state.gameSource;
  if (!gs) {
    dom.modeBadge.classList.add("hidden");
    dom.btnRescan.classList.add("hidden");
    dom.gameFolderSummary.textContent =
      "No folder selected yet. Pick your Driver: San Francisco 1.04 folder (the one containing Driver.exe).";
  } else {
    dom.modeBadge.textContent = gs.writable ? "Direct Install (Read/Write)" : "Read-Only (ZIP Export)";
    dom.modeBadge.className = `mode-badge ${gs.writable ? "badge-ok" : "badge-warn"}`;
    dom.modeBadge.classList.remove("hidden");
    dom.btnRescan.classList.remove("hidden");
    dom.btnAddForzaDir.disabled = !hasDirectoryPicker();
    dom.gameFolderSummary.innerHTML = `<strong>${escapeHtml(gs.name)}</strong> &mdash; ${
      gs.writable
        ? "Cars and generated GUI files will be installed directly into this folder."
        : "Read-only mode: converted cars and generated GUI files will be packaged as a downloadable ZIP overlay."
    }`;
  }

  const forza = allForzaFiles();
  dom.forzaCount.textContent = String(forza.length);
  dom.btnClearForza.classList.toggle("hidden", state.externalForza.length === 0);

  if (!forza.length) {
    dom.forzaList.innerHTML = '<li class="muted">No Forza discs or DLC packs detected yet.</li>';
    return;
  }
  dom.forzaList.innerHTML = forza
    .map(
      (f) =>
        `<li>
          <span>
            <span class="badge-src ${f.kind === "stfs" ? "badge-src-dlc" : "badge-src-fh1"}">${f.kind === "stfs" ? "STFS" : "XISO"}</span>
            ${escapeHtml(f.name)}
          </span>
          <span class="src-meta">${formatBytes(f.size)} &middot; ${escapeHtml(f.origin)}</span>
        </li>`,
    )
    .join("");
}

async function onGameSourceSelected(gameSource) {
  state.gameSource = gameSource;
  state.autoForza = [];
  state.roster = [];
  state.selectedKeys.clear();
  renderSources();

  dom.sectionChecklist.classList.remove("hidden");
  dom.sectionRoster.classList.remove("hidden");
  showBanner(dom.globalBanner, "");

  // Run instant JS integrity check + auto-scan for Forza discs/DLC in parallel.
  const [checklist, autoForza] = await Promise.all([
    runRuntimeChecklist(),
    gameSource.scanForzaSources(),
  ]);
  state.autoForza = autoForza;
  renderSources();

  if (checklist?.gameValid) {
    await runDiscover();
  }
}

// --- Step 2: Runtime & Game Integrity Checklist ---------------------------------------------

async function runRuntimeChecklist() {
  if (!state.gameSource || state.recheckBusy) return state.checklist;
  state.recheckBusy = true;
  dom.btnRecheck.disabled = true;
  try {
    const res = await checkGameRuntime(state.gameSource, state.manifest, (msg) => {
      dom.checklistGrid.innerHTML = `<div class="progress-inline"><span class="spinner"></span><span>${escapeHtml(msg)}</span></div>`;
    });
    state.checklist = res;
    renderChecklist(res);
    return res;
  } finally {
    state.recheckBusy = false;
    dom.btnRecheck.disabled = false;
  }
}

function renderChecklist(res) {
  if (!res) return;
  dom.btnInstallTextRuntime.disabled = !state.gameSource || !state.manifest;
  dom.btnInstallTextRuntime.textContent = state.gameSource?.writable
    ? "Install / Update Lua & INI"
    : "Download Lua & INI ZIP";

  const statusBadgeClass = (status) => {
    if (status === "ok") return "badge-ok";
    if (status === "warn") return "badge-warn";
    if (status === "info") return "badge-info";
    return "badge-err";
  };

  dom.checklistGrid.innerHTML = res.items
    .map((item) => {
      const linkHtml = item.actionLink
        ? `<div class="check-actions">
             <a class="btn btn-secondary btn-xs" href="${escapeHtml(item.actionLink.href)}" ${
               item.actionLink.download
                 ? `download="${escapeHtml(item.actionLink.download)}"`
                 : 'target="_blank" rel="noopener noreferrer"'
             }>${escapeHtml(item.actionLink.label)}</a>
           </div>`
        : "";
      return `<article class="check-item status-${escapeHtml(item.status)}">
        <div class="check-top">
          <span class="check-title">${escapeHtml(item.title)}</span>
          <span class="badge ${statusBadgeClass(item.status)}">${escapeHtml(item.badge)}</span>
        </div>
        <p class="check-detail">${escapeHtml(item.detail)}</p>
        ${linkHtml}
      </article>`;
    })
    .join("");
}

async function handleInstallTextRuntime() {
  if (!state.gameSource || !state.manifest) return;
  dom.btnInstallTextRuntime.disabled = true;
  try {
    if (state.gameSource.writable) {
      const written = await installTextRuntimeFiles(state.gameSource, state.manifest);
      appendLog(`Installed text runtime files: ${written.join(", ")}`);
      showBanner(dom.globalBanner, `Installed ${written.join(", ")} into ${state.gameSource.name}.`, "ok");
      await runRuntimeChecklist();
    } else {
      const files = await buildTextRuntimeFiles(state.gameSource, state.manifest);
      const blob = buildStoredZipBlob(files.map((f) => ({ path: f.path, data: f.content })));
      triggerDownload(blob, "dsfcars-lua-ini.zip");
      showBanner(
        dom.globalBanner,
        "Downloaded dsfcars-lua-ini.zip. Extract it into your Driver: San Francisco folder.",
        "ok",
      );
    }
  } catch (err) {
    showBanner(dom.globalBanner, `Failed to install Lua & INI files: ${err.message}`, "err");
  } finally {
    dom.btnInstallTextRuntime.disabled = false;
  }
}

// Auto re-check when returning to the browser tab after dropping .asi/.dll files.
let focusTimer = null;
window.addEventListener("focus", () => {
  if (!state.gameSource || state.building || state.discovering) return;
  clearTimeout(focusTimer);
  focusTimer = setTimeout(() => {
    runRuntimeChecklist();
  }, 350);
});

// --- Step 3: Discovery & Roster Browser -----------------------------------------------------

async function runDiscover() {
  if (!state.gameSource || state.discovering || state.building) return;
  state.discovering = true;
  dom.discoverProgress.classList.remove("hidden");
  dom.discoverProgressText.textContent = "Booting Pyodide discovery worker...";
  dom.btnRescan.disabled = true;

  try {
    const worker = await getDiscoveryWorker();
    const gameFiles = await state.gameSource.collectWorkerFiles();
    const forzaFiles = allForzaFiles();
    const result = await worker.call("discover", { gameFiles, forzaFiles });

    if (result.builder) {
      state.currentBuilder = result.builder;
      dom.pillBuilder.textContent = `Builder: ${result.builder}`;
    }
    if (result.runtime) {
      updateRuntimePills({
        pyodideVersion: state.manifest?.pyodide?.version || "ready",
        accel: result.runtime.accel,
        xmaWasm: result.runtime.xma_wasm,
      });
    }

    state.roster = Array.isArray(result.cars) ? result.cars : [];
    for (const note of result.notes || []) {
      appendLog(`[discover] ${note}`);
    }
    appendLog(
      `[discover] ${state.roster.length} cars (${result.discs?.length || 0} disc(s), ${result.dlc_packs?.length || 0} DLC pack(s)) in ${result.seconds}s`,
    );

    populateMakeFilter();
    applyFilters();
  } catch (err) {
    appendLog(`[discover] ERROR: ${err.message}`);
    showBanner(dom.globalBanner, `Discovery failed: ${err.message}`, "err");
  } finally {
    state.discovering = false;
    dom.discoverProgress.classList.add("hidden");
    dom.btnRescan.disabled = false;
  }
}

function populateMakeFilter() {
  const prev = dom.filterMake.value;
  const makes = Array.from(new Set(state.roster.map((c) => c.make).filter(Boolean))).sort((a, b) =>
    a.localeCompare(b),
  );
  dom.filterMake.innerHTML =
    '<option value="">All Makes</option>' +
    makes.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
  if (makes.includes(prev)) dom.filterMake.value = prev;
}

function applyFilters() {
  const q = dom.filterSearch.value.trim().toLowerCase();
  const make = dom.filterMake.value;
  const src = dom.filterSource.value;
  const status = dom.filterStatus.value;

  state.filteredRoster = state.roster.filter((c) => {
    if (make && c.make !== make) return false;
    if (src && c.source_label !== src) return false;
    if (status && c.status !== status) return false;
    if (q) {
      const hay = `${c.make} ${c.model} ${c.media} ${c.display} ${c.year ?? ""} ${c.where ?? ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  renderRosterStats();
  renderRosterTable();
  updateBuildButton();
}

function renderRosterStats() {
  const total = state.roster.length;
  const installed = state.roster.filter((c) => c.installed && c.enabled).length;
  const updates = state.roster.filter((c) => c.status === "update_available").length;
  const disabled = state.roster.filter((c) => c.status === "disabled").length;
  dom.rosterStats.innerHTML = `
    <span class="pill">${total} cars</span>
    <span class="pill pill-ok">${installed} installed</span>
    ${updates ? `<span class="pill pill-warn">${updates} updates</span>` : ""}
    ${disabled ? `<span class="pill pill-muted">${disabled} disabled</span>` : ""}
  `;
}

function statusBadgeHtml(car) {
  if (car.status === "installed") {
    return '<span class="badge badge-ok">Installed (current)</span>';
  }
  if (car.status === "update_available") {
    const oldB = car.installed_builder || "unknown";
    const newB = state.currentBuilder || "current";
    return `<span class="badge badge-warn" title="${escapeHtml(oldB)} -> ${escapeHtml(newB)}">Update (${escapeHtml(oldB)} &rarr; ${escapeHtml(newB)})</span>`;
  }
  if (car.status === "disabled") {
    return '<span class="badge badge-muted">Disabled</span>';
  }
  return '<span class="badge badge-muted">Not installed</span>';
}

function sourceBadgeHtml(car) {
  const label = car.source_label || car.game || "?";
  const cls = label === "DLC" ? "badge-src-dlc" : label === "FM4" ? "badge-src-fm4" : "badge-src-fh1";
  return `<span class="badge-src ${cls}" title="${escapeHtml(car.where || "")}">${escapeHtml(label)}</span>`;
}

function renderRosterTable() {
  if (!state.filteredRoster.length) {
    dom.rosterTbody.innerHTML =
      '<tr><td colspan="9" class="empty-cell">No cars match the current filters.</td></tr>';
    dom.chkHead.checked = false;
    return;
  }

  const frag = document.createDocumentFragment();
  let allVisibleSelected = true;
  let selectableCount = 0;

  for (const car of state.filteredRoster) {
    const canBuild = Boolean(car.on_disc && car.source);
    const checked = state.selectedKeys.has(car.key);
    if (canBuild) {
      selectableCount++;
      if (!checked) allVisibleSelected = false;
    }

    const tr = document.createElement("tr");
    if (checked) tr.classList.add("row-selected");
    tr.dataset.key = car.key;

    const actionsHtml = car.installed
      ? `<div class="row-actions">
           <button type="button" class="btn btn-secondary btn-xs" data-act="${car.enabled ? "disable" : "enable"}" data-key="${escapeHtml(car.key)}">
             ${car.enabled ? "Disable" : "Enable"}
           </button>
           <button type="button" class="btn btn-danger btn-xs" data-act="remove" data-key="${escapeHtml(car.key)}">
             Remove
           </button>
         </div>`
      : '<span class="muted">&mdash;</span>';

    tr.innerHTML = `
      <td class="col-check">
        <input type="checkbox" class="row-chk" data-key="${escapeHtml(car.key)}" ${checked ? "checked" : ""} ${canBuild ? "" : "disabled title='Source disc/DLC not mounted'"} />
      </td>
      <td>${escapeHtml(car.make)}</td>
      <td>
        <span class="cell-model">${escapeHtml(car.model)}</span>
        <span class="cell-media">${escapeHtml(car.media)}</span>
      </td>
      <td class="col-num">${car.year ?? "&mdash;"}</td>
      <td>${sourceBadgeHtml(car)}</td>
      <td>${statusBadgeHtml(car)}</td>
      <td class="cell-builder">${car.installed ? escapeHtml(car.installed_builder || "unknown") : "&mdash;"}</td>
      <td class="col-num">${car.model_id ?? "&mdash;"}</td>
      <td class="col-actions">${actionsHtml}</td>
    `;
    frag.appendChild(tr);
  }

  dom.rosterTbody.innerHTML = "";
  dom.rosterTbody.appendChild(frag);
  dom.chkHead.checked = selectableCount > 0 && allVisibleSelected;
}

function updateBuildButton() {
  const n = state.selectedKeys.size;
  dom.selectedCount.textContent = `${n} selected`;
  const verb = state.gameSource?.writable ? "Build & Install Selected" : "Build & Download ZIP";
  dom.btnBuild.textContent = `${verb} (${n})`;
  dom.btnBuild.disabled =
    n === 0 || state.building || state.discovering || !state.gameSource || !state.checklist?.gameValid;
}

// --- Installed Car Manager Actions (Enable / Disable / Remove) ------------------------------

async function applyManagerAndSync({ actions, packages = [], unpackedCars = [] }) {
  const worker = await getDiscoveryWorker();
  const gameFiles = await state.gameSource.collectWorkerFiles();
  const allowMissingPlugin = !state.checklist?.dsfcarsAsiReady;

  const res = await worker.call("applyManager", {
    gameFiles,
    actions,
    packages,
    unpackedCars,
    allowMissingPlugin,
  });

  for (const line of res.logs || []) appendLog(`[manager] ${line}`);
  for (const warn of res.warnings || []) appendLog(`[manager warning] ${warn}`);

  if (!res.ok) {
    throw new Error(res.error || "car_manager failed");
  }

  if (state.gameSource.writable) {
    for (const rel of res.deletes || []) {
      await state.gameSource.removePath(rel);
    }
    // Replace dsfcars/generated cleanly before writing updated generated files.
    if ((res.files || []).some((f) => f.path.startsWith("dsfcars/generated/"))) {
      await state.gameSource.removePath("dsfcars/generated");
    }
    for (const file of res.files || []) {
      await state.gameSource.writeFile(file.path, file.bytes);
    }
    return { mode: "direct", written: res.files?.length || 0, warnings: res.warnings || [] };
  }

  // Read-only fallback: bundle generated manager files + Lua/INI runtime files into one overlay zip.
  const zipEntries = (res.files || []).map((f) => ({ path: f.path, data: f.bytes }));
  try {
    const textFiles = await buildTextRuntimeFiles(state.gameSource, state.manifest);
    for (const tf of textFiles) {
      zipEntries.push({ path: tf.path, data: tf.content });
    }
  } catch (err) {
    appendLog(`[overlay] skipped Lua/INI files: ${err.message}`);
  }
  state.overlayBlob = buildStoredZipBlob(zipEntries);
  dom.btnDownloadOverlay.classList.remove("hidden");
  return { mode: "zip", written: zipEntries.length, warnings: res.warnings || [] };
}

async function handleRowAction(action, key) {
  if (state.building || state.discovering || !state.gameSource) return;
  if (action === "remove" && !window.confirm(`Remove ${key} from your game folder? (Its model ID stays reserved for save compatibility.)`)) {
    return;
  }
  dom.discoverProgress.classList.remove("hidden");
  dom.discoverProgressText.textContent = `Applying ${action} on ${key}...`;
  try {
    const out = await applyManagerAndSync({ actions: [{ type: action, key }] });
    if (out.mode === "zip") {
      triggerDownload(state.overlayBlob, "dsfcars-overlay.zip");
      showBanner(
        dom.globalBanner,
        `Prepared updated dsfcars-overlay.zip (${action}: ${key}). Extract it into your Driver: San Francisco folder.`,
        "ok",
      );
    } else {
      showBanner(dom.globalBanner, `Applied ${action} to ${key} and regenerated GUI files.`, "ok");
    }
    await runDiscover();
  } catch (err) {
    showBanner(dom.globalBanner, `Manager action failed: ${err.message}`, "err");
  } finally {
    dom.discoverProgress.classList.add("hidden");
  }
}

// --- Step 4: Worker Pool Build Orchestration ------------------------------------------------

function renderWorkerSlots(slotStates) {
  dom.workerSlots.innerHTML = slotStates
    .map(
      (s, i) =>
        `<div class="slot-chip ${s.busy ? "active" : ""}">W${i + 1}: ${escapeHtml(s.text)}</div>`,
    )
    .join("");
}

function appendBuildCard(res) {
  const card = document.createElement("article");
  card.className = `car-card ${res.ok ? "ok" : "fail"}`;

  let thumbHtml = '<div class="car-thumb muted">No preview</div>';
  if (res.picture_png_bytes) {
    const blob = new Blob([res.picture_png_bytes], { type: "image/png" });
    const url = URL.createObjectURL(blob);
    state.thumbUrls.push(url);
    thumbHtml = `<div class="car-thumb"><img src="${url}" alt="${escapeHtml(res.display || res.media)}" loading="lazy" /></div>`;
  }

  const sizeText = res.dsfcar_bytes ? formatBytes(res.dsfcar_bytes.byteLength) : "";
  const hostInfo = res.report?.host ? `Host #${res.report.host}` : "";
  const metaLine = res.ok
    ? [hostInfo, `${res.seconds}s`, sizeText].filter(Boolean).join(" · ")
    : res.error || "Conversion failed";

  card.innerHTML = `
    ${thumbHtml}
    <div class="car-card-body">
      <div class="car-card-title">${escapeHtml(res.display || res.media)}</div>
      <div class="car-card-meta">${escapeHtml(metaLine)}</div>
      <div class="car-card-foot">
        <span class="badge ${res.ok ? "badge-ok" : "badge-err"}">${res.ok ? "Built" : "Failed"}</span>
        ${
          res.ok && res.dsfcar_bytes
            ? `<button type="button" class="btn btn-ghost btn-xs" data-dl-pkg="${escapeHtml(res.key)}">.dsfcar</button>`
            : ""
        }
      </div>
    </div>
  `;

  if (res.ok && res.dsfcar_bytes) {
    const dlBtn = card.querySelector("[data-dl-pkg]");
    const copyBytes = new Uint8Array(res.dsfcar_bytes);
    dlBtn?.addEventListener("click", () => {
      triggerDownload(new Blob([copyBytes], { type: "application/zip" }), `${res.key}.dsfcar`);
    });
  }

  dom.buildFeed.prepend(card);
}

async function startBuild() {
  if (state.building || !state.gameSource || !state.selectedKeys.size) return;

  const selectedCars = state.roster.filter((c) => state.selectedKeys.has(c.key) && c.on_disc && c.source);
  if (!selectedCars.length) return;

  // Clean up old preview URLs.
  for (const url of state.thumbUrls) URL.revokeObjectURL(url);
  state.thumbUrls = [];
  state.overlayBlob = null;
  state.lastBuiltReadonlyPackages.clear();

  state.building = true;
  state.cancelRequested = false;
  dom.sectionBuild.classList.remove("hidden");
  dom.buildFeed.innerHTML = "";
  dom.btnDownloadOverlay.classList.add("hidden");
  dom.btnCancelBuild.classList.remove("hidden");
  dom.btnCancelBuild.disabled = false;
  dom.btnBuild.disabled = true;
  dom.btnRescan.disabled = true;
  dom.buildProgressFill.style.width = "0%";
  dom.buildSummaryText.textContent = "Prewarming shared caches...";
  dom.buildEtaText.textContent = "";
  showBanner(dom.globalBanner, "");

  await acquireWakeLock();

  const startedAt = Date.now();
  const poolSize = Math.min(Math.max(1, Number(dom.workerCount.value) || 2), selectedCars.length);
  const slotStates = Array.from({ length: poolSize }, () => ({ busy: false, text: "starting..." }));
  renderWorkerSlots(slotStates);

  const extraWorkers = [];
  const completedUnpacked = []; // for direct incremental install
  const completedPackages = []; // for read-only zip install
  let okCount = 0;
  let failCount = 0;
  const total = selectedCars.length;

  try {
    // Auto-install text runtime files (`dsfcars.ini`, `bootstrap.lua`, `register.lua`) in writable mode.
    if (state.gameSource.writable && !state.checklist?.textRuntimeReady) {
      dom.buildSummaryText.textContent = "Installing Lua scripts & dsfcars.ini...";
      try {
        const written = await installTextRuntimeFiles(state.gameSource, state.manifest);
        appendLog(`[runtime] Installed ${written.join(", ")}`);
        await runRuntimeChecklist();
      } catch (err) {
        appendLog(`[runtime] Warning: could not auto-install Lua/INI: ${err.message}`);
      }
    }

    const gameFiles = await state.gameSource.collectWorkerFiles();
    const forzaFiles = allForzaFiles();

    // Step A: Prewarm shared caches ONCE on the discovery worker and persist to OPFS.
    const mainWorker = await getDiscoveryWorker();
    slotStates[0] = { busy: true, text: "prewarming shared caches..." };
    renderWorkerSlots(slotStates);
    const prewarmRes = await mainWorker.call("prewarm", {
      gameFiles,
      forzaFiles,
      includeBackdrop: true,
    });
    appendLog(`[prewarm] Built caches (${(prewarmRes.caches || []).join(", ")}) in ${prewarmRes.seconds}s`);
    if (state.cancelRequested) {
      dom.buildSummaryText.textContent = "Build cancelled before conversion started.";
      return;
    }

    // Step B: Boot additional build workers (reusing mainWorker as slot 0).
    dom.buildSummaryText.textContent = `Initializing ${poolSize} Pyodide worker${poolSize > 1 ? "s" : ""}...`;
    const workers = [mainWorker];
    for (let i = 1; i < poolSize; i++) {
      const w = new PyodideWorkerClient(
        i,
        (slot, line) => appendLog(`[worker ${slot}] ${line}`),
        (slot, _stage, detail) => {
          slotStates[slot] = { busy: true, text: detail || "working..." };
          renderWorkerSlots(slotStates);
        },
      );
      extraWorkers.push(w);
      workers.push(w);
    }
    state.activeBuildWorkers = extraWorkers;

    const mountedForzaPerSlot = await Promise.all(
      workers.map(async (w, idx) => {
        if (!w.initialized) {
          slotStates[idx] = { busy: true, text: "loading Pyodide..." };
          renderWorkerSlots(slotStates);
          await w.ensureInit(state.manifest);
        }
        slotStates[idx] = { busy: true, text: "mounting sources..." };
        renderWorkerSlots(slotStates);
        const prep = await w.call("prepareBuild", { gameFiles, forzaFiles });
        slotStates[idx] = { busy: false, text: "idle" };
        renderWorkerSlots(slotStates);
        return prep.mountedForza || [];
      }),
    );

    const mountedForza = mountedForzaPerSlot[0] || [];
    const mountedIsos = mountedForza.filter((_, idx) => forzaFiles[idx]?.kind === "xiso");
    const mountedDlc = mountedForza.filter((_, idx) => forzaFiles[idx]?.kind === "stfs");

    // Step C: Fan out queue across workers with incremental per-car writes.
    const queue = [...selectedCars];
    let doneCount = 0;

    const updateProgress = () => {
      const pct = total ? Math.round((doneCount / total) * 100) : 0;
      dom.buildProgressFill.style.width = `${pct}%`;
      const elapsed = (Date.now() - startedAt) / 1000;
      dom.buildSummaryText.textContent = `${doneCount} / ${total} cars processed (${okCount} built, ${failCount} failed)${
        state.cancelRequested ? " — cancelling..." : ""
      }`;
      if (doneCount > 0 && doneCount < total) {
        const eta = (elapsed / doneCount) * (total - doneCount);
        dom.buildEtaText.textContent = `Elapsed ${formatDuration(elapsed)} · ETA ~${formatDuration(eta)}`;
      } else {
        dom.buildEtaText.textContent = `Elapsed ${formatDuration(elapsed)}`;
      }
    };
    updateProgress();

    const runSlot = async (worker, slotIdx) => {
      while (!state.cancelRequested && queue.length > 0) {
        const car = queue.shift();
        slotStates[slotIdx] = { busy: true, text: `building ${car.media}...` };
        renderWorkerSlots(slotStates);

        const job = {
          media: car.media,
          game: car.game,
          year: car.year,
          games: car.games,
          source: car.source,
          spool_id: 1,
          game_dir: "/game",
          dsf: "/game/Install/dngvehicles.sp",
          cache: "/repo/out/cache",
          isos: mountedIsos,
          dlc_files: mountedDlc,
          builder: state.currentBuilder,
          render_picture: true,
        };

        let res;
        try {
          res = await worker.call("buildCar", { job });
        } catch (err) {
          res = {
            ok: false,
            key: car.key,
            media: car.media,
            display: car.display,
            error: err.message,
            seconds: 0,
          };
        }

        doneCount++;
        if (res.ok && res.dsfcar_bytes) {
          okCount++;
          appendLog(`[build] OK ${res.key} in ${res.seconds}s (${formatBytes(res.dsfcar_bytes.byteLength)})`);

          // Incremental per-car install!
          if (state.gameSource.writable) {
            try {
              const members = readStoredZip(res.dsfcar_bytes);
              const lightFiles = [];
              for (const [memberName, memberBytes] of members.entries()) {
                await state.gameSource.writeFile(`dsfcars/cars/${res.key}/${memberName}`, memberBytes);
                if (LIGHTWEIGHT_CAR_FILES.has(memberName.toLowerCase())) {
                  lightFiles.push({ name: memberName, bytes: memberBytes });
                }
              }
              completedUnpacked.push({ key: res.key, files: lightFiles });
            } catch (writeErr) {
              appendLog(`[install] Write error for ${res.key}: ${writeErr.message}`);
            }
          } else {
            completedPackages.push({ key: res.key, name: `${res.key}.dsfcar`, bytes: res.dsfcar_bytes });
          }
        } else {
          failCount++;
          appendLog(`[build] FAILED ${car.key}: ${res.error || "unknown error"}`);
        }

        appendBuildCard(res);
        updateProgress();
      }
      slotStates[slotIdx] = { busy: false, text: state.cancelRequested ? "stopped" : "done" };
      renderWorkerSlots(slotStates);
    };

    await Promise.all(workers.map((w, idx) => runSlot(w, idx)));

    // Step D: Run car_manager ONCE at the end (even after cancel!) to finalize manager.json + dsfcars/generated/.
    if (okCount > 0) {
      dom.buildSummaryText.textContent = `Finalizing ${okCount} car(s) with car_manager & regenerating GUI files...`;
      let actions;
      let packages = [];
      let unpackedCars = [];

      if (state.gameSource.writable) {
        actions = completedUnpacked.map((c) => ({ type: "install_unpacked", key: c.key, force: true }));
        unpackedCars = completedUnpacked;
      } else {
        actions = completedPackages.map((p) => ({ type: "install", package: p.name, force: true }));
        packages = completedPackages.map((p) => ({ name: p.name, bytes: p.bytes }));
      }

      const mgrOut = await applyManagerAndSync({ actions, packages, unpackedCars });
      const cancelNote = state.cancelRequested ? " (cancelled early; completed cars were kept)" : "";
      if (mgrOut.mode === "zip") {
        triggerDownload(state.overlayBlob, "dsfcars-overlay.zip");
        dom.buildSummaryText.textContent = `Done! Built ${okCount} car(s)${cancelNote}. Download dsfcars-overlay.zip and extract into your game folder.`;
        showBanner(
          dom.globalBanner,
          `Built ${okCount} car(s) into dsfcars-overlay.zip${cancelNote}. Extract it into your Driver: San Francisco folder.`,
          "ok",
        );
      } else {
        dom.buildSummaryText.textContent = `Done! Installed ${okCount} car(s) directly into ${state.gameSource.name}${cancelNote}.`;
        showBanner(
          dom.globalBanner,
          `Installed ${okCount} car(s) into ${state.gameSource.name}${cancelNote}.` +
            (mgrOut.warnings.length ? ` Note: ${mgrOut.warnings.join(" ")}` : ""),
          mgrOut.warnings.length ? "warn" : "ok",
        );
      }
      state.selectedKeys.clear();
      await runDiscover();
    } else {
      dom.buildSummaryText.textContent = state.cancelRequested
        ? "Build cancelled (no cars completed)."
        : `Build finished with ${failCount} failure(s) and 0 cars installed.`;
    }
  } catch (err) {
    appendLog(`[build] ERROR: ${err.message}`);
    showBanner(dom.globalBanner, `Build failed: ${err.message}`, "err");
    dom.buildSummaryText.textContent = `Build error: ${err.message}`;
  } finally {
    for (const w of extraWorkers) w.terminate();
    state.activeBuildWorkers = [];
    state.building = false;
    state.cancelRequested = false;
    dom.btnCancelBuild.classList.add("hidden");
    dom.btnRescan.disabled = false;
    updateBuildButton();
    await releaseWakeLock();
  }
}

// --- Event wiring ---------------------------------------------------------------------------

function wireEvents() {
  const defaultWorkers = Math.min(Math.max(1, (navigator.hardwareConcurrency || 4) - 1), 4);
  dom.workerCount.value = String(defaultWorkers);
  dom.workerCountVal.textContent = String(defaultWorkers);
  dom.workerCount.addEventListener("input", () => {
    dom.workerCountVal.textContent = dom.workerCount.value;
  });

  if (!hasDirectoryPicker()) {
    showBanner(
      dom.pickerFallback,
      "Direct folder writes require a Chromium browser (Chrome, Edge, Brave). You can still use \"Open Read-Only Folder (ZIP Export)\" to build cars and download a ready-to-extract dsfcars-overlay.zip.",
      "warn",
    );
  }

  dom.btnOpenGame.addEventListener("click", async () => {
    const { source, fallbackReason } = await pickGameDirectory();
    if (fallbackReason) {
      showBanner(dom.pickerFallback, fallbackReason, "warn");
      return;
    }
    if (!source) return;
    showBanner(dom.pickerFallback, "");
    await onGameSourceSelected(source);
  });

  dom.inputReadonlyGame.addEventListener("change", async (e) => {
    const files = e.target.files;
    if (!files || !files.length) return;
    showBanner(dom.pickerFallback, "");
    const source = new FileListGameSource(files);
    await onGameSourceSelected(source);
    e.target.value = "";
  });

  dom.btnAddForzaDir.addEventListener("click", async () => {
    try {
      const res = await pickExternalForzaDirectory();
      if (res.cancelled || res.unsupported) return;
      state.externalForza.push(...res.files);
      renderSources();
      if (state.gameSource && state.checklist?.gameValid) {
        await runDiscover();
      }
    } catch (err) {
      showBanner(dom.globalBanner, `Could not read external Forza folder: ${err.message}`, "err");
    }
  });

  dom.inputForzaFiles.addEventListener("change", async (e) => {
    const files = e.target.files;
    if (!files || !files.length) return;
    const probed = await probePickedForzaFiles(files, "picked files");
    if (!probed.length) {
      showBanner(
        dom.globalBanner,
        "None of the selected files were recognized as Xbox 360 Forza ISOs or STFS DLC packages.",
        "warn",
      );
    } else {
      state.externalForza.push(...probed);
      renderSources();
      if (state.gameSource && state.checklist?.gameValid) {
        await runDiscover();
      }
    }
    e.target.value = "";
  });

  dom.btnClearForza.addEventListener("click", async () => {
    state.externalForza = [];
    renderSources();
    if (state.gameSource && state.checklist?.gameValid) {
      await runDiscover();
    }
  });

  dom.btnRescan.addEventListener("click", async () => {
    if (!state.gameSource) return;
    await runRuntimeChecklist();
    state.autoForza = await state.gameSource.scanForzaSources();
    renderSources();
    if (state.checklist?.gameValid) {
      await runDiscover();
    }
  });

  dom.btnRecheck.addEventListener("click", () => runRuntimeChecklist());
  dom.btnInstallTextRuntime.addEventListener("click", () => handleInstallTextRuntime());

  dom.btnClearCache.addEventListener("click", async () => {
    try {
      if (state.discoveryWorker?.initialized) {
        await state.discoveryWorker.call("clearCache", {});
      } else if (navigator.storage?.getDirectory) {
        const root = await navigator.storage.getDirectory();
        await root.removeEntry("dsfforza-web-cache-v1", { recursive: true }).catch(() => {});
      }
      showBanner(dom.globalBanner, "Cleared browser OPFS shared cache.", "ok");
    } catch (err) {
      showBanner(dom.globalBanner, `Could not clear cache: ${err.message}`, "err");
    }
  });

  // Filters
  dom.filterSearch.addEventListener("input", applyFilters);
  dom.filterMake.addEventListener("change", applyFilters);
  dom.filterSource.addEventListener("change", applyFilters);
  dom.filterStatus.addEventListener("change", applyFilters);

  // Quick selection buttons
  dom.btnSelAll.addEventListener("click", () => {
    for (const c of state.roster) {
      if (c.on_disc && c.source) state.selectedKeys.add(c.key);
    }
    renderRosterTable();
    updateBuildButton();
  });

  dom.btnSelUpdates.addEventListener("click", () => {
    state.selectedKeys.clear();
    for (const c of state.roster) {
      if (c.on_disc && c.source && c.update_available) state.selectedKeys.add(c.key);
    }
    renderRosterTable();
    updateBuildButton();
  });

  dom.btnSelFiltered.addEventListener("click", () => {
    for (const c of state.filteredRoster) {
      if (c.on_disc && c.source) state.selectedKeys.add(c.key);
    }
    renderRosterTable();
    updateBuildButton();
  });

  dom.btnSelClear.addEventListener("click", () => {
    state.selectedKeys.clear();
    renderRosterTable();
    updateBuildButton();
  });

  dom.chkHead.addEventListener("change", () => {
    const check = dom.chkHead.checked;
    for (const c of state.filteredRoster) {
      if (!c.on_disc || !c.source) continue;
      if (check) state.selectedKeys.add(c.key);
      else state.selectedKeys.delete(c.key);
    }
    renderRosterTable();
    updateBuildButton();
  });

  // Delegated table checkbox & row action clicks
  dom.rosterTbody.addEventListener("change", (e) => {
    const chk = e.target.closest(".row-chk");
    if (!chk) return;
    const key = chk.dataset.key;
    if (chk.checked) state.selectedKeys.add(key);
    else state.selectedKeys.delete(key);
    chk.closest("tr")?.classList.toggle("row-selected", chk.checked);
    updateBuildButton();
  });

  dom.rosterTbody.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    handleRowAction(btn.dataset.act, btn.dataset.key);
  });

  // Build & cancel
  dom.btnBuild.addEventListener("click", () => startBuild());
  dom.btnCancelBuild.addEventListener("click", () => {
    state.cancelRequested = true;
    dom.btnCancelBuild.disabled = true;
    dom.buildSummaryText.textContent =
      "Cancelling after in-flight cars finish (already completed cars will be kept)...";
  });

  dom.btnDownloadOverlay.addEventListener("click", () => {
    if (state.overlayBlob) {
      triggerDownload(state.overlayBlob, "dsfcars-overlay.zip");
    }
  });
}

// --- Boot -----------------------------------------------------------------------------------

wireEvents();
loadManifest();
