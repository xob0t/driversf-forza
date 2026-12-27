// Dedicated ES Module Web Worker running Pyodide 314.0.8 + dsfforza (`worker_py.py`).
// Supports lazy File.slice() WORKERFS mounts (with split /game and /forza mount signatures),
// packed OPFS shared cache persistence (preserving mtimes), parallel prewarm/backdrop-v3,
// optional dsff_accel.so WASM accelerator, and optional xma_wasm FSB4/XMA2 decoder.

import {
  buildForzaMountSignature,
  buildGameMountSignature,
  crc32,
  decodeOpfsBundle,
  encodeOpfsBundle,
  mapWithConcurrency,
  packageCarTitle,
  readStoredZipMember,
} from "./fs-bridge.js";
import { decryptFh4GameDb, isEncryptedFh4GameDbHeader, parseFh4KeyBlob } from "./fh4-crypto.js";

let py = null;
let siteBaseUrl = null;
let manifestData = null;
let runtimeInfo = { xmaWasm: false, accel: "unloaded", pyodideVersion: null };
let fh4KeyBundle = null;
let xmaConfig = null;
let xmaDecoderLoaded = false;
let xmaDecoderPromise = null;
let activeGameBaseMounts = [];
let activeGameCarsMounts = [];
let activeForzaMounts = [];
let lastGameBaseMountKey = null;
let lastGameCarsMountKey = null;
let lastForzaMountKey = null;
let lastMountedForzaPaths = [];
let lastMountedForzaByKind = { xiso: [], stfs: [], fh4_db: [], fh4_reader: [], fh4_cars: [] };
let lastOpfsMtimesText = null;
let lastOpfsEntryCount = 0;
let hasSyncedOpfs = false;
let lastDamageHostGen = -1;
let legacyDamageHostChecked = false;
const restoredBundleFingerprints = new Map();

const OPFS_ROOT_NAME = "dsfforza-web-cache-v1";
const MTIMES_FILE = ".mtimes.json";
const OPFS_BUNDLES_DIR = ".bundles";
const OPFS_RESTORE_CONCURRENCY = 16;
const OPFS_WRITE_CONCURRENCY = 8;
const DAMAGE_HOST_DIR = "cache/damage-host";
const DAMAGE_HOST_MAX_ENTRIES = 32;

// Shared cache files/folders synced between OPFS and `/repo/out` across workers & reloads.
const SHARED_CACHE_FILES = [
  "lua-src/LuaScripts/vehiclestats/vehiclestats.lua",
  "lua-src/LuaScripts.copy/vehiclestats/vehiclestats.lua",
  "db/fh1_gamedb.slt",
  "db/fm4_gamedb.slt",
  "db/fh4_gamedb.slt",
  "db/fh4_gamedb.stamp.json",
  "cache/host-survey.json",
  "cache/dsf-fleet.json",
  "cache/forza-roster.json",
  "cache/fh4-roster.json",
  "cache/carbin-doors.json",
  "cache/car-texts.json",
  "cache/sound/vanilla-banks.json",
  "cache/fh1/gamedb.slt",
  "cache/fm4/gamedb.slt",
];

const SHARED_CACHE_DIRS = [
  "cache/glass-donors",
  "cache/gui",
  "cache/fh1/strings",
  "cache/fm4/strings",
  "cache/fh1/dash_media",
  "cache/fm4/dash_media",
  "cache/fh1/trim_media",
  "cache/fm4/trim_media",
];

// Multi-file cache dirs packed into 1 uncompressed `dsff-bundle-v1` file each in OPFS.
// `cache/damage-host` stays as individual lazy per-host files (avoids repacking ~32 host files on every build).
export const PACKED_CACHE_DIRS = [
  "cache/glass-donors",
  "cache/fh1/dash_media",
  "cache/fm4/dash_media",
  "cache/fh1/trim_media",
  "cache/fm4/trim_media",
];
const PACKED_CACHE_DIR_SET = new Set(PACKED_CACHE_DIRS);
const PACKED_BUNDLE_NAME_TO_DIR = new Map(
  PACKED_CACHE_DIRS.map((dirRel) => [`${dirRel.replaceAll("/", "__")}.bin`, dirRel]),
);

const _UTF8_DECODER = new TextDecoder("utf-8");
// Only allow bit 11 (UTF-8 filename encoding); reject encrypted, data-descriptor, patched,
// or any other general-purpose flags and fall back to Python zipfile.
const ALLOWED_ZIP_FLAGS = 0x0800;

/**
 * Unpack an uncompressed (ZIP_STORED, method 0) ZIP archive directly into Emscripten FS
 * without copying file payloads through Python's `zipfile` module or writing a temp ZIP file.
 * Verifies headers, local/central consistency, and IEEE CRC-32 for every member before writing
 * anything to `FS`. Returns true on success; returns false (so callers fall back to Python
 * `zipfile`) on any compression, ZIP64, unsupported flag, header mismatch, or CRC mismatch.
 */
export function unpackStoredZipToFs(FS, zipBytes, targetDir) {
  if (!(zipBytes instanceof Uint8Array) || zipBytes.byteLength < 22) return false;
  const view = new DataView(zipBytes.buffer, zipBytes.byteOffset, zipBytes.byteLength);
  const len = zipBytes.byteLength;
  // Locate End of Central Directory (0x06054b50) within trailing 65 KiB.
  const minOff = Math.max(0, len - 65557);
  let eocd = -1;
  for (let i = len - 22; i >= minOff; i--) {
    if (view.getUint32(i, true) === 0x06054b50) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) return false;
  const entryCount = view.getUint16(eocd + 10, true);
  const cdSize = view.getUint32(eocd + 12, true);
  const cdOffset = view.getUint32(eocd + 16, true);
  if (entryCount === 0xffff || cdSize === 0xffffffff || cdOffset === 0xffffffff) return false;
  if (cdOffset + cdSize > len) return false;

  const entries = [];
  let pos = cdOffset;
  const cdEnd = cdOffset + cdSize;
  for (let i = 0; i < entryCount; i++) {
    if (pos + 46 > cdEnd || view.getUint32(pos, true) !== 0x02014b50) return false;
    const cdFlags = view.getUint16(pos + 8, true);
    if ((cdFlags & ~ALLOWED_ZIP_FLAGS) !== 0) return false;
    const method = view.getUint16(pos + 10, true);
    if (method !== 0) return false; // Compressed entry: fall back to Python zipfile.
    const cdCrc = view.getUint32(pos + 16, true);
    const compSize = view.getUint32(pos + 20, true);
    const uncompSize = view.getUint32(pos + 24, true);
    const nameLen = view.getUint16(pos + 28, true);
    const extraLen = view.getUint16(pos + 30, true);
    const commentLen = view.getUint16(pos + 32, true);
    const localOff = view.getUint32(pos + 42, true);
    if (compSize !== uncompSize || compSize === 0xffffffff || localOff === 0xffffffff) return false;
    if (pos + 46 + nameLen + extraLen + commentLen > cdEnd) return false;
    const cdNameStart = pos + 46;
    const rawName = _UTF8_DECODER.decode(zipBytes.subarray(cdNameStart, cdNameStart + nameLen));
    pos += 46 + nameLen + extraLen + commentLen;
    if (!rawName || rawName.startsWith("/") || rawName.includes("\\") || rawName.split("/").includes("..")) {
      return false;
    }
    if (localOff + 30 > len || view.getUint32(localOff, true) !== 0x04034b50) return false;
    const lFlags = view.getUint16(localOff + 6, true);
    if (lFlags !== cdFlags) return false;
    const lMethod = view.getUint16(localOff + 8, true);
    if (lMethod !== 0) return false;
    const lCrc = view.getUint32(localOff + 14, true);
    const lCompSize = view.getUint32(localOff + 18, true);
    const lUncompSize = view.getUint32(localOff + 22, true);
    const lNameLen = view.getUint16(localOff + 26, true);
    const lExtraLen = view.getUint16(localOff + 28, true);
    if (lCrc !== cdCrc || lCompSize !== uncompSize || lUncompSize !== uncompSize || lNameLen !== nameLen) {
      return false;
    }
    const lNameStart = localOff + 30;
    const dataStart = lNameStart + lNameLen + lExtraLen;
    const dataEnd = dataStart + uncompSize;
    if (dataEnd > len) return false;
    for (let k = 0; k < nameLen; k++) {
      if (zipBytes[lNameStart + k] !== zipBytes[cdNameStart + k]) return false;
    }
    if (crc32(zipBytes.subarray(dataStart, dataEnd)) !== cdCrc) return false;
    entries.push({ name: rawName, dataStart, dataEnd });
  }

  const base = targetDir.replace(/\/+$/, "");
  const madeDirs = new Set([base]);
  const ensureDir = (dir) => {
    if (madeDirs.has(dir)) return;
    FS.mkdirTree(dir);
    madeDirs.add(dir);
  };
  ensureDir(base);
  for (const { name, dataStart, dataEnd } of entries) {
    if (name.endsWith("/")) {
      ensureDir(`${base}/${name.slice(0, -1)}`);
      continue;
    }
    const fullPath = `${base}/${name}`;
    const slash = fullPath.lastIndexOf("/");
    if (slash > base.length) ensureDir(fullPath.slice(0, slash));
    FS.writeFile(fullPath, zipBytes.subarray(dataStart, dataEnd));
  }
  return true;
}

export function opfsBundleRelPath(dirRel) {
  return `${OPFS_BUNDLES_DIR}/${dirRel.replaceAll("/", "__")}.bin`;
}

function assetUrl(relPath) {
  return new URL(relPath, siteBaseUrl).href;
}

function sendProgress(id, stage, detail = "") {
  self.postMessage({ type: "progress", id, stage, detail });
}

function safeUnlinkTree(FS, targetPath) {
  let stat;
  try {
    stat = FS.lstat(targetPath);
  } catch {
    return;
  }
  if (FS.isDir(stat.mode)) {
    for (const name of FS.readdir(targetPath)) {
      if (name === "." || name === "..") continue;
      safeUnlinkTree(FS, `${targetPath}/${name}`);
    }
    try {
      FS.rmdir(targetPath);
    } catch {
      // Ignore if mount point or non-empty.
    }
  } else {
    try {
      FS.unlink(targetPath);
    } catch {
      // Ignore.
    }
  }
}

