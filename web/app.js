// Main UI & Pyodide Web Worker Pool controller for the static browser Web Builder.

import {
  AsyncWritePipeline,
  FileListGameSource,
  WarmWorkerPool,
  addSavedForzaHandle,
  availableSources,
  buildCarDsfcarBlob,
  buildMountSignature,
  buildStoredZipBlob,
  carTitle,
  clearGameHandle,
  clearSavedForzaHandles,
  collectTransferBuffers,
  createPackageDownloadBlob,
  formatBytes,
  hasDirectoryPicker,
  loadGameHandle,
  loadSavedForzaHandles,
  openGameSourceFromHandle,
  pickExternalForzaDirectory,
  pickGameDirectory,
  probePickedForzaFiles,
  queryHandlePermission,
  readStoredZipMember,
  recommendedWorkerCount,
  requestHandlePermission,
  saveGameHandle,
  scanForzaDirectoryHandle,
  syncManagerFilesToGameSource,
  triggerDownload,
} from "./fs-bridge.js";
import {
  buildTextRuntimeFiles,
  canWriteUnpackedPackage,
  checkGameRuntime,
  checkBuildCapabilities,
  clearSha256Cache,
  installTextRuntimeFiles,
} from "./runtime-check.js";
import {
  ddsBufferToBlob,
  ddsFileToBlob,
  pauseThumbWorkers,
  resumeThumbWorkers,
  terminateThumbWorkers,
} from "./dds-decode.js";
import { PersistentThumbCache, ViewportThumbQueue, seedThumbFromDds } from "./thumb-queue.js";
import { wireRosterSelection } from "./roster-selection.js";

const LIGHTWEIGHT_CAR_FILES = new Set(["car.json", "picture.dds", "badge.png", "plate.png", "emblem.dds"]);

// --- Worker RPC wrapper ---------------------------------------------------------------------

class PyodideWorkerClient {
  constructor(slotIndex, onLog, onProgress, onCrash = null) {
    this.slotIndex = slotIndex;
    this.worker = new Worker(new URL("./worker.js", import.meta.url), { type: "module" });
    this.nextId = 1;
    this.pending = new Map();
    this.initialized = false;
    this._initPromise = null;
    this._initResult = null;
    this.terminated = false;
    this.crashed = false;
    this.lastPrepareSig = null;
    this.lastPrepareOpfsVersion = -1;
    this.lastMountedForza = null;
    this.lastMountedForzaByKind = null;
    this.onLog = onLog;
    this.onProgress = onProgress;
    this.onCrash = onCrash;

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
      this.crashed = true;
      this.terminated = true;
      this._initPromise = null;
      for (const { reject } of this.pending.values()) {
        reject(new Error(err?.message || "Web Worker crashed"));
      }
      this.pending.clear();
      this.onCrash?.(this, err);
    };
  }

  invalidateMount() {
    this.lastPrepareSig = null;
    this.lastMountedForza = null;
    this.lastMountedForzaByKind = null;
  }

  call(type, payload, transfer = []) {
    if (this.terminated || this.crashed) {
      return Promise.reject(new Error("Worker is no longer running"));
    }
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.worker.postMessage({ id, type, payload }, transfer);
    });
  }

  async ensureInit(manifest) {
    if (this.initialized) return this._initResult;
    if (this._initPromise) return this._initPromise;
    const baseUrl = new URL("./", window.location.href).href;
    this._initPromise = this.call("init", { manifest, baseUrl })
      .then((res) => {
        this.initialized = true;
        this._initResult = res;
        return res;
      })
      .catch((err) => {
        this._initPromise = null;
        throw err;
      });
    return this._initPromise;
  }

  terminate() {
    this.terminated = true;
    this._initPromise = null;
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
  savedGameRec: null, // { handle, name } persisted in IndexedDB
  pendingForzaHandles: [], // saved Forza handles awaiting read permission
  checklist: null,
  roster: [],
  filteredRoster: [],
  selectedKeys: new Set(),
  lastSelectedKey: null,
  currentBuilder: null,
  discoveryWorker: null,
  lastPrewarmSig: null,
  opfsAvailable: true,
  opfsVersion: 0,
  buildGeneration: 0,
  discovering: false,
  building: false,
  cancelRequested: false,
  busy: false,
  checklistBusy: false,
  checklistGeneration: 0,
  checklistInFlight: null,
  installingTextRuntime: false,
  accelerated: false,
  status: "",
  source: "",
  viewMode: (() => {
    try {
      return localStorage.getItem("dsfforza.viewMode") === "list" ? "list" : "grid";
    } catch {
      return "grid";
    }
  })(),
  carCompression: "deflate",
  carThumbs: new Map(), // key -> { stamp, url } | { stamp, missing: true }
  wakeLock: null,
  overlayBlob: null,
  thumbUrls: [],
  logLines: [],
};

// --- DOM refs -------------------------------------------------------------------------------

const $ = (id) => document.getElementById(id);

const dom = {
  pillBuilder: $("pill-builder"),
  pillPyodide: $("pill-pyodide"),
  pillAccel: $("pill-accel"),
  pillXma: $("pill-xma"),
  settingCarCompression: $("setting-car-compression"),
  btnClearCache: $("btn-clear-cache"),
  globalBanner: $("global-banner"),

  inputReadonlyGame: $("input-readonly-game"),
  inputForzaDir: $("input-forza-dir"),
  savedResume: $("saved-resume"),
  btnReopenSaved: $("btn-reopen-saved"),
  btnReopenSavedLabel: $("btn-reopen-saved-label"),
  savedResumeMeta: $("saved-resume-meta"),
  forgetSavedSep: $("forget-saved-sep"),
  btnForgetSaved: $("btn-forget-saved"),
  btnReconnectForza: $("btn-reconnect-forza"),
  btnReconnectForzaMenu: $("btn-reconnect-forza-menu"),
  btnAlertAddForza: $("btn-alert-add-forza"),
  btnRescan: $("btn-rescan"),
  btnClearForza: $("btn-clear-forza"),
  modeBadge: $("mode-badge"),
  pickerFallback: $("picker-fallback"),
  gameFolderSummary: $("game-folder-summary"),
  forzaCount: $("forza-count"),
  forzaList: $("forza-list"),

  sectionChecklist: $("section-checklist"),
  checklistGrid: $("checklist-grid"),
  setupSummary: $("setup-summary"),
  btnReinstallTextRuntime: $("btn-reinstall-text-runtime"),
  btnRecheck: $("btn-recheck"),
  alertRuntime: $("alert-runtime"),
  alertRuntimeTitle: $("alert-runtime-title"),
  alertRuntimeText: $("alert-runtime-text"),
  alertRuntimeDownload: $("alert-runtime-download"),
  alertRuntimeOpen: $("alert-runtime-open"),
  alertForza: $("alert-forza"),

  sectionRoster: $("section-roster"),
  rosterStats: $("roster-stats"),
  filterSearch: $("filter-search"),
  filterMake: $("filter-make"),
  filterSource: $("filter-source"),
  filterStatus: $("filter-status"),
  btnSelUpdates: $("btn-sel-updates"),
  btnSelFiltered: $("btn-sel-filtered"),
  selectedCount: $("selected-count"),
  workerControl: $("worker-control"),
  workerCount: $("worker-count"),
  btnBatchEnable: $("btn-batch-enable"),
  btnBatchDisable: $("btn-batch-disable"),
  btnBatchRemove: $("btn-batch-remove"),
  btnBuild: $("btn-build"),
  discoverProgress: $("discover-progress"),
  discoverProgressText: $("discover-progress-text"),
  chkHead: $("chk-head"),
  viewMode: $("view-mode"),
  rosterView: $("roster-view"),
  rosterGrid: $("roster-grid"),
  rosterTable: $("roster-table"),
  rosterTbody: $("roster-tbody"),

  buildProgress: $("build-progress"),
  sectionBuild: $("section-build"),
  pillWakelock: $("pill-wakelock"),
  btnDownloadOverlay: $("btn-download-overlay"),
  btnCancelBuild: $("btn-cancel-build"),
  buildSummaryText: $("build-summary-text"),
  buildEtaText: $("build-eta-text"),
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
  if ($("log-panel").open) renderLog();
}

