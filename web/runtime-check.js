// Instant browser-side Game Integrity & Runtime Checklist (runs before Pyodide boots).
// Uses Web Crypto SHA-256 + binary capability marker scans against manifest.json.

import { LEGACY_PATHS } from "./fs-bridge.js";

const CAPABILITIES_MARKER = "DSFCARS-CAPABILITIES: ";
const LEGACY_CAPABILITIES_MARKER = "DSFFORZA-CAPABILITIES: ";

// Known bootstrap headers from src/dsfforza/build/install_ops.py OUR_BOOTSTRAP_HEADERS.
const OUR_BOOTSTRAP_HEADERS = new Set([
  "-- dsfforza player bootstrap: registers the added Forza cars with the game.",
  "-- DriverNGHook user bootstrapper for dsfforza tests.",
  "-- Test bootstrap for dsfforza.asi garage/save runs (tools/asi/test): the",
  "-- dsfcars player bootstrap: registers the added cars with the game.",
  "-- DriverNGHook user bootstrapper for dsfcars tests.",
  "-- Test bootstrap for dsfcars.asi garage/save runs (tools/asi/test): the",
]);

function hexFromBuffer(buffer) {
  const bytes = new Uint8Array(buffer);
  let out = "";
  for (let i = 0; i < bytes.length; i++) {
    out += bytes[i].toString(16).padStart(2, "0");
  }
  return out.toUpperCase();
}

function findAsciiMarker(bytes, marker) {
  const mLen = marker.length;
  const first = marker.charCodeAt(0);
  outer: for (let i = 0; i <= bytes.length - mLen; i++) {
    if (bytes[i] !== first) continue;
    for (let j = 1; j < mLen; j++) {
      if (bytes[i + j] !== marker.charCodeAt(j)) continue outer;
    }
    return i;
  }
  return -1;
}

function parseCapabilities(bytes) {
  const at = findAsciiMarker(bytes, CAPABILITIES_MARKER);
  if (at < 0) return { found: false, legacy: findAsciiMarker(bytes, LEGACY_CAPABILITIES_MARKER) >= 0, caps: [] };
  let end = at + CAPABILITIES_MARKER.length;
  while (end < bytes.length && bytes[end] !== 0) end++;
  let text = "";
  for (let i = at + CAPABILITIES_MARKER.length; i < end; i++) {
    text += String.fromCharCode(bytes[i]);
  }
  const caps = text
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  return { found: true, legacy: false, caps };
}

const SHA256_CACHE_STORAGE_KEY = "dsfforza.sha256Cache.v1";
const SHA256_SPOT_BYTES = 64 * 1024;
const SHA256_WORKER_MIN_BYTES = 4 * 1024 * 1024;
// Memoize immutable File snapshots strictly by object identity so replacing a file with identical
// (name, size, lastModified) metadata can never falsely verify a modified archive.
let _sha256FileCache = new WeakMap();

function getCachedSha256(file) {
  if (!file || (typeof file !== "object" && typeof file !== "function")) return null;
  return _sha256FileCache.get(file) ?? null;
}

function setCachedSha256(file, hex) {
  if (!file || (typeof file !== "object" && typeof file !== "function") || !hex) return;
  _sha256FileCache.set(file, hex);
}