function unmountList(FS, mountList) {
  for (let i = mountList.length - 1; i >= 0; i--) {
    const mp = mountList[i];
    try {
      FS.unmount(mp);
    } catch {
      // Ignore if already unmounted.
    }
  }
  mountList.length = 0;
}

export function resetWorkerMountState() {
  activeGameBaseMounts = [];
  activeGameCarsMounts = [];
  activeForzaMounts = [];
  lastGameBaseMountKey = null;
  lastGameCarsMountKey = null;
  lastForzaMountKey = null;
  lastMountedForzaPaths = [];
  lastMountedForzaByKind = { xiso: [], stfs: [], fh4_db: [], fh4_reader: [], fh4_cars: [] };
}

export function resetWorkerOpfsState() {
  lastOpfsMtimesText = null;
  lastOpfsEntryCount = 0;
  hasSyncedOpfs = false;
  lastDamageHostGen = -1;
  legacyDamageHostChecked = false;
  restoredBundleFingerprints.clear();
}

export function mountSignature(gameFiles, forzaFiles) {
  return `${buildGameMountSignature(gameFiles)}\0${buildForzaMountSignature(forzaFiles)}`;
}

function normalizeFileForMount(file, canonicalName) {
  if (file.name === canonicalName) return file;
  // Lazy wrapper preserving exact File.lastModified without copying file bytes.
  return new File([file], canonicalName, { lastModified: file.lastModified });
}

function isGameCarsRelPath(clean) {
  const low = clean.toLowerCase();
  return low === "dsfcars/cars" || low.startsWith("dsfcars/cars/");
}

async function mountGameGroup(FS, files, mountList) {
  const WORKERFS = FS.filesystems.WORKERFS;
  const dirHasSubdirs = new Set();
  const byDir = new Map();
  for (const item of files || []) {
    const clean = String(item.path).replaceAll("\\", "/").replace(/^\/+/, "");
    const parts = clean.split("/").filter(Boolean);
    if (!parts.length) continue;
    const baseName = parts.pop();
    const dirRel = parts.join("/");
    for (let i = 0; i < parts.length; i++) {
      dirHasSubdirs.add(parts.slice(0, i).join("/"));
    }
    if (!byDir.has(dirRel)) byDir.set(dirRel, []);
    byDir.get(dirRel).push({ baseName, file: item.file });
  }

  for (const [dirRel, entries] of byDir.entries()) {
    const mountPath = dirRel ? `/game/${dirRel}` : "/game";
    FS.mkdirTree(mountPath);
    if (dirHasSubdirs.has(dirRel)) {
      // Directory contains subdirectories (e.g. dsfcars/cars holds manager.json + <key>/):
      // copy small files directly into MEMFS so subdirs remain mountable/writable.
      for (const { baseName, file } of entries) {
        const buf = new Uint8Array(await file.arrayBuffer());
        FS.writeFile(`${mountPath}/${baseName}`, buf);
        const sec = Math.floor((file.lastModified || Date.now()) / 1000);
        try {
          FS.utime(`${mountPath}/${baseName}`, sec * 1000, sec * 1000);
        } catch {
          // Ignore utime failure on older builds.
        }
      }
    } else {
      const mountFiles = entries.map(({ baseName, file }) => normalizeFileForMount(file, baseName));
      FS.mount(WORKERFS, { files: mountFiles }, mountPath);
      mountList.push(mountPath);
    }
  }
}

async function mountGameFiles(FS, gameFiles) {
  const baseFiles = [];
  const carsFiles = [];
  for (const item of gameFiles || []) {
    const clean = String(item.path).replaceAll("\\", "/").replace(/^\/+/, "");
    if (isGameCarsRelPath(clean)) {
      carsFiles.push(item);
    } else {
      baseFiles.push(item);
    }
  }

  const baseSig = buildGameMountSignature(baseFiles);
  const carsSig = buildGameMountSignature(carsFiles);
  const baseChanged =
    baseSig !== lastGameBaseMountKey || (activeGameBaseMounts.length === 0 && baseFiles.length > 0);
  const carsChanged =
    baseChanged || carsSig !== lastGameCarsMountKey || (activeGameCarsMounts.length === 0 && carsFiles.length > 0);

  if (!baseChanged && !carsChanged) {
    return false;
  }

  if (baseChanged) {
    unmountList(FS, activeGameCarsMounts);
    unmountList(FS, activeGameBaseMounts);
    safeUnlinkTree(FS, "/game");
    FS.mkdirTree("/game");
    await mountGameGroup(FS, baseFiles, activeGameBaseMounts);
    lastGameBaseMountKey = baseSig;
    if (carsFiles.length > 0) {
      await mountGameGroup(FS, carsFiles, activeGameCarsMounts);
    }
    lastGameCarsMountKey = carsSig;
    return true;
  }

  // Only `/game/dsfcars/cars` changed (e.g. discover -> build -> applyManager): leave static
  // `/game/Install`, `/game/media`, `/game/Locale`, `/game/plugins` WORKERFS mounts untouched!
  unmountList(FS, activeGameCarsMounts);
  safeUnlinkTree(FS, "/game/dsfcars/cars");
  if (carsFiles.length > 0) {
    await mountGameGroup(FS, carsFiles, activeGameCarsMounts);
  }
  lastGameCarsMountKey = carsSig;
  return true;
}

const FH4_DECRYPTED_DB_PATH = "/repo/out/db/fh4_gamedb.slt";
const FH4_DECRYPTED_DB_STAMP_PATH = "/repo/out/db/fh4_gamedb.stamp.json";
const FH4_KEYS_BIN_PATH = "/repo/src/dsfforza/formats/fh4_gamedb_keys.bin";

function loadFh4KeyBundle(FS) {
  if (fh4KeyBundle) return fh4KeyBundle;
  const raw = FS.readFile(FH4_KEYS_BIN_PATH);
  fh4KeyBundle = parseFh4KeyBlob(raw);
  return fh4KeyBundle;
}

function fileExistsInFs(FS, path) {
  try {
    const st = FS.stat(path);
    return typeof FS.isFile === "function" ? FS.isFile(st.mode) : true;
  } catch {
    return false;
  }
}

async function ensureDecryptedFh4Db(FS, encryptedFile, id) {
  const stamp = {
    name: String(encryptedFile?.name || "gamedbRC.slt"),
    size: Number(encryptedFile?.size ?? -1),
    lastModified: Number(encryptedFile?.lastModified ?? -1),
  };
  if (fileExistsInFs(FS, FH4_DECRYPTED_DB_PATH) && fileExistsInFs(FS, FH4_DECRYPTED_DB_STAMP_PATH)) {
    try {
      const saved = JSON.parse(new TextDecoder().decode(FS.readFile(FH4_DECRYPTED_DB_STAMP_PATH)));
      if (saved && saved.name === stamp.name && saved.size === stamp.size && saved.lastModified === stamp.lastModified) {
        return FH4_DECRYPTED_DB_PATH;
      }
    } catch {
      // Fall through to decrypt.
    }
  }
  const kb = loadFh4KeyBundle(FS);
  const encBytes = new Uint8Array(await encryptedFile.arrayBuffer());
  if (!isEncryptedFh4GameDbHeader(encBytes.subarray(0, 36), encBytes.byteLength, kb)) {
    return null;
  }
  if (id !== null && id !== undefined) {
    sendProgress(id, "decrypt", "Decrypting Forza Horizon 4 database (cached after first run)...");
  }
  const plain = decryptFh4GameDb(encBytes, kb, {
    onProgress: (done, total) => {
      if (id !== null && id !== undefined) {
        sendProgress(id, "decrypt", `Decrypting Forza Horizon 4 database (${done}/${total})...`);
      }
    },
  });
  FS.mkdirTree("/repo/out/db");
  FS.writeFile(FH4_DECRYPTED_DB_PATH, plain);
  FS.writeFile(FH4_DECRYPTED_DB_STAMP_PATH, new TextEncoder().encode(JSON.stringify(stamp)));
  return FH4_DECRYPTED_DB_PATH;
}