function renderLog() {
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
    const key = item.kind === "fh4_media" && item.relPath
      ? `fh4_media|${item.relPath.toLowerCase()}`
      : `${item.kind || ""}|${item.name.toLowerCase()}|${item.size}|${item.file.lastModified}`;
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

function setIndicator(el, status, detail) {
  el.className = `dot ${status}`;
  el.title = detail;
  el.setAttribute("aria-label", `${el.textContent}: ${detail}`);
}

function updateRuntimePills(runtime) {
  if (!runtime) return;
  state.accelerated = runtime.accel === "loaded";
  setIndicator(dom.pillPyodide, "ready", runtime.pyodideVersion || "Ready");
  setIndicator(dom.pillAccel, state.accelerated ? "ready" : "warn", runtime.accel || "Pure NumPy");
  setIndicator(dom.pillXma, runtime.xmaWasm ? "ready" : "warn", runtime.xmaWasm ? "WASM active" : "Host fallback");
}

function showBuilder() {
  dom.pillBuilder.title = state.currentBuilder || "Development";
  dom.pillBuilder.textContent = `Builder ${state.currentBuilder?.replace(/^release /, "") || "dev"}`;
}

// --- Wake Lock ------------------------------------------------------------------------------

async function acquireWakeLock() {
  if (!("wakeLock" in navigator) || !navigator.wakeLock) return;
  try {
    const lock = await navigator.wakeLock.request("screen");
    if (!state.building || state.wakeLock) {
      await lock.release();
      return;
    }
    state.wakeLock = lock;
    dom.pillWakelock.textContent = "Keeping screen on";
    dom.pillWakelock.className = "pill pill-ok";
    dom.pillWakelock.classList.remove("hidden");
    lock.addEventListener("release", () => {
      if (state.wakeLock !== lock) return;
      state.wakeLock = null;
      dom.pillWakelock.textContent = "Screen lock released";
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
    showBuilder();
  } catch (err) {
    showBanner(
      dom.globalBanner,
      `Could not load manifest.json (${err.message}). Run tools/web-builder/bundle.py to generate the static bundle before serving web/.`,
      "err",
    );
    dom.pillBuilder.textContent = "No manifest";
    dom.pillBuilder.className = "badge-err";
  }
}

// --- Discovery & build worker pool lifecycle ------------------------------------------------

const BUILD_WORKER_IDLE_MS = 3 * 60 * 1000;
const buildWorkerPool = new WarmWorkerPool({
  idleTimeoutMs: BUILD_WORKER_IDLE_MS,
  createWorker: (slotIndex) =>
    new PyodideWorkerClient(
      slotIndex,
      (slot, line) => appendLog(`[worker ${slot}] ${line}`),
      null,
      (client) => buildWorkerPool.evict(client),
    ),
});

function cleanupWorkers() {
  buildWorkerPool.terminateAll();
  if (state.discoveryWorker) {
    state.discoveryWorker.terminate();
    state.discoveryWorker = null;
  }
  state.lastPrewarmSig = null;
  terminateThumbWorkers();
}

async function getDiscoveryWorker() {
  if (!state.manifest) throw new Error("manifest.json is not loaded");
  if (state.discoveryWorker && (state.discoveryWorker.crashed || state.discoveryWorker.terminated)) {
    state.discoveryWorker = null;
    state.lastPrewarmSig = null;
  }
  if (!state.discoveryWorker) {
    state.discoveryWorker = new PyodideWorkerClient(
      0,
      (_slot, line) => appendLog(`[worker 0] ${line}`),
      (_slot, _stage, detail) => {
        if (detail) dom.discoverProgressText.textContent = detail;
      },
      (client) => {
        if (state.discoveryWorker === client) {
          state.discoveryWorker = null;
          state.lastPrewarmSig = null;
        }
      },
    );
  }
  const worker = state.discoveryWorker;
  if (!worker.initialized) {
    setIndicator(dom.pillPyodide, "warn", "Loading…");
    try {
      const initRes = await worker.ensureInit(state.manifest);
      updateRuntimePills(initRes?.runtime);
    } catch (err) {
      if (state.discoveryWorker === worker) {
        setIndicator(dom.pillPyodide, "warn", "Failed to start");
        worker.terminate();
        state.discoveryWorker = null;
      }
      throw err;
    }
  }
  return worker;
}

function prebootDiscoveryWorker() {
  if (!state.manifest) return;
  getDiscoveryWorker().catch((err) => {
    appendLog(`[pyodide] Background pre-boot deferred: ${err?.message || err}`);
  });
}

// --- Step 1: Game folder & Forza sources ----------------------------------------------------

function updateSavedControls() {
  const hasSavedGame = Boolean(state.savedGameRec?.handle);
  const pendingForza = state.pendingForzaHandles;
  dom.savedResume.hidden = !hasSavedGame;
  dom.forgetSavedSep.hidden = !hasSavedGame && !pendingForza.length;
  dom.btnForgetSaved.hidden = !hasSavedGame && !pendingForza.length;
  if (hasSavedGame) {
    dom.btnReopenSavedLabel.textContent = `Reopen ${state.savedGameRec.name}`;
    if (pendingForza.length === 1) {
      dom.savedResumeMeta.textContent = `Includes saved Forza folder: ${pendingForza[0].name}`;
    } else if (pendingForza.length > 1) {
      dom.savedResumeMeta.textContent = `Includes ${pendingForza.length} saved Forza folders`;
    } else {
      dom.savedResumeMeta.textContent = "Last used Driver: San Francisco folder";
    }
  }

  const hasPendingForza = pendingForza.length > 0;
  const reconnectLabel = pendingForza.length === 1
    ? `Reconnect ${pendingForza[0].name}`
    : `Reconnect ${pendingForza.length} saved Forza folders`;
  dom.btnReconnectForza.hidden = !hasPendingForza;
  dom.btnReconnectForza.textContent = reconnectLabel;
  dom.btnAlertAddForza.className = hasPendingForza ? "" : "primary";
  dom.btnReconnectForzaMenu.hidden = !hasPendingForza;
  dom.btnReconnectForzaMenu.textContent = reconnectLabel;
}

function renderSources(result) {
  const gs = state.gameSource;
  const files = allForzaFiles();
  $("welcome").hidden = Boolean(gs);
  $("workspace").hidden = !gs;
  document.querySelector(".connections").hidden = !gs;
  updateSavedControls();
  if (!gs) {
    $("pending-files").textContent = files.length
      ? `${files.length} Forza file${files.length === 1 ? "" : "s"} added. Open your game folder to continue.`
      : "";
    return;
  }
  $("folder-name").textContent = gs.name;
  dom.gameFolderSummary.textContent = gs.writable ? gs.name : "ZIP export";
  dom.modeBadge.textContent = gs.writable ? "Direct install" : "Read-only · ZIP export";
  $("location").querySelector("summary").title = gs.name + " · " + dom.modeBadge.textContent;
  const discs = result?.discs || [];
  const sources = [...new Set(discs.map(d => d.game.toUpperCase()))];
  const fh4Info = result?.fh4 || null;
  if (fh4Info?.cars_found > 0) sources.push("FH4");
  const packs = result?.dlc_packs?.filter(p => p.valid).length || 0;
  if (packs) sources.push(`${packs} DLC`);
  const discNames = discs.map(d => d.where);
  if (fh4Info?.cars_found > 0) discNames.push(`FH4 (${fh4Info.cars_found} cars)`);
  else if (fh4Info?.cars && !fh4Info?.db) discNames.push("FH4 media (missing gamedbRC.slt)");
  if (packs) discNames.push(`${packs} DLC`);
  $("disc-list").textContent = discNames.join(" · ");
  const fh4Media = files.filter(f => f.kind === "fh4_media");
  const flatFiles = files.filter(f => f.kind !== "fh4_media");
  const sourceCount = flatFiles.length + (fh4Media.length ? 1 : 0);
  $("source-chips").textContent = sources.join(" · ") || (sourceCount ? `${sourceCount} source${sourceCount === 1 ? "" : "s"}` : "No Forza data");
  $("sources").classList.toggle("warn", files.length === 0);
  dom.alertForza.hidden = files.length > 0;
  dom.forzaCount.textContent = String(sourceCount);
  dom.btnClearForza.hidden = !state.externalForza.length && !state.pendingForzaHandles.length;
  const kindLabels = {
    stfs: "STFS",
    xiso: "XISO",
    fh4_db: "SQLite DB",
    fh4_db_encrypted: "FH4 GameDB",
    fh4_reader: "FH4 Reader",
  };
  const itemsHtml = flatFiles.map(f =>
    `<li>${escapeHtml(f.name)}
      <span class="src-meta">${formatBytes(f.size)} · ${kindLabels[f.kind] || "Forza"} · ${escapeHtml(f.origin)}</span>
    </li>`
  );
  if (fh4Media.length) {
    const totalBytes = fh4Media.reduce((sum, f) => sum + (f.size || 0), 0);
    itemsHtml.push(
      `<li>Forza Horizon 4 media (${fh4Media.length} archives)
        <span class="src-meta">${formatBytes(totalBytes)} · FH4 · ${escapeHtml(fh4Media[0].origin)}</span>
      </li>`
    );
  }
  dom.forzaList.innerHTML = itemsHtml.join("") ||
    "<li>Add a Forza ISO, DLC pack, or Forza Horizon 4 folder, or copy files into dsfcars/sources/.</li>";
}

// Keep the active game folder and worker mounts stable throughout a scan, install or build.
// Intentionally excludes the Runtime Setup modal so download/update links and setup actions stay usable
// immediately even while Pyodide discovery is still booting in the background.
async function runOperation(task) {
  if (state.busy) return;
  state.busy = true;
  clearTimeout(focusTimer);
  const controls = document.querySelectorAll(".connections, #workspace-alerts, #section-roster, #welcome, #settings");
  for (const el of controls) el.inert = true;
  try {
    await task();
  } catch (err) {
    showFeedback(err.message, "err");
    appendLog(err.message);
  } finally {
    state.busy = false;
    for (const el of controls) el.inert = false;
    updateBuildButton();
  }
}

async function rescan() {
  const gs = state.gameSource;
  if (!gs) return;
  state.lastPrewarmSig = null;
  gs.invalidateCarHandleCache?.();
  clearCarThumbs();
  prebootDiscoveryWorker();
  const [checklist, autoForza] = await Promise.all([
    runRuntimeChecklist({ force: true }),
    gs.scanForzaSources(),
  ]);
  if (state.gameSource !== gs) return;
  state.autoForza = autoForza;
  renderSources();
  await refreshRoster(checklist);
}

async function refreshRoster(checklist) {
  if (checklist?.gameValid) return runDiscover();
  state.roster = [];
  populateMakeFilter();
  populateSourceFilter();
  applyFilters();
}

async function recheck({ force = false } = {}) {
  const gs = state.gameSource;
  if (!gs) return;
  const previous = state.checklist?.gameValid;
  const checklist = await runRuntimeChecklist({ force });
  if (checklist && state.gameSource === gs && previous !== checklist.gameValid && !state.discovering && !state.building) {
    await runOperation(() => refreshRoster(checklist));
  }
}

function clearCarThumbs() {
  for (const entry of state.carThumbs.values()) {
    if (entry?.url) URL.revokeObjectURL(entry.url);
  }
  state.carThumbs.clear();
  thumbQueue.clear();
  if (thumbObserver) thumbObserver.disconnect();
}

async function onGameSourceSelected(gameSource) {
  buildWorkerPool.terminateAll();
  state.lastPrewarmSig = null;
  state.discoveryWorker?.invalidateMount();
  clearCarThumbs();
  state.checklistGeneration++;
  state.checklistInFlight = null;
  state.checklistBusy = false;
  state.installingTextRuntime = false;
  state.gameSource = gameSource;
  state.autoForza = [];
  state.roster = [];
  state.checklist = null;
  state.selectedKeys.clear();
  state.lastSelectedKey = null;
  state.source = "";
  state.status = "";
  dom.filterSearch.value = "";
  dom.filterMake.value = "";
  dom.sectionChecklist.close();
  showBanner($("setup-feedback"), "");
  $("runtime-status").textContent = "Checking…";
  $("runtime-status").className = "dot";
  dom.checklistGrid.replaceChildren();
  dom.setupSummary.textContent = "";
  dom.setupSummary.className = "";
  dom.btnReinstallTextRuntime.hidden = true;
  dom.alertRuntime.hidden = true;
  dom.alertForza.hidden = true;
  resetBuild();
  $("btn-results").hidden = true;
  showStudio(false);
  populateMakeFilter();
  populateSourceFilter();
  applyFilters();
  renderSources();
  showBanner(dom.pickerFallback, "");
  showBanner(dom.globalBanner, "");
  window.scrollTo(0, 0);
  await rescan();
}

// --- Step 2: Runtime & Game Integrity Checklist ---------------------------------------------

async function runRuntimeChecklist({ force = false } = {}) {
  const gs = state.gameSource;
  if (!gs) return null;
  if (
    !force &&
    state.checklistInFlight &&
    state.checklistInFlight.gameSource === gs &&
    state.checklistInFlight.gen === state.checklistGeneration
  ) {
    return state.checklistInFlight.promise;
  }
  const gen = ++state.checklistGeneration;
  const firstCheck = !state.checklist;
  state.checklistBusy = true;
  dom.btnRecheck.disabled = true;
  dom.btnRecheck.textContent = "Checking…";
  const promise = (async () => {
    try {
      const res = await checkGameRuntime(gs, state.manifest, (msg) => {
        if (gen === state.checklistGeneration && state.gameSource === gs) {
          $("runtime-status").title = msg;
        }
      });
      if (gen !== state.checklistGeneration || state.gameSource !== gs) {
        return null;
      }
      state.checklist = res;
      renderChecklist(res);
      if (firstCheck && res.promptSetup) dom.sectionChecklist.showModal();
      return res;
    } catch (err) {
      if (gen !== state.checklistGeneration || state.gameSource !== gs) {
        return null;
      }
      throw err;
    } finally {
      if (gen === state.checklistGeneration) {
        state.checklistBusy = false;
        state.checklistInFlight = null;
        dom.btnRecheck.disabled = false;
        dom.btnRecheck.textContent = "Re-check";
        $("runtime-status").title = "Runtime setup";
      }
    }
  })();
  state.checklistInFlight = { gen, gameSource: gs, promise };
  return promise;
}

function checklistRowMeta(item, res, writable) {
  const names = {
    vanilla_archive: "Game archive",
    legacy_layout: "Legacy installation",
    dsfcars_asi: "Car plugin",
    asi_loader: "Ultimate ASI Loader",
    text_runtime: "Lua & INI",
  };
  const name = names[item.id] || item.title;
  if (item.status === "ok") {
    return { name, note: "", actionLabel: null };
  }

  switch (item.id) {
    case "vanilla_archive":
      return {
        name,
        note: res.hasExe || res.gameValid
          ? "Restore the original 1.04 Install/dngvehicles.sp archive."
          : "Choose the game folder containing Driver.exe.",
        actionLabel: null,
      };
    case "legacy_layout":
      return {
        name,
        note: "Run tools/install.ps1 -Migrate first so cars keep their save IDs.",
        actionLabel: null,
      };
    case "dsfcars_asi": {
      if (item.badge === "Outdated") {
        const missing = Array.isArray(item.missingCaps) && item.missingCaps.length
          ? item.missingCaps.join(", ")
          : (/Missing required capabilities:\s*(.+?)\.\s+Update\b/i.exec(item.detail || "")?.[1] || "").trim();
        return {
          name,
          note: (res.gameValid ? "3D view is available. " : "") +
            "Update plugins/dsfcars.asi before installing new cars." +
            (missing ? ` Missing ${missing}.` : ""),
          actionLabel: "Update",
        };
      }
      if (item.badge === "Update available") {
        return {
          name,
          note: "Newer release available — download and replace plugins/dsfcars.asi.",
          actionLabel: "Update",
        };
      }
      if (item.status === "error") {
        return {
          name,
          note: "Replace legacy plugin with the current plugins/dsfcars.asi.",
          actionLabel: "Download",
        };
      }
      return {
        name,
        note: "Download dsfcars.asi and copy it into the plugins folder.",
        actionLabel: "Download",
      };
    }
    case "asi_loader":
      return {
        name,
        note: item.status === "warn"
          ? "DLL found, but not recognized as Ultimate ASI Loader — verify it loads plugins/*.asi or replace it."
          : "Download Win32 Ultimate ASI Loader and copy dinput8.dll into the game folder.",
        actionLabel: "Download",
      };
    case "text_runtime": {
      const reason = (item.detail || "").replace(/\.\s*Click "Install .+$/, "").trim();
      return {
        name,
        note: reason || (writable ? "Install dsfcars.ini and registration scripts." : "Download and extract Lua & INI into the game folder."),
        actionLabel: writable ? "Install" : "Download ZIP",
      };
    }
    default:
      return { name, note: item.detail || "", actionLabel: item.actionLink ? "Download" : null };
  }
}

function renderRuntimeAlert(res, writable) {
  const problems = res.items.filter(i => !["ok", "info"].includes(i.status));
  if (!problems.length) {
    dom.alertRuntime.hidden = true;
    return;
  }
  const hasError = problems.some(i => i.status === "error");
  dom.alertRuntime.className = hasError ? "callout is-error" : "callout warn";
  dom.alertRuntimeTitle.className = hasError ? "dot err" : "dot warn";

  if (problems.length === 1) {
    const only = problems[0];
    const meta = checklistRowMeta(only, res, writable);
    dom.alertRuntimeTitle.textContent = `${meta.name}: ${only.badge}`;
    dom.alertRuntimeText.textContent = meta.note || only.detail;
    if (only.actionLink) {
      dom.alertRuntimeDownload.hidden = false;
      dom.alertRuntimeDownload.href = only.actionLink.href;
      dom.alertRuntimeDownload.textContent = meta.actionLabel || "Download";
      if (only.actionLink.download) {
        dom.alertRuntimeDownload.setAttribute("download", only.actionLink.download);
        dom.alertRuntimeDownload.removeAttribute("target");
        dom.alertRuntimeDownload.removeAttribute("rel");
      } else {
        dom.alertRuntimeDownload.removeAttribute("download");
        dom.alertRuntimeDownload.setAttribute("target", "_blank");
        dom.alertRuntimeDownload.setAttribute("rel", "noopener noreferrer");
      }
      dom.alertRuntimeOpen.className = "";
    } else {
      dom.alertRuntimeDownload.hidden = true;
      dom.alertRuntimeOpen.className = "primary";
    }
  } else {
    const labels = problems.map(i => `${checklistRowMeta(i, res, writable).name} (${i.badge})`).join(" · ");
    dom.alertRuntimeTitle.textContent = `Runtime setup needed (${problems.length} items)`;
    dom.alertRuntimeText.textContent = labels;
    dom.alertRuntimeDownload.hidden = true;
    dom.alertRuntimeOpen.className = "primary";
  }
  dom.alertRuntime.hidden = false;
}

function renderChecklist(res) {
  const issues = res.items.filter(i => !["ok", "info"].includes(i.status)).length;
  $("runtime-status").className = res.ok ? "dot ready" : "dot warn";
  $("runtime-status").textContent = res.ok ? "Runtime ready" : `Setup · ${issues} ${issues === 1 ? "item" : "items"}`;
  const writable = state.gameSource.writable;
  renderRuntimeAlert(res, writable);
  $("check-hint").textContent = writable
    ? "Close the game before copying files. This window re-checks when you return."
    : "Extract downloads into your game folder, then reopen it to see changes.";

  dom.setupSummary.className = res.ok ? "ready" : "warn";
  dom.setupSummary.textContent = res.ok
    ? "All checks passed"
    : `${issues} ${issues === 1 ? "item needs" : "items need"} attention`;

  const canInstallText = Boolean(res.gameValid && state.manifest);
  dom.btnReinstallTextRuntime.hidden = !res.textRuntimeReady || !canInstallText;
  dom.btnReinstallTextRuntime.disabled = !canInstallText;
  dom.btnReinstallTextRuntime.textContent = writable ? "Reinstall Lua & INI" : "Download Lua & INI ZIP";

  dom.checklistGrid.innerHTML = res.items.map(item => {
    const { name, note, actionLabel } = checklistRowMeta(item, res, writable);
    const isOk = item.status === "ok";
    const isInfo = item.status === "info";
    const isError = item.status === "error";
    const needsAction = !isOk && !isInfo;
    const dotClass = isOk ? "ready" : isInfo ? "" : isError ? "err" : "warn";
    const badgeClass = isOk ? "ok" : isInfo ? "" : isError ? "error" : "warn";
    const rowClass = needsAction ? `check-item needs-action${isError ? " is-error" : ""}` : "check-item";

    let action = "";
    if (item.id === "text_runtime" && needsAction) {
      action = `<button type="button" class="primary" data-install-text ${canInstallText ? "" : "disabled"}>${escapeHtml(actionLabel || "Install")}</button>`;
    } else if (item.actionLink) {
      const link = item.actionLink;
      const btnClass = needsAction ? "button primary" : "button";
      action = `<a class="${btnClass}" href="${escapeHtml(link.href)}"
        aria-label="${escapeHtml(link.label)}" title="${escapeHtml(link.label)}"
        ${link.download ? `download="${escapeHtml(link.download)}"` : 'target="_blank" rel="noopener noreferrer"'}>${escapeHtml(actionLabel || "Download")}</a>`;
    }

    return `<article class="${rowClass}">
      <div class="check-body">
        <div class="check-title">
          <strong class="dot ${dotClass}">${escapeHtml(name)}</strong>
          <span class="check-badge ${badgeClass}">${escapeHtml(item.badge)}</span>
        </div>
        ${note ? `<p>${escapeHtml(note)}</p>` : ""}
      </div>
      ${action}
    </article>`;
  }).join("");
}

function showFeedback(message, kind) {
  showBanner(dom.sectionChecklist.open ? $("setup-feedback") : dom.globalBanner, message, kind);
}

async function handleInstallTextRuntime() {
  const gs = state.gameSource;
  if (!gs || !state.manifest || state.installingTextRuntime || state.checklistBusy || state.building) return;
  state.installingTextRuntime = true;
  const buttons = [dom.btnReinstallTextRuntime, ...dom.checklistGrid.querySelectorAll("[data-install-text]")];
  for (const b of buttons) {
    b.disabled = true;
    if (b.hasAttribute("data-install-text")) b.textContent = "Installing…";
  }
  try {
    if (gs.writable) {
      const written = await installTextRuntimeFiles(gs, state.manifest);
      if (state.gameSource !== gs) return;
      appendLog(`Installed text runtime files: ${written.join(", ")}`);
      showFeedback(`Installed Lua & INI into ${gs.name}.`, "ok");
      await runRuntimeChecklist({ force: true });
    } else {
      const files = await buildTextRuntimeFiles(gs, state.manifest);
      if (state.gameSource !== gs) return;
      const blob = buildStoredZipBlob(files.map((f) => ({ path: f.path, data: f.content })));
      triggerDownload(blob, "dsfcars-lua-ini.zip");
      showFeedback("Downloaded dsfcars-lua-ini.zip. Extract it into your Driver: San Francisco folder.", "ok");
    }
  } catch (err) {
    if (state.gameSource === gs) {
      showFeedback(`Failed to install Lua & INI files: ${err.message}`, "err");
    }
  } finally {
    if (state.gameSource === gs) {
      state.installingTextRuntime = false;
      const enabled = Boolean(state.checklist?.gameValid && state.manifest);
      for (const b of [dom.btnReinstallTextRuntime, ...dom.checklistGrid.querySelectorAll("[data-install-text]")]) {
        b.disabled = !enabled;
      }
    }
  }
}

// Auto re-check when returning to the browser tab after dropping .asi/.dll files.
let focusTimer = null;
window.addEventListener("focus", () => {
  if (!state.gameSource || state.building || state.busy || state.checklistBusy || state.installingTextRuntime) return;
  clearTimeout(focusTimer);
  focusTimer = setTimeout(() => {
    recheck().catch(err => showFeedback(err.message, "err"));
  }, 350);
});

// --- Step 3: Discovery & Roster Browser -----------------------------------------------------

function prebootBuildWorkers() {
  if (!state.manifest || state.building) return;
  const target = Math.max(0, (Number(dom.workerCount?.value) || recommendedWorkerCount()) - 1);
  if (target <= 0) return;
  const { workers } = buildWorkerPool.acquire(target);
  try {
    for (const w of workers) {
      if (!w.initialized && !w._initPromise && !w.crashed && !w.terminated) {
        w.ensureInit(state.manifest).catch((err) => {
          buildWorkerPool.evict(w);
          appendLog(`[pool] Background worker pre-boot deferred: ${err?.message || err}`);
        });
      }
    }
  } finally {
    buildWorkerPool.release();
  }
}

async function runDiscover() {
  if (!state.gameSource || state.discovering || state.building) return;
  state.discovering = true;
  dom.discoverProgress.classList.remove("hidden");
  dom.discoverProgressText.textContent = "Booting Pyodide discovery worker...";
  dom.btnRescan.disabled = true;

  try {
    const worker = await getDiscoveryWorker();
    const gameFiles = await state.gameSource.collectWorkerFiles({ includeCarImages: false });
    const forzaFiles = allForzaFiles();
    worker.invalidateMount();
    const result = await worker.call("discover", { gameFiles, forzaFiles });
    state.opfsVersion++;

    if (result.builder) {
      state.currentBuilder = result.builder;
      showBuilder();
    }
    if (result.runtime) {
      updateRuntimePills({
        pyodideVersion: state.manifest?.pyodide?.version || "ready",
        accel: result.runtime.accel,
        xmaWasm: result.runtime.xma_wasm,
      });
    }

    state.roster = Array.isArray(result.cars) ? result.cars : [];
    renderSources(result);
    for (const note of result.notes || []) {
      appendLog(`[discover] ${note}`);
    }
    appendLog(
      `[discover] ${state.roster.length} cars (${result.discs?.length || 0} disc(s), ${result.dlc_packs?.length || 0} DLC pack(s)) in ${result.seconds}s`,
    );

    populateMakeFilter();
    populateSourceFilter();
    applyFilters();
    if (state.roster.length > 0) {
      prebootBuildWorkers();
    }
  } catch (err) {
    state.roster = [];
    populateMakeFilter();
    populateSourceFilter();
    applyFilters();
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

function populateSourceFilter() {
  const sources = availableSources(state.roster);
  if (state.source && !sources.includes(state.source)) {
    state.source = "";
  }
  dom.filterSource.hidden = sources.length === 0;
  dom.filterSource.innerHTML = sources
    .map(
      (src) =>
        `<button type="button" data-value="${escapeHtml(src)}" aria-pressed="${state.source === src}">${escapeHtml(src)}</button>`,
    )
    .join("");
}

function canBuild(car) {
  return Boolean(car.on_disc && car.source);
}

function canSelect(car) {
  return canBuild(car) || Boolean(car.installed);
}

function applyFilters() {
  const q = dom.filterSearch.value.trim().toLowerCase();
  const make = dom.filterMake.value;
  const candidates = state.roster.filter(c => {
    if (make && c.make !== make) return false;
    if (state.source && c.source_label !== state.source) return false;
    const hay = [c.make, c.model, c.media, c.display, c.year, c.where, c.model_id, c.key].join(" ");
    return !q || hay.toLowerCase().includes(q);
  });

  for (const button of dom.filterStatus.children) {
    const status = button.dataset.value;
    button.setAttribute("aria-pressed", status === state.status);
    button.querySelector("span").textContent = status
      ? candidates.filter(c => c.status === status).length : candidates.length;
  }
  for (const button of dom.filterSource.children) {
    button.setAttribute("aria-pressed", state.source === button.dataset.value);
  }
  const filterCount = [make, state.source, compactFilters.matches && state.status].filter(Boolean).length;
  $("filter-count").textContent = filterCount || "";
  state.filteredRoster = candidates.filter(c => !state.status || c.status === state.status);
  dom.rosterStats.textContent = `${state.filteredRoster.length} of ${state.roster.length} cars`;
  $("btn-sel-all").hidden = state.filteredRoster.length === state.roster.length;
  dom.btnSelUpdates.disabled = !state.roster.some(c => c.update_available && canBuild(c));
  renderRosterTable();
  updateBuildButton();
}

function statusBadgeHtml(car) {
  const version = car.installed_builder?.replace(/^release /, "").replace(/^(?:git )?([a-f0-9]{7})[a-f0-9]{33}/i, "$1");
  if (car.status === "disabled") {
    const upd = car.update_available ? '<span class="dot warn">Update available</span>' : "";
    const ver = version ? `<span class="version">${escapeHtml(version)}</span>` : "";
    return `<span class="status-disabled">Disabled</span>${ver}${upd}`;
  }
  const statuses = {
    installed: ["ready", "Installed"],
    update_available: ["warn", "Update available"],
    not_installed: ["", "Not installed"],
  };
  const [style, label] = statuses[car.status] || statuses.not_installed;
  const badge = version && style ? `<span class="version">${escapeHtml(version)}</span>` : "";
  return `<span class="dot ${style}">${label}${badge}</span>`;
}

// --- Lazy DXT5 thumbnail loader for installed cars ------------------------------------------

const THUMB_CONCURRENCY = 8;
const thumbCache = new PersistentThumbCache();
const thumbQueue = new ViewportThumbQueue({
  concurrency: THUMB_CONCURRENCY,
  load: (key, gen) => loadCarThumb(key, gen),
});

function thumbFolderScope(gs = state.gameSource) {
  if (!gs) return "default";
  return `${gs.mode || "readonly"}:${gs.name || "default"}`;
}

function unobserveThumbSlots(key) {
  if (!thumbObserver) return;
  for (const slot of dom.rosterView.querySelectorAll(`.car-thumb-slot[data-thumb-key="${CSS.escape(key)}"]`)) {
    thumbObserver.unobserve(slot);
  }
}

const thumbObserver =
  typeof IntersectionObserver !== "undefined"
    ? new IntersectionObserver(
        entries => {
          for (const entry of entries) {
            const slot = entry.target;
            const key = slot.dataset.thumbKey;
            if (!key) continue;
            if (entry.isIntersecting) {
              const cached = state.carThumbs.get(key);
              if (cached?.url) {
                applyThumbToDom(key, cached.url);
                thumbObserver.unobserve(slot);
              } else if (cached?.missing) {
                thumbObserver.unobserve(slot);
              } else {
                thumbQueue.markVisible(key);
              }
            } else {
              thumbQueue.markHidden(key);
            }
          }
        },
        { rootMargin: "320px 0px" },
      )
    : null;

function applyThumbToDom(key, url) {
  for (const slot of dom.rosterView.querySelectorAll(`.car-thumb-slot[data-thumb-key="${CSS.escape(key)}"]`)) {
    if (thumbObserver) thumbObserver.unobserve(slot);
    const existing = slot.querySelector("img.car-thumb-img");
    if (existing && existing.src === url) continue;
    const img = document.createElement("img");
    img.className = "car-thumb-img";
    img.alt = "";
    img.decoding = "async";
    img.src = url;
    img.onload = () => img.classList.add("loaded");
    if (img.complete) img.classList.add("loaded");
    slot.replaceChildren(img);
  }
}

async function loadCarThumb(key, gen) {
  const gs = state.gameSource;
  if (!gs) return;
  const file =
    typeof gs.getCarFile === "function"
      ? await gs.getCarFile(key, "picture.dds")
      : await gs.getFile(`dsfcars/cars/${key}/picture.dds`);
  if (state.gameSource !== gs || gen !== thumbQueue.generation) return;

  const scope = thumbFolderScope(gs);
  if (!file) {
    state.carThumbs.set(key, { stamp: "none", missing: true });
    unobserveThumbSlots(key);
    thumbCache.delete(scope, key).catch(() => {});
    return;
  }

  const stamp = `${file.size}:${file.lastModified}`;
  const prev = state.carThumbs.get(key);
  if (prev?.stamp === stamp && prev.url) {
    applyThumbToDom(key, prev.url);
    return;
  }

  let blob = await thumbCache.get(scope, key, stamp);
  if (state.gameSource !== gs || gen !== thumbQueue.generation) return;

  if (!blob) {
    blob = await ddsFileToBlob(file);
    if (state.gameSource !== gs || gen !== thumbQueue.generation) return;
    thumbCache.put(scope, key, stamp, blob).catch(() => {});
  }

  const url = URL.createObjectURL(blob);
  const current = state.carThumbs.get(key);
  if (current?.url) URL.revokeObjectURL(current.url);
  state.carThumbs.set(key, { stamp, url });
  applyThumbToDom(key, url);
}

function observeThumbSlots() {
  const slots = dom.rosterView.querySelectorAll(".car-thumb-slot[data-thumb-key]");
  for (const slot of slots) {
    const key = slot.dataset.thumbKey;
    const cached = state.carThumbs.get(key);
    if (cached?.url) {
      applyThumbToDom(key, cached.url);
    } else if (!cached?.missing) {
      if (thumbObserver) thumbObserver.observe(slot);
      else thumbQueue.enqueueOffscreen(key);
    }
  }
}

function previewButton(title, deferred = false) {
  return `<button type="button" class="link preview-model" data-act="preview" aria-haspopup="dialog"
      aria-label="View ${escapeHtml(title)} in 3D"
      ${deferred ? 'data-deferred-dl="1" hidden disabled' : ""}>
    <svg class="icon" aria-hidden="true"><use href="#cube"/></svg>3D view
  </button>`;
}

async function previewCar(title, key, file = null, packaged = false) {
  const gs = state.gameSource;
  if (!gs || state.building) return;
  const { openModel } = await import("./model-viewer.js");
  // Keep both camera requests on the same file snapshots for this opening.
  let files;
  await openModel(title, async (signal, cockpit) => {
    files ??= Promise.all([
      gs.getFile("Install/dngvehicles.sp"),
      file || gs.getFile(`dsfcars/cars/${key}/car.sp`),
    ]);
    const [vanilla, car] = await files;
    if (!vanilla) throw new Error("Select a game folder with Install/dngvehicles.sp.");
    if (!car) throw new Error("Missing car.sp. Rescan the game folder.");
    const worker = await getDiscoveryWorker();
    if (signal.aborted) return;
    return worker.call("previewModel", { vanilla, car, packaged, cockpit });
  });
}

function carActionsHtml(car) {
  if (!car.installed) return "";
  const action = car.enabled ? "disable" : "enable";
  return `<details class="menu row-actions">
    <summary aria-label="Manage ${escapeHtml(carTitle(car))}" title="Manage car">
      <svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 12h.1m7.9 0h.1m7.9 0h.1" stroke-width="4"/></svg>
    </summary>
    <div class="popup">
      <button data-act="${action}">${car.enabled ? "Disable" : "Enable"}</button>
      <button data-act="remove">Remove</button>
    </div>
  </details>`;
}

function placeholderHtml(car) {
  return `<div class="car-thumb-placeholder" aria-hidden="true">
    <span class="car-thumb-make">${escapeHtml(car.make || car.source_label || "Forza")}</span>
    ${car.year ? `<span class="car-thumb-year">${escapeHtml(car.year)}</span>` : ""}
  </div>`;
}

function setViewMode(mode) {
  state.viewMode = mode === "list" ? "list" : "grid";
  try {
    localStorage.setItem("dsfforza.viewMode", state.viewMode);
  } catch {
    // Ignore storage quota / privacy mode errors.
  }
  for (const btn of dom.viewMode.querySelectorAll("button[data-view]")) {
    btn.setAttribute("aria-pressed", String(btn.dataset.view === state.viewMode));
  }
  renderRosterTable();
}

function renderRosterTable() {
  const validKeys = new Set(state.roster.filter(canSelect).map(c => c.key));
  for (const key of state.selectedKeys) {
    if (!validKeys.has(key)) state.selectedKeys.delete(key);
  }
  if (state.lastSelectedKey && !validKeys.has(state.lastSelectedKey)) {
    state.lastSelectedKey = null;
  }
  const isGrid = state.viewMode !== "list";
  dom.rosterGrid.hidden = !isGrid;
  dom.rosterTable.hidden = isGrid;
  if (thumbObserver) thumbObserver.disconnect();
  thumbQueue.clear();

  const emptyHint = state.roster.length
    ? "No cars match your filters."
    : !state.checklist?.gameValid
      ? "Waiting for a valid game folder."
      : "Add a Forza folder to discover cars.";

  if (!state.filteredRoster.length) {
    if (isGrid) {
      dom.rosterGrid.innerHTML = `<div class="garage-empty">${emptyHint}</div>`;
      dom.rosterTbody.replaceChildren();
    } else {
      dom.rosterTbody.innerHTML = `<tr><td colspan="4" class="empty-cell">${emptyHint}</td></tr>`;
      dom.rosterGrid.replaceChildren();
    }
    return;
  }

  if (isGrid) {
    dom.rosterTbody.replaceChildren();
    dom.rosterGrid.innerHTML = state.filteredRoster.map(car => {
      const checked = state.selectedKeys.has(car.key);
      const selectable = canSelect(car);
      const disabled = car.installed && !car.enabled;
      const details = [car.media, car.model_id == null ? "" : `#${car.model_id}`, car.where,
        car.installed_builder, car.update_available ? `Update to ${state.currentBuilder}` : ""].filter(Boolean).join(" · ");
      const mediaInner = car.installed
        ? `<div class="car-thumb-slot" data-thumb-key="${escapeHtml(car.key)}">${placeholderHtml(car)}</div>`
        : placeholderHtml(car);
      const disabledRibbon = disabled ? '<span class="card-disabled-ribbon">Disabled</span>' : "";
      return `<article data-key="${escapeHtml(car.key)}" title="${escapeHtml(details)}"
          class="garage-card ${selectable ? "selectable" : ""} ${checked ? "row-selected" : ""} ${disabled ? "is-disabled" : ""}">
        <div class="garage-card-media">
          ${mediaInner}
          ${disabledRibbon}
        </div>
        <div class="card-overlay-top">
          <label class="card-check" title="${selectable ? "Select car (Shift+click for range)" : "Unavailable"}">
            <input type="checkbox" class="row-chk" aria-label="Select ${escapeHtml(carTitle(car))}"
              ${checked ? "checked" : ""} ${selectable ? "" : "disabled"} />
          </label>
          <div class="card-overlay-right">
            <span class="source">${escapeHtml(car.source_label || car.game || "?")}</span>
            ${carActionsHtml(car)}
          </div>
        </div>
        <div class="garage-card-body">
          <div class="garage-card-head">
            <span class="make">${escapeHtml(car.make)}</span>
            <span class="cell-model">${escapeHtml(car.model)}</span>
            <span class="year">${escapeHtml(car.year)}</span>
          </div>
          <div class="garage-card-foot">
            ${statusBadgeHtml(car)}
            ${car.installed ? previewButton(carTitle(car)) : ""}
          </div>
        </div>
      </article>`;
    }).join("");
  } else {
    dom.rosterGrid.replaceChildren();
    dom.rosterTbody.innerHTML = state.filteredRoster.map(car => {
      const checked = state.selectedKeys.has(car.key);
      const selectable = canSelect(car);
      const disabled = car.installed && !car.enabled;
      const details = [car.media, car.model_id == null ? "" : `#${car.model_id}`, car.where,
        car.installed_builder, car.update_available ? `Update to ${state.currentBuilder}` : ""].filter(Boolean).join(" · ");
      const thumb = car.installed
        ? `<div class="list-thumb car-thumb-slot" data-thumb-key="${escapeHtml(car.key)}"></div>`
        : "";
      return `<tr data-key="${escapeHtml(car.key)}" title="${escapeHtml(details)}"
          class="${selectable ? "selectable" : ""} ${checked ? "row-selected" : ""} ${disabled ? "is-disabled" : ""}">
        <td><input type="checkbox" class="row-chk" aria-label="Select ${escapeHtml(carTitle(car))}"
          title="${selectable ? "Select car (Shift+click for range)" : "Unavailable"}"
          ${checked ? "checked" : ""} ${selectable ? "" : "disabled"} /></td>
        <td>
          <div class="list-car-cell">
            ${thumb}
            <div>
              <span class="make">${escapeHtml(car.make)}</span>
              <span class="cell-model">${escapeHtml(car.model)}</span>
              <span class="year">${escapeHtml(car.year)}</span>
              <span class="source">${escapeHtml(car.source_label || car.game || "?")}</span>
            </div>
          </div>
        </td>
        <td class="status">${statusBadgeHtml(car)} ${car.installed ? previewButton(carTitle(car)) : ""}</td>
        <td class="col-actions">${carActionsHtml(car)}</td>
      </tr>`;
    }).join("");
  }

  observeThumbSlots();
}

function updateBuildButton() {
  const visible = state.filteredRoster.filter(canSelect);
  const selected = visible.filter(c => state.selectedKeys.has(c.key)).length;
  dom.chkHead.disabled = dom.btnSelFiltered.disabled = visible.length === 0;
  dom.chkHead.checked = selected > 0 && selected === visible.length;
  dom.chkHead.indeterminate = selected > 0 && selected < visible.length;

  const selectedCars = state.roster.filter(c => state.selectedKeys.has(c.key));
  const buildableCars = selectedCars.filter(canBuild);
  const installedCars = selectedCars.filter(c => c.installed);
  const enabledCars = installedCars.filter(c => c.enabled);
  const disabledCars = installedCars.filter(c => !c.enabled);

  const n = selectedCars.length;
  const nb = buildableCars.length;
  const actionDisabled = state.busy || !state.checklist?.gameValid;
  for (const button of document.querySelectorAll("[data-clear]")) button.disabled = !n;
  $("action-bar").hidden = !n || state.building;
  dom.selectedCount.textContent = `${n} selected`;

  dom.btnBatchEnable.hidden = disabledCars.length === 0;
  dom.btnBatchEnable.disabled = actionDisabled;
  dom.btnBatchEnable.textContent = disabledCars.length === n ? "Enable" : `Enable (${disabledCars.length})`;

  dom.btnBatchDisable.hidden = enabledCars.length === 0;
  dom.btnBatchDisable.disabled = actionDisabled;
  dom.btnBatchDisable.textContent = enabledCars.length === n ? "Disable" : `Disable (${enabledCars.length})`;

  dom.btnBatchRemove.hidden = installedCars.length === 0;
  dom.btnBatchRemove.disabled = actionDisabled;
  dom.btnBatchRemove.textContent = installedCars.length === n ? "Remove" : `Remove (${installedCars.length})`;

  dom.workerControl.hidden = nb === 0;
  dom.btnBuild.hidden = nb === 0;
  if (nb > 0) {
    // Rough planning estimates only. Warm conversions in research/web-builder.md, Measurements
    // range from 12–27s with acceleration and 34–175s without, excluding cache setup.
    const batches = Math.ceil(nb / Number(dom.workerCount.value));
    const seconds = state.accelerated ? 25 : 90;
    $("estimate").textContent = `~${formatDuration(batches * seconds)} conversion`;
    const verb = state.gameSource?.writable ? "Build & Install" : "Build ZIP for";
    dom.btnBuild.textContent = `${verb} ${nb} ${nb === 1 ? "Car" : "Cars"}`;
    dom.btnBuild.disabled = actionDisabled;
  } else {
    $("estimate").textContent = "Batch manage";
    dom.btnBuild.disabled = true;
  }
}
// --- Installed Car Manager Actions (Enable / Disable / Remove) ------------------------------

function computeCarStatus(installed, currentBuilder) {
  if (!installed) return { status: "not_installed", updateAvailable: false };
  const instBuilder = installed.builder ?? null;
  const updateAvailable = Boolean(currentBuilder) && instBuilder !== currentBuilder;
  if (!installed.enabled) return { status: "disabled", updateAvailable };
  if (updateAvailable) return { status: "update_available", updateAvailable: true };
  return { status: "installed", updateAvailable: false };
}

function applyManagerStatusToRoster(status) {
  const installedByKey = new Map((status?.cars || []).map((c) => [c.key, c]));
  const nextRoster = [];
  for (const row of state.roster) {
    const inst = installedByKey.get(row.key) ?? null;
    if (inst) {
      const { status: nextStatus, updateAvailable } = computeCarStatus(inst, state.currentBuilder);
      row.installed = true;
      row.enabled = Boolean(inst.enabled);
      row.model_id = inst.id ?? null;
      row.installed_version = inst.version ?? null;
      row.installed_builder = inst.builder ?? null;
      row.status = nextStatus;
      row.update_available = updateAvailable;
      if (inst.display) row.display = inst.display;
      nextRoster.push(row);
    } else {
      const cachedThumb = state.carThumbs.get(row.key);
      if (row.installed || cachedThumb) {
        if (cachedThumb?.url) URL.revokeObjectURL(cachedThumb.url);
        state.carThumbs.delete(row.key);
        thumbQueue.cancel(row.key);
        thumbCache.delete(thumbFolderScope(), row.key).catch(() => {});
      }
      if (!row.on_disc) {
        state.selectedKeys.delete(row.key);
        if (state.lastSelectedKey === row.key) state.lastSelectedKey = null;
        continue;
      }
      row.installed = false;
      row.enabled = false;
      row.model_id = null;
      row.installed_version = null;
      row.installed_builder = null;
      row.status = "not_installed";
      row.update_available = false;
      nextRoster.push(row);
    }
  }
  state.roster = nextRoster;
  populateMakeFilter();
  populateSourceFilter();
  applyFilters();
}

async function applyManagerAndSync({
  actions,
  packages = [],
  unpackedCars = [],
  stagedKeys = [],
  stageId = "default",
  expectedCarSpSha256 = null,
}) {
  const worker = await getDiscoveryWorker();
  const gameFiles = await state.gameSource.collectWorkerFiles({ includeCarImages: "auto" });
  const allowMissingPlugin = !state.checklist?.dsfcarsAsiReady;

  // Mount build-scoped staged car.sp files lazily via WORKERFS so worker_py independently verifies
  // car.sp SHA-256, UIDs, and Wwise sound IDs BEFORE overwriting live installed car files.
  if (state.gameSource.writable && stagedKeys.length > 0 && typeof state.gameSource.getFile === "function") {
    const stagedFiles = await Promise.all(
      stagedKeys.map(async (key) => {
        const rel = `dsfcars/.staging/${stageId}/${key}/car.sp`;
        const file = await state.gameSource.getFile(rel);
        return file ? { path: rel, file } : null;
      }),
    );
    for (const item of stagedFiles) {
      if (item) gameFiles.push(item);
    }
  }

  const transfer = collectTransferBuffers({ packages, unpackedCars });

  worker.invalidateMount();
  let res;
  try {
    res = await worker.call(
      "applyManager",
      {
        gameFiles,
        actions,
        packages,
        unpackedCars,
        allowMissingPlugin,
      },
      transfer,
    );
  } catch (err) {
    if (state.gameSource.writable && stagedKeys.length > 0 && typeof state.gameSource.discardStagedCarFiles === "function") {
      await state.gameSource.discardStagedCarFiles(stagedKeys, stageId).catch(() => {});
    }
    throw err;
  }

  for (const line of res.logs || []) appendLog(`[manager] ${line}`);
  for (const warn of res.warnings || []) appendLog(`[manager warning] ${warn}`);

  if (!res.ok) {
    if (state.gameSource.writable && stagedKeys.length > 0 && typeof state.gameSource.discardStagedCarFiles === "function") {
      await state.gameSource.discardStagedCarFiles(stagedKeys, stageId).catch(() => {});
    }
    throw new Error(res.error || "car_manager failed");
  }

  if (state.gameSource.writable) {
    if (stagedKeys.length > 0) {
      if (typeof state.gameSource.commitStagedCarFiles === "function") {
        await state.gameSource.commitStagedCarFiles(stagedKeys, { stageId, expectedCarSpSha256 });
      } else {
        for (const key of stagedKeys) {
          const entries = await state.gameSource.listDir(`dsfcars/.staging/${stageId}/${key}`);
          if (!entries.length) throw new Error(`Missing staged files for ${key}`);
          for (const e of entries) {
            if (e.kind !== "file") continue;
            const f = await state.gameSource.getFile(`dsfcars/.staging/${stageId}/${key}/${e.name}`);
            if (f) await state.gameSource.writeFile(`dsfcars/cars/${key}/${e.name}`, new Uint8Array(await f.arrayBuffer()));
          }
          await state.gameSource.removePath(`dsfcars/.staging/${stageId}/${key}`).catch(() => {});
        }
      }
    }
    await syncManagerFilesToGameSource(state.gameSource, {
      deletes: res.deletes || [],
      files: res.files || [],
      concurrency: 6,
    });
    return { mode: "direct", written: res.files?.length || 0, warnings: res.warnings || [], status: res.status || null };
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
  return { mode: "zip", written: zipEntries.length, warnings: res.warnings || [], status: res.status || null };
}

async function handleBatchAction(action, keys) {
  if (state.building || state.discovering || !state.gameSource || !keys.length) return;
  const label = keys.length === 1 ? keys[0] : `${keys.length} cars`;
  if (
    action === "remove" &&
    !window.confirm(`Remove ${label} from your game folder? (Model IDs stay reserved for save compatibility.)`)
  ) {
    return;
  }
  dom.discoverProgress.classList.remove("hidden");
  dom.discoverProgressText.textContent = `Applying ${action} to ${label}...`;
  try {
    const out = await applyManagerAndSync({ actions: keys.map(key => ({ type: action, key })) });
    for (const key of keys) {
      state.selectedKeys.delete(key);
      if (state.lastSelectedKey === key) state.lastSelectedKey = null;
    }
    if (out.mode === "zip") {
      triggerDownload(state.overlayBlob, "dsfcars-overlay.zip");
      showBanner(
        dom.globalBanner,
        `Prepared updated dsfcars-overlay.zip (${action}: ${label}). Extract it into your Driver: San Francisco folder.`,
        "ok",
      );
      applyFilters();
    } else {
      showBanner(dom.globalBanner, `Applied ${action} to ${label}.`, "ok");
      if (out.status) {
        applyManagerStatusToRoster(out.status);
      } else {
        await runDiscover();
      }
    }
  } catch (err) {
    showBanner(dom.globalBanner, `Manager action failed: ${err.message}`, "err");
  } finally {
    dom.discoverProgress.classList.add("hidden");
  }
}

async function handleRowAction(action, key) {
  if (action === "preview") {
    const car = state.roster.find(item => item.key === key);
    if (car?.installed) await previewCar(carTitle(car), key);
    return;
  }
  return handleBatchAction(action, [key]);
}

// --- Step 4: Worker Pool Build Orchestration ------------------------------------------------

function showStudio(visible) {
  dom.sectionBuild.classList.toggle("hidden", !visible);
  dom.sectionRoster.hidden = visible;
  $("workspace-alerts").hidden = visible;
  if (visible) {
    $("build-title").focus({ preventScroll: true });
    dom.sectionBuild.scrollIntoView();
  }
}

function resetBuild() {
  state.buildGeneration++;
  for (const url of state.thumbUrls) URL.revokeObjectURL(url);
  state.thumbUrls = [];
  state.overlayBlob = null;
  dom.buildFeed.replaceChildren();
  dom.btnDownloadOverlay.classList.add("hidden");
  $("log-panel").open = false;
  $("workers").open = false;
}

function renderWorkerSlots(slotStates) {
  const active = slotStates.filter(s => s.busy).length;
  $("worker-summary").textContent = slotStates.length === 1
    ? (active ? "1 worker active" : "1 worker idle")
    : `${active} of ${slotStates.length} workers active`;
  dom.workerSlots.innerHTML = slotStates.map((s, i) =>
    `<div class="dot ${s.busy ? "ready" : ""}">
       Worker ${i + 1} · ${escapeHtml(s.car ? s.car + " · " : "")}${escapeHtml(s.text)}
     </div>`
  ).join("");
}

function appendBuildCard(res, title) {
  const card = document.createElement("article");
  card.className = `car-card ${res.ok ? "ok" : "fail"}`;

  let thumbHtml = '<div class="car-thumb muted">No preview</div>';
  const hasDdsPreview = Boolean(res.picture_dds_buffer);
  if (res.picture_png_bytes) {
    const blob = new Blob([res.picture_png_bytes], { type: "image/png" });
    const url = URL.createObjectURL(blob);
    state.thumbUrls.push(url);
    thumbHtml = `<div class="car-thumb"><img src="${url}" alt="${escapeHtml(title)}" loading="lazy" /></div>`;
    if (res.ok && res.key) {
      const prev = state.carThumbs.get(res.key);
      if (prev?.url) URL.revokeObjectURL(prev.url);
      state.carThumbs.set(res.key, { stamp: res.picture_stamp || `built:${Date.now()}`, url: URL.createObjectURL(blob) });
      thumbQueue.cancel(res.key);
      if (res.picture_stamp) {
        thumbCache.put(thumbFolderScope(), res.key, res.picture_stamp, blob).catch(() => {});
      } else {
        thumbCache.delete(thumbFolderScope(), res.key).catch(() => {});
      }
    }
  } else if (hasDdsPreview) {
    thumbHtml = '<div class="car-thumb muted">Rendering preview…</div>';
  } else if (res.ok && res.key) {
    const prev = state.carThumbs.get(res.key);
    if (prev?.url) URL.revokeObjectURL(prev.url);
    state.carThumbs.delete(res.key);
    thumbQueue.cancel(res.key);
    thumbCache.delete(thumbFolderScope(), res.key).catch(() => {});
  }

  const byteSize = res.dsfcar_blob
    ? res.dsfcar_blob.size
    : (res.dsfcar_bytes ? res.dsfcar_bytes.byteLength : (res.dsfcar_size || 0));
  const sizeText = byteSize ? formatBytes(byteSize) : "";
  if (res.report?.host) card.title = `Host #${res.report.host}`;
  const metaLine = res.ok
    ? [`${res.seconds}s`, sizeText].filter(Boolean).join(" · ")
    : res.error || "Conversion failed";
  const canDownload = Boolean(res.ok && (res.dsfcar_blob || res.dsfcar_bytes || res.canLazyDownload));
  const deferDownload = Boolean(res.ok && res.canLazyDownload && res.deferLazyDownload);

  card.innerHTML = `
    ${thumbHtml}
    <div class="car-card-body">
      <div class="car-card-title">${escapeHtml(title)}</div>
      <div class="car-card-meta">${escapeHtml(metaLine)}</div>
      <div class="car-card-foot">
        <span class="badge ${res.ok ? "badge-ok" : "badge-err"}">${res.ok ? "Built" : "Failed"}</span>
        ${canDownload ? previewButton(title, deferDownload) : ""}
        ${
          canDownload
            ? `<button type="button" class="link" data-dl-pkg="${escapeHtml(res.key)}"${
                deferDownload ? ' data-deferred-dl="1" hidden disabled' : ""
              }>.dsfcar</button>`
            : ""
        }
      </div>
    </div>
  `;

  if (hasDdsPreview) {
    const ddsBuffer = res.picture_dds_buffer;
    const gs = state.gameSource;
    const scope = thumbFolderScope(gs);
    const buildGen = state.buildGeneration;
    const thumbBox = card.querySelector(".car-thumb");
    const altText = title || "";
    const seedKey = res.ok && res.key && res.picture_stamp ? res.key : null;
    if (res.ok && res.key && !res.picture_stamp && gs?.writable) {
      const prev = state.carThumbs.get(res.key);
      if (prev?.url) URL.revokeObjectURL(prev.url);
      state.carThumbs.delete(res.key);
      thumbQueue.cancel(res.key);
      thumbCache.delete(scope, res.key).catch(() => {});
    }
    seedThumbFromDds({
      ddsBuffer,
      key: seedKey,
      stamp: res.picture_stamp || null,
      scope,
      decodeDdsToBlob: ddsBufferToBlob,
      thumbCache,
      carThumbs: state.carThumbs,
      thumbQueue,
      isStale: () => state.gameSource !== gs,
    })
      .then(({ blob, garageUrl }) => {
        if (buildGen === state.buildGeneration && thumbBox) {
          const cardUrl = URL.createObjectURL(blob);
          state.thumbUrls.push(cardUrl);
          const img = document.createElement("img");
          img.src = cardUrl;
          img.alt = altText;
          img.loading = "lazy";
          thumbBox.classList.remove("muted");
          thumbBox.replaceChildren(img);
        }
        if (garageUrl && seedKey && state.gameSource === gs) {
          applyThumbToDom(seedKey, garageUrl);
        }
      })
      .catch(() => {
        if (buildGen === state.buildGeneration && thumbBox) {
          thumbBox.textContent = "No preview";
        }
        if (res.ok && res.key && state.gameSource === gs) {
          thumbCache.delete(scope, res.key).catch(() => {});
        }
      });
  }

  if (canDownload) {
    const dlBtn = card.querySelector("[data-dl-pkg]");
    const preview = card.querySelector(".preview-model");
    const key = res.key;
    if (res.dsfcar_blob || res.dsfcar_bytes) {
      const blob = res.dsfcar_blob || createPackageDownloadBlob(res.dsfcar_bytes);
      preview.addEventListener("click", () => runOperation(() => previewCar(title, key, blob, true)));
      dlBtn?.addEventListener("click", () => {
        triggerDownload(blob, `${res.key}.dsfcar`);
      });
    } else if (res.canLazyDownload) {
      preview.addEventListener("click", () => runOperation(() => previewCar(title, key)));
      const gs = state.gameSource;
      const carKey = res.key;
      dlBtn?.addEventListener("click", async () => {
        if (!gs || dlBtn.disabled) return;
        const origText = dlBtn.textContent;
        dlBtn.disabled = true;
        dlBtn.textContent = "Packing…";
        try {
          const blob = await buildCarDsfcarBlob(gs, carKey);
          triggerDownload(blob, `${carKey}.dsfcar`);
        } catch (err) {
          showBanner(dom.globalBanner, `Could not pack ${carKey}.dsfcar: ${err.message}`, "err");
          appendLog(`[download] Failed to pack ${carKey}.dsfcar: ${err.message}`);
        } finally {
          dlBtn.disabled = false;
          dlBtn.textContent = origText;
        }
      });
    }
  }

  dom.buildFeed.prepend(card);
}

const BACKDROP_CHUNK_SIZE = 6;

async function runParallelPrewarm({
  workers,
  workerInitPromises,
  gameFiles,
  forzaFiles,
  buildSig,
  slotStates,
}) {
  const discovery = workers[0];
  const startedAt = Date.now();
  if (workers.length <= 1) {
    slotStates[0] = { busy: true, text: "prewarming shared caches..." };
    renderWorkerSlots(slotStates);
    const prewarmRes = await discovery.call("prewarm", {
      gameFiles,
      forzaFiles,
      includeBackdrop: true,
    });
    state.opfsAvailable = prewarmRes.opfsAvailable !== false;
    state.lastPrewarmSig = buildSig;
    state.opfsVersion++;
    discovery.lastPrepareSig = buildSig;
    discovery.lastPrepareOpfsVersion = state.opfsVersion;
    discovery.lastMountedForza = prewarmRes.mountedForza || [];
    discovery.lastMountedForzaByKind = prewarmRes.mountedByKind || null;
    appendLog(`[prewarm] Built caches (${(prewarmRes.caches || []).join(", ")}) in ${prewarmRes.seconds}s`);
    return;
  }

  // Phase 0: Plan & extract base game_data on Worker 0 while extra workers boot in parallel.
  slotStates[0] = { busy: true, text: "checking shared caches..." };
  renderWorkerSlots(slotStates);
  const plan = await discovery.call("prewarmPlan", {
    gameFiles,
    forzaFiles,
    includeBackdrop: true,
  });
  state.opfsVersion++;
  discovery.lastPrepareSig = buildSig;
  discovery.lastPrepareOpfsVersion = state.opfsVersion;
  discovery.lastMountedForza = plan.mountedForza || [];
  discovery.lastMountedForzaByKind = plan.mountedByKind || null;

  if (state.cancelRequested) return;

  if (!plan.opfsAvailable) {
    // Without OPFS, workers cannot share written caches via storage; fall back cleanly to Worker 0
    // for both prewarm and subsequent car conversion (including warm builds).
    state.opfsAvailable = false;
    slotStates[0] = { busy: true, text: "prewarming shared caches..." };
    renderWorkerSlots(slotStates);
    const prewarmRes = await discovery.call("prewarm", {
      gameFiles,
      forzaFiles,
      includeBackdrop: true,
    });
    state.opfsAvailable = false;
    state.lastPrewarmSig = buildSig;
    state.opfsVersion++;
    discovery.lastPrepareSig = buildSig;
    discovery.lastPrepareOpfsVersion = state.opfsVersion;
    discovery.lastMountedForza = prewarmRes.mountedForza || [];
    discovery.lastMountedForzaByKind = prewarmRes.mountedByKind || null;
    appendLog(`[prewarm] Built caches (${(prewarmRes.caches || []).join(", ")}) in ${prewarmRes.seconds}s`);
    return;
  }
  state.opfsAvailable = true;

  // Ensure all extra workers are booted, OPFS-synced, and mounted so every worker helps prewarm.
  dom.buildSummaryText.textContent = `Preparing ${workers.length} workers for parallel cache setup...`;
  let prepFirstErr = null;
  await Promise.allSettled(
    workers.map(async (w, idx) => {
      if (idx === 0) return;
      try {
        const initRes = await workerInitPromises[idx];
        if (!initRes.ok) throw initRes.err;
        if (prepFirstErr || state.cancelRequested) return;
        if (
          w.lastPrepareSig === buildSig &&
          w.lastPrepareOpfsVersion === state.opfsVersion &&
          Array.isArray(w.lastMountedForza)
        ) {
          slotStates[idx] = { busy: false, text: "ready" };
          renderWorkerSlots(slotStates);
          return;
        }
        slotStates[idx] = { busy: true, text: "mounting sources..." };
        renderWorkerSlots(slotStates);
        const prep = await w.call("prepareBuild", { gameFiles, forzaFiles });
        w.lastPrepareSig = buildSig;
        w.lastPrepareOpfsVersion = state.opfsVersion;
        w.lastMountedForza = prep.mountedForza || [];
        w.lastMountedForzaByKind = prep.mountedByKind || null;
        slotStates[idx] = { busy: false, text: "ready" };
        renderWorkerSlots(slotStates);
      } catch (err) {
        if (!prepFirstErr) prepFirstErr = err;
        if (w.crashed) buildWorkerPool.evict(w);
        slotStates[idx] = { busy: false, text: "failed" };
        renderWorkerSlots(slotStates);
      }
    }),
  );
  if (prepFirstErr) throw prepFirstErr;

  if (state.cancelRequested) return;

  // Phase 1: Fan out independent cache tasks across all workers without racing on .mtimes.json.
  const builtCaches = [];
  const taskQueue = [...(plan.tasks || [])];
  if (taskQueue.length > 0) {
    dom.buildSummaryText.textContent = `Prewarming ${taskQueue.length} shared caches across ${workers.length} workers...`;
    const mergedMeta = {};
    let taskFirstErr = null;
    const runPrewarmSlot = async (w, slotIdx) => {
      try {
        while (!taskFirstErr && !state.cancelRequested && taskQueue.length > 0 && !w.crashed && !w.terminated) {
          const task = taskQueue.shift();
          slotStates[slotIdx] = { busy: true, text: `cache: ${task}` };
          renderWorkerSlots(slotStates);
          const res = await w.call("prewarmTask", { task });
          if (res.built) builtCaches.push(task);
          if (res.opfsMeta && typeof res.opfsMeta === "object") {
            Object.assign(mergedMeta, res.opfsMeta);
          }
        }
      } catch (err) {
        if (!taskFirstErr) taskFirstErr = err;
        if (slotIdx > 0 && w.crashed) buildWorkerPool.evict(w);
      } finally {
        slotStates[slotIdx] = { busy: false, text: w.crashed ? "crashed" : "ready" };
        renderWorkerSlots(slotStates);
      }
    };
    await Promise.allSettled(workers.map((w, idx) => runPrewarmSlot(w, idx)));
    if (Object.keys(mergedMeta).length > 0) {
      if (taskFirstErr) {
        try {
          await discovery.call("mergeOpfsMeta", { meta: mergedMeta });
          state.opfsVersion++;
          discovery.lastPrepareOpfsVersion = state.opfsVersion;
        } catch {
          // Best-effort commit of completed tasks before rethrowing taskFirstErr.
        }
      } else {
        await discovery.call("mergeOpfsMeta", { meta: mergedMeta });
        state.opfsVersion++;
        discovery.lastPrepareOpfsVersion = state.opfsVersion;
      }
    }
    if (taskFirstErr) throw taskFirstErr;
  }

  if (state.cancelRequested) return;

  // Phase 2: Parallelize cold backdrop-v3 silhouette fitting across all workers via dynamic chunks.
  if (plan.backdrop_needed) {
    dom.buildSummaryText.textContent = "Preparing vanilla backdrop pictures...";
    slotStates[0] = { busy: true, text: "preparing backdrop-v3..." };
    renderWorkerSlots(slotStates);
    const bdPrep = await discovery.call("backdropPrepare", {});
    if (!bdPrep.cached && bdPrep.count > 0) {
      const count = bdPrep.count;
      const width = bdPrep.width;
      const height = bdPrep.height;
      const maskStride = Math.ceil((width * height) / 8);

      // Dynamic work-stealing tail chunks (4 -> 2 -> 1) eliminate tail stragglers across workers.
      let nextIdx = 0;
      const takeNextChunk = () => {
        if (nextIdx >= count) return null;
        const rem = count - nextIdx;
        const size = rem > workers.length * 4 ? 4 : rem > workers.length * 2 ? 2 : 1;
        const start = nextIdx;
        const end = Math.min(count, start + size);
        nextIdx = end;
        const indices = [];
        const sidsList = [];
        for (let i = start; i < end; i++) {
          indices.push(i);
          sidsList.push(bdPrep.sids_list[i]);
        }
        const obsCarSlice = bdPrep.obs_car_bits.slice(start * maskStride, end * maskStride);
        const obsValidSlice = bdPrep.obs_valid_bits.slice(start * maskStride, end * maskStride);
        return { indices, sidsList, obsCarSlice, obsValidSlice };
      };

      const allIndices = [];
      const allRecalls = [];
      const allPackedChunks = [];
      let completedCars = 0;
      let backdropFirstErr = null;

      const updateBackdropProgress = () => {
        dom.buildSummaryText.textContent = `Building backdrop cache (${completedCars} / ${count} vanilla cars across ${workers.length} workers)...`;
      };
      updateBackdropProgress();

      const runBackdropSlot = async (w, slotIdx) => {
        try {
          while (!backdropFirstErr && !state.cancelRequested && !w.crashed && !w.terminated) {
            const ch = takeNextChunk();
            if (!ch) break;
            slotStates[slotIdx] = {
              busy: true,
              text: `backdrop ${ch.indices[0] + 1}-${ch.indices[ch.indices.length - 1] + 1}/${count}`,
            };
            renderWorkerSlots(slotStates);
            const transfer = [ch.obsCarSlice.buffer, ch.obsValidSlice.buffer];
            const res = await w.call(
              "backdropChunk",
              {
                indices: ch.indices,
                sids_list: ch.sidsList,
                obs_car_bits: ch.obsCarSlice,
                obs_valid_bits: ch.obsValidSlice,
                width,
                height,
                ref_id: bdPrep.ref_id,
              },
              transfer,
            );
            for (let k = 0; k < res.indices.length; k++) {
              allIndices.push(res.indices[k]);
              allRecalls.push(res.recalls[k]);
            }
            allPackedChunks.push(res.packed_masks);
            completedCars += res.indices.length;
            updateBackdropProgress();
          }
        } catch (err) {
          if (!backdropFirstErr) backdropFirstErr = err;
          if (slotIdx > 0 && w.crashed) buildWorkerPool.evict(w);
        } finally {
          slotStates[slotIdx] = { busy: false, text: w.crashed ? "crashed" : "ready" };
          renderWorkerSlots(slotStates);
        }
      };

      await Promise.allSettled(workers.map((w, idx) => runBackdropSlot(w, idx)));
      if (backdropFirstErr) {
        await discovery.call("backdropAbort", {}).catch(() => {});
        throw backdropFirstErr;
      }

      if (state.cancelRequested) {
        await discovery.call("backdropAbort", {}).catch(() => {});
        return;
      }

      const mergedPacked = new Uint8Array(count * maskStride);
      let outOff = 0;
      for (const chunkArr of allPackedChunks) {
        mergedPacked.set(chunkArr, outOff);
        outOff += chunkArr.byteLength;
      }
      dom.buildSummaryText.textContent = "Finalizing backdrop-v3 median...";
      slotStates[0] = { busy: true, text: "finalizing backdrop-v3..." };
      renderWorkerSlots(slotStates);
      await discovery.call(
        "backdropFinalize",
        { indices: allIndices, recalls: allRecalls, packed_masks: mergedPacked },
        [mergedPacked.buffer],
      );
      builtCaches.push("gui/backdrop-v3");
    } else if (bdPrep.cached) {
      builtCaches.push("gui/backdrop-v3 (cached)");
    }
  } else if (plan.backdrop_cached) {
    builtCaches.push("gui/backdrop-v3 (cached)");
  }

  state.lastPrewarmSig = buildSig;
  state.opfsVersion++;
  discovery.lastPrepareSig = buildSig;
  discovery.lastPrepareOpfsVersion = state.opfsVersion;
  const elapsedSec = ((Date.now() - startedAt) / 1000).toFixed(1);
  appendLog(`[prewarm] Built caches in parallel (${builtCaches.join(", ")}) in ${elapsedSec}s`);
}

async function startBuild() {
  if (state.building || !state.gameSource || !state.selectedKeys.size) return;

  const selectedCars = state.roster.filter((c) => state.selectedKeys.has(c.key) && c.on_disc && c.source);
  if (!selectedCars.length) return;

  // Refuse direct writable installation before touching any file when an outdated/legacy
  // plugins/dsfcars.asi is present (prevents overwriting an enabled car before finalize fails).
  if (state.gameSource.writable) {
    const preCheck = checkBuildCapabilities(state.checklist, state.carCompression);
    if (!preCheck.ok) {
      showBanner(dom.globalBanner, preCheck.reason, "error");
      appendLog(`[install] Blocked: ${preCheck.reason}`);
      return;
    }
  }

  resetBuild();
  state.building = true;
  state.cancelRequested = false;
  updateBuildButton();
  dom.workerSlots.replaceChildren();
  $("btn-garage").hidden = true;
  $("cancel-note").hidden = false;
  $("build-title").textContent = "Build studio";
  dom.btnCancelBuild.classList.remove("hidden");
  showStudio(true);

  dom.btnCancelBuild.disabled = false;
  dom.btnBuild.disabled = true;
  dom.btnRescan.disabled = true;
  dom.buildProgress.max = selectedCars.length;
  dom.buildProgress.value = 0;
  $("build-count").textContent = `0 / ${selectedCars.length}`;
  dom.buildSummaryText.textContent = "Prewarming shared caches...";
  dom.buildEtaText.textContent = "";
  showBanner(dom.globalBanner, "");

  await acquireWakeLock();

  const startedAt = Date.now();
  const poolSize = Math.min(Math.max(1, Number(dom.workerCount.value) || 2), selectedCars.length);
  const slotStates = Array.from({ length: poolSize }, () => ({ busy: false, text: "starting..." }));
  renderWorkerSlots(slotStates);

  const completedUnpacked = []; // for direct incremental install (lightweight metadata/images only)
  const completedPackages = []; // for read-only zip install
  const buildStageId =
    typeof crypto?.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  let stagedCommitted = false;
  let finalMgrStatus = null;
  let okCount = 0;
  let failCount = 0;
  const total = selectedCars.length;
  let doneCount = 0;
  let conversionStart = null;
  const updateClock = () => {
    const elapsed = (Date.now() - startedAt) / 1000;
    let eta = "";
    if (conversionStart && doneCount && doneCount < total && !state.cancelRequested) {
      const remaining = (Date.now() - conversionStart) / 1000 / doneCount * (total - doneCount);
      eta = ` · ETA ~${formatDuration(remaining)}`;
    }
    dom.buildEtaText.textContent = `Elapsed ${formatDuration(elapsed)}${eta}`;
  };
  const timer = setInterval(updateClock, 1000);
  let buildActive = true;
  const onProgress = (slot, stage, detail) => {
    if (!buildActive || !slotStates[slot]) return;
    slotStates[slot] = { ...slotStates[slot], busy: true, text: stage === "convert" ? "Converting" : detail || stage };
    renderWorkerSlots(slotStates);
  };
  let discovery = null;
  let originalProgress = null;
  let poolAcquired = false;
  let pendingInitPromises = [];
  let anyDamageHostSynced = false;
  let damageHostGen = 0;

  // Pause background thumbnail decoding while Pyodide workers use CPU cores.
  thumbQueue.pause();
  pauseThumbWorkers();

  try {
    discovery = await getDiscoveryWorker();
    originalProgress = discovery.onProgress;
    discovery.onProgress = onProgress;

    // Auto-install text runtime files (`dsfcars.ini`, `bootstrap.lua`, `register.lua`) in writable mode.
    if (state.gameSource.writable && !state.checklist?.textRuntimeReady) {
      dom.buildSummaryText.textContent = "Installing Lua scripts & dsfcars.ini...";
      try {
        const written = await installTextRuntimeFiles(state.gameSource, state.manifest);
        appendLog(`[runtime] Installed ${written.join(", ")}`);
        await runRuntimeChecklist({ force: true });
      } catch (err) {
        appendLog(`[runtime] Warning: could not auto-install Lua/INI: ${err.message}`);
      }
    }

    const gameFiles = await state.gameSource.collectWorkerFiles({ includeCars: false });
    const forzaFiles = allForzaFiles();
    const buildSig = buildMountSignature(gameFiles, forzaFiles);

    // Step A & B (overlapped): Reuse warm extra workers from `buildWorkerPool` and boot any
    // newly spawned workers in parallel with `prewarm()` on the discovery worker.
    const { workers: extraWorkers, reusedCount, spawnedCount } = buildWorkerPool.acquire(poolSize - 1);
    poolAcquired = true;
    const workers = [discovery, ...extraWorkers];
    const workerInitPromises = [Promise.resolve({ ok: true })];
    pendingInitPromises = workerInitPromises;
    for (let i = 1; i < workers.length; i++) {
      const w = workers[i];
      const idx = i;
      w.slotIndex = idx;
      w.onProgress = onProgress;
      if (w.initialized) {
        slotStates[idx] = { busy: false, text: "ready (warm)" };
        workerInitPromises.push(Promise.resolve({ ok: true }));
      } else {
        slotStates[idx] = { busy: true, text: "loading Pyodide..." };
        workerInitPromises.push(
          w.ensureInit(state.manifest).then(
            () => {
              if (buildActive) {
                slotStates[idx] = { busy: false, text: "ready (waiting for caches)" };
                renderWorkerSlots(slotStates);
              }
              return { ok: true };
            },
            (err) => {
              buildWorkerPool.evict(w);
              return { ok: false, err };
            },
          ),
        );
      }
    }
    if (reusedCount > 0) {
      appendLog(
        `[pool] Reusing ${reusedCount} warm build worker${reusedCount === 1 ? "" : "s"}${
          spawnedCount ? `, starting ${spawnedCount} new` : ""
        }`,
      );
    }

    if (state.lastPrewarmSig === buildSig) {
      slotStates[0] = { busy: false, text: "ready (warm caches)" };
      renderWorkerSlots(slotStates);
      appendLog("[prewarm] Skipping prewarm (shared caches already warm for current sources)");
    } else {
      await runParallelPrewarm({
        workers,
        workerInitPromises,
        gameFiles,
        forzaFiles,
        buildSig,
        slotStates,
      });
    }
    if (state.cancelRequested) {
      dom.buildSummaryText.textContent = "Build cancelled before conversion started.";
      return;
    }

    // Wait for any still-booting extra workers, then sync OPFS caches and mount sources
    // (skipped completely on warm workers whose mount signature & OPFS version match).
    // When OPFS is unavailable, only Worker 0 holds the prepared caches/vehiclestats.lua.
    const activeWorkers = state.opfsAvailable ? workers : [discovery];
    const activeCount = activeWorkers.length;
    dom.buildSummaryText.textContent = `Preparing ${activeCount} Pyodide worker${activeCount > 1 ? "s" : ""}...`;
    let mountFirstErr = null;
    const mountedForzaPerSlot = new Array(activeCount);
    const mountedByKindPerSlot = new Array(activeCount);
    await Promise.allSettled(
      activeWorkers.map(async (w, idx) => {
        try {
          const initRes = await workerInitPromises[idx];
          if (!initRes.ok) throw initRes.err;
          if (mountFirstErr || state.cancelRequested) return;
          if (
            w.lastPrepareSig === buildSig &&
            w.lastPrepareOpfsVersion === state.opfsVersion &&
            Array.isArray(w.lastMountedForza)
          ) {
            slotStates[idx] = { busy: false, text: "idle (warm)" };
            renderWorkerSlots(slotStates);
            mountedForzaPerSlot[idx] = w.lastMountedForza;
            mountedByKindPerSlot[idx] = w.lastMountedForzaByKind;
            return;
          }
          slotStates[idx] = { busy: true, text: "mounting sources..." };
          renderWorkerSlots(slotStates);
          const prep = await w.call("prepareBuild", { gameFiles, forzaFiles });
          w.lastPrepareSig = buildSig;
          w.lastPrepareOpfsVersion = state.opfsVersion;
          w.lastMountedForza = prep.mountedForza || [];
          w.lastMountedForzaByKind = prep.mountedByKind || null;
          slotStates[idx] = { busy: false, text: "idle" };
          renderWorkerSlots(slotStates);
          mountedForzaPerSlot[idx] = w.lastMountedForza;
          mountedByKindPerSlot[idx] = w.lastMountedForzaByKind;
        } catch (err) {
          if (!mountFirstErr) mountFirstErr = err;
          if (idx > 0 && w.crashed) buildWorkerPool.evict(w);
          slotStates[idx] = { busy: false, text: "failed" };
          renderWorkerSlots(slotStates);
        }
      }),
    );
    if (mountFirstErr) throw mountFirstErr;

    const mountedForza = mountedForzaPerSlot[0] || [];
    const byKind = mountedByKindPerSlot[0] || null;
    const mountedIsos = byKind ? byKind.xiso || [] : mountedForza.filter((_, idx) => forzaFiles[idx]?.kind === "xiso");
    const mountedDlc = byKind ? byKind.stfs || [] : mountedForza.filter((_, idx) => forzaFiles[idx]?.kind === "stfs");
    const mountedFh4Cars = byKind?.fh4_cars?.[0] || null;
    const mountedFh4Db = byKind?.fh4_db?.[0] || null;
    const mountedFh4Reader = byKind?.fh4_reader?.[0] || null;

    // Step C: Fan out queue across workers with overlapped parallel disk writes in writable mode.
    const writable = Boolean(state.gameSource.writable);
    const writePipeline = writable
      ? new AsyncWritePipeline({ concurrency: 4, maxPending: Math.max(4, poolSize * 2) })
      : null;
    // Group mixed-game queues stably by game so per-worker string/gamedb/trim caches stay hot.
    const queue = [...selectedCars].sort((a, b) => String(a.game || "").localeCompare(String(b.game || "")));
    conversionStart = Date.now();
    const updateProgress = () => {
      dom.buildProgress.value = doneCount;
      $("build-count").textContent = `${doneCount} / ${total}`;
      dom.buildSummaryText.textContent =
        `${okCount} built · ${failCount} failed${state.cancelRequested ? " · Cancelling…" : ""}`;
      updateClock();
    };
    updateProgress();

    const runSlot = async (worker, slotIdx) => {
      while (!state.cancelRequested && queue.length > 0 && !worker.crashed && !worker.terminated) {
        const car = queue.shift();
        const title = carTitle(car);
        slotStates[slotIdx] = { busy: true, car: title, text: "Converting" };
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
          fh4_cars: car.source?.cars || mountedFh4Cars,
          fh4_db: car.source?.db || mountedFh4Db,
          fh4_reader: mountedFh4Reader,
          builder: state.currentBuilder,
          render_picture: true,
          render_preview_png: false,
          unpack_only: writable,
          check_plugin: writable,
          car_compression: state.carCompression,
        };

        let res;
        try {
          res = await worker.call("buildCar", { job, damageHostGen });
          if (res?.damage_host_synced > 0) {
            anyDamageHostSynced = true;
            damageHostGen++;
          }
        } catch (err) {
          if (slotIdx > 0 && worker.crashed) buildWorkerPool.evict(worker);
          res = {
            ok: false,
            key: car.key,
            media: car.media,
            display: car.display,
            error: err.message,
            seconds: 0,
          };
        }

        if (writable) {
          if (res.ok && res.members) {
            const members = new Map(Object.entries(res.members));
            res.members = null;
            const compat = canWriteUnpackedPackage(state.checklist, members);
            if (!compat.ok) {
              appendLog(`[install] Blocked ${res.key}: ${compat.reason}`);
              failCount++;
              doneCount++;
              appendBuildCard({ ...res, ok: false, error: `Install failed: ${compat.reason}` }, title);
              updateProgress();
            } else {
              appendLog(`[build] OK ${res.key} in ${res.seconds}s (${formatBytes(res.dsfcar_size || 0)})`);
              const picBytes = members.get("picture.dds");
              const pictureDdsBuffer = picBytes ? picBytes.slice().buffer : null;
              const lightFiles = [];
              for (const [memberName, memberBytes] of members.entries()) {
                if (LIGHTWEIGHT_CAR_FILES.has(memberName.toLowerCase())) {
                  lightFiles.push({ name: memberName, bytes: memberBytes });
                }
              }
              const cardRes = {
                ok: true,
                key: res.key,
                media: res.media,
                display: res.display,
                seconds: res.seconds,
                dsfcar_size: res.dsfcar_size,
                report: res.report,
                canLazyDownload: true,
                deferLazyDownload: true,
                picture_dds_buffer: pictureDdsBuffer,
                picture_png_bytes: res.picture_png_bytes || null,
                picture_stamp: null,
              };
              let writeMembers = members;
              await writePipeline.enqueue(async () => {
                try {
                  // Stage under dsfcars/.staging/<buildStageId>/<key>/ so existing live car files
                  // are never overwritten before applyManager validates manifest, car.sp, and clashes.
                  if (typeof state.gameSource.writeStagedCarFiles === "function") {
                    await state.gameSource.writeStagedCarFiles(cardRes.key, writeMembers, buildStageId);
                  } else {
                    for (const [memberName, memberBytes] of writeMembers.entries()) {
                      await state.gameSource.writeFile(
                        `dsfcars/.staging/${buildStageId}/${cardRes.key}/${memberName}`,
                        memberBytes,
                      );
                    }
                  }
                  writeMembers = null; // Drop car.sp (~6 MiB) from JS RAM immediately after disk write.
                  completedUnpacked.push({
                    key: cardRes.key,
                    files: lightFiles,
                    uids_b64: res.car_uids_b64 ?? null,
                    sound_ids_b64: res.car_sound_ids_b64 ?? null,
                    car_sp_sha256: res.manifest?.car?.sha256 ?? null,
                  });
                  okCount++;
                  doneCount++;
                  appendBuildCard(cardRes, title);
                  updateProgress();
                } catch (writeErr) {
                  writeMembers = null;
                  if (typeof state.gameSource.discardStagedCarFiles === "function") {
                    await state.gameSource.discardStagedCarFiles([cardRes.key], buildStageId).catch(() => {});
                  } else if (typeof state.gameSource.removePath === "function") {
                    await state.gameSource.removePath(`dsfcars/.staging/${buildStageId}/${cardRes.key}`).catch(() => {});
                  }
                  appendLog(`[install] Write error for ${cardRes.key}: ${writeErr.message}`);
                  failCount++;
                  doneCount++;
                  appendBuildCard({
                    ...cardRes,
                    ok: false,
                    canLazyDownload: false,
                    deferLazyDownload: false,
                    error: `Install failed: ${writeErr.message}`,
                  }, title);
                  updateProgress();
                }
              });
            }
          } else {
            appendLog(`[build] FAILED ${car.key}: ${res.error || "unknown error"}`);
            failCount++;
            doneCount++;
            appendBuildCard(res, title);
            updateProgress();
          }
        } else {
          if (res.ok && res.dsfcar_bytes) {
            appendLog(`[build] OK ${res.key} in ${res.seconds}s (${formatBytes(res.dsfcar_bytes.byteLength)})`);
            // Create the download Blob BEFORE applyManagerAndSync transfers res.dsfcar_bytes.buffer
            // (which neuters the ArrayBuffer and would otherwise leave downloads empty).
            res.dsfcar_blob = createPackageDownloadBlob(res.dsfcar_bytes);
            completedPackages.push({
              key: res.key,
              name: `${res.key}.dsfcar`,
              bytes: res.dsfcar_bytes,
              uids_b64: res.car_uids_b64 ?? null,
              sound_ids_b64: res.car_sound_ids_b64 ?? null,
              car_sp_sha256: res.manifest?.car?.sha256 ?? null,
            });
            if (!res.picture_png_bytes) {
              try {
                const picMember = readStoredZipMember(res.dsfcar_bytes, "picture.dds");
                res.picture_dds_buffer = picMember ? picMember.buffer : null;
              } catch {
                res.picture_dds_buffer = null;
              }
            }
            okCount++;
          } else {
            appendLog(`[build] FAILED ${car.key}: ${res.error || "unknown error"}`);
            failCount++;
          }
          doneCount++;
          appendBuildCard(res, title);
          updateProgress();
        }
      }
      slotStates[slotIdx] = {
        busy: false,
        text: worker.crashed ? "crashed" : state.cancelRequested ? "stopped" : "done",
      };
      renderWorkerSlots(slotStates);
    };

    try {
      const slotResults = await Promise.allSettled(activeWorkers.map((w, idx) => runSlot(w, idx)));
      const rejected = slotResults.find((r) => r.status === "rejected");
      if (rejected) throw rejected.reason;
    } finally {
      if (writePipeline) {
        if (writePipeline.pendingCount > 0) {
          dom.buildSummaryText.textContent = "Finishing disk writes…";
        }
        await writePipeline.drain();
      }
      // Resume thumbnail decoding immediately now that Pyodide conversion workers are idle.
      resumeThumbWorkers();
      thumbQueue.resume();
    }

    // Prune per-host damage-host OPFS/MEMFS cache if any new host entries were persisted.
    if (anyDamageHostSynced && discovery && !discovery.crashed && !discovery.terminated) {
      try {
        await discovery.call("syncDamageHostBundle", {});
      } catch (err) {
        appendLog(`[cache] Warning: could not prune damage-host OPFS cache (${err.message})`);
      }
    }

    dom.btnCancelBuild.disabled = true;
    $("cancel-note").hidden = true;
    dom.workerSlots.replaceChildren();
    if (discovery && originalProgress !== null) discovery.onProgress = originalProgress;
    // Step D: Run car_manager ONCE at the end (even after cancel!) to finalize manager.json + dsfcars/generated/.
    if (okCount > 0) {
      const built = `${okCount} ${okCount === 1 ? "car" : "cars"}`;
      dom.buildSummaryText.textContent = `Finalizing ${built} and regenerating game files…`;
      let actions;
      let packages = [];
      let unpackedCars = [];

      if (state.gameSource.writable) {
        actions = completedUnpacked.map((c) => ({
          type: "install_unpacked",
          key: c.key,
          force: true,
          stage_id: buildStageId,
          uids_b64: c.uids_b64,
          sound_ids_b64: c.sound_ids_b64,
          car_sp_sha256: c.car_sp_sha256,
        }));
        unpackedCars = completedUnpacked;
      } else {
        actions = completedPackages.map((p) => ({
          type: "install",
          package: p.name,
          force: true,
          uids_b64: p.uids_b64,
          sound_ids_b64: p.sound_ids_b64,
          car_sp_sha256: p.car_sp_sha256,
        }));
        packages = completedPackages.map((p) => ({ name: p.name, bytes: p.bytes }));
      }

      const stagedKeys = state.gameSource.writable ? completedUnpacked.map((c) => c.key) : [];
      const expectedCarSpSha256 = state.gameSource.writable
        ? new Map(completedUnpacked.filter((c) => c.car_sp_sha256).map((c) => [c.key, c.car_sp_sha256]))
        : null;
      const mgrOut = await applyManagerAndSync({
        actions,
        packages,
        unpackedCars,
        stagedKeys,
        stageId: buildStageId,
        expectedCarSpSha256,
      });
      stagedCommitted = true;
      for (const btn of dom.buildFeed.querySelectorAll('[data-deferred-dl="1"]')) {
        btn.hidden = false;
        btn.disabled = false;
        btn.removeAttribute("data-deferred-dl");
      }
      finalMgrStatus = mgrOut.status || null;
      const note = state.cancelRequested ? " Completed cars were kept." : "";
      const failed = failCount ? ` ${failCount} failed.` : "";
      let summary;
      if (mgrOut.mode === "zip") {
        triggerDownload(state.overlayBlob, "dsfcars-overlay.zip");
        summary = `Built ${built}. Extract dsfcars-overlay.zip into your game folder.`;
      } else {
        summary = `Installed ${built} into ${state.gameSource.name}.`;
      }
      dom.buildSummaryText.textContent = summary + failed + note;
      if (mgrOut.warnings.length) showBanner(dom.globalBanner, mgrOut.warnings.join(" "), "warn");
      state.selectedKeys.clear();
      state.lastSelectedKey = null;
    } else {
      dom.buildSummaryText.textContent = state.cancelRequested
        ? "Build cancelled (no cars completed)."
        : `Build finished with ${failCount} failure(s) and 0 cars installed.`;
    }
  } catch (err) {
    if (
      !stagedCommitted &&
      state.gameSource?.writable &&
      completedUnpacked.length > 0 &&
      typeof state.gameSource.discardStagedCarFiles === "function"
    ) {
      await state.gameSource.discardStagedCarFiles(completedUnpacked.map((c) => c.key), buildStageId).catch(() => {});
    }
    appendLog(`[build] ERROR: ${err.message}`);
    showBanner(dom.globalBanner, `Build failed: ${err.message}`, "err");
    dom.buildSummaryText.textContent = `Build error: ${err.message}`;
  } finally {
    buildActive = false;
    resumeThumbWorkers();
    thumbQueue.resume();
    if (pendingInitPromises.length) {
      await Promise.allSettled(pendingInitPromises);
    }
    if (poolAcquired) buildWorkerPool.release();
    clearInterval(timer);
    conversionStart = null;
    updateClock();
    if (discovery && originalProgress !== null) discovery.onProgress = originalProgress;
    dom.workerSlots.replaceChildren();
    $("cancel-note").hidden = true;
    $("build-title").textContent = state.cancelRequested ? "Build cancelled" : "Build report";
    $("btn-results").hidden = false;
    $("btn-garage").hidden = false;
    state.building = false;
    state.cancelRequested = false;
    dom.btnCancelBuild.classList.add("hidden");
    dom.btnRescan.disabled = false;
    updateBuildButton();
    await releaseWakeLock();
    if (okCount && state.gameSource.writable) {
      if (finalMgrStatus) {
        applyManagerStatusToRoster(finalMgrStatus);
      } else {
        await runDiscover();
      }
    }
  }
}

// --- Event wiring ---------------------------------------------------------------------------

function addSources(files) {
  if (!files.length) {
    showBanner(dom.globalBanner, "No Xbox 360 disc images or DLC packages found.", "warn");
    return;
  }
  showBanner(dom.globalBanner, "");
  state.externalForza.push(...files);
  renderSources();
  if (state.checklist?.gameValid) return runDiscover();
}

const compactFilters = window.matchMedia("(max-width: 1020px)");

async function reconnectPendingForza({ requestPermission = true } = {}) {
  if (!state.pendingForzaHandles.length) return 0;
  const remaining = [];
  const addedFiles = [];
  for (const rec of state.pendingForzaHandles) {
    const perm = await queryHandlePermission(rec.handle, "read");
    let granted = perm === "granted";
    if (!granted && requestPermission) {
      granted = await requestHandlePermission(rec.handle, "read");
    }
    if (granted) {
      try {
        const scanned = await scanForzaDirectoryHandle(rec.handle);
        addedFiles.push(...scanned);
      } catch (err) {
        appendLog(`[forza] Could not read saved folder ${rec.name}: ${err.message}`);
        remaining.push(rec);
      }
    } else {
      remaining.push(rec);
    }
  }
  state.pendingForzaHandles = remaining;
  if (addedFiles.length) {
    state.externalForza.push(...addedFiles);
  }
  renderSources();
  return addedFiles.length;
}

async function restoreSavedFoldersOnBoot() {
  if (!hasDirectoryPicker()) return;
  const [savedGame, savedForza] = await Promise.all([loadGameHandle(), loadSavedForzaHandles()]);
  state.savedGameRec = savedGame;

  // Auto-scan any saved Forza folders that already have granted read permission.
  const stillPending = [];
  for (const rec of savedForza) {
    if ((await queryHandlePermission(rec.handle, "read")) === "granted") {
      try {
        const scanned = await scanForzaDirectoryHandle(rec.handle);
        state.externalForza.push(...scanned);
      } catch {
        stillPending.push(rec);
      }
    } else {
      stillPending.push(rec);
    }
  }
  state.pendingForzaHandles = stillPending;
  renderSources();

  // If the browser still holds readwrite permission for the last game folder, reopen automatically.
  if (savedGame && (await queryHandlePermission(savedGame.handle, "readwrite")) === "granted") {
    await runOperation(() => onGameSourceSelected(openGameSourceFromHandle(savedGame.handle)));
  }
}

async function reopenSavedSession() {
  const rec = state.savedGameRec;
  if (!rec?.handle) return;
  const perm = await queryHandlePermission(rec.handle, "readwrite");
  const granted = perm === "granted" || (await requestHandlePermission(rec.handle, "readwrite"));
  if (!granted) {
    showBanner(dom.pickerFallback, `Permission was not granted for "${rec.name}". Click Reopen again or choose a folder.`, "warn");
    return;
  }
  // Also request permission for any saved Forza folders while we have a user gesture.
  await reconnectPendingForza({ requestPermission: true });
  await runOperation(() => onGameSourceSelected(openGameSourceFromHandle(rec.handle)));
}

function wireCarCompression(select) {
  const key = "dsfforza.carCompression";
  try {
    const saved = localStorage.getItem(key);
    if (Array.from(select.options).some(option => option.value === saved)) state.carCompression = saved;
  } catch {
    // Keep the default when browser storage is unavailable.
  }
  select.value = state.carCompression;
  select.addEventListener("change", () => {
    state.carCompression = select.value;
    try {
      localStorage.setItem(key, select.value);
    } catch {
      // The selection still applies to builds in this tab.
    }
  });
}

function wireEvents() {
  $("open-model").addEventListener("click", () => $("model-file").click());
  $("model-file").addEventListener("change", e => {
    const file = e.target.files[0];
    e.target.value = "";
    if (file) runOperation(() => previewCar(file.name, null, file, /\.dsfcar$/i.test(file.name)));
  });
  dom.workerCount.value = String(recommendedWorkerCount());
  dom.workerCount.addEventListener("change", () => {
    buildWorkerPool.trimTo(Math.max(0, (Number(dom.workerCount.value) || 1) - 1));
    updateBuildButton();
  });
  $("log-panel").addEventListener("toggle", renderLog);

  $("runtime-status").addEventListener("click", () => dom.sectionChecklist.showModal());
  dom.sectionChecklist.addEventListener("close", () => showBanner($("setup-feedback"), ""));
  $("close-setup").addEventListener("click", () => dom.sectionChecklist.close());

  document.addEventListener("click", e => {
    for (const menu of document.querySelectorAll(".menu[open]")) {
      if (!menu.contains(e.target) || (e.target.closest("button") && menu.id !== "more-filters")) menu.open = false;
    }
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") {
      for (const menu of document.querySelectorAll(".menu[open]")) {
        menu.querySelector("summary").focus();
        menu.open = false;
      }
    }
    if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey || e.target.matches?.("input, select")) return;
    if (!state.gameSource || state.busy || dom.sectionRoster.hidden || document.querySelector("dialog[open]")) return;
    e.preventDefault();
    dom.filterSearch.focus();
    dom.filterSearch.select();
  });

  if (!hasDirectoryPicker()) {
    document.querySelector("#location [data-open-game]").hidden = true;
    showBanner(dom.pickerFallback, "This browser will open your game folder read-only and export a ZIP. Use Chrome or Edge for direct installation.");
  }
  for (const button of document.querySelectorAll("[data-open-game]")) {
    button.addEventListener("click", async () => {
      if (!hasDirectoryPicker()) {
        dom.inputReadonlyGame.click();
        return;
      }
      const { source, handle, fallbackReason } = await pickGameDirectory();
      if (fallbackReason) showBanner(dom.pickerFallback, fallbackReason, "warn");
      if (source) {
        if (handle) {
          await saveGameHandle(handle);
          state.savedGameRec = { handle, name: handle.name || source.name };
        }
        await runOperation(() => onGameSourceSelected(source));
      }
    });
  }
  for (const button of document.querySelectorAll("[data-readonly]")) {
    button.addEventListener("click", () => dom.inputReadonlyGame.click());
  }
  dom.inputReadonlyGame.addEventListener("change", e => {
    if (!e.target.files.length) return;
    const source = new FileListGameSource(e.target.files);
    e.target.value = "";
    runOperation(() => onGameSourceSelected(source));
  });

  dom.btnReopenSaved.addEventListener("click", () => {
    reopenSavedSession().catch(err => showBanner(dom.pickerFallback, err.message, "err"));
  });
  dom.btnForgetSaved.addEventListener("click", async () => {
    await Promise.all([clearGameHandle(), clearSavedForzaHandles()]);
    state.savedGameRec = null;
    state.pendingForzaHandles = [];
    state.externalForza = [];
    renderSources();
  });
  for (const btn of [dom.btnReconnectForza, dom.btnReconnectForzaMenu]) {
    btn.addEventListener("click", () => runOperation(async () => {
      const added = await reconnectPendingForza({ requestPermission: true });
      if (added > 0 && state.checklist?.gameValid) await runDiscover();
    }));
  }
  for (const button of document.querySelectorAll("[data-add-forza]")) {
    button.addEventListener("click", () => {
      if (!hasDirectoryPicker()) {
        dom.inputForzaDir.click();
        return;
      }
      runOperation(async () => {
        const res = await pickExternalForzaDirectory();
        if (!res.cancelled && !res.unsupported) {
          if (res.handle) {
            await addSavedForzaHandle(res.handle);
            // Drop any matching entry from pendingForzaHandles now that it's actively loaded.
            const kept = [];
            for (const rec of state.pendingForzaHandles) {
              let same = false;
              try {
                same = typeof rec.handle.isSameEntry === "function"
                  ? await rec.handle.isSameEntry(res.handle)
                  : rec.name === res.handle.name;
              } catch {
                same = rec.name === res.handle.name;
              }
              if (!same) kept.push(rec);
            }
            state.pendingForzaHandles = kept;
          }
          await addSources(res.files);
        }
      });
    });
  }
  dom.inputForzaDir.addEventListener("change", e => {
    const files = Array.from(e.target.files);
    e.target.value = "";
    if (!files.length) return;
    const rootName = (files[0].webkitRelativePath || "").split("/")[0] || "picked folder";
    runOperation(async () => addSources(await probePickedForzaFiles(files, rootName)));
  });
  dom.btnClearForza.addEventListener("click", () => runOperation(async () => {
    state.externalForza = [];
    state.pendingForzaHandles = [];
    await clearSavedForzaHandles();
    renderSources();
    if (state.checklist?.gameValid) await runDiscover();
  }));
  dom.btnRescan.addEventListener("click", () => runOperation(rescan));
  dom.btnRecheck.addEventListener("click", () => {
    clearSha256Cache();
    recheck({ force: true }).catch(err => showFeedback(err.message, "err"));
  });
  dom.alertRuntimeOpen.addEventListener("click", () => dom.sectionChecklist.showModal());
  dom.btnReinstallTextRuntime.addEventListener("click", () => handleInstallTextRuntime());
  dom.checklistGrid.addEventListener("click", e => {
    if (e.target.closest("[data-install-text]")) handleInstallTextRuntime();
  });

  wireCarCompression(dom.settingCarCompression);

  dom.btnClearCache.addEventListener("click", async () => {
    if (dom.btnClearCache.disabled) return;
    dom.btnClearCache.disabled = true;
    try {
      clearSha256Cache();
      buildWorkerPool.terminateAll();
      state.lastPrewarmSig = null;
      state.opfsAvailable = true;
      state.opfsVersion++;
      state.discoveryWorker?.invalidateMount();
      if (state.discoveryWorker?.initialized) {
        await state.discoveryWorker.call("clearCache", {});
      } else {
        const prebooting = state.discoveryWorker;
        if (prebooting) {
          state.discoveryWorker = null;
          prebooting.terminate();
        }
        if (navigator.storage?.getDirectory) {
          const root = await navigator.storage.getDirectory();
          await root.removeEntry("dsfforza-web-cache-v1", { recursive: true }).catch(() => {});
        }
        if (prebooting && state.manifest) {
          prebootDiscoveryWorker();
        }
      }
      await thumbCache.clearAll();
      clearCarThumbs();
      if (state.gameSource && state.roster.length) renderRosterTable();
      showBanner(dom.globalBanner, "Cleared browser OPFS shared cache and thumbnail cache.", "ok");
    } catch (err) {
      showBanner(dom.globalBanner, `Could not clear cache: ${err.message}`, "err");
    } finally {
      dom.btnClearCache.disabled = false;
    }
  });

  // Share the status buttons between the wide toolbar and the narrow filter menu.
  function placeStatusFilter() {
    if (compactFilters.matches) $("more-filters").querySelector(".popup").prepend(dom.filterStatus);
    else $("more-filters").before(dom.filterStatus);
    applyFilters();
  }
  compactFilters.addEventListener("change", placeStatusFilter);
  placeStatusFilter();

  function filterFromTop() {
    if (dom.sectionRoster.getBoundingClientRect().top < 0) dom.sectionRoster.scrollIntoView();
    applyFilters();
  }
  dom.filterSearch.addEventListener("input", filterFromTop);
  dom.filterMake.addEventListener("change", filterFromTop);
  $("clear-search").addEventListener("click", () => {
    dom.filterSearch.value = "";
    dom.filterSearch.focus();
    filterFromTop();
  });
  dom.filterSource.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-value]");
    if (!button || !dom.filterSource.contains(button)) return;
    state.source = state.source === button.dataset.value ? "" : button.dataset.value;
    filterFromTop();
  });
  for (const button of dom.filterStatus.children) {
    button.addEventListener("click", () => {
      state.status = button.dataset.value;
      filterFromTop();
    });
  }

  function selectCars(cars, check) {
    state.lastSelectedKey = null;
    for (const car of cars) {
      if (!canSelect(car)) continue;
      if (check) state.selectedKeys.add(car.key);
      else state.selectedKeys.delete(car.key);
    }
    renderRosterTable();
    updateBuildButton();
  }
  $("btn-sel-all").addEventListener("click", () => selectCars(state.roster, true));
  dom.btnSelFiltered.addEventListener("click", () => selectCars(state.filteredRoster, true));
  dom.chkHead.addEventListener("change", () => selectCars(state.filteredRoster, dom.chkHead.checked));
  dom.btnSelUpdates.addEventListener("click", () => {
    state.selectedKeys.clear();
    state.lastSelectedKey = null;
    for (const car of state.roster) {
      if (canBuild(car) && car.update_available) state.selectedKeys.add(car.key);
    }
    renderRosterTable();
    updateBuildButton();
  });
  for (const button of document.querySelectorAll("[data-clear]")) {
    button.addEventListener("click", () => {
      state.selectedKeys.clear();
      state.lastSelectedKey = null;
      renderRosterTable();
      updateBuildButton();
    });
  }
  for (const btn of dom.viewMode.querySelectorAll("button[data-view]")) {
    btn.setAttribute("aria-pressed", String(btn.dataset.view === state.viewMode));
    btn.addEventListener("click", () => setViewMode(btn.dataset.view));
  }
  wireRosterSelection({
    rosterView: dom.rosterView,
    state,
    canSelect,
    onSelectionChange: updateBuildButton,
    onRowAction: (action, key) => runOperation(() => handleRowAction(action, key)),
  });
  // Open upwards near the end of the list/grid, including when the selection bar is visible.
  dom.rosterView.addEventListener("toggle", e => {
    const menu = e.target;
    if (!menu.matches(".row-actions[open]")) return;
    const popup = menu.querySelector(".popup");
    const bar = $("action-bar");
    const limit = bar.hidden ? window.innerHeight : bar.getBoundingClientRect().top;
    menu.classList.remove("above");
    menu.classList.toggle("above", popup.getBoundingClientRect().bottom > limit);
  }, true);

  $("btn-results").addEventListener("click", () => showStudio(true));
  $("btn-garage").addEventListener("click", () => {
    showStudio(false);
    $("garage-title").focus();
  });
  dom.btnBuild.addEventListener("click", () => runOperation(startBuild));
  dom.btnBatchEnable.addEventListener("click", () => {
    const keys = state.roster.filter(c => state.selectedKeys.has(c.key) && c.installed && !c.enabled).map(c => c.key);
    runOperation(() => handleBatchAction("enable", keys));
  });
  dom.btnBatchDisable.addEventListener("click", () => {
    const keys = state.roster.filter(c => state.selectedKeys.has(c.key) && c.installed && c.enabled).map(c => c.key);
    runOperation(() => handleBatchAction("disable", keys));
  });
  dom.btnBatchRemove.addEventListener("click", () => {
    const keys = state.roster.filter(c => state.selectedKeys.has(c.key) && c.installed).map(c => c.key);
    runOperation(() => handleBatchAction("remove", keys));
  });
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

  window.addEventListener("pagehide", cleanupWorkers);
  window.addEventListener("beforeunload", cleanupWorkers);
}

// --- Boot -----------------------------------------------------------------------------------

await loadManifest();
wireEvents();
prebootDiscoveryWorker();
await restoreSavedFoldersOnBoot();