function readPersistedSha256Cache() {
  try {
    if (typeof localStorage === "undefined" || !localStorage) return {};
    const raw = localStorage.getItem(SHA256_CACHE_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function writePersistedSha256Entry(metaKey, entry) {
  try {
    if (typeof localStorage === "undefined" || !localStorage) return;
    const all = readPersistedSha256Cache();
    all[metaKey] = entry;
    const keys = Object.keys(all);
    if (keys.length > 8) {
      for (const oldKey of keys.slice(0, keys.length - 8)) delete all[oldKey];
    }
    localStorage.setItem(SHA256_CACHE_STORAGE_KEY, JSON.stringify(all));
  } catch {
    // Ignore private-mode / quota errors.
  }
}

async function spotCheckHashes(file) {
  const size = file.size;
  const headBuf = await file.slice(0, Math.min(size, SHA256_SPOT_BYTES)).arrayBuffer();
  const tailStart = Math.max(0, size - SHA256_SPOT_BYTES);
  const tailBuf = await file.slice(tailStart, size).arrayBuffer();
  const [headDig, tailDig] = await Promise.all([
    crypto.subtle.digest("SHA-256", headBuf),
    crypto.subtle.digest("SHA-256", tailBuf),
  ]);
  return { headSha256: hexFromBuffer(headDig), tailSha256: hexFromBuffer(tailDig) };
}

async function sha256FileInWorker(file) {
  if (
    typeof Worker !== "function" ||
    typeof Blob !== "function" ||
    typeof URL === "undefined" ||
    typeof URL.createObjectURL !== "function"
  ) {
    return null;
  }
  const src = `
self.onmessage = async (e) => {
  try {
    const buf = await e.data.arrayBuffer();
    const dig = await crypto.subtle.digest("SHA-256", buf);
    const bytes = new Uint8Array(dig);
    let out = "";
    for (let i = 0; i < bytes.length; i++) out += bytes[i].toString(16).padStart(2, "0");
    self.postMessage({ ok: true, hex: out.toUpperCase() });
  } catch (err) {
    self.postMessage({ ok: false, error: err && err.message ? err.message : String(err) });
  }
};`;
  let url = null;
  let worker = null;
  try {
    url = URL.createObjectURL(new Blob([src], { type: "text/javascript" }));
    worker = new Worker(url);
    return await new Promise((resolve) => {
      worker.onmessage = (ev) => resolve(ev.data?.ok ? ev.data.hex : null);
      worker.onerror = () => resolve(null);
      worker.postMessage(file);
    });
  } catch {
    return null;
  } finally {
    try {
      worker?.terminate();
    } catch {
      // Ignore.
    }
    if (url) {
      try {
        URL.revokeObjectURL(url);
      } catch {
        // Ignore.
      }
    }
  }
}

export function clearSha256Cache() {
  _sha256FileCache = new WeakMap();
  try {
    if (typeof localStorage !== "undefined" && localStorage) {
      localStorage.removeItem(SHA256_CACHE_STORAGE_KEY);
    }
  } catch {
    // Ignore.
  }
}

async function sha256File(file) {
  // Vanilla dngvehicles.sp is 483 MiB; Web Crypto handles <= 650 MiB natively via SHA-NI.
  // Larger modified archives (> 650 MiB) cannot match vanilla and would risk transient RAM spikes.
  if (file.size > 650 * 1024 * 1024) {
    return null;
  }
  const cached = getCachedSha256(file);
  if (cached) {
    return cached;
  }

  // For large archives (> 128 KiB), verify persisted localStorage entry with a fast 64 KiB head + 64 KiB tail
  // SHA-256 spot-check so reloads skip re-reading 483 MiB on the main thread while still catching modifications.
  let spot = null;
  const usePersisted = file.size > SHA256_SPOT_BYTES * 2 && typeof file.slice === "function";
  const metaKey = `${file.name}|${file.size}|${file.lastModified}`;
  if (usePersisted) {
    const persisted = readPersistedSha256Cache()[metaKey];
    if (
      persisted &&
      persisted.name === file.name &&
      persisted.size === file.size &&
      persisted.lastModified === file.lastModified &&
      typeof persisted.sha256 === "string" &&
      typeof persisted.headSha256 === "string" &&
      typeof persisted.tailSha256 === "string"
    ) {
      spot = await spotCheckHashes(file);
      if (spot.headSha256 === persisted.headSha256 && spot.tailSha256 === persisted.tailSha256) {
        setCachedSha256(file, persisted.sha256);
        return persisted.sha256;
      }
    }
  }

  let hex = null;
  if (file.size >= SHA256_WORKER_MIN_BYTES) {
    hex = await sha256FileInWorker(file);
  }
  if (!hex) {
    const buf = await file.arrayBuffer();
    const digest = await crypto.subtle.digest("SHA-256", buf);
    hex = hexFromBuffer(digest);
  }
  setCachedSha256(file, hex);
  if (usePersisted) {
    if (!spot) {
      spot = await spotCheckHashes(file);
    }
    writePersistedSha256Entry(metaKey, {
      name: file.name,
      size: file.size,
      lastModified: file.lastModified,
      headSha256: spot.headSha256,
      tailSha256: spot.tailSha256,
      sha256: hex,
    });
  }
  return hex;
}

function hasPackagesEnabledInIni(text) {
  let inArchive = false;
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith(";") || line.startsWith("#")) continue;
    if (line.startsWith("[") && line.endsWith("]")) {
      inArchive = line.slice(1, -1).trim().toLowerCase() === "archive";
      continue;
    }
    if (inArchive) {
      const m = /^packages\s*=\s*(\d+)/i.exec(line);
      if (m) return m[1] === "1";
    }
  }
  return false;
}

export function patchIniPackagesEnabled(text) {
  const lines = text.split(/\r?\n/);
  let inArchive = false;
  let archiveIndex = -1;
  let patched = false;
  for (let i = 0; i < lines.length; i++) {
    const trimmed = lines[i].trim();
    if (trimmed.startsWith("[") && trimmed.endsWith("]")) {
      inArchive = trimmed.slice(1, -1).trim().toLowerCase() === "archive";
      if (inArchive) archiveIndex = i;
      continue;
    }
    if (inArchive && /^packages\s*=/i.test(trimmed)) {
      lines[i] = "packages=1";
      patched = true;
      break;
    }
  }
  if (!patched) {
    if (archiveIndex >= 0) {
      lines.splice(archiveIndex + 1, 0, "packages=1");
    } else {
      lines.push("", "[archive]", "packages=1");
    }
  }
  return lines.join("\r\n") + (text.endsWith("\n") ? "" : "\r\n");
}

function isOurBootstrapText(text) {
  const clean = text.replace(/^\uFEFF/, "");
  const first = clean.split(/\r?\n/).find((l) => l.trim().length > 0)?.trim() ?? "";
  return OUR_BOOTSTRAP_HEADERS.has(first);
}

/**
 * Inspect the selected game folder directly in JS.
 * Returns `{ ok, gameValid, legacyPaths, items, canInstallTextRuntime }`.
 */
export async function checkGameRuntime(gameSource, manifest, onProgress = null) {
  const items = [];
  const asiCfg = manifest?.runtime?.dsfcars_asi || {};
  const asiPath = asiCfg.path || "plugins/dsfcars.asi";
  const loaderCfg = manifest?.runtime?.asi_loader || {};
  const loaderNames = Array.isArray(loaderCfg.names)
    ? loaderCfg.names
    : ["dinput8.dll", "winmm.dll", "version.dll", "d3d9.dll", "dsound.dll", "xinput1_3.dll", "wininet.dll", "winhttp.dll", "dinput.dll", "vorbisFile.dll", "binkw32.dll.asi"];

  onProgress?.("Checking game files and runtime...");
  const [
    legacyHits,
    hasExe,
    spFile,
    asiFile,
    hasLegacyAsi,
    loaderChecks,
    iniFile,
    bootFile,
    regFile,
  ] = await Promise.all([
    Promise.all(LEGACY_PATHS.map(async (rel) => ((await gameSource.pathExists(rel)) ? rel : null))),
    gameSource.exists("Driver.exe"),
    gameSource.getFile("Install/dngvehicles.sp"),
    gameSource.getFile(asiPath),
    gameSource.exists("plugins/dsfforza.asi"),
    Promise.all(
      loaderNames.map(async (name) => {
        const f = await gameSource.getFile(name);
        if (!f) return null;
        // Check for ASI loader binary markers like install_ops.find_asi_loader.
        const probeBytes = new Uint8Array(await f.slice(0, Math.min(f.size, 2 * 1024 * 1024)).arrayBuffer());
        const text = new TextDecoder("latin1").decode(probeBytes);
        const verified = text.includes("InitializeASI") || text.toLowerCase().includes("asi-loader");
        return { name, verified };
      }),
    ),
    gameSource.getFile("plugins/dsfcars.ini"),
    gameSource.getFile("Common/UserLuaScripts/bootstrap.lua"),
    gameSource.getFile("Common/UserLuaScripts/dsfcars/register.lua"),
  ]);

  const legacyPaths = legacyHits.filter(Boolean);

  // 1. Vanilla Install/dngvehicles.sp SHA-256 (memoized by immutable File snapshot identity)
  const expectedSpSha = manifest?.vanilla?.dngvehicles_sha256?.toUpperCase() || null;
  if (!spFile) {
    items.push({
      id: "vanilla_archive",
      title: "Vanilla Install/dngvehicles.sp",
      status: "missing",
      badge: "Missing",
      detail: hasExe
        ? "Install/dngvehicles.sp was not found in this folder."
        : "Not a Driver: San Francisco folder (Driver.exe and Install/dngvehicles.sp missing).",
    });
  } else {
    if (!getCachedSha256(spFile)) {
      onProgress?.("Hashing Install/dngvehicles.sp...");
    }
    const actualSha = await sha256File(spFile);
    if (expectedSpSha && actualSha === expectedSpSha) {
      items.push({
        id: "vanilla_archive",
        title: "Vanilla Install/dngvehicles.sp",
        status: "ok",
        badge: "Verified 1.04",
        detail: `SHA-256 matches vanilla 1.04 (${actualSha.slice(0, 12)}…).`,
      });
    } else if (actualSha === null) {
      items.push({
        id: "vanilla_archive",
        title: "Vanilla Install/dngvehicles.sp",
        status: "warn",
        badge: "Modified (oversized)",
        detail: `Archive is ${(spFile.size / (1024 * 1024)).toFixed(0)} MiB (vanilla 1.04 is 461 MiB). Restore vanilla dngvehicles.sp for clean car package builds.`,
      });
    } else {
      items.push({
        id: "vanilla_archive",
        title: "Vanilla Install/dngvehicles.sp",
        status: "warn",
        badge: "Modified",
        detail: `SHA-256 ${actualSha.slice(0, 12)}… differs from vanilla 1.04 (${expectedSpSha?.slice(0, 12) ?? "?"}…). Car packages work best on an unmodified vanilla archive.`,
      });
    }
  }

  if (legacyPaths.length) {
    items.push({
      id: "legacy_layout",
      title: "Legacy dsfforza/ layout",
      status: "error",
      badge: "Migration required",
      detail: `Found pre-rename files (${legacyPaths.join(", ")}). Run tools/install.ps1 -Migrate from a release first so cars keep their save IDs.`,
    });
  }

  // 2. plugins/dsfcars.asi capability + SHA-256 check
  onProgress?.("Checking plugins/dsfcars.asi...");
  const reqCaps = Array.isArray(asiCfg.required_capabilities)
    ? asiCfg.required_capabilities
    : [
        "archive.packages",
        "archive.ids",
        "archive.gui_pictures",
        "lua.packages",
        "lua.bootstrap",
        "locale.strings",
        "hud.fonts",
        "archive.lamp_shaders_v4",
        "archive.decal_shaders_v1",
        "archive.trim_shaders_v1",
        "archive.dash_shaders_v1",
        "archive.rear_hubs_v1",
        "archive.vehicle_buffer_v1",
        "archive.vehicle_buffer_v2",
        "archive.dash_shaders_v2",
        "archive.compressed_packages",
      ];
  const expectedAsiSha = asiCfg.sha256 ? asiCfg.sha256.toUpperCase() : null;
  let asiPresent = false;
  let asiLegacy = hasLegacyAsi;
  let asiCapabilities = [];

  if (!asiFile) {
    items.push({
      id: "dsfcars_asi",
      title: "plugins/dsfcars.asi",
      status: hasLegacyAsi ? "error" : "missing",
      badge: hasLegacyAsi ? "Legacy dsfforza.asi" : "Missing",
      detail: hasLegacyAsi
        ? "Found legacy plugins/dsfforza.asi. Replace it with dsfcars.asi after migrating."
        : "Download dsfcars.asi and copy it into <game>/plugins/dsfcars.asi.",
      actionLink: asiCfg.download ? { label: "Download dsfcars.asi", href: asiCfg.download, download: "dsfcars.asi" } : null,
    });
  } else {
    asiPresent = true;
    const buf = await asiFile.arrayBuffer();
    const bytes = new Uint8Array(buf);
    const parsed = parseCapabilities(bytes);
    asiLegacy = Boolean(parsed.legacy);
    asiCapabilities = [...parsed.caps];
    const actualSha = hexFromBuffer(await crypto.subtle.digest("SHA-256", buf));
    const missingCaps = reqCaps.filter((c) => !parsed.caps.includes(c));

    if (parsed.legacy) {
      items.push({
        id: "dsfcars_asi",
        title: "plugins/dsfcars.asi",
        status: "error",
        badge: "Legacy plugin",
        detail: "This plugin carries legacy DSFFORZA-CAPABILITIES (reads dsfforza/cars/). Replace it with the current dsfcars.asi.",
        actionLink: asiCfg.download ? { label: "Download dsfcars.asi", href: asiCfg.download, download: "dsfcars.asi" } : null,
      });
    } else if (missingCaps.length > 0) {
      items.push({
        id: "dsfcars_asi",
        title: "plugins/dsfcars.asi",
        status: "warn",
        badge: "Outdated",
        missingCaps,
        detail: `Missing required capabilities: ${missingCaps.join(", ")}. Update plugins/dsfcars.asi.`,
        actionLink: asiCfg.download ? { label: "Download updated dsfcars.asi", href: asiCfg.download, download: "dsfcars.asi" } : null,
      });
    } else if (expectedAsiSha && actualSha !== expectedAsiSha) {
      items.push({
        id: "dsfcars_asi",
        title: "plugins/dsfcars.asi",
        status: "warn",
        badge: "Update available",
        detail: `Capabilities OK (${parsed.caps.length}), but SHA-256 differs from this release (${expectedAsiSha.slice(0, 10)}…).`,
        actionLink: asiCfg.download ? { label: "Download latest dsfcars.asi", href: asiCfg.download, download: "dsfcars.asi" } : null,
      });
    } else {
      items.push({
        id: "dsfcars_asi",
        title: "plugins/dsfcars.asi",
        status: "ok",
        badge: "Current",
        detail: `Capabilities verified (${parsed.caps.join(", ")}).`,
      });
    }
  }

  // 3. ASI loader DLL in game root (checked in parallel, priority matches loaderNames order)
  let foundLoader = null;
  let foundLoaderUnverified = null;
  for (const hit of loaderChecks) {
    if (!hit) continue;
    if (hit.verified) {
      foundLoader = hit.name;
      break;
    }
    foundLoaderUnverified = foundLoaderUnverified || hit.name;
  }
  if (foundLoader) {
    items.push({
      id: "asi_loader",
      title: "Ultimate ASI Loader",
      status: "ok",
      badge: `Installed (${foundLoader})`,
      detail: `Verified ASI loader in game root (${foundLoader}).`,
    });
  } else if (foundLoaderUnverified) {
    items.push({
      id: "asi_loader",
      title: "Ultimate ASI Loader",
      status: "warn",
      badge: `Unverified (${foundLoaderUnverified})`,
      detail: `${foundLoaderUnverified} is present, but no Ultimate ASI Loader signature was found. Confirm it loads plugins/*.asi or install Ultimate ASI Loader ${loaderCfg.version || ""}.`,
      actionLink: loaderCfg.url ? { label: `Get ASI Loader ${loaderCfg.version || ""}`.trim(), href: loaderCfg.url } : null,
    });
  } else {
    items.push({
      id: "asi_loader",
      title: "Ultimate ASI Loader",
      status: "missing",
      badge: "Missing",
      detail: `Required to load dsfcars.asi. Download Win32 Ultimate ASI Loader (${loaderCfg.version || "v9.7.4"}) and copy dinput8.dll into the game root.`,
      actionLink: loaderCfg.url ? { label: `Get ASI Loader ${loaderCfg.version || ""}`.trim(), href: loaderCfg.url } : null,
    });
  }

  // 4. Text runtime files (dsfcars.ini with packages=1, bootstrap.lua, register.lua)
  onProgress?.("Checking Lua & INI runtime files...");
  const [iniText, bootText] = await Promise.all([
    iniFile ? iniFile.text() : Promise.resolve(null),
    bootFile ? bootFile.text() : Promise.resolve(null),
  ]);
  const iniOk = iniText !== null ? hasPackagesEnabledInIni(iniText) : false;
  const bootIsOurs = bootText ? isOurBootstrapText(bootText) : false;
  const regOk = regFile !== null;

  const missingParts = [];
  if (!iniFile) missingParts.push("plugins/dsfcars.ini missing");
  else if (!iniOk) missingParts.push("dsfcars.ini has packages=0");
  if (!bootFile) missingParts.push("bootstrap.lua missing");
  else if (!bootIsOurs) missingParts.push("foreign bootstrap.lua (will be chained)");
  if (!regOk) missingParts.push("dsfcars/register.lua missing");

  const textAllGood = iniOk && bootIsOurs && regOk;
  items.push({
    id: "text_runtime",
    title: "Lua Scripts & dsfcars.ini",
    status: textAllGood ? "ok" : "warn",
    badge: textAllGood ? "Ready" : "Needs setup",
    detail: textAllGood
      ? "plugins/dsfcars.ini (packages=1), bootstrap.lua, and dsfcars/register.lua are in place."
      : `${missingParts.join("; ")}. Click "Install / Update Lua & INI" (also applied automatically on car install).`,
  });

  const gameValid = spFile !== null && legacyPaths.length === 0;
  const allReady = items.every((i) => i.status === "ok" || i.status === "info");

  return {
    ok: allReady,
    gameValid,
    hasExe,
    legacyPaths,
    items,
    textRuntimeReady: textAllGood,
    dsfcarsAsiReady: items.find((i) => i.id === "dsfcars_asi")?.status === "ok",
    asiPresent,
    asiLegacy,
    asiCapabilities,
    asiRequiredCapabilities: reqCaps,
  };
}

/**
 * Check whether an already-installed `plugins/dsfcars.asi` satisfies `requires`.
 * When no `dsfcars.asi` is installed yet (`!asiPresent` and `!asiLegacy`), returns `ok: true`
 * matching `allow_missing_plugin` so users can install cars before copying the plugin.
 * When an outdated or legacy plugin is installed, refuses BEFORE any car file is written.
 */
export function checkPluginCapabilitiesForRequires(checklist, requires = []) {
  if (!checklist) return { ok: true, missing: [], reason: "" };
  if (checklist.asiLegacy) {
    return {
      ok: false,
      missing: [],
      reason: "Legacy plugins/dsfforza.asi or DSFFORZA-CAPABILITIES plugin detected. Update plugins/dsfcars.asi before installing.",
    };
  }
  if (!checklist.asiPresent) {
    return { ok: true, missing: [], reason: "" };
  }
  const have = new Set(checklist.asiCapabilities || []);
  const missing = (requires || []).filter((cap) => !have.has(cap));
  if (missing.length > 0) {
    return {
      ok: false,
      missing,
      reason: `Installed plugins/dsfcars.asi is missing required capabilities: ${missing.join(", ")}. Update plugins/dsfcars.asi before installing.`,
    };
  }
  return { ok: true, missing: [], reason: "" };
}

/**
 * Guard incremental per-car writes in writable mode by checking `car.json`'s `requires`
 * against the installed `plugins/dsfcars.asi` BEFORE touching `dsfcars/cars/<key>/`.
 */
export function canWriteUnpackedPackage(checklist, members) {
  const manifestBytes = members?.get("car.json");
  if (!manifestBytes) {
    return { ok: false, missing: [], reason: "Package is missing car.json." };
  }
  let manifest;
  try {
    manifest = JSON.parse(new TextDecoder().decode(manifestBytes));
  } catch (err) {
    return { ok: false, missing: [], reason: `Invalid car.json: ${err.message}` };
  }
  return checkPluginCapabilitiesForRequires(checklist, manifest?.requires || []);
}

/**
 * Fetch and generate the plain-text runtime files (`dsfcars.ini`, `bootstrap.lua`, `register.lua`, `config.lua`).
 * Returns `Array<{ path: string, content: string }>`.
 * If `gameSource` has an existing `dsfcars.ini`, preserves user settings while setting `packages=1`.
 * If `gameSource` has a foreign `bootstrap.lua`, chains it into `Common/UserLuaScripts/dsfcars/chained-bootstrap.lua`.
 */
export async function buildTextRuntimeFiles(gameSource, manifest) {
  const assets = manifest?.assets || {};
  const fetchText = async (url, label) => {
    if (!url) throw new Error(`manifest.json is missing asset URL for ${label}`);
    const res = await fetch(url);
    if (!res.ok) throw new Error(`Failed to fetch ${label} (${res.status})`);
    return await res.text();
  };

  const [iniTemplate, bootstrapLua, registerLua] = await Promise.all([
    fetchText(assets.dsfcars_ini, "dsfcars.ini"),
    fetchText(assets.bootstrap_lua, "bootstrap.lua"),
    fetchText(assets.register_lua, "register.lua"),
  ]);

  const out = [];

  // Preserve existing dsfcars.ini user tweaks if present, ensuring packages=1 under [archive].
  const existingIni = gameSource ? await gameSource.getFile("plugins/dsfcars.ini") : null;
  const iniContent = patchIniPackagesEnabled(existingIni ? await existingIni.text() : iniTemplate);
  out.push({ path: "plugins/dsfcars.ini", content: iniContent });

  // Chain another mod's bootstrap.lua (e.g. Felony Rework) instead of clobbering it.
  const existingBoot = gameSource ? await gameSource.getFile("Common/UserLuaScripts/bootstrap.lua") : null;
  if (existingBoot) {
    const existingText = await existingBoot.text();
    if (!isOurBootstrapText(existingText)) {
      out.push({ path: "Common/UserLuaScripts/dsfcars/chained-bootstrap.lua", content: existingText });
    }
  }
  out.push({ path: "Common/UserLuaScripts/bootstrap.lua", content: bootstrapLua });
  out.push({ path: "Common/UserLuaScripts/dsfcars/register.lua", content: registerLua });

  // Enable profile unlock switch unless the user already wrote their own config.lua.
  const hasConfig = gameSource ? await gameSource.exists("Common/UserLuaScripts/dsfcars/config.lua") : false;
  if (!hasConfig) {
    out.push({
      path: "Common/UserLuaScripts/dsfcars/config.lua",
      content: "-- Written by dsfforza Web Builder\nreturn { register = { writeProfile = true } }\n",
    });
  }

  return out;
}

/**
 * Write `dsfcars.ini`, `bootstrap.lua`, `register.lua`, and `config.lua` directly to a writable game folder.
 */
export async function installTextRuntimeFiles(gameSource, manifest) {
  const files = await buildTextRuntimeFiles(gameSource, manifest);
  for (const f of files) {
    await gameSource.writeFile(f.path, f.content);
  }
  return files.map((f) => f.path);
}