async function mountForzaFiles(FS, forzaFiles, id = null) {
  const forzaSig = buildForzaMountSignature(forzaFiles);
  const cachedDbOk =
    !lastMountedForzaByKind.fh4_db.includes(FH4_DECRYPTED_DB_PATH) || fileExistsInFs(FS, FH4_DECRYPTED_DB_PATH);
  if (forzaSig === lastForzaMountKey && cachedDbOk && (activeForzaMounts.length > 0 || (forzaFiles || []).length === 0)) {
    return lastMountedForzaPaths.slice();
  }
  unmountList(FS, activeForzaMounts);
  safeUnlinkTree(FS, "/repo/assets");
  FS.mkdirTree("/repo/assets");

  const WORKERFS = FS.filesystems.WORKERFS;
  // Mount Forza ISOs, DLC STFS packs, FH4 SQLite DBs and optional reader under `/repo/assets/main/`
  // (and `extra_<N>/` on name collision). Mount FH4 `media/` archives lazily in flat WORKERFS
  // buckets under `/repo/assets/.fh4_raw/b<N>/` with MEMFS symlinks at `/repo/assets/fh4/<relPath>`
  // so nested directories like `media/cars/` + `media/cars/_library/` stay zero-copy.
  const mountedForzaPaths = [];
  const byKind = { xiso: [], stfs: [], fh4_db: [], fh4_reader: [], fh4_cars: [] };
  const usedNames = new Set();
  const rootBatch = [];
  let collisionIdx = 0;

  const fh4Buckets = [];
  const fh4Links = [];
  const fh4SeenRel = new Set();
  let encryptedFh4DbFile = null;

  for (const item of forzaFiles || []) {
    const file = item.file || item;
    if (item.kind === "fh4_db_encrypted") {
      if (!encryptedFh4DbFile) encryptedFh4DbFile = file;
      continue;
    }
    if (item.kind === "fh4_media" && item.relPath) {
      const cleanRel = String(item.relPath).replaceAll("\\", "/").replace(/^\/+/, "");
      if (!cleanRel || cleanRel.split("/").includes("..") || fh4SeenRel.has(cleanRel)) continue;
      if (cleanRel.toLowerCase() === "media/stripped/gamedbrc.slt") {
        if (!encryptedFh4DbFile) encryptedFh4DbFile = file;
        continue;
      }
      fh4SeenRel.add(cleanRel);
      const baseName = cleanRel.slice(cleanRel.lastIndexOf("/") + 1);
      const lowBase = baseName.toLowerCase();
      let bucketIdx = fh4Buckets.findIndex((b) => !b.names.has(lowBase));
      if (bucketIdx < 0) {
        bucketIdx = fh4Buckets.length;
        fh4Buckets.push({ names: new Set(), files: [] });
      }
      fh4Buckets[bucketIdx].names.add(lowBase);
      fh4Buckets[bucketIdx].files.push(normalizeFileForMount(file, baseName));
      fh4Links.push({
        target: `/repo/assets/.fh4_raw/b${bucketIdx}/${baseName}`,
        link: `/repo/assets/fh4/${cleanRel}`,
      });
      continue;
    }

    const name = file.name;
    const low = name.toLowerCase();
    let mountedPath;
    if (!usedNames.has(low)) {
      usedNames.add(low);
      rootBatch.push(file);
      mountedPath = `/repo/assets/main/${name}`;
    } else {
      const subDir = `/repo/assets/extra_${collisionIdx++}`;
      FS.mkdirTree(subDir);
      FS.mount(WORKERFS, { files: [file] }, subDir);
      activeForzaMounts.push(subDir);
      mountedPath = `${subDir}/${name}`;
    }
    mountedForzaPaths.push(mountedPath);
    if (item.kind && Object.hasOwn(byKind, item.kind)) {
      byKind[item.kind].push(mountedPath);
    }
  }

  if (rootBatch.length) {
    FS.mkdirTree("/repo/assets/main");
    FS.mount(WORKERFS, { files: rootBatch }, "/repo/assets/main");
    activeForzaMounts.push("/repo/assets/main");
  }

  if (fh4Links.length) {
    for (let i = 0; i < fh4Buckets.length; i++) {
      const rawDir = `/repo/assets/.fh4_raw/b${i}`;
      FS.mkdirTree(rawDir);
      FS.mount(WORKERFS, { files: fh4Buckets[i].files }, rawDir);
      activeForzaMounts.push(rawDir);
    }
    const madeDirs = new Set();
    for (const { target, link } of fh4Links) {
      const dir = link.slice(0, link.lastIndexOf("/"));
      if (!madeDirs.has(dir)) {
        FS.mkdirTree(dir);
        madeDirs.add(dir);
      }
      FS.symlink(target, link);
    }
    const carsDir = "/repo/assets/fh4/media/cars";
    if (madeDirs.has(carsDir)) {
      mountedForzaPaths.push(carsDir);
      byKind.fh4_cars.push(carsDir);
    }
  }

  if (byKind.fh4_db.length === 0 && encryptedFh4DbFile) {
    const decPath = await ensureDecryptedFh4Db(FS, encryptedFh4DbFile, id);
    if (decPath) {
      mountedForzaPaths.push(decPath);
      byKind.fh4_db.push(decPath);
    }
  }

  lastForzaMountKey = forzaSig;
  lastMountedForzaPaths = mountedForzaPaths.slice();
  lastMountedForzaByKind = byKind;
  return mountedForzaPaths;
}

/**
 * Mount user game files at `/game/...` and Forza disc/DLC files at `/repo/assets/...`
 * via Emscripten WORKERFS with independent mount signatures so remounting `/game`
 * (e.g. for `applyManager`) never unmounts or remounts `/forza` ISOs.
 */
export async function mountUserFiles(FS, gameFiles, forzaFiles, { preserveForza = false, progressId = null } = {}) {
  await mountGameFiles(FS, gameFiles);
  if (preserveForza || forzaFiles === null || forzaFiles === undefined) {
    return lastMountedForzaPaths.slice();
  }
  return mountForzaFiles(FS, forzaFiles, progressId);
}

// --- OPFS shared cache sync (packed bundles + parallel restore + mtime preservation) --------

async function getOpfsRoot(create = false) {
  if (typeof navigator === "undefined" || !navigator.storage || typeof navigator.storage.getDirectory !== "function") {
    return null;
  }
  try {
    const storageRoot = await navigator.storage.getDirectory();
    return await storageRoot.getDirectoryHandle(OPFS_ROOT_NAME, { create });
  } catch {
    return null;
  }
}

async function opfsEnsureDir(root, parts) {
  let cur = root;
  for (const p of parts) {
    cur = await cur.getDirectoryHandle(p, { create: true });
  }
  return cur;
}

async function opfsGetDir(root, parts) {
  let cur = root;
  for (const p of parts) {
    try {
      cur = await cur.getDirectoryHandle(p, { create: false });
    } catch {
      return null;
    }
  }
  return cur;
}

async function opfsWriteFile(root, relPath, bytes) {
  const parts = relPath.split("/").filter(Boolean);
  const name = parts.pop();
  const dir = await opfsEnsureDir(root, parts);
  const fh = await dir.getFileHandle(name, { create: true });
  if (typeof fh.createSyncAccessHandle === "function") {
    const sync = await fh.createSyncAccessHandle();
    try {
      sync.truncate(0);
      const written = sync.write(bytes, { at: 0 });
      if (typeof written === "number" && written !== bytes.byteLength) {
        try {
          sync.truncate(0);
        } catch {
          // Ignore cleanup error.
        }
        throw new Error(`OPFS short write for ${relPath}: wrote ${written} of ${bytes.byteLength} bytes`);
      }
      if (typeof sync.getSize === "function" && sync.getSize() !== bytes.byteLength) {
        try {
          sync.truncate(0);
        } catch {
          // Ignore cleanup error.
        }
        throw new Error(`OPFS size mismatch for ${relPath}: size ${sync.getSize()} != ${bytes.byteLength}`);
      }
    } finally {
      sync.close();
    }
  } else {
    const writable = await fh.createWritable();
    try {
      await writable.write(bytes);
      await writable.close();
    } catch (err) {
      if (typeof writable.abort === "function") {
        await writable.abort().catch(() => {});
      }
      throw err;
    }
  }
}

function hasMemfsFile(FS, path) {
  try {
    return FS.isFile(FS.stat(path).mode);
  } catch {
    return false;
  }
}

function parseOpfsMetaEntry(raw) {
  if (typeof raw === "number") {
    return { mtimeMs: raw, size: null, fingerprint: null };
  }
  if (raw && typeof raw === "object" && typeof raw.mtimeMs === "number") {
    return {
      mtimeMs: raw.mtimeMs,
      size: typeof raw.size === "number" ? raw.size : null,
      fingerprint: typeof raw.fingerprint === "string" ? raw.fingerprint : null,
    };
  }
  return null;
}

function isMemfsUpToDate(FS, target, mtimeMs, size) {
  try {
    const st = FS.stat(target);
    const sameMtime = st.mtime instanceof Date && Math.abs(st.mtime.getTime() - mtimeMs) < 1;
    const sameSize = size === null || st.size === size;
    return FS.isFile(st.mode) && sameMtime && sameSize;
  } catch {
    return false;
  }
}

function writeMemfsWithMtime(FS, target, bytes, mtimeMs) {
  const parent = target.slice(0, target.lastIndexOf("/"));
  if (parent) FS.mkdirTree(parent);
  FS.writeFile(target, bytes);
  if (typeof mtimeMs === "number" && Number.isFinite(mtimeMs)) {
    try {
      FS.utime(target, mtimeMs, mtimeMs);
    } catch {
      // Ignore.
    }
  }
}

function dirFingerprint(entries) {
  return entries.map((e) => `${e.rel}|${e.mtimeMs}|${e.size}`).join("\n");
}

function pruneDamageHostMemfs(FS, maxEntries = DAMAGE_HOST_MAX_ENTRIES) {
  const entries = [];
  listMemfsFilesRecursive(FS, `/repo/out/${DAMAGE_HOST_DIR}`, DAMAGE_HOST_DIR, entries);
  if (entries.length <= maxEntries) return 0;
  entries.sort((a, b) => (b.mtimeMs - a.mtimeMs) || a.rel.localeCompare(b.rel));
  let removed = 0;
  for (const doomed of entries.slice(maxEntries)) {
    try {
      FS.unlink(doomed.full);
      removed++;
    } catch {
      // Ignore.
    }
  }
  return removed;
}

async function restoreOpfsBundles(root, FS, mtimes) {
  const restoredDirs = new Set();
  const bundlesDir = await opfsGetDir(root, [OPFS_BUNDLES_DIR]);
  if (!bundlesDir) return restoredDirs;

  const bundleHandles = [];
  for await (const [name, handle] of bundlesDir.entries()) {
    if (handle.kind !== "file") continue;
    const dirRel = PACKED_BUNDLE_NAME_TO_DIR.get(name);
    if (!dirRel) continue;
    bundleHandles.push({ name, dirRel, handle, bundleRel: `${OPFS_BUNDLES_DIR}/${name}` });
  }

  await mapWithConcurrency(bundleHandles, OPFS_RESTORE_CONCURRENCY, async ({ name, dirRel, handle, bundleRel }) => {
    try {
      const meta = parseOpfsMetaEntry(mtimes[bundleRel]);
      const fpKey = meta?.fingerprint || (meta ? `${meta.mtimeMs}|${meta.size}` : null);
      if (fpKey && restoredBundleFingerprints.get(dirRel) === fpKey) {
        restoredDirs.add(dirRel);
        return;
      }
      const file = await handle.getFile();
      const bytes = new Uint8Array(await file.arrayBuffer());
      const decoded = decodeOpfsBundle(bytes);
      if (!decoded) {
        restoredBundleFingerprints.delete(dirRel);
        if (typeof bundlesDir.removeEntry === "function") {
          await bundlesDir.removeEntry(name).catch(() => {});
        }
        return;
      }
      FS.mkdirTree(`/repo/out/${dirRel}`);
      for (const entry of decoded) {
        const target = `/repo/out/${dirRel}/${entry.rel}`;
        if (isMemfsUpToDate(FS, target, entry.mtimeMs, entry.bytes.byteLength)) {
          continue;
        }
        writeMemfsWithMtime(FS, target, entry.bytes, entry.mtimeMs);
      }
      if (fpKey) restoredBundleFingerprints.set(dirRel, fpKey);
      restoredDirs.add(dirRel);
    } catch {
      // Invalidate cached fingerprint and fall back to any unpacked legacy files when unreadable.
      restoredBundleFingerprints.delete(dirRel);
      if (typeof bundlesDir.removeEntry === "function") {
        await bundlesDir.removeEntry(name).catch(() => {});
      }
    }
  });
  return restoredDirs;
}

function isInsideRestoredPackedDir(rel, restoredBundleDirs) {
  for (const dirRel of restoredBundleDirs) {
    if (rel === dirRel || rel.startsWith(`${dirRel}/`)) return true;
  }
  return false;
}

function isDamageHostPath(rel) {
  return rel === DAMAGE_HOST_DIR || rel.startsWith(`${DAMAGE_HOST_DIR}/`);
}

async function collectOpfsFiles(dirHandle, prefix, restoredBundleDirs, out, { excludeDamageHost = true } = {}) {
  for await (const [name, handle] of dirHandle.entries()) {
    if (!prefix && (name === MTIMES_FILE || name === OPFS_BUNDLES_DIR)) continue;
    const rel = prefix ? `${prefix}/${name}` : name;
    if (excludeDamageHost && isDamageHostPath(rel)) continue;
    if (isInsideRestoredPackedDir(rel, restoredBundleDirs)) continue;
    if (handle.kind === "directory") {
      await collectOpfsFiles(handle, rel, restoredBundleDirs, out, { excludeDamageHost });
    } else {
      out.push({ rel, handle });
    }
  }
}

async function migrateLegacyDamageHostBundle(root, mtimes = null) {
  if (legacyDamageHostChecked) return false;
  const bundleRel = opfsBundleRelPath(DAMAGE_HOST_DIR);
  const bundleName = `${DAMAGE_HOST_DIR.replaceAll("/", "__")}.bin`;
  const bundlesDir = await opfsGetDir(root, [OPFS_BUNDLES_DIR]);
  let bundleHandle = null;
  if (bundlesDir) {
    try {
      bundleHandle = await bundlesDir.getFileHandle(bundleName);
    } catch {
      bundleHandle = null;
    }
  }
  const hasMtimeKey = Boolean(mtimes && Object.prototype.hasOwnProperty.call(mtimes, bundleRel));
  if (!bundleHandle && !hasMtimeKey) {
    legacyDamageHostChecked = true;
    return false;
  }
  if (bundleHandle) {
    try {
      const file = await bundleHandle.getFile();
      const bytes = new Uint8Array(await file.arrayBuffer());
      const decoded = decodeOpfsBundle(bytes);
      if (decoded && decoded.length > 0) {
        await mapWithConcurrency(decoded, OPFS_WRITE_CONCURRENCY, async (entry) => {
          const rel = `${DAMAGE_HOST_DIR}/${entry.rel}`;
          const existing = await opfsGetFileSize(root, rel);
          if (existing === null) {
            await opfsWriteFile(root, rel, entry.bytes);
          }
        });
        await pruneDamageHostOpfs(root);
      }
    } catch {
      // Corrupt or unreadable legacy bundle: remove it below so it never blocks future boots.
    }
    if (typeof bundlesDir.removeEntry === "function") {
      await bundlesDir.removeEntry(bundleName).catch(() => {});
    }
  }
  // Remove legacy bundle key from .mtimes.json if present.
  let nextMtimes = mtimes;
  if (!nextMtimes) {
    try {
      const mf = await root.getFileHandle(MTIMES_FILE);
      nextMtimes = JSON.parse(await (await mf.getFile()).text());
    } catch {
      nextMtimes = null;
    }
  }
  if (nextMtimes && Object.prototype.hasOwnProperty.call(nextMtimes, bundleRel)) {
    delete nextMtimes[bundleRel];
    try {
      const text = JSON.stringify(nextMtimes, null, 1);
      await opfsWriteFile(root, MTIMES_FILE, new TextEncoder().encode(text));
    } catch {
      // Ignore if OPFS is read-only/unavailable.
    }
  }
  legacyDamageHostChecked = true;
  return true;
}

async function opfsWalkRestore(
  dirHandle,
  prefix,
  FS,
  mtimes,
  restoredBundleDirs = new Set(),
  requireCommittedMeta = false,
) {
  const fileTasks = [];
  await collectOpfsFiles(dirHandle, prefix, restoredBundleDirs, fileTasks, { excludeDamageHost: true });
  await mapWithConcurrency(fileTasks, OPFS_RESTORE_CONCURRENCY, async ({ rel, handle }) => {
    try {
      const target = `/repo/out/${rel}`;
      const meta = parseOpfsMetaEntry(mtimes[rel]);
      if (requireCommittedMeta && !meta) {
        return;
      }
      if (meta && isMemfsUpToDate(FS, target, meta.mtimeMs, meta.size)) {
        return;
      }
      const file = await handle.getFile();
      if (!meta && isMemfsUpToDate(FS, target, file.lastModified, file.size)) {
        return;
      }
      if (meta && meta.size !== null && file.size !== meta.size) {
        return;
      }
      const bytes = new Uint8Array(await file.arrayBuffer());
      writeMemfsWithMtime(FS, target, bytes, meta ? meta.mtimeMs : file.lastModified);
    } catch {
      // Skip unreadable cache entry.
    }
  });
}

export async function syncFromOpfs(FS, rootOverride = null) {
  const root = rootOverride || (await getOpfsRoot(false));
  if (!root) return 0;
  let mtimesText = null;
  let mtimes = {};
  try {
    const mf = await root.getFileHandle(MTIMES_FILE);
    mtimesText = await (await mf.getFile()).text();
    if (!rootOverride && hasSyncedOpfs && mtimesText === lastOpfsMtimesText) {
      return lastOpfsEntryCount;
    }
    mtimes = JSON.parse(mtimesText);
  } catch {
    if (!rootOverride && hasSyncedOpfs && lastOpfsMtimesText === null) {
      return lastOpfsEntryCount;
    }
    mtimes = {};
  }
  const migrated = await migrateLegacyDamageHostBundle(root, mtimes);
  if (migrated && mtimesText !== null) {
    mtimesText = JSON.stringify(mtimes, null, 1);
  }
  const restoredBundleDirs = await restoreOpfsBundles(root, FS, mtimes);
  await opfsWalkRestore(root, "", FS, mtimes, restoredBundleDirs, mtimesText !== null);
  if (!rootOverride) {
    lastOpfsMtimesText = mtimesText;
    lastOpfsEntryCount = Object.keys(mtimes).length;
    hasSyncedOpfs = true;
  }
  return Object.keys(mtimes).length;
}

function listMemfsFilesRecursive(FS, rootPath, basePrefix, out) {
  let stat;
  try {
    stat = FS.stat(rootPath);
  } catch {
    return;
  }
  if (!FS.isDir(stat.mode)) {
    out.push({
      rel: basePrefix,
      full: rootPath,
      mtimeMs: stat.mtime instanceof Date ? stat.mtime.getTime() : Date.now(),
      size: typeof stat.size === "number" ? stat.size : null,
    });
    return;
  }
  for (const name of FS.readdir(rootPath)) {
    if (name === "." || name === "..") continue;
    listMemfsFilesRecursive(FS, `${rootPath}/${name}`, basePrefix ? `${basePrefix}/${name}` : name, out);
  }
}

function snapshotDamageHostFiles(FS) {
  const entries = [];
  listMemfsFilesRecursive(FS, `/repo/out/${DAMAGE_HOST_DIR}`, DAMAGE_HOST_DIR, entries);
  return new Map(entries.map((e) => [e.rel, e]));
}

export async function syncDamageHostFromOpfs(FS, rootOverride = null) {
  const root = rootOverride || (await getOpfsRoot(false));
  if (!root) return 0;
  await migrateLegacyDamageHostBundle(root);
  const dhDir = await opfsGetDir(root, DAMAGE_HOST_DIR.split("/"));
  if (!dhDir) return 0;
  const fileTasks = [];
  await collectOpfsFiles(dhDir, DAMAGE_HOST_DIR, new Set(), fileTasks, { excludeDamageHost: false });
  let restored = 0;
  await mapWithConcurrency(fileTasks, OPFS_RESTORE_CONCURRENCY, async ({ rel, handle }) => {
    const target = `/repo/out/${rel}`;
    if (hasMemfsFile(FS, target)) return;
    try {
      const file = await handle.getFile();
      const bytes = new Uint8Array(await file.arrayBuffer());
      writeMemfsWithMtime(FS, target, bytes, file.lastModified);
      restored++;
    } catch {
      // Skip if locked by sibling worker currently writing it.
    }
  });
  pruneDamageHostMemfs(FS);
  return restored;
}

async function pruneDamageHostOpfs(root, maxEntries = DAMAGE_HOST_MAX_ENTRIES) {
  const dhDir = await opfsGetDir(root, DAMAGE_HOST_DIR.split("/"));
  if (!dhDir) return 0;
  const entries = [];
  const walk = async (dirHandle, relPrefix) => {
    for await (const [name, handle] of dirHandle.entries()) {
      const rel = relPrefix ? `${relPrefix}/${name}` : name;
      if (handle.kind === "directory") {
        await walk(handle, rel);
      } else {
        try {
          const f = await handle.getFile();
          entries.push({ dirHandle, name, rel, mtimeMs: f.lastModified || 0 });
        } catch {
          // Ignore locked sibling file.
        }
      }
    }
  };
  await walk(dhDir, "");
  if (entries.length <= maxEntries) return 0;
  entries.sort((a, b) => (b.mtimeMs - a.mtimeMs) || a.rel.localeCompare(b.rel));
  let removed = 0;
  for (const doomed of entries.slice(maxEntries)) {
    try {
      if (typeof doomed.dirHandle.removeEntry === "function") {
        await doomed.dirHandle.removeEntry(doomed.name);
        removed++;
      }
    } catch {
      // Ignore.
    }
  }
  return removed;
}

export async function syncNewDamageHostFilesToOpfs(FS, beforeMap, rootOverride = null) {
  const afterMap = snapshotDamageHostFiles(FS);
  const created = [];
  for (const [rel, entry] of afterMap.entries()) {
    const prev = beforeMap.get(rel);
    if (!prev || prev.mtimeMs !== entry.mtimeMs || prev.size !== entry.size) {
      created.push(entry);
    }
  }
  if (!created.length) {
    pruneDamageHostMemfs(FS);
    return 0;
  }
  const root = rootOverride || (await getOpfsRoot(true));
  if (!root) {
    pruneDamageHostMemfs(FS);
    return 0;
  }
  let written = 0;
  await mapWithConcurrency(created, OPFS_WRITE_CONCURRENCY, async (entry) => {
    try {
      const bytes = FS.readFile(entry.full);
      await opfsWriteFile(root, entry.rel, bytes);
      written++;
    } catch {
      // Content-addressed key: if a sibling worker holds an exclusive lock on the same host file, skip cleanly.
    }
  });
  await pruneDamageHostOpfs(root);
  pruneDamageHostMemfs(FS);
  return written;
}

async function opfsGetFileSize(root, relPath) {
  const parts = relPath.split("/").filter(Boolean);
  const name = parts.pop();
  const dir = await opfsGetDir(root, parts);
  if (!dir) return null;
  try {
    const fh = await dir.getFileHandle(name);
    const file = await fh.getFile();
    return typeof file.size === "number" ? file.size : null;
  } catch {
    return null;
  }
}

async function syncPackedDirToOpfs(root, FS, dirRel, mtimes) {
  const entries = [];
  listMemfsFilesRecursive(FS, `/repo/out/${dirRel}`, "", entries);
  if (!entries.length) return null;
  entries.sort((a, b) => a.rel.localeCompare(b.rel));
  const fp = dirFingerprint(entries);
  const bundleRel = opfsBundleRelPath(dirRel);
  const prev = parseOpfsMetaEntry(mtimes[bundleRel]);
  if (prev && prev.fingerprint === fp) {
    const existingSize = await opfsGetFileSize(root, bundleRel);
    if (existingSize !== null && (prev.size === null || existingSize === prev.size)) {
      return null;
    }
  }
  const bundleEntries = entries.map((e) => ({
    rel: e.rel,
    mtimeMs: e.mtimeMs,
    bytes: FS.readFile(e.full),
  }));
  const bundleBytes = encodeOpfsBundle(bundleEntries);
  await opfsWriteFile(root, bundleRel, bundleBytes);
  const metaEntry = {
    mtimeMs: Date.now(),
    size: bundleBytes.byteLength,
    fingerprint: fp,
    entryCount: entries.length,
  };
  mtimes[bundleRel] = metaEntry;
  restoredBundleFingerprints.set(dirRel, fp);
  return { [bundleRel]: metaEntry };
}

export async function syncToOpfs(FS, rootOverride = null) {
  const root = rootOverride || (await getOpfsRoot(true));
  if (!root) return 0;

  let mtimes = {};
  try {
    const mf = await root.getFileHandle(MTIMES_FILE);
    mtimes = JSON.parse(await (await mf.getFile()).text());
  } catch {
    mtimes = {};
  }

  const toSync = [];
  for (const rel of SHARED_CACHE_FILES) {
    const full = `/repo/out/${rel}`;
    try {
      const st = FS.stat(full);
      if (FS.isFile(st.mode)) {
        toSync.push({
          rel,
          full,
          mtimeMs: st.mtime instanceof Date ? st.mtime.getTime() : Date.now(),
          size: typeof st.size === "number" ? st.size : null,
        });
      }
    } catch {
      // Absent.
    }
  }
  pruneDamageHostMemfs(FS);
  for (const dirRel of SHARED_CACHE_DIRS) {
    if (PACKED_CACHE_DIR_SET.has(dirRel)) continue;
    listMemfsFilesRecursive(FS, `/repo/out/${dirRel}`, dirRel, toSync);
  }

  // Also persist merged FM4 DLC gamedbs under `/repo/out/cache/fm4/dlc-*`.
  try {
    const fm4Dir = "/repo/out/cache/fm4";
    for (const name of FS.readdir(fm4Dir)) {
      if (name.startsWith("dlc-")) {
        listMemfsFilesRecursive(FS, `${fm4Dir}/${name}`, `cache/fm4/${name}`, toSync);
      }
    }
  } catch {
    // Absent.
  }

  const pendingFiles = [];
  for (const entry of toSync) {
    const prev = parseOpfsMetaEntry(mtimes[entry.rel]);
    if (prev && prev.mtimeMs === entry.mtimeMs && prev.size !== null && prev.size === entry.size) {
      continue;
    }
    pendingFiles.push(entry);
  }
  let written = 0;
  if (pendingFiles.length > 0) {
    await mapWithConcurrency(pendingFiles, OPFS_WRITE_CONCURRENCY, async (entry) => {
      const bytes = FS.readFile(entry.full);
      await opfsWriteFile(root, entry.rel, bytes);
      mtimes[entry.rel] = { mtimeMs: entry.mtimeMs, size: bytes.byteLength };
      written++;
    });
  }

  await mapWithConcurrency(PACKED_CACHE_DIRS, OPFS_WRITE_CONCURRENCY, async (dirRel) => {
    const res = await syncPackedDirToOpfs(root, FS, dirRel, mtimes);
    if (res) written++;
  });

  if (written > 0) {
    const mtimesText = JSON.stringify(mtimes, null, 1);
    await opfsWriteFile(root, MTIMES_FILE, new TextEncoder().encode(mtimesText));
    if (!rootOverride) {
      lastOpfsMtimesText = mtimesText;
      lastOpfsEntryCount = Object.keys(mtimes).length;
      hasSyncedOpfs = true;
    }
  }
  return written;
}

export async function syncSubsetToOpfsNoMtimes(FS, cacheFiles = [], cacheDirs = [], rootOverride = null) {
  const root = rootOverride || (await getOpfsRoot(true));
  if (!root) {
    throw new Error("OPFS storage became unavailable while saving prewarm task caches");
  }
  const metaUpdates = {};
  const looseTasks = [];
  for (const rel of cacheFiles) {
    const full = `/repo/out/${rel}`;
    try {
      const st = FS.stat(full);
      if (!FS.isFile(st.mode)) continue;
      looseTasks.push({
        rel,
        full,
        mtimeMs: st.mtime instanceof Date ? st.mtime.getTime() : Date.now(),
      });
    } catch {
      // Absent in MEMFS.
    }
  }
  const packedDirs = [];
  for (const dirRel of cacheDirs) {
    if (PACKED_CACHE_DIR_SET.has(dirRel)) {
      packedDirs.push(dirRel);
    } else {
      const entries = [];
      listMemfsFilesRecursive(FS, `/repo/out/${dirRel}`, dirRel, entries);
      looseTasks.push(...entries);
    }
  }
  await mapWithConcurrency(looseTasks, OPFS_WRITE_CONCURRENCY, async (entry) => {
    const bytes = FS.readFile(entry.full);
    // Propagate OPFS persistence failures (e.g. short write / quota error) rather than treating as absent.
    await opfsWriteFile(root, entry.rel, bytes);
    metaUpdates[entry.rel] = { mtimeMs: entry.mtimeMs, size: bytes.byteLength };
  });
  await mapWithConcurrency(packedDirs, OPFS_WRITE_CONCURRENCY, async (dirRel) => {
    const res = await syncPackedDirToOpfs(root, FS, dirRel, {});
    if (res) Object.assign(metaUpdates, res);
  });
  return metaUpdates;
}

export async function mergeOpfsMeta(FS, metaUpdates = {}, rootOverride = null) {
  const keys = Object.keys(metaUpdates || {});
  // Require an existing OPFS root when committing metadata so a cleared cache directory is
  // never silently recreated as an empty folder with dangling metadata entries.
  const root = rootOverride || (await getOpfsRoot(false));
  if (!root) {
    if (keys.length > 0) {
      throw new Error("OPFS cache root disappeared before committing shared cache metadata");
    }
    return 0;
  }
  for (const rel of keys) {
    const meta = parseOpfsMetaEntry(metaUpdates[rel]);
    const actualSize = await opfsGetFileSize(root, rel);
    if (actualSize === null || (meta && meta.size !== null && actualSize !== meta.size)) {
      throw new Error(`OPFS task output missing or truncated before metadata commit: ${rel}`);
    }
  }
  let mtimes = {};
  try {
    const mf = await root.getFileHandle(MTIMES_FILE);
    mtimes = JSON.parse(await (await mf.getFile()).text());
  } catch {
    mtimes = {};
  }
  if (keys.length > 0) {
    Object.assign(mtimes, metaUpdates);
    const mtimesText = JSON.stringify(mtimes, null, 1);
    await opfsWriteFile(root, MTIMES_FILE, new TextEncoder().encode(mtimesText));
    lastOpfsMtimesText = null; // Force this worker to pull sibling workers' newly written entries below.
  }
  await syncFromOpfs(FS, rootOverride);
  return keys.length;
}

async function clearOpfsCache() {
  resetWorkerOpfsState();
  if (py) {
    try {
      py.runPython("import worker_py; worker_py.clear_caches()");
    } catch {
      // Ignore if worker_py wasn't imported yet.
    }
  }
  if (py?.FS) {
    safeUnlinkTree(py.FS, "/repo/out/cache");
    safeUnlinkTree(py.FS, "/repo/out/db");
    safeUnlinkTree(py.FS, "/repo/out/lua-src");
    py.FS.mkdirTree("/repo/out/cache");
  }
  if (typeof navigator === "undefined" || !navigator.storage || typeof navigator.storage.getDirectory !== "function") {
    return false;
  }
  try {
    const storageRoot = await navigator.storage.getDirectory();
    await storageRoot.removeEntry(OPFS_ROOT_NAME, { recursive: true });
    return true;
  } catch {
    return false;
  }
}

// --- Initialization -------------------------------------------------------------------------

async function initPyodide(id, { manifest, baseUrl }) {
  if (py) {
    return { ok: true, runtime: runtimeInfo };
  }
  manifestData = manifest;
  siteBaseUrl = baseUrl;

  const pyCfg = manifest?.pyodide || {};
  const indexURL = pyCfg.indexURL || "https://cdn.jsdelivr.net/pyodide/v0.27.5/full/";
  runtimeInfo.pyodideVersion = pyCfg.version || "unknown";

  // Prefetch static converter assets and XMA WASM decoder in parallel with Pyodide boot.
  const zipRel = manifest?.assets?.dsfforza_zip || "assets/dsfforza.zip";
  const zipPromise = fetch(assetUrl(zipRel))
    .then(async (res) => {
      if (!res.ok) throw new Error(`Failed to fetch ${zipRel}: HTTP ${res.status}`);
      return { ok: true, bytes: new Uint8Array(await res.arrayBuffer()) };
    })
    .catch((err) => ({ ok: false, err }));
  const workerPyPromise = fetch(new URL("./worker_py.py", import.meta.url).href)
    .then(async (res) => {
      if (!res.ok) throw new Error(`Failed to fetch worker_py.py: HTTP ${res.status}`);
      return { ok: true, bytes: new Uint8Array(await res.arrayBuffer()) };
    })
    .catch((err) => ({ ok: false, err }));
  const accelSoPromise = manifest?.assets?.accel_so
    ? fetch(assetUrl(manifest.assets.accel_so))
        .then(async (res) => (res.ok ? { ok: true, bytes: new Uint8Array(await res.arrayBuffer()) } : { ok: false, status: res.status }))
        .catch((err) => ({ ok: false, error: err }))
    : null;
  const accelStampPromise =
    manifest?.assets?.accel_so && manifest?.assets?.accel_stamp
      ? fetch(assetUrl(manifest.assets.accel_stamp))
          .then(async (res) => (res.ok ? new Uint8Array(await res.arrayBuffer()) : null))
          .catch(() => null)
      : null;
  xmaConfig =
    manifest?.assets?.xma_decode && manifest?.assets?.xma_mjs
      ? {
          decodeUrl: assetUrl(manifest.assets.xma_decode),
          moduleUrl: assetUrl(manifest.assets.xma_mjs),
          wasmUrl: manifest.assets.xma_wasm ? assetUrl(manifest.assets.xma_wasm) : null,
        }
      : null;
  xmaDecoderLoaded = false;
  xmaDecoderPromise = null;

  sendProgress(id, "boot", `Loading Pyodide ${runtimeInfo.pyodideVersion}...`);
  const { loadPyodide } = await import(new URL("pyodide.mjs", indexURL).href);
  const instance = await loadPyodide({
    indexURL,
    stdout: (line) => self.postMessage({ type: "log", id, stream: "stdout", line }),
    stderr: (line) => self.postMessage({ type: "log", id, stream: "stderr", line }),
  });

  sendProgress(id, "packages", "Loading NumPy, Pillow...");
  await instance.loadPackage(["numpy", "pillow"]);

  const FS = instance.FS;
  FS.mkdirTree("/repo/web");
  FS.mkdirTree("/repo/out/cache");
  FS.mkdirTree("/repo/out/accel");
  FS.mkdirTree("/tmp");

  sendProgress(id, "bundle", `Unpacking ${zipRel}...`);
  const [zipRes, workerPyRes] = await Promise.all([zipPromise, workerPyPromise]);
  if (!zipRes.ok) throw zipRes.err;
  if (!workerPyRes.ok) throw workerPyRes.err;
  FS.writeFile("/repo/web/worker_py.py", workerPyRes.bytes);

  sendProgress(id, "unpack", "Unpacking converter bundle into /repo...");
  const unpackedFast = unpackStoredZipToFs(FS, zipRes.bytes, "/repo");
  if (!unpackedFast) {
    FS.writeFile("/tmp/dsfforza.zip", zipRes.bytes);
  }
  instance.runPython(`
import sys, types
${unpackedFast ? "" : 'import zipfile\nwith zipfile.ZipFile("/tmp/dsfforza.zip") as z:\n    z.extractall("/repo")\n'}for p in ("/repo/src", "/repo/web"):
    if p not in sys.path:
        sys.path.insert(0, p)
# Single-threaded WASM has no native BLAS threadpool; register a pure-Python no-op stub before dsfforza imports.
if "threadpoolctl" not in sys.modules:
    class _NoOpLimits:
        def __init__(self, limits=None, user_api=None):
            self.limits = limits
            self.user_api = user_api
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def restore_original_limits(self): return None
        def unregister(self): return None
    _tpc = types.ModuleType("threadpoolctl")
    _tpc.threadpool_limits = _NoOpLimits
    _tpc.threadpool_info = list
    sys.modules["threadpoolctl"] = _tpc
`);
  if (!unpackedFast) {
    try {
      FS.unlink("/tmp/dsfforza.zip");
    } catch {
      // Ignore.
    }
  }

  // Optional C++17 WASM accelerator (`dsff_accel.so`).
  if (accelSoPromise) {
    sendProgress(id, "accel", "Loading WASM accelerator (dsff_accel.so)...");
    try {
      const [soRes, stampBytes] = await Promise.all([accelSoPromise, accelStampPromise]);
      if (soRes.ok) {
        FS.writeFile("/repo/out/accel/dsff_accel.so", soRes.bytes);
        if (stampBytes) {
          FS.writeFile("/repo/out/accel/dsff_accel.wasm.build.json", stampBytes);
        }
        await instance._module.loadDynamicLibrary("/repo/out/accel/dsff_accel.so", {
          loadAsync: true,
          global: false,
          nodelete: true,
          fs: FS,
        });
        runtimeInfo.accel = "loaded";
      } else if (soRes.error) {
        runtimeInfo.accel = `fallback (${soRes.error?.message || soRes.error})`;
      } else {
        runtimeInfo.accel = `http-${soRes.status}`;
      }
    } catch (err) {
      runtimeInfo.accel = `fallback (${err?.message || err})`;
    }
  } else {
    runtimeInfo.accel = "not-bundled";
  }

  // Defer WASM XMA2/FSB4 decoder instantiation until the first `buildCar` call so discover/prewarm/applyManager boot faster.
  runtimeInfo.xmaWasm = Boolean(xmaConfig);

  sendProgress(id, "cache", "Restoring shared caches from OPFS...");
  await syncFromOpfs(FS);

  py = instance;
  return { ok: true, runtime: runtimeInfo };
}

async function ensureXmaDecoder(id) {
  if (xmaDecoderLoaded || !xmaConfig) {
    return runtimeInfo.xmaWasm;
  }
  if (!xmaDecoderPromise) {
    sendProgress(id, "xma", "Loading WASM XMA2 audio decoder...");
    xmaDecoderPromise = (async () => {
      try {
        const decodeMod = await import(xmaConfig.decodeUrl);
        const decoder = await decodeMod.createFsbDecoder({
          moduleUrl: xmaConfig.moduleUrl,
          moduleArgs: xmaConfig.wasmUrl
            ? {
                locateFile(fname) {
                  return fname.endsWith(".wasm") ? xmaConfig.wasmUrl : new URL(fname, xmaConfig.moduleUrl).href;
                },
              }
            : {},
        });
        if (decoder && py) {
          py.registerJsModule("dsff_xma", {
            decodeFsbBank: (fsbBytes) => decoder.decodeFsbBank(fsbBytes),
            decodeFsbSubsong: (fsbBytes, idx) => decoder.decodeFsbSubsong(fsbBytes, idx),
          });
          runtimeInfo.xmaWasm = true;
        } else {
          runtimeInfo.xmaWasm = false;
        }
      } catch {
        runtimeInfo.xmaWasm = false;
      }
      xmaDecoderLoaded = true;
      return runtimeInfo.xmaWasm;
    })();
  }
  return xmaDecoderPromise;
}

// --- Task handlers --------------------------------------------------------------------------

async function handleDiscover(id, payload) {
  sendProgress(id, "mount", "Mounting game folder and Forza sources...");
  await syncFromOpfs(py.FS);
  const mountedForza = await mountUserFiles(py.FS, payload.gameFiles, payload.forzaFiles, { progressId: id });

  sendProgress(id, "discover", "Extracting game data and scanning Forza discs...");
  py.globals.set("_dsff_forza_files", py.toPy(mountedForza));
  const jsonResult = py.runPython(`
import json, worker_py
res = worker_py.discover("/game", list(_dsff_forza_files), "/repo/out/cache")
json.dumps(res)
`);
  py.globals.delete("_dsff_forza_files");

  sendProgress(id, "cache", "Saving derived game data to OPFS...");
  await syncToOpfs(py.FS);
  const parsed = JSON.parse(jsonResult);
  if (parsed?.runtime && xmaConfig && !xmaDecoderLoaded) {
    parsed.runtime.xma_wasm = true;
  }
  return parsed;
}

async function handlePrewarm(id, payload) {
  sendProgress(id, "mount", "Mounting game folder and Forza sources...");
  await syncFromOpfs(py.FS);
  const mountedForza = await mountUserFiles(py.FS, payload.gameFiles, payload.forzaFiles, { progressId: id });

  sendProgress(id, "prewarm", "Building shared caches (hosts, fleet, sound banks, glass, backdrop)...");
  py.globals.set("_dsff_forza_files", py.toPy(mountedForza));
  py.globals.set("_dsff_include_backdrop", payload.includeBackdrop !== false);
  const jsonResult = py.runPython(`
import json, worker_py
res = worker_py.prewarm(
    "/game",
    list(_dsff_forza_files),
    "/repo/out/cache",
    include_backdrop=bool(_dsff_include_backdrop),
)
json.dumps(res)
`);
  py.globals.delete("_dsff_forza_files");
  py.globals.delete("_dsff_include_backdrop");

  sendProgress(id, "cache", "Persisting shared caches to OPFS...");
  const opfsRoot = await getOpfsRoot(true);
  const opfsAvailable = Boolean(opfsRoot);
  if (opfsAvailable) {
    await syncToOpfs(py.FS);
  }
  return { ...JSON.parse(jsonResult), opfsAvailable, mountedForza, mountedByKind: lastMountedForzaByKind };
}

async function handlePrepareBuild(id, payload) {
  sendProgress(id, "mount", "Mounting game folder and Forza sources for build slot...");
  await syncFromOpfs(py.FS);
  const mountedForza = await mountUserFiles(py.FS, payload.gameFiles, payload.forzaFiles, { progressId: id });
  return { ok: true, mountedForza, mountedByKind: lastMountedForzaByKind };
}

function pushTransferableBuffer(transfer, seen, arr) {
  if (
    arr instanceof Uint8Array &&
    arr.byteOffset === 0 &&
    arr.byteLength === arr.buffer.byteLength &&
    !seen.has(arr.buffer)
  ) {
    seen.add(arr.buffer);
    transfer.push(arr.buffer);
  }
}

async function handlePrewarmPlan(id, payload) {
  sendProgress(id, "mount", "Mounting game folder and Forza sources...");
  await syncFromOpfs(py.FS);
  const mountedForza = await mountUserFiles(py.FS, payload.gameFiles, payload.forzaFiles, { progressId: id });

  sendProgress(id, "prewarm", "Preparing shared game data and checking cache status...");
  py.globals.set("_dsff_forza_files", py.toPy(mountedForza));
  py.globals.set("_dsff_include_backdrop", payload.includeBackdrop !== false);
  const jsonResult = py.runPython(`
import json, worker_py
res = worker_py.prewarm_plan(
    "/game",
    list(_dsff_forza_files),
    "/repo/out/cache",
    include_backdrop=bool(_dsff_include_backdrop),
)
json.dumps(res)
`);
  py.globals.delete("_dsff_forza_files");
  py.globals.delete("_dsff_include_backdrop");

  const opfsRoot = await getOpfsRoot(true);
  const opfsAvailable = Boolean(opfsRoot);
  if (opfsAvailable) {
    await syncToOpfs(py.FS);
  }
  return { ...JSON.parse(jsonResult), opfsAvailable, mountedForza, mountedByKind: lastMountedForzaByKind };
}

async function handlePrewarmTask(id, payload) {
  const { task } = payload;
  sendProgress(id, "prewarm", `Building cache (${task})...`);
  py.globals.set("_dsff_forza_files", py.toPy(lastMountedForzaPaths));
  py.globals.set("_dsff_prewarm_task", String(task));
  const jsonResult = py.runPython(`
import json, worker_py
res = worker_py.prewarm_task("/game", list(_dsff_forza_files), "/repo/out/cache", str(_dsff_prewarm_task))
json.dumps(res)
`);
  py.globals.delete("_dsff_forza_files");
  py.globals.delete("_dsff_prewarm_task");

  const res = JSON.parse(jsonResult);
  const opfsMeta = await syncSubsetToOpfsNoMtimes(py.FS, res.cache_files || [], res.cache_dirs || []);
  return { ...res, opfsMeta };
}

async function handleBackdropPrepare(id) {
  sendProgress(id, "prewarm", "Preparing vanilla backdrop pictures...");
  const proxy = py.runPython(`
import json, worker_py
res = worker_py.backdrop_prepare("/game", "/repo/out/cache", include_dds=False)
obs_car = res.pop("obs_car_bits", None)
obs_valid = res.pop("obs_valid_bits", None)
(json.dumps(res), obs_car, obs_valid)
`);

  let metaJson;
  let obsCarBits = null;
  let obsValidBits = null;
  try {
    metaJson = proxy.get(0);
    const takeBytes = (idx) => {
      const raw = proxy.get(idx);
      if (!raw) return null;
      const arr = raw.toJs({ create_proxies: false });
      raw.destroy?.();
      return arr;
    };
    obsCarBits = takeBytes(1);
    obsValidBits = takeBytes(2);
  } finally {
    proxy.destroy?.();
  }

  const meta = JSON.parse(metaJson);
  const transfer = [];
  const seen = new Set();
  pushTransferableBuffer(transfer, seen, obsCarBits);
  pushTransferableBuffer(transfer, seen, obsValidBits);
  return {
    result: {
      ...meta,
      obs_car_bits: obsCarBits,
      obs_valid_bits: obsValidBits,
    },
    transfer,
  };
}

export async function handleBackdropChunk(id, payload, pyOverride = null) {
  const pyRt = pyOverride || py;
  const {
    indices,
    sids_list,
    dds_blob,
    dds_lengths,
    glyph_bits,
    obs_car_bits,
    obs_valid_bits,
    width,
    height,
    ref_rgb_bytes,
    ref_known_bytes,
    ref_id,
  } = payload;
  sendProgress(id, "prewarm", `Fitting ${indices.length} vanilla backdrop silhouettes...`);
  const hasObs = obs_car_bits != null && obs_valid_bits != null;
  const hasRefRgb = ref_rgb_bytes != null;
  const hasRefKnown = ref_known_bytes != null;
  pyRt.globals.set(
    "_dsff_bd_meta",
    JSON.stringify({
      indices,
      sids_list,
      dds_lengths: dds_lengths ?? null,
      width,
      height,
      ref_id: ref_id ?? null,
      has_obs: hasObs,
      has_ref_rgb: hasRefRgb,
      has_ref_known: hasRefKnown,
    }),
  );
  // Pass undefined (not null) when omitted so Pyodide binds Python None rather than pyodide.ffi.jsnull.
  pyRt.globals.set("_dsff_bd_dds", hasObs ? undefined : dds_blob);
  pyRt.globals.set("_dsff_bd_glyphs", hasObs ? undefined : glyph_bits);
  pyRt.globals.set("_dsff_bd_obs_car", hasObs ? obs_car_bits : undefined);
  pyRt.globals.set("_dsff_bd_obs_valid", hasObs ? obs_valid_bits : undefined);
  pyRt.globals.set("_dsff_bd_ref_rgb", hasRefRgb ? ref_rgb_bytes : undefined);
  pyRt.globals.set("_dsff_bd_ref_known", hasRefKnown ? ref_known_bytes : undefined);

  let proxy;
  try {
    proxy = pyRt.runPython(`
import json, worker_py
meta = json.loads(_dsff_bd_meta)
if meta["has_obs"]:
    res = worker_py.backdrop_chunk(
        "/game",
        "/repo/out/cache",
        meta["indices"],
        meta["sids_list"],
        None,
        None,
        None,
        int(meta["width"]),
        int(meta["height"]),
        ref_id=meta["ref_id"],
        obs_car_bits=_dsff_bd_obs_car.to_bytes(),
        obs_valid_bits=_dsff_bd_obs_valid.to_bytes(),
    )
else:
    res = worker_py.backdrop_chunk(
        "/game",
        "/repo/out/cache",
        meta["indices"],
        meta["sids_list"],
        _dsff_bd_dds.to_bytes(),
        meta["dds_lengths"],
        _dsff_bd_glyphs.to_bytes(),
        int(meta["width"]),
        int(meta["height"]),
        ref_rgb_bytes=_dsff_bd_ref_rgb.to_bytes() if meta["has_ref_rgb"] else None,
        ref_known_bytes=_dsff_bd_ref_known.to_bytes() if meta["has_ref_known"] else None,
        ref_id=meta["ref_id"],
    )
packed = res.pop("packed_masks", None)
(json.dumps(res), packed)
`);
  } finally {
    pyRt.globals.delete("_dsff_bd_meta");
    pyRt.globals.delete("_dsff_bd_dds");
    pyRt.globals.delete("_dsff_bd_glyphs");
    pyRt.globals.delete("_dsff_bd_obs_car");
    pyRt.globals.delete("_dsff_bd_obs_valid");
    pyRt.globals.delete("_dsff_bd_ref_rgb");
    pyRt.globals.delete("_dsff_bd_ref_known");
  }

  let metaJson;
  let packedMasks = null;
  try {
    metaJson = proxy.get(0);
    const raw = proxy.get(1);
    if (raw) {
      packedMasks = raw.toJs({ create_proxies: false });
      raw.destroy?.();
    }
  } finally {
    proxy.destroy?.();
  }

  const meta = JSON.parse(metaJson);
  const transfer = [];
  pushTransferableBuffer(transfer, new Set(), packedMasks);
  return {
    result: { ...meta, packed_masks: packedMasks },
    transfer,
  };
}

async function handleBackdropFinalize(id, payload) {
  sendProgress(id, "prewarm", "Finalizing backdrop-v3 median...");
  py.globals.set("_dsff_bdf_meta", JSON.stringify({ indices: payload.indices, recalls: payload.recalls }));
  py.globals.set("_dsff_bdf_masks", payload.packed_masks);
  let jsonResult;
  try {
    jsonResult = py.runPython(`
import json, worker_py
meta = json.loads(_dsff_bdf_meta)
res = worker_py.backdrop_finalize(meta["indices"], meta["recalls"], _dsff_bdf_masks.to_bytes())
json.dumps(res)
`);
  } finally {
    py.globals.delete("_dsff_bdf_meta");
    py.globals.delete("_dsff_bdf_masks");
  }
  sendProgress(id, "cache", "Persisting backdrop-v3 to OPFS...");
  await syncToOpfs(py.FS);
  return JSON.parse(jsonResult);
}

async function handleBackdropAbort() {
  py.runPython("import worker_py; worker_py.backdrop_abort()");
  return { ok: true };
}

// An isolated, read-only WORKERFS mount keeps the vanilla archive lazy and
// leaves the converter's current game, sources and build caches undisturbed.
export async function previewModel(runtime, { vanilla, car, packaged, cockpit }) {
  let title = null;
  if (packaged) {
    const bytes = await car.arrayBuffer();
    const member = readStoredZipMember(bytes, "car.sp");
    title = packageCarTitle(bytes);
    if (!member) throw new Error("No car.sp in this package.");
    car = new File([member], "car.sp");
  }
  const { FS } = runtime;
  const path = "/preview";
  FS.mkdirTree(path);
  const files = [normalizeFileForMount(vanilla, "dngvehicles.sp"), normalizeFileForMount(car, "car.sp")];
  FS.mount(FS.filesystems.WORKERFS, { files }, path);
  let proxy;
  try {
    proxy = runtime.runPython(`
from pathlib import Path
from dsfforza.game import model_preview
model_preview.pack(Path("/preview/dngvehicles.sp"), Path("/preview/car.sp"), cockpit=${cockpit ? "True" : "False"})
`);
    return { bytes: proxy.toJs({ create_proxies: false }), title };
  } finally {
    proxy?.destroy();
    FS.unmount(path);
  }
}

async function handleBuildCar(id, payload) {
  const { job, damageHostGen } = payload;
  await ensureXmaDecoder(id);
  sendProgress(id, "convert", `Converting ${job.media}...`);

  // Pick up any damage-host cache files written mid-build by sibling workers.
  // Skip the OPFS directory walk when no sibling has written a new damage-host entry since our last sync.
  if (typeof damageHostGen !== "number" || damageHostGen !== lastDamageHostGen) {
    await syncDamageHostFromOpfs(py.FS);
    if (typeof damageHostGen === "number") {
      lastDamageHostGen = damageHostGen;
    }
  }
  const damageBefore = snapshotDamageHostFiles(py.FS);

  py.globals.set("_dsff_job_json", JSON.stringify(job));
  const proxy = py.runPython(`
import json, worker_py
job = json.loads(_dsff_job_json)
res = worker_py.build_car(job)
dsfcar_bytes = res.pop("dsfcar_bytes", None)
pic_bytes = res.pop("picture_png_bytes", None)
members = res.pop("members", None)
member_names = list(members.keys()) if isinstance(members, dict) else []
member_values = [members[k] for k in member_names] if isinstance(members, dict) else []
(json.dumps(res, default=str), dsfcar_bytes, pic_bytes, member_names, member_values)
`);
  py.globals.delete("_dsff_job_json");

  let metaJson;
  let dsfcarBytes = null;
  let picturePngBytes = null;
  let members = null;
  try {
    metaJson = proxy.get(0);
    const rawPkg = proxy.get(1);
    if (rawPkg) {
      dsfcarBytes = rawPkg.toJs({ create_proxies: false });
      rawPkg.destroy?.();
    }
    const rawPic = proxy.get(2);
    if (rawPic) {
      picturePngBytes = rawPic.toJs({ create_proxies: false });
      rawPic.destroy?.();
    }
    const rawNames = proxy.get(3);
    const rawValues = proxy.get(4);
    try {
      if (rawNames && rawValues) {
        const names = rawNames.toJs({ create_proxies: false });
        if (Array.isArray(names) && names.length > 0) {
          members = {};
          for (let i = 0; i < names.length; i++) {
            const rawVal = rawValues.get(i);
            try {
              members[names[i]] = rawVal.toJs({ create_proxies: false });
            } finally {
              rawVal?.destroy?.();
            }
          }
        }
      }
    } finally {
      rawNames?.destroy?.();
      rawValues?.destroy?.();
    }
  } finally {
    proxy.destroy?.();
  }

  // Persist any newly computed damage-host/*.z files to OPFS so sibling workers & reloads reuse them.
  const damageSynced = await syncNewDamageHostFilesToOpfs(py.FS, damageBefore);

  // Clean per-car extracted folder under `/repo/out/cache/<game>/<media>` to keep MEMFS lean.
  if (job.game && job.media) {
    safeUnlinkTree(py.FS, `/repo/out/cache/${String(job.game).toLowerCase()}/${job.media}`);
  }

  const meta = JSON.parse(metaJson);
  const transfer = [];
  const seenBuffers = new Set();
  pushTransferableBuffer(transfer, seenBuffers, dsfcarBytes);
  pushTransferableBuffer(transfer, seenBuffers, picturePngBytes);
  if (members) {
    for (const arr of Object.values(members)) {
      pushTransferableBuffer(transfer, seenBuffers, arr);
    }
  }

  return {
    result: {
      ...meta,
      damage_host_synced: damageSynced,
      dsfcar_bytes: dsfcarBytes,
      members,
      picture_png_bytes: picturePngBytes,
    },
    transfer,
  };
}

async function handleApplyManager(id, payload) {
  sendProgress(id, "mount", "Preparing car manager staging...");
  if (!hasMemfsFile(py.FS, "/repo/out/lua-src/LuaScripts.copy/vehiclestats/vehiclestats.lua")) {
    await syncFromOpfs(py.FS);
  }
  await mountUserFiles(py.FS, payload.gameFiles, null, { preserveForza: true });

  const FS = py.FS;
  safeUnlinkTree(FS, "/stage");
  safeUnlinkTree(FS, "/stage_pkgs");
  FS.mkdirTree("/stage");
  FS.mkdirTree("/stage_pkgs");

  // Write any `.dsfcar` packages passed from JS into `/stage_pkgs/`.
  for (const pkg of payload.packages || []) {
    FS.writeFile(`/stage_pkgs/${pkg.name}`, new Uint8Array(pkg.bytes));
  }

  // Write any incrementally unpacked cars (`car.json`, `picture.dds`, `badge.png`, `plate.png`, `emblem.dds`)
  // into `/stage/dsfcars/cars/<key>/` before calling apply_manager.
  for (const car of payload.unpackedCars || []) {
    const dir = `/stage/dsfcars/cars/${car.key}`;
    FS.mkdirTree(dir);
    for (const f of car.files || []) {
      FS.writeFile(`${dir}/${f.name}`, new Uint8Array(f.bytes));
    }
  }

  sendProgress(id, "manager", "Updating car list and plugin files...");
  py.globals.set("_dsff_actions_json", JSON.stringify(payload.actions || []));
  py.globals.set("_dsff_allow_missing", Boolean(payload.allowMissingPlugin));
  const resJson = py.runPython(`
import json, worker_py
res = worker_py.apply_manager(
    "/game",
    json.loads(_dsff_actions_json),
    "/stage_pkgs",
    out_dir="/stage",
    cache_dir="/repo/out/cache",
    allow_missing_plugin=bool(_dsff_allow_missing),
)
json.dumps(res)
`);
  py.globals.delete("_dsff_actions_json");
  py.globals.delete("_dsff_allow_missing");

  const res = JSON.parse(resJson);
  const files = [];
  const transfer = [];
  if (res.ok && Array.isArray(res.writes)) {
    for (const rel of res.writes) {
      const data = FS.readFile(`/stage/${rel}`);
      const copy = new Uint8Array(data.byteLength);
      copy.set(data);
      files.push({ path: rel, bytes: copy });
      transfer.push(copy.buffer);
    }
  }

  safeUnlinkTree(FS, "/stage");
  safeUnlinkTree(FS, "/stage_pkgs");

  return {
    result: {
      ...res,
      files,
    },
    transfer,
  };
}

// --- Message dispatcher ---------------------------------------------------------------------

if (typeof self !== "undefined") {
  self.onmessage = async (event) => {
    const { id, type, payload } = event.data || {};
    try {
      if (type === "init") {
        const result = await initPyodide(id, payload);
        self.postMessage({ type: "result", id, result });
      } else if (type === "discover") {
        const result = await handleDiscover(id, payload);
        self.postMessage({ type: "result", id, result });
      } else if (type === "prewarm") {
        const result = await handlePrewarm(id, payload);
        self.postMessage({ type: "result", id, result });
      } else if (type === "prewarmPlan") {
        const result = await handlePrewarmPlan(id, payload);
        self.postMessage({ type: "result", id, result });
      } else if (type === "prewarmTask") {
        const result = await handlePrewarmTask(id, payload);
        self.postMessage({ type: "result", id, result });
      } else if (type === "mergeOpfsMeta") {
        const merged = await mergeOpfsMeta(py.FS, payload?.meta || {});
        self.postMessage({ type: "result", id, result: { ok: true, merged } });
      } else if (type === "backdropPrepare") {
        const { result, transfer } = await handleBackdropPrepare(id);
        self.postMessage({ type: "result", id, result }, transfer);
      } else if (type === "backdropChunk") {
        const { result, transfer } = await handleBackdropChunk(id, payload);
        self.postMessage({ type: "result", id, result }, transfer);
      } else if (type === "backdropFinalize") {
        const result = await handleBackdropFinalize(id, payload);
        self.postMessage({ type: "result", id, result });
      } else if (type === "backdropAbort") {
        const result = await handleBackdropAbort();
        self.postMessage({ type: "result", id, result });
      } else if (type === "syncDamageHostBundle") {
        const root = await getOpfsRoot(false);
        if (root) await pruneDamageHostOpfs(root);
        pruneDamageHostMemfs(py.FS);
        self.postMessage({ type: "result", id, result: { ok: true, written: 0 } });
      } else if (type === "prepareBuild") {
        const result = await handlePrepareBuild(id, payload);
        self.postMessage({ type: "result", id, result });
      } else if (type === "previewModel") {
        const result = await previewModel(py, payload);
        const transfer = [];
        pushTransferableBuffer(transfer, new Set(), result.bytes);
        self.postMessage({ type: "result", id, result }, transfer);
      } else if (type === "buildCar") {
        const { result, transfer } = await handleBuildCar(id, payload);
        self.postMessage({ type: "result", id, result }, transfer);
      } else if (type === "applyManager") {
        const { result, transfer } = await handleApplyManager(id, payload);
        self.postMessage({ type: "result", id, result }, transfer);
      } else if (type === "clearCache") {
        const cleared = await clearOpfsCache();
        self.postMessage({ type: "result", id, result: { ok: true, cleared } });
      } else {
        throw new Error(`Unknown worker message type: ${type}`);
      }
    } catch (err) {
      self.postMessage({
        type: "error",
        id,
        error: err?.message || String(err),
        stack: err?.stack || "",
      });
    }
  };
}
