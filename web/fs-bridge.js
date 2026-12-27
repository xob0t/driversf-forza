// Browser File System Access API bridge + read-only fallback + Forza source scanner
// + zero-dependency stored ZIP reader/writer for .dsfcar packages and overlay downloads.

const XISO_MAGIC = "MICROSOFT*XBOX*MEDIA";
// Partition offsets from src/dsfforza/formats/xiso.py (each volume descriptor sits at +0x10000).
const XISO_DESCRIPTOR_OFFSETS = [0x02090000, 0x0fda0000, 0x18310000, 0x00010000];
const STFS_MAGICS = new Set(["CON ", "LIVE", "PIRS"]);
const SQLITE_MAGIC = "SQLite format 3\0";
const FH4_READER_NAME = "carbin_importer.py";

const IGNORED_FORZA_EXTENSIONS = new Set([
  ".dll",
  ".exe",
  ".asi",
  ".ini",
  ".lua",
  ".txt",
  ".json",
  ".log",
  ".dds",
  ".png",
  ".jpg",
  ".jpeg",
  ".fchunk",
  ".sp",
  ".pck",
  ".dsfcar",
  ".bik",
  ".bnk",
  ".cfg",
  ".xml",
  ".dat",
  ".md",
]);

const LIGHTWEIGHT_CAR_FILES = new Set(["car.json", "picture.dds", "badge.png", "plate.png", "emblem.dds"]);
const CAR_MANIFEST_FILE = "car.json";

// A media-derived display name can omit the race number, team or full model.
// Roster rows and car.json names both carry the garage card's original fields.
export function carTitle({ make, model, year, display, media }) {
  if (!make || make === "UNKNOWN" || !model || model === media?.toUpperCase()) return display || media;
  return `${make} ${model}` + (year ? ` (${year})` : "");
}

export function packageCarTitle(bytes) {
  // Optional metadata must not block a valid standalone car.sp preview.
  try {
    const manifest = readStoredZipMember(bytes, CAR_MANIFEST_FILE);
    if (!manifest) return null;
    const names = JSON.parse(new TextDecoder().decode(manifest))?.names;
    const { make, model, year, display } = names || {};
    if (typeof make === "string" && typeof model === "string") {
      const title = carTitle({ make, model, year: Number.isInteger(year) ? year : null });
      if (title) return title;
    }
    return typeof display === "string" && display ? display : null;
  } catch {
    return null;
  }
}
const CAR_PICTURE_FILE = "picture.dds";
const CAR_GLYPH_FILES = new Set(["badge.png", "plate.png"]);
const CAR_SCAN_CONCURRENCY = 32;
const FORZA_PROBE_CONCURRENCY = 8;
const DSFCARS_CAPABILITIES_MARKER = "DSFCARS-CAPABILITIES: ";
const CAP_GUI_PICTURES = "archive.gui_pictures";
const CAP_HUD_FONTS = "hud.fonts";
const BASE_WORKER_FILES = [
  "Install/dngvehicles.sp",
  "Install/gui.sp",
  "media/ScriptsLuaScripts.fchunk",
  "media/san_franciscoAI.fchunk",
  "media/Fonts.fchunk",
  "media/SfxMisc.fchunk",
  "media/WWiseDefault.pck",
  "plugins/dsfcars.asi",
  "plugins/dsfcars.ini",
  "dsfcars/cars/manager.json",
];

function isCompatEmblemFile(name) {
  const low = String(name).toLowerCase();
  return low.startsWith("emblem_compat_") && low.endsWith(".dds");
}

async function writeFileHandleAtomically(handle, data) {
  const writable = await handle.createWritable();
  try {
    await writable.write(data);
    await writable.close();
  } catch (err) {
    if (typeof writable.abort === "function") {
      await writable.abort().catch(() => {});
    }
    throw err;
  }
}

function parseDsfcarsCapabilities(bytes) {
  const mLen = DSFCARS_CAPABILITIES_MARKER.length;
  const first = DSFCARS_CAPABILITIES_MARKER.charCodeAt(0);
  let at = -1;
  outer: for (let i = 0; i <= bytes.length - mLen; i++) {
    if (bytes[i] !== first) continue;
    for (let j = 1; j < mLen; j++) {
      if (bytes[i + j] !== DSFCARS_CAPABILITIES_MARKER.charCodeAt(j)) continue outer;
    }
    at = i;
    break;
  }
  if (at < 0) return new Set();
  let end = at + mLen;
  while (end < bytes.length && bytes[end] !== 0) end++;
  let text = "";
  for (let i = at + mLen; i < end; i++) {
    text += String.fromCharCode(bytes[i]);
  }
  return new Set(text.trim().split(/\s+/).filter(Boolean));
}

async function resolveCarImagePolicy(includeCarImages, asiFile) {
  if (includeCarImages === false) {
    return { includeImages: false, stubPictures: false, stubGlyphs: false };
  }
  if (includeCarImages === "virtual") {
    return { includeImages: true, stubPictures: true, stubGlyphs: true };
  }
  if (includeCarImages === "auto") {
    if (!asiFile) {
      return { includeImages: true, stubPictures: false, stubGlyphs: false };
    }
    try {
      const bytes = new Uint8Array(await asiFile.arrayBuffer());
      const caps = parseDsfcarsCapabilities(bytes);
      return {
        includeImages: true,
        stubPictures: caps.has(CAP_GUI_PICTURES),
        stubGlyphs: caps.has(CAP_HUD_FONTS),
      };
    } catch {
      return { includeImages: true, stubPictures: false, stubGlyphs: false };
    }
  }
  return { includeImages: true, stubPictures: false, stubGlyphs: false };
}

function shouldStubCarFile(lowerName, policy) {
  return (policy.stubPictures && lowerName === CAR_PICTURE_FILE) || (policy.stubGlyphs && CAR_GLYPH_FILES.has(lowerName));
}

export async function mapWithConcurrency(items, limit, fn) {
  const results = new Array(items.length);
  if (!items.length) return results;
  const workerCount = Math.min(Math.max(1, limit), items.length);
  let next = 0;
  const workers = Array.from({ length: workerCount }, async () => {
    while (next < items.length) {
      const idx = next++;
      results[idx] = await fn(items[idx], idx);
    }
  });
  await Promise.all(workers);
  return results;
}

export const LEGACY_PATHS = [
  "dsfforza",
  "Common/UserLuaScripts/dsfforza",
  "plugins/dsfforza.asi",
  "plugins/dsfforza.ini",
  "dsfforza-backup",
];

export function hasDirectoryPicker() {
  return typeof window !== "undefined" && typeof window.showDirectoryPicker === "function";
}

function splitPath(relPath) {
  return String(relPath)
    .replaceAll("\\", "/")
    .split("/")
    .filter((s) => s && s !== ".");
}

function extOf(name) {
  const idx = name.lastIndexOf(".");
  return idx >= 0 ? name.slice(idx).toLowerCase() : "";
}

async function readAsciiSlice(file, start, length) {
  if (file.size < start + length) return "";
  const buf = await file.slice(start, start + length).arrayBuffer();
  const bytes = new Uint8Array(buf);
  let out = "";
  for (let i = 0; i < bytes.length; i++) {
    out += String.fromCharCode(bytes[i]);
  }
  return out;
}

export function availableSources(roster) {
  return Array.from(
    new Set(
      (roster || [])
        .map((car) => (typeof car?.source_label === "string" ? car.source_label.trim() : ""))
        .filter(Boolean),
    ),
  ).sort((a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" }));
}

// Canonicalize a path relative to an FH4 `media/` folder into the exact POSIX casing
// expected by `dsfforza.build.fh4` / `dsfforza.convert.fh4` on case-sensitive Emscripten MEMFS.
// Returns `media/...` when the file is used by FH4 discovery/conversion, or `null` otherwise.
export function canonicalFh4MediaRelPath(relFromMedia) {
  const parts = splitPath(relFromMedia);
  if (parts.length < 2) return null;
  const last = parts[parts.length - 1];
  const low = parts.map((p) => p.toLowerCase());

  if (low[0] === "stripped" && parts.length === 2 && low[1] === "gamedbrc.slt") {
    return "media/stripped/gamedbRC.slt";
  }
  if (!last.toLowerCase().endsWith(".zip")) return null;

  if (low[0] === "cars") {
    if (parts.length === 2) {
      return `media/cars/${last}`;
    }
    if (low[1] === "_library") {
      // Preserve folder casing expected by `_library_paths` and `_compound` (`_library/scene/tires`).
      const mid = parts.slice(2, -1).map((seg) => {
        const l = seg.toLowerCase();
        return l === "scene" || l === "tires" ? l : seg;
      });
      return ["media", "cars", "_library", ...mid, last].join("/");
    }
    return null;
  }

  if (low[0] === "_library") {
    if (parts.length === 2) {
      return `media/_library/${last}`;
    }
    if (parts.length === 3 && (low[1] === "materialspg" || low[1] === "shaderspg" || low[1] === "texturespg")) {
      return `media/_library/${low[1]}/${last}`;
    }
    return null;
  }

  if (low[0] === "stripped") {
    if (parts.length === 3 && low[1] === "stringtables" && low[2] === "en.zip") {
      return "media/stripped/stringtables/EN.zip";
    }
    if (parts.length === 2) {
      const m = /^rc([0-9]+)(hires)?\.zip$/i.exec(last);
      if (m) {
        return `media/stripped/RC${m[1]}${m[2] ? "HiRes" : ""}.zip`;
      }
    }
    return null;
  }

  if (low[0] === "ui") {
    if (parts.length === 2 && low[1] === "fonts.zip") {
      return "media/ui/Fonts.zip";
    }
    if (parts.length === 5 && low[1] === "textures" && low[2] === "hires" && low[3] === "data_bound" && low[4] === "anthem.zip") {
      return "media/ui/textures/hires/data_bound/Anthem.zip";
    }
    if (parts.length === 4 && low[1] === "textures" && low[2] === "data_bound" && low[3] === "anthem.zip") {
      return "media/ui/textures/data_bound/Anthem.zip";
    }
    return null;
  }

  return null;
}

/**
 * Inspect a browser `File` by header bytes (without assuming extensions).
 * Returns `"stfs"`, `"xiso"`, `"fh4_db"`, `"fh4_db_encrypted"`, `"fh4_reader"`, or `null`.
 */
export async function probeForzaFile(file) {
  if (!file) return null;
  const lowName = String(file.name || "").toLowerCase();
  if (lowName === FH4_READER_NAME && file.size >= 10000) {
    return "fh4_reader";
  }
  if (file.size < 0x1000) return null;
  const ext = extOf(file.name);
  if (ext === ".zip" || IGNORED_FORZA_EXTENSIONS.has(ext)) return null;

  const head16 = await readAsciiSlice(file, 0, 16);
  if (head16 === SQLITE_MAGIC) {
    return "fh4_db";
  }
  if (ext === ".slt" && file.size > 36 && (file.size - 36) % 0x20010 === 0) {
    const padBuf = await file.slice(16, 20).arrayBuffer();
    if (padBuf.byteLength === 4) {
      const padSize = new DataView(padBuf).getUint32(0, true);
      if (padSize <= 0x20000) {
        return "fh4_db_encrypted";
      }
    }
  }
  const head4 = head16.slice(0, 4);
  if (STFS_MAGICS.has(head4)) {
    return "stfs";
  }

  // Only probe XDVDFS descriptor offsets for .iso files or large disc-sized images (>= 100 MiB).
  if (ext === ".iso" || file.size >= 100 * 1024 * 1024) {
    for (const off of XISO_DESCRIPTOR_OFFSETS) {
      if (file.size < off + XISO_MAGIC.length) continue;
      const sig = await readAsciiSlice(file, off, XISO_MAGIC.length);
      if (sig === XISO_MAGIC) {
        return "xiso";
      }
    }
  }
  return null;
}

// --- Chromium FileSystemDirectoryHandle helpers ---------------------------------------------

async function findChildCaseInsensitive(dirHandle, name, wantKind = null) {
  // Fast path: exact match first.
  try {
    if (wantKind === "file") {
      return await dirHandle.getFileHandle(name);
    }
    if (wantKind === "directory") {
      return await dirHandle.getDirectoryHandle(name);
    }
  } catch {
    // Fall through to case-insensitive scan.
  }
  const target = name.toLowerCase();
  for await (const [entryName, handle] of dirHandle.entries()) {
    if (entryName.toLowerCase() === target && (!wantKind || handle.kind === wantKind)) {
      return handle;
    }
  }
  return null;
}

async function resolveHandle(rootHandle, relPath, wantKind = null) {
  const parts = splitPath(relPath);
  let cur = rootHandle;
  for (let i = 0; i < parts.length; i++) {
    const isLast = i === parts.length - 1;
    const child = await findChildCaseInsensitive(cur, parts[i], isLast ? wantKind : "directory");
    if (!child) return null;
    cur = child;
  }
  return cur;
}

async function ensureDir(rootHandle, parts) {
  let cur = rootHandle;
  for (const part of parts) {
    const existing = await findChildCaseInsensitive(cur, part, "directory");
    cur = existing ?? (await cur.getDirectoryHandle(part, { create: true }));
  }
  return cur;
}

async function probeFileHandles(fileHandles, originLabel, results, seenKeys, concurrency = FORZA_PROBE_CONCURRENCY) {
  if (!fileHandles.length) return;
  const probed = await mapWithConcurrency(fileHandles, concurrency, async ({ name, handle }) => {
    if (IGNORED_FORZA_EXTENSIONS.has(extOf(name))) return null;
    let file;
    try {
      file = await handle.getFile();
    } catch {
      return null;
    }
    const kind = await probeForzaFile(file);
    return kind ? { file, kind } : null;
  });
  for (const hit of probed) {
    if (!hit) continue;
    const { file, kind } = hit;
    const dedupKey = `${file.name.toLowerCase()}|${file.size}|${file.lastModified}`;
    if (seenKeys.has(dedupKey)) continue;
    seenKeys.add(dedupKey);
    results.push({
      id: `${results.length}-${file.name}`,
      file,
      name: file.name,
      size: file.size,
      kind,
      origin: originLabel,
    });
  }
}

async function collectFh4ZipTree(dirHandle, relPrefix, originLabel, results, seenKeys, maxDepth = 4, depth = 0) {
  if (depth > maxDepth) return;
  const subdirs = [];
  const zipHandles = [];
  for await (const [name, handle] of dirHandle.entries()) {
    if (handle.kind === "directory") {
      subdirs.push({ name, handle });
    } else if (handle.kind === "file" && name.toLowerCase().endsWith(".zip")) {
      const rel = canonicalFh4MediaRelPath(`${relPrefix}/${name}`);
      if (rel) zipHandles.push({ name, handle, rel });
    }
  }
  if (zipHandles.length) {
    const loaded = await mapWithConcurrency(zipHandles, CAR_SCAN_CONCURRENCY, async ({ handle, rel }) => {
      try {
        return { file: await handle.getFile(), rel };
      } catch {
        return null;
      }
    });
    for (const item of loaded) {
      if (!item) continue;
      const { file, rel } = item;
      const dedupKey = `fh4_media|${rel.toLowerCase()}`;
      if (seenKeys.has(dedupKey)) continue;
      seenKeys.add(dedupKey);
      results.push({
        id: `${results.length}-${rel}`,
        file,
        name: file.name,
        size: file.size,
        kind: "fh4_media",
        relPath: rel,
        origin: originLabel,
      });
    }
  }
  for (const { name, handle } of subdirs) {
    const low = name.toLowerCase();
    const prefLow = relPrefix.toLowerCase();
    if (prefLow === "cars" && low !== "_library") continue;
    if (prefLow === "stripped" && low !== "stringtables") continue;
    if (prefLow === "ui" && low !== "textures") continue;
    if (prefLow === "ui/textures" && low !== "data_bound" && low !== "hires") continue;
    if (prefLow === "ui/textures/hires" && low !== "data_bound") continue;
    await collectFh4ZipTree(handle, `${relPrefix}/${name}`, originLabel, results, seenKeys, maxDepth, depth + 1);
  }
}

async function isFh4MediaDir(subdirs) {
  const byLow = new Map(subdirs.map((d) => [d.name.toLowerCase(), d.handle]));
  const cars = byLow.get("cars");
  if (!cars || !(byLow.has("_library") || byLow.has("stripped") || byLow.has("ui"))) {
    return false;
  }
  for await (const [name, handle] of cars.entries()) {
    if (handle.kind === "file" && name.toLowerCase().endsWith(".zip")) {
      return true;
    }
  }
  return false;
}

async function collectFh4MediaHandle(mediaHandle, originLabel, results, seenKeys, concurrency = FORZA_PROBE_CONCURRENCY) {
  const byLow = new Map();
  const rootFiles = [];
  for await (const [name, handle] of mediaHandle.entries()) {
    if (handle.kind === "directory") byLow.set(name.toLowerCase(), handle);
    else if (handle.kind === "file") rootFiles.push({ name, handle });
  }
  if (rootFiles.length) {
    await probeFileHandles(rootFiles, originLabel, results, seenKeys, concurrency);
  }
  // Check media/db or media/stripped for a decrypted SQLite export or encrypted gamedbRC.slt.
  for (const dbSub of ["db", "stripped"]) {
    const sub = byLow.get(dbSub);
    if (!sub) continue;
    const dbFiles = [];
    for await (const [name, handle] of sub.entries()) {
      if (handle.kind !== "file" || name.toLowerCase().endsWith(".zip")) continue;
      if (dbSub === "stripped" && name.toLowerCase() === "gamedbrc.slt") {
        const rel = "media/stripped/gamedbRC.slt";
        const dedupKey = `fh4_media|${rel.toLowerCase()}`;
        if (!seenKeys.has(dedupKey)) {
          try {
            const file = await handle.getFile();
            seenKeys.add(dedupKey);
            results.push({
              id: `${results.length}-${rel}`,
              file,
              name: file.name,
              size: file.size,
              kind: "fh4_media",
              relPath: rel,
              origin: originLabel,
            });
          } catch {
            // Skip unreadable entry.
          }
        }
        continue;
      }
      dbFiles.push({ name, handle });
    }
    if (dbFiles.length) {
      await probeFileHandles(dbFiles, `${originLabel}/${dbSub}`, results, seenKeys, concurrency);
    }
  }

  for (const subName of ["cars", "_library", "stripped", "ui"]) {
    const sub = byLow.get(subName);
    if (!sub) continue;
    await collectFh4ZipTree(sub, subName, originLabel, results, seenKeys, 4, 0);
  }
}

async function scanDirectoryHandleForForza(
  dirHandle,
  originLabel,
  results,
  seenKeys,
  maxDepth = 4,
  depth = 0,
  concurrency = FORZA_PROBE_CONCURRENCY,
) {
  if (depth > maxDepth) return;
  const subdirs = [];
  const fileHandles = [];
  for await (const [name, handle] of dirHandle.entries()) {
    const low = name.toLowerCase();
    if (handle.kind === "directory") {
      // Skip huge irrelevant game folders when scanning the game root.
      if (
        depth === 0 &&
        originLabel.endsWith("(root)") &&
        !["dsfcars", "assets", "sources", "forza", "dlc"].includes(low)
      ) {
        continue;
      }
      subdirs.push({ name, handle });
    } else if (handle.kind === "file") {
      fileHandles.push({ name, handle });
    }
  }
  if (await isFh4MediaDir(subdirs)) {
    await collectFh4MediaHandle(dirHandle, originLabel, results, seenKeys, concurrency);
    return;
  }
  await probeFileHandles(fileHandles, originLabel, results, seenKeys, concurrency);
  for (const { name, handle } of subdirs) {
    await scanDirectoryHandleForForza(handle, `${originLabel}/${name}`, results, seenKeys, maxDepth, depth + 1, concurrency);
  }
}

/**
 * Game folder source backed by a Chromium `FileSystemDirectoryHandle`.
 */
export class DirectoryGameSource {
  constructor(rootHandle, mode = "readwrite") {
    this.rootHandle = rootHandle;
    this.mode = mode;
    this.name = rootHandle.name;
    this._carsDirHandle = null;
    this._carsDirPromise = null;
    this._carsDirEnsurePromise = null;
    this._carDirHandles = new Map();
  }

  get writable() {
    return this.mode === "readwrite";
  }

  invalidateCarHandleCache(key = null) {
    if (key != null) {
      this._carDirHandles.delete(String(key).toLowerCase());
      return;
    }
    this._carsDirHandle = null;
    this._carsDirPromise = null;
    this._carsDirEnsurePromise = null;
    this._carDirHandles.clear();
  }

  async _getCarsDir() {
    if (this._carsDirHandle) return this._carsDirHandle;
    if (!this._carsDirPromise) {
      this._carsDirPromise = resolveHandle(this.rootHandle, "dsfcars/cars", "directory")
        .then((dir) => {
          this._carsDirHandle = dir;
          return dir;
        })
        .finally(() => {
          this._carsDirPromise = null;
        });
    }
    return this._carsDirPromise;
  }

  async _getCarDir(key) {
    const lowKey = String(key).toLowerCase();
    const cached = this._carDirHandles.get(lowKey);
    if (cached) return cached;
    const carsDir = await this._getCarsDir();
    if (!carsDir) return null;
    const carDir = await findChildCaseInsensitive(carsDir, key, "directory");
    if (carDir) {
      this._carDirHandles.set(lowKey, carDir);
    }
    return carDir;
  }

  async getCarFile(key, filename) {
    const lowKey = String(key).toLowerCase();
    const readOnce = async () => {
      const carDir = await this._getCarDir(key);
      if (!carDir) return null;
      const fh = await findChildCaseInsensitive(carDir, filename, "file");
      return fh ? await fh.getFile() : null;
    };
    try {
      return await readOnce();
    } catch {
      // Cached directory handles can go stale if folders were removed/replaced externally; retry once from root.
      this._carDirHandles.delete(lowKey);
      this._carsDirHandle = null;
      try {
        return await readOnce();
      } catch {
        return null;
      }
    }
  }

  async getFile(relPath) {
    const handle = await resolveHandle(this.rootHandle, relPath, "file");
    return handle ? await handle.getFile() : null;
  }

  async exists(relPath) {
    return (await resolveHandle(this.rootHandle, relPath, "file")) !== null;
  }

  async dirExists(relPath) {
    return (await resolveHandle(this.rootHandle, relPath, "directory")) !== null;
  }

  async pathExists(relPath) {
    return (await resolveHandle(this.rootHandle, relPath, null)) !== null;
  }

  async listDir(relPath) {
    const dir = relPath ? await resolveHandle(this.rootHandle, relPath, "directory") : this.rootHandle;
    if (!dir) return [];
    const out = [];
    for await (const [name, handle] of dir.entries()) {
      out.push({ name, kind: handle.kind, handle });
    }
    out.sort((a, b) => a.name.localeCompare(b.name));
    return out;
  }

  async writeFile(relPath, data) {
    if (!this.writable) {
      throw new Error("Game folder was opened read-only");
    }
    const parts = splitPath(relPath);
    if (!parts.length) throw new Error(`Invalid path: ${relPath}`);
    const fileName = parts.pop();
    const dir = await ensureDir(this.rootHandle, parts);
    if (parts.length >= 2 && parts[0].toLowerCase() === "dsfcars" && parts[1].toLowerCase() === "cars") {
      if (parts.length === 2) {
        this._carsDirHandle = dir;
      } else if (parts.length === 3) {
        this._carDirHandles.set(parts[2].toLowerCase(), dir);
      }
    }
    const handle = await dir.getFileHandle(fileName, { create: true });
    await writeFileHandleAtomically(handle, data);
  }

  async _ensureCarsDir() {
    if (this._carsDirHandle) return this._carsDirHandle;
    if (!this._carsDirEnsurePromise) {
      this._carsDirEnsurePromise = ensureDir(this.rootHandle, ["dsfcars", "cars"])
        .then((dir) => {
          this._carsDirHandle = dir;
          return dir;
        })
        .finally(() => {
          this._carsDirEnsurePromise = null;
        });
    }
    return this._carsDirEnsurePromise;
  }

  async _ensureCarDir(key) {
    const lowKey = String(key).toLowerCase();
    const cached = this._carDirHandles.get(lowKey);
    if (cached) return cached;
    const carsDir = await this._ensureCarsDir();
    const existing = await findChildCaseInsensitive(carsDir, key, "directory");
    const carDir = existing ?? (await carsDir.getDirectoryHandle(key, { create: true }));
    this._carDirHandles.set(lowKey, carDir);
    return carDir;
  }

  /**
   * Write all files for one car (`dsfcars/cars/<key>/<name>`) concurrently into the cached
   * car directory handle. Returns `{ pictureStamp }` (`"<size>:<lastModified>"`) for the
   * written `picture.dds` when present so thumbnail caches can be seeded immediately.
   */
  async writeCarFiles(key, entries) {
    if (!this.writable) {
      throw new Error("Game folder was opened read-only");
    }
    const list = entries instanceof Map ? Array.from(entries.entries()) : Array.from(entries || []);
    const lowKey = String(key).toLowerCase();
    const usedCache = this._carDirHandles.has(lowKey) || Boolean(this._carsDirHandle);

    const writeAll = async (carDir) => {
      let pictureHandle = null;
      await Promise.all(
        list.map(async ([fileName, data]) => {
          const handle = await carDir.getFileHandle(fileName, { create: true });
          await writeFileHandleAtomically(handle, data);
          if (String(fileName).toLowerCase() === CAR_PICTURE_FILE) {
            pictureHandle = handle;
          }
        }),
      );
      let pictureStamp = null;
      if (pictureHandle) {
        try {
          const f = await pictureHandle.getFile();
          pictureStamp = `${f.size}:${f.lastModified}`;
        } catch {
          pictureStamp = null;
        }
      }
      return { pictureStamp };
    };

    try {
      const carDir = await this._ensureCarDir(key);
      return await writeAll(carDir);
    } catch (err) {
      if (usedCache && (err?.name === "NotFoundError" || err?.name === "InvalidStateError")) {
        this.invalidateCarHandleCache(key);
        this._carsDirHandle = null;
        const carDir = await this._ensureCarDir(key);
        return await writeAll(carDir);
      }
      throw err;
    }
  }

  async removePath(relPath) {
    if (!this.writable) return;
    const parts = splitPath(relPath);
    if (!parts.length) return;
    if (parts[0].toLowerCase() === "dsfcars") {
      if (parts.length === 1 || (parts.length === 2 && parts[1].toLowerCase() === "cars")) {
        this.invalidateCarHandleCache();
      } else if (parts.length === 3 && parts[1].toLowerCase() === "cars") {
        this.invalidateCarHandleCache(parts[2]);
      }
    }
    const targetName = parts.pop();
    const parent = parts.length ? await resolveHandle(this.rootHandle, parts.join("/"), "directory") : this.rootHandle;
    if (!parent) return;
    const child = await findChildCaseInsensitive(parent, targetName, null);
    if (!child) return;
    await parent.removeEntry(child.name, { recursive: child.kind === "directory" });
  }

  async removeCarDir(key) {
    this.invalidateCarHandleCache(key);
    await this.removePath(`dsfcars/cars/${key}`);
  }

  async _removeEmptyDir(parentRelPath, dirName) {
    if (!this.writable) return;
    const parent = parentRelPath
      ? await resolveHandle(this.rootHandle, parentRelPath, "directory")
      : this.rootHandle;
    if (!parent) return;
    const child = await findChildCaseInsensitive(parent, dirName, "directory");
    if (!child) return;
    // Non-recursive removeEntry fails atomically if a concurrent build creates an entry inside.
    await parent.removeEntry(child.name, { recursive: false }).catch(() => {});
  }

  /**
   * Stage car files under `dsfcars/.staging/<stageId>/<key>/<name>` so existing live installs
   * under `dsfcars/cars/<key>/` are never overwritten before manager validation & clash checks pass,
   * and concurrent builds cannot overwrite each other's staged files.
   * Waits for every member write to settle and close before cleaning up partial files on error.
   */
  async writeStagedCarFiles(key, entries, stageId = "default") {
    if (!this.writable) {
      throw new Error("Game folder was opened read-only");
    }
    const sid = String(stageId || "default");
    if (!sid || sid === "." || sid === ".." || /[\\/]/.test(sid)) {
      throw new Error(`Invalid stageId: ${sid}`);
    }
    const list = entries instanceof Map ? Array.from(entries.entries()) : Array.from(entries || []);
    try {
      const stageDir = await ensureDir(this.rootHandle, ["dsfcars", ".staging", sid, String(key)]);
      const settled = await Promise.allSettled(
        list.map(async ([fileName, data]) => {
          const handle = await stageDir.getFileHandle(fileName, { create: true });
          await writeFileHandleAtomically(handle, data);
        }),
      );
      const rejected = settled.find((r) => r.status === "rejected");
      if (rejected) throw rejected.reason;
    } catch (err) {
      await this.discardStagedCarFiles([key], sid).catch(() => {});
      throw err;
    }
  }

  /**
   * Verify and commit previously staged car directories (`dsfcars/.staging/<stageId>/<key>/`)
   * into live `dsfcars/cars/<key>/` after manager validation succeeds, then remove staging dirs.
   * Rejects missing staged directories/files or SHA-256 mismatches BEFORE touching live installs,
   * retaining only lightweight `File` snapshots during preflight so batch RAM stays O(1).
   */
  async commitStagedCarFiles(keys, options = {}) {
    if (!this.writable) {
      throw new Error("Game folder was opened read-only");
    }
    const sid = typeof options === "string" ? options : String(options?.stageId || "default");
    const expectedMap =
      options && typeof options === "object" && options.expectedCarSpSha256 instanceof Map
        ? options.expectedCarSpSha256
        : null;
    const keyList = Array.from(keys || []);

    const stagedFilesByKey = [];
    for (const key of keyList) {
      const stageDir = await resolveHandle(this.rootHandle, `dsfcars/.staging/${sid}/${key}`, "directory");
      if (!stageDir) {
        throw new Error(`Missing staged directory for ${key}`);
      }
      const fileEntries = [];
      let carSpFile = null;
      let hasManifest = false;
      for await (const [name, handle] of stageDir.entries()) {
        if (handle.kind !== "file") continue;
        const f = await handle.getFile();
        fileEntries.push([name, f]);
        const low = name.toLowerCase();
        if (low === "car.sp") carSpFile = f;
        else if (low === "car.json") hasManifest = true;
      }
      if (!hasManifest || !carSpFile) {
        throw new Error(`Incomplete staged files for ${key}`);
      }
      const expectedSha = expectedMap?.get(key);
      if (expectedSha) {
        const digestBuf = await crypto.subtle.digest("SHA-256", await carSpFile.arrayBuffer());
        const actualSha = Array.from(new Uint8Array(digestBuf))
          .map((b) => b.toString(16).padStart(2, "0"))
          .join("");
        if (actualSha !== String(expectedSha).toLowerCase()) {
          throw new Error(`Staged car.sp changed before commit for ${key}`);
        }
      }
      stagedFilesByKey.push([key, fileEntries]);
    }

    const stamps = new Map();
    for (const [key, fileEntries] of stagedFilesByKey) {
      const entries = await Promise.all(
        fileEntries.map(async ([name, f]) => [
          name,
          typeof Blob !== "undefined" && f instanceof Blob ? f : new Uint8Array(await f.arrayBuffer()),
        ]),
      );
      const { pictureStamp } = await this.writeCarFiles(key, entries);
      if (pictureStamp) stamps.set(key, pictureStamp);
      const keepLower = new Set(entries.map(([name]) => String(name).toLowerCase()));
      const carDir = await this._getCarDir(key);
      if (carDir && typeof carDir.entries === "function" && typeof carDir.removeEntry === "function") {
        const stale = [];
        for await (const [existingName, existingHandle] of carDir.entries()) {
          if (!keepLower.has(existingName.toLowerCase())) {
            stale.push([existingName, existingHandle.kind === "directory"]);
          }
        }
        for (const [staleName, isDir] of stale) {
          await carDir.removeEntry(staleName, { recursive: isDir });
        }
      }
      await this.removePath(`dsfcars/.staging/${sid}/${key}`);
    }
    await this._removeEmptyDir("dsfcars/.staging", sid);
    await this._removeEmptyDir("dsfcars", ".staging");
    return stamps;
  }

  /**
   * Discard staged car directories (`dsfcars/.staging/<stageId>/<key>/`) without modifying live installs.
   */
  async discardStagedCarFiles(keys, stageId = "default") {
    if (!this.writable) return;
    const sid = String(stageId || "default");
    for (const key of keys || []) {
      await this.removePath(`dsfcars/.staging/${sid}/${key}`).catch(() => {});
    }
    await this._removeEmptyDir("dsfcars/.staging", sid);
    await this._removeEmptyDir("dsfcars", ".staging");
  }

  /**
   * Auto-discover Forza ISOs and FM4 DLC STFS packs under:
   * `<game>/dsfcars/sources/`, `<game>/assets/`, and `<game>/` root.
   */
  async scanForzaSources(options = {}) {
    const concurrency = options?.concurrency ?? FORZA_PROBE_CONCURRENCY;
    const results = [];
    const seen = new Set();

    const subdirs = [
      ["dsfcars/sources", "game/dsfcars/sources"],
      ["assets", "game/assets"],
    ];
    const resolvedDirs = await Promise.all(
      subdirs.map(async ([rel, label]) => ({
        label,
        dir: await resolveHandle(this.rootHandle, rel, "directory"),
      })),
    );
    for (const { dir, label } of resolvedDirs) {
      if (dir) {
        await scanDirectoryHandleForForza(dir, label, results, seen, 5, 0, concurrency);
      }
    }

    // Check top-level files in the game root (non-recursive) with bounded concurrency.
    const rootFiles = [];
    for await (const [name, handle] of this.rootHandle.entries()) {
      if (handle.kind === "file") {
        rootFiles.push({ name, handle });
      }
    }
    await probeFileHandles(rootFiles, "game root", results, seen, concurrency);
    return results;
  }

  /**
   * Collect the canonical `/game/...` files that Pyodide Web Workers mount lazily via WORKERFS.
   * Returns `Array<{ path: string, file: File }>` using exact POSIX casing expected by `dsfforza`.
   *
   * Options:
   * - `includeCars` (default `true`): include `dsfcars/cars/<key>/...` entries.
   * - `includeCarImages` (default `true`):
   *   - `true`: call `getFile()` for all lightweight car files (legacy parity).
   *   - `false`: only collect `car.json` per car (used by `discover`).
   *   - `"virtual"`: substitute 0-byte `File` stubs for `picture.dds`, `badge.png`, `plate.png`
   *     without calling `getFile()` (real `File` kept for `car.json` and `emblem.dds`).
   *   - `"auto"`: inspect `plugins/dsfcars.asi` capabilities and stub `picture.dds` when
   *     `archive.gui_pictures` is present and `badge.png`/`plate.png` when `hud.fonts` is present.
   * - `concurrency` (default 32): max parallel car folder scans.
   */
  async collectWorkerFiles(options = {}) {
    const { includeCars = true, includeCarImages = true, concurrency = CAR_SCAN_CONCURRENCY } = options || {};
    const files = [];
    const basePaths = includeCars
      ? BASE_WORKER_FILES
      : BASE_WORKER_FILES.filter((p) => p !== "dsfcars/cars/manager.json");

    const [baseResults, localeDir, carsDir, trafficDir] = await Promise.all([
      Promise.all(basePaths.map(async (rel) => ({ path: rel, file: await this.getFile(rel) }))),
      resolveHandle(this.rootHandle, "Locale", "directory"),
      includeCars ? resolveHandle(this.rootHandle, "dsfcars/cars", "directory") : Promise.resolve(null),
      resolveHandle(this.rootHandle, "dsfcars/traffic", "directory"),
    ]);

    let asiFile = null;
    for (const item of baseResults) {
      if (item.file) {
        files.push(item);
        if (item.path === "plugins/dsfcars.asi") asiFile = item.file;
      }
    }

    // All installed languages under Locale/<Lang>/global.fchunk
    if (localeDir) {
      const langDirs = [];
      for await (const [lang, handle] of localeDir.entries()) {
        if (handle.kind === "directory") langDirs.push([lang, handle]);
      }
      const localeFiles = await Promise.all(
        langDirs.map(async ([lang, handle]) => {
          const gf = await findChildCaseInsensitive(handle, "global.fchunk", "file");
          return gf ? { path: `Locale/${lang}/global.fchunk`, file: await gf.getFile() } : null;
        }),
      );
      for (const item of localeFiles) {
        if (item) files.push(item);
      }
    }

    // Installed car lightweight metadata & images (skip huge car.sp blobs in worker mounts).
    if (includeCars) {
      if (carsDir) {
        this._carsDirHandle = carsDir;
        this._carDirHandles.clear();
        const policy = await resolveCarImagePolicy(includeCarImages, asiFile);
        const carDirs = [];
        const compatHandles = [];
        for await (const [carKey, handle] of carsDir.entries()) {
          if (handle.kind === "directory") {
            carDirs.push([carKey, handle]);
            this._carDirHandles.set(carKey.toLowerCase(), handle);
          } else if (handle.kind === "file" && isCompatEmblemFile(carKey)) {
            compatHandles.push([carKey.toLowerCase(), handle]);
          }
        }
        const [perCar, compatFiles] = await Promise.all([
          mapWithConcurrency(carDirs, concurrency, async ([carKey, handle]) => {
            if (!policy.includeImages) {
              const manifestHandle = await findChildCaseInsensitive(handle, CAR_MANIFEST_FILE, "file");
              return manifestHandle
                ? [{ path: `dsfcars/cars/${carKey}/${CAR_MANIFEST_FILE}`, file: await manifestHandle.getFile() }]
                : [];
            }
            const entries = [];
            for await (const [fname, fhandle] of handle.entries()) {
              if (fhandle.kind !== "file") continue;
              const low = fname.toLowerCase();
              if (!LIGHTWEIGHT_CAR_FILES.has(low)) continue;
              const file = shouldStubCarFile(low, policy) ? new File([], low) : await fhandle.getFile();
              entries.push({ path: `dsfcars/cars/${carKey}/${low}`, file });
            }
            return entries;
          }),
          policy.includeImages && compatHandles.length
            ? Promise.all(
                compatHandles.map(async ([low, fhandle]) => ({
                  path: `dsfcars/cars/${low}`,
                  file: await fhandle.getFile(),
                })),
              )
            : Promise.resolve([]),
        ]);
        for (const entries of perCar) {
          for (const item of entries) files.push(item);
        }
        for (const item of compatFiles) files.push(item);
      } else {
        this.invalidateCarHandleCache();
      }
    }

    // Optional traffic state files.
    if (trafficDir) {
      const trafficHandles = [];
      for await (const [fname, fhandle] of trafficDir.entries()) {
        if (fhandle.kind === "file") trafficHandles.push([fname, fhandle]);
      }
      const trafficFiles = await Promise.all(
        trafficHandles.map(async ([fname, fhandle]) => ({
          path: `dsfcars/traffic/${fname}`,
          file: await fhandle.getFile(),
        })),
      );
      for (const item of trafficFiles) files.push(item);
    }

    return files;
  }
}

/**
 * Read-only fallback `GameSource` built from `<input type="file" webkitdirectory>`
 * (works on Firefox, Safari, or when Chromium blocks `C:\Program Files (x86)`).
 */
export class FileListGameSource {
  constructor(fileList, folderName = "Driver San Francisco") {
    this.mode = "readonly";
    this.name = folderName;
    /** @type {Map<string, { rel: string, file: File }>} */
    this.byLower = new Map();
    /** @type {Set<string>} */
    this.dirsLower = new Set();

    const all = Array.from(fileList || []);
    if (all.length && all[0].webkitRelativePath) {
      const firstRoot = all[0].webkitRelativePath.split("/")[0];
      if (firstRoot) this.name = firstRoot;
    }

    for (const file of all) {
      let rel = (file.webkitRelativePath || file.name).replaceAll("\\", "/");
      const slash = rel.indexOf("/");
      if (slash > 0 && file.webkitRelativePath) {
        rel = rel.slice(slash + 1);
      }
      const norm = splitPath(rel).join("/");
      if (!norm) continue;
      this.byLower.set(norm.toLowerCase(), { rel: norm, file });
      const parts = norm.split("/");
      for (let i = 1; i < parts.length; i++) {
        this.dirsLower.add(parts.slice(0, i).join("/").toLowerCase());
      }
    }
  }

  get writable() {
    return false;
  }

  async getFile(relPath) {
    const key = splitPath(relPath).join("/").toLowerCase();
    return this.byLower.get(key)?.file ?? null;
  }

  async getCarFile(key, filename) {
    return this.getFile(`dsfcars/cars/${key}/${filename}`);
  }

  invalidateCarHandleCache() {}

  async removeCarDir() {
    throw new Error("Game folder is read-only; download the dsfcars overlay zip instead.");
  }

  async exists(relPath) {
    return this.byLower.has(splitPath(relPath).join("/").toLowerCase());
  }

  async dirExists(relPath) {
    return this.dirsLower.has(splitPath(relPath).join("/").toLowerCase());
  }

  async pathExists(relPath) {
    const key = splitPath(relPath).join("/").toLowerCase();
    return this.byLower.has(key) || this.dirsLower.has(key);
  }

  async listDir(relPath) {
    const prefix = splitPath(relPath).join("/").toLowerCase();
    const seen = new Map();
    for (const { rel } of this.byLower.values()) {
      const low = rel.toLowerCase();
      if (prefix && !low.startsWith(prefix + "/")) continue;
      const rest = prefix ? rel.slice(prefix.length + 1) : rel;
      const slash = rest.indexOf("/");
      if (slash < 0) {
        seen.set(rest.toLowerCase(), { name: rest, kind: "file" });
      } else {
        const sub = rest.slice(0, slash);
        seen.set(sub.toLowerCase(), { name: sub, kind: "directory" });
      }
    }
    return Array.from(seen.values()).sort((a, b) => a.name.localeCompare(b.name));
  }

  async writeFile() {
    throw new Error("Game folder is read-only; download the dsfcars overlay zip instead.");
  }

  async writeCarFiles() {
    throw new Error("Game folder is read-only; download the dsfcars overlay zip instead.");
  }

  async removePath() {
    throw new Error("Game folder is read-only; download the dsfcars overlay zip instead.");
  }

  async scanForzaSources(options = {}) {
    const concurrency = options?.concurrency ?? FORZA_PROBE_CONCURRENCY;
    const candidates = [];
    for (const item of this.byLower.values()) {
      const low = item.rel.toLowerCase();
      const inSources = low.startsWith("dsfcars/sources/") || low.startsWith("assets/") || !low.includes("/");
      if (inSources) candidates.push(item);
    }
    const probed = await mapWithConcurrency(candidates, concurrency, async ({ rel, file }) => {
      const kind = await probeForzaFile(file);
      return kind ? { rel, file, kind } : null;
    });
    const results = [];
    const seen = new Set();
    for (const hit of probed) {
      if (!hit) continue;
      const { rel, file, kind } = hit;
      const dedupKey = `${file.name.toLowerCase()}|${file.size}|${file.lastModified}`;
      if (seen.has(dedupKey)) continue;
      seen.add(dedupKey);
      results.push({
        id: `${results.length}-${file.name}`,
        file,
        name: file.name,
        size: file.size,
        kind,
        origin: rel.includes("/") ? `game/${rel.slice(0, rel.lastIndexOf("/"))}` : "game root",
      });
    }
    return results;
  }

  async collectWorkerFiles(options = {}) {
    const { includeCars = true, includeCarImages = true } = options || {};
    const files = [];
    let asiFile = null;
    const basePaths = includeCars
      ? BASE_WORKER_FILES
      : BASE_WORKER_FILES.filter((p) => p !== "dsfcars/cars/manager.json");

    for (const rel of basePaths) {
      const f = await this.getFile(rel);
      if (f) {
        files.push({ path: rel, file: f });
        if (rel === "plugins/dsfcars.asi") asiFile = f;
      }
    }

    const policy = includeCars ? await resolveCarImagePolicy(includeCarImages, asiFile) : null;

    for (const { rel, file } of this.byLower.values()) {
      const parts = rel.split("/");
      if (parts.length === 3 && parts[0].toLowerCase() === "locale" && parts[2].toLowerCase() === "global.fchunk") {
        files.push({ path: `Locale/${parts[1]}/global.fchunk`, file });
      } else if (
        includeCars &&
        policy.includeImages &&
        parts.length === 3 &&
        parts[0].toLowerCase() === "dsfcars" &&
        parts[1].toLowerCase() === "cars" &&
        isCompatEmblemFile(parts[2])
      ) {
        files.push({ path: `dsfcars/cars/${parts[2].toLowerCase()}`, file });
      } else if (
        includeCars &&
        parts.length === 4 &&
        parts[0].toLowerCase() === "dsfcars" &&
        parts[1].toLowerCase() === "cars" &&
        LIGHTWEIGHT_CAR_FILES.has(parts[3].toLowerCase())
      ) {
        const low = parts[3].toLowerCase();
        if (!policy.includeImages && low !== CAR_MANIFEST_FILE) continue;
        const outFile = shouldStubCarFile(low, policy) ? new File([], low) : file;
        files.push({ path: `dsfcars/cars/${parts[2]}/${low}`, file: outFile });
      } else if (parts.length === 3 && parts[0].toLowerCase() === "dsfcars" && parts[1].toLowerCase() === "traffic") {
        files.push({ path: `dsfcars/traffic/${parts[2]}`, file });
      }
    }
    return files;
  }
}

// --- Picker entry points --------------------------------------------------------------------

/**
 * Open the Driver: San Francisco game folder via Chromium's File System Access API.
 * Returns `{ source, error, fallbackReason }`.
 */
export async function pickGameDirectory() {
  if (!hasDirectoryPicker()) {
    return {
      source: null,
      error: null,
      fallbackReason:
        "This browser does not support direct folder writes (File System Access API requires Chromium: Chrome, Edge, or Brave). Use the Read-Only Folder picker below to build and download a ready-to-extract dsfcars overlay zip.",
    };
  }
  try {
    const handle = await window.showDirectoryPicker({ id: "dsf-game-folder", mode: "readwrite" });
    return { source: new DirectoryGameSource(handle, "readwrite"), handle, error: null, fallbackReason: null };
  } catch (err) {
    if (err?.name === "AbortError") {
      return { source: null, error: null, fallbackReason: null };
    }
    if (err?.name === "SecurityError") {
      return {
        source: null,
        error: err.message,
        fallbackReason:
          "Chromium blocked write access to this protected folder (for example C:\\Program Files (x86)). You can either move Driver: San Francisco outside Program Files (e.g. C:\\Games\\Driver San Francisco), or use the Read-Only Folder picker below and extract the downloaded dsfcars overlay zip.",
      };
    }
    return {
      source: null,
      error: err?.message || String(err),
      fallbackReason: "Could not open folder with write access. Try the Read-Only Folder picker below instead.",
    };
  }
}

/**
 * Scan a previously obtained Forza `FileSystemDirectoryHandle` for Xbox 360 ISOs / STFS DLC packs.
 */
export async function scanForzaDirectoryHandle(handle) {
  const results = [];
  const seen = new Set();
  await scanDirectoryHandleForForza(handle, `external/${handle.name}`, results, seen, 5, 0);
  return results;
}

/**
 * Pick an external folder containing Forza ISOs / FM4 DLC packs (read-only).
 */
export async function pickExternalForzaDirectory() {
  if (!hasDirectoryPicker()) {
    return { files: [], handle: null, cancelled: false, unsupported: true };
  }
  try {
    const handle = await window.showDirectoryPicker({ id: "forza-sources-folder", mode: "read" });
    const results = await scanForzaDirectoryHandle(handle);
    return { files: results, handle, cancelled: false, unsupported: false, folderName: handle.name };
  } catch (err) {
    if (err?.name === "AbortError") {
      return { files: [], handle: null, cancelled: true, unsupported: false };
    }
    throw err;
  }
}

export function openGameSourceFromHandle(handle) {
  return new DirectoryGameSource(handle, "readwrite");
}

export async function queryHandlePermission(handle, mode = "read") {
  if (!handle || typeof handle.queryPermission !== "function") return "prompt";
  try {
    return await handle.queryPermission({ mode });
  } catch {
    return "denied";
  }
}

export async function requestHandlePermission(handle, mode = "read") {
  if (!handle || typeof handle.requestPermission !== "function") return false;
  try {
    return (await handle.requestPermission({ mode })) === "granted";
  } catch {
    return false;
  }
}

// --- IndexedDB persistence for FileSystemDirectoryHandle ------------------------------------

const HANDLES_DB = "dsfforza-web-handles-v1";
const HANDLES_STORE = "handles";

function openHandlesDb() {
  if (typeof indexedDB === "undefined") return Promise.resolve(null);
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open(HANDLES_DB, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(HANDLES_STORE)) {
          db.createObjectStore(HANDLES_STORE);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

async function idbGet(key) {
  const db = await openHandlesDb();
  if (!db) return null;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(HANDLES_STORE, "readonly");
      const req = tx.objectStore(HANDLES_STORE).get(key);
      req.onsuccess = () => resolve(req.result ?? null);
      req.onerror = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

async function idbPut(key, value) {
  const db = await openHandlesDb();
  if (!db) return false;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(HANDLES_STORE, "readwrite");
      tx.objectStore(HANDLES_STORE).put(value, key);
      tx.oncomplete = () => resolve(true);
      tx.onerror = () => resolve(false);
    } catch {
      resolve(false);
    }
  });
}

async function idbDelete(key) {
  const db = await openHandlesDb();
  if (!db) return false;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(HANDLES_STORE, "readwrite");
      tx.objectStore(HANDLES_STORE).delete(key);
      tx.oncomplete = () => resolve(true);
      tx.onerror = () => resolve(false);
    } catch {
      resolve(false);
    }
  });
}

export async function saveGameHandle(handle) {
  if (!handle) return false;
  return idbPut("game", { handle, name: handle.name || "Driver: San Francisco", savedAt: Date.now() });
}

export async function loadGameHandle() {
  const rec = await idbGet("game");
  return rec?.handle ? rec : null;
}

export async function clearGameHandle() {
  return idbDelete("game");
}

export async function loadSavedForzaHandles() {
  const list = await idbGet("forza");
  if (!Array.isArray(list)) return [];
  return list.filter((item) => item?.handle);
}

export async function addSavedForzaHandle(handle) {
  if (!handle) return false;
  const existing = await loadSavedForzaHandles();
  const kept = [];
  for (const item of existing) {
    let same = false;
    try {
      same = typeof item.handle.isSameEntry === "function"
        ? await item.handle.isSameEntry(handle)
        : item.name === handle.name;
    } catch {
      same = item.name === handle.name;
    }
    if (!same) kept.push(item);
  }
  kept.push({ handle, name: handle.name || "Forza", savedAt: Date.now() });
  return idbPut("forza", kept);
}

export async function clearSavedForzaHandles() {
  return idbDelete("forza");
}

function fh4RelFromPickedPath(webkitRelativePath) {
  const parts = splitPath(webkitRelativePath || "");
  if (parts.length < 2) return null;
  const low = parts.map((p) => p.toLowerCase());
  const mediaIdx = low.lastIndexOf("media");
  if (mediaIdx >= 0 && mediaIdx + 1 < parts.length) {
    const rel = canonicalFh4MediaRelPath(parts.slice(mediaIdx + 1).join("/"));
    if (rel) return rel;
  }
  // Also allow picking the `media` directory itself (top folder name is `media` or custom root
  // whose immediate children are `cars/`, `_library/`, `stripped/`, `ui/`).
  for (let i = 0; i < parts.length - 1; i++) {
    if (low[i] === "cars" || low[i] === "_library" || low[i] === "stripped" || low[i] === "ui") {
      const rel = canonicalFh4MediaRelPath(parts.slice(i).join("/"));
      if (rel) return rel;
    }
  }
  return null;
}

/**
 * Probe an array/FileList of user-picked files (e.g. from `<input type="file" multiple>` or `webkitdirectory`).
 */
export async function probePickedForzaFiles(fileList, originLabel = "picked files", concurrency = FORZA_PROBE_CONCURRENCY) {
  const input = Array.from(fileList || []);
  const results = [];
  const seen = new Set();
  const toProbe = [];

  for (const file of input) {
    const fh4Rel = file.webkitRelativePath ? fh4RelFromPickedPath(file.webkitRelativePath) : null;
    if (fh4Rel) {
      const dedupKey = `fh4_media|${fh4Rel.toLowerCase()}`;
      if (seen.has(dedupKey)) continue;
      seen.add(dedupKey);
      results.push({
        id: `${results.length}-${fh4Rel}`,
        file,
        name: file.name,
        size: file.size,
        kind: "fh4_media",
        relPath: fh4Rel,
        origin: originLabel,
      });
    } else {
      toProbe.push(file);
    }
  }

  const probed = await mapWithConcurrency(toProbe, concurrency, async (file) => {
    const kind = await probeForzaFile(file);
    return kind ? { file, kind } : null;
  });
  for (const hit of probed) {
    if (!hit) continue;
    const { file, kind } = hit;
    const dedupKey = `${file.name.toLowerCase()}|${file.size}|${file.lastModified}`;
    if (seen.has(dedupKey)) continue;
    seen.add(dedupKey);
    results.push({
      id: `${results.length}-${file.name}`,
      file,
      name: file.name,
      size: file.size,
      kind,
      origin: originLabel,
    });
  }
  return results;
}

// --- Zero-dependency stored ZIP reader & writer (for .dsfcar and overlay zip downloads) -----

// Slice-by-8 IEEE 802.3 CRC-32 tables (polynomial 0xedb88320, bit-exact with byte-by-byte CRC-32).
const CRC32_TABLES = (() => {
  const tables = Array.from({ length: 8 }, () => new Uint32Array(256));
  const t0 = tables[0];
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let k = 0; k < 8; k++) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    t0[i] = c >>> 0;
  }
  for (let t = 1; t < 8; t++) {
    const prev = tables[t - 1];
    const cur = tables[t];
    for (let i = 0; i < 256; i++) {
      cur[i] = (t0[prev[i] & 0xff] ^ (prev[i] >>> 8)) >>> 0;
    }
  }
  return tables;
})();

const IS_LITTLE_ENDIAN = new Uint8Array(new Uint16Array([0x00ff]).buffer)[0] === 0xff;

export function crc32(bytes) {
  const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  const len = data.length;
  const t0 = CRC32_TABLES[0];
  const t1 = CRC32_TABLES[1];
  const t2 = CRC32_TABLES[2];
  const t3 = CRC32_TABLES[3];
  const t4 = CRC32_TABLES[4];
  const t5 = CRC32_TABLES[5];
  const t6 = CRC32_TABLES[6];
  const t7 = CRC32_TABLES[7];
  let c = 0xffffffff;
  let i = 0;

  if (IS_LITTLE_ENDIAN && len >= 16) {
    const misalign = (data.byteOffset + i) & 3;
    if (misalign) {
      const lead = 4 - misalign;
      while (i < lead) {
        c = t0[(c ^ data[i++]) & 0xff] ^ (c >>> 8);
      }
    }
    const wordPairs = (len - i) >>> 3;
    if (wordPairs > 0) {
      const u32 = new Uint32Array(data.buffer, data.byteOffset + i, wordPairs << 1);
      const endW = wordPairs << 1;
      for (let w = 0; w < endW; w += 2) {
        const lo = c ^ u32[w];
        const hi = u32[w + 1];
        c =
          t7[lo & 0xff] ^
          t6[(lo >>> 8) & 0xff] ^
          t5[(lo >>> 16) & 0xff] ^
          t4[lo >>> 24] ^
          t3[hi & 0xff] ^
          t2[(hi >>> 8) & 0xff] ^
          t1[(hi >>> 16) & 0xff] ^
          t0[hi >>> 24];
      }
      i += wordPairs << 3;
    }
  } else {
    const end8 = len - 7;
    while (i < end8) {
      const lo = c ^ (data[i] | (data[i + 1] << 8) | (data[i + 2] << 16) | (data[i + 3] << 24));
      c =
        t7[lo & 0xff] ^
        t6[(lo >>> 8) & 0xff] ^
        t5[(lo >>> 16) & 0xff] ^
        t4[lo >>> 24] ^
        t3[data[i + 4]] ^
        t2[data[i + 5]] ^
        t1[data[i + 6]] ^
        t0[data[i + 7]];
      i += 8;
    }
  }
  while (i < len) {
    c = t0[(c ^ data[i++]) & 0xff] ^ (c >>> 8);
  }
  return (c ^ 0xffffffff) >>> 0;
}

/**
 * Unpack an uncompressed (ZIP_STORED) archive such as a `.dsfcar` package.
 * Returns `Map<string, Uint8Array>`.
 */
export function readStoredZip(input) {
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const decoder = new TextDecoder("utf-8");

  // Locate End of Central Directory (EOCD) signature 0x06054b50 from the tail.
  let eocd = -1;
  const minPos = Math.max(0, bytes.byteLength - 65557);
  for (let pos = bytes.byteLength - 22; pos >= minPos; pos--) {
    if (view.getUint32(pos, true) === 0x06054b50) {
      eocd = pos;
      break;
    }
  }
  if (eocd < 0) throw new Error("Not a valid ZIP file (missing EOCD)");

  const totalEntries = view.getUint16(eocd + 10, true);
  let cdPos = view.getUint32(eocd + 16, true);
  const members = new Map();

  for (let i = 0; i < totalEntries; i++) {
    if (view.getUint32(cdPos, true) !== 0x02014b50) {
      throw new Error("Corrupt ZIP central directory header");
    }
    const method = view.getUint16(cdPos + 10, true);
    const compSize = view.getUint32(cdPos + 20, true);
    const nameLen = view.getUint16(cdPos + 28, true);
    const extraLen = view.getUint16(cdPos + 30, true);
    const commentLen = view.getUint16(cdPos + 32, true);
    const localOffset = view.getUint32(cdPos + 42, true);
    const name = decoder.decode(bytes.subarray(cdPos + 46, cdPos + 46 + nameLen));
    cdPos += 46 + nameLen + extraLen + commentLen;

    if (method !== 0) {
      throw new Error(`ZIP member ${name} uses compression method ${method} (expected stored=0)`);
    }
    if (view.getUint32(localOffset, true) !== 0x04034b50) {
      throw new Error(`Corrupt local header for ${name}`);
    }
    const localNameLen = view.getUint16(localOffset + 26, true);
    const localExtraLen = view.getUint16(localOffset + 28, true);
    const dataStart = localOffset + 30 + localNameLen + localExtraLen;
    members.set(name, bytes.slice(dataStart, dataStart + compSize));
  }
  return members;
}

/**
 * Extract a single member from an uncompressed (ZIP_STORED) archive without copying other
 * members (e.g. reading `picture.dds` from a `.dsfcar` without touching the 6 MiB `car.sp`).
 */
export function readStoredZipMember(input, memberName) {
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const decoder = new TextDecoder("utf-8");
  const targetLow = String(memberName).toLowerCase();

  let eocd = -1;
  const minPos = Math.max(0, bytes.byteLength - 65557);
  for (let pos = bytes.byteLength - 22; pos >= minPos; pos--) {
    if (view.getUint32(pos, true) === 0x06054b50) {
      eocd = pos;
      break;
    }
  }
  if (eocd < 0) throw new Error("Not a valid ZIP file (missing EOCD)");

  const totalEntries = view.getUint16(eocd + 10, true);
  let cdPos = view.getUint32(eocd + 16, true);

  for (let i = 0; i < totalEntries; i++) {
    if (view.getUint32(cdPos, true) !== 0x02014b50) {
      throw new Error("Corrupt ZIP central directory header");
    }
    const method = view.getUint16(cdPos + 10, true);
    const compSize = view.getUint32(cdPos + 20, true);
    const nameLen = view.getUint16(cdPos + 28, true);
    const extraLen = view.getUint16(cdPos + 30, true);
    const commentLen = view.getUint16(cdPos + 32, true);
    const localOffset = view.getUint32(cdPos + 42, true);
    const name = decoder.decode(bytes.subarray(cdPos + 46, cdPos + 46 + nameLen));
    cdPos += 46 + nameLen + extraLen + commentLen;

    if (name !== memberName && name.toLowerCase() !== targetLow) continue;
    if (method !== 0) {
      throw new Error(`ZIP member ${name} uses compression method ${method} (expected stored=0)`);
    }
    if (view.getUint32(localOffset, true) !== 0x04034b50) {
      throw new Error(`Corrupt local header for ${name}`);
    }
    const localNameLen = view.getUint16(localOffset + 26, true);
    const localExtraLen = view.getUint16(localOffset + 28, true);
    const dataStart = localOffset + 30 + localNameLen + localExtraLen;
    return bytes.slice(dataStart, dataStart + compSize);
  }
  return null;
}

/**
 * Lazily pack an installed car directory (`dsfcars/cars/<key>/`) into a stored `.dsfcar`
 * ZIP Blob on demand so writable builds do not pin ~6 MiB per car in JS RAM.
 */
export async function buildCarDsfcarBlob(gameSource, key, memberNames = null) {
  if (!gameSource) throw new Error("No game folder is open");
  const readFile = (name) =>
    typeof gameSource.getCarFile === "function"
      ? gameSource.getCarFile(key, name)
      : gameSource.getFile(`dsfcars/cars/${key}/${name}`);

  let names = Array.isArray(memberNames) && memberNames.length ? [...memberNames] : null;
  let manifestBytes = null;
  if (!names) {
    const manifestFile = await readFile(CAR_MANIFEST_FILE);
    if (!manifestFile) throw new Error(`Missing ${CAR_MANIFEST_FILE} for ${key}`);
    manifestBytes = new Uint8Array(await manifestFile.arrayBuffer());
    const manifest = JSON.parse(new TextDecoder().decode(manifestBytes));
    const imgNames = Object.values(manifest?.images || {}).sort();
    names = [CAR_MANIFEST_FILE, "car.sp", ...imgNames];
  }

  const loaded = await Promise.all(
    names.map(async (name) => {
      if (name === CAR_MANIFEST_FILE && manifestBytes) {
        return { path: name, data: manifestBytes };
      }
      const f = await readFile(name);
      if (!f) throw new Error(`Missing ${name} for ${key}`);
      return { path: name, data: new Uint8Array(await f.arrayBuffer()) };
    }),
  );
  return buildStoredZipBlob(loaded);
}

/**
 * Compute deterministic mount signatures for `/game` and `/forza` independently, plus combined.
 */
export function buildGameMountSignature(gameFiles) {
  return (gameFiles || [])
    .map((item) => {
      const clean = String(item.path).replaceAll("\\", "/").replace(/^\/+/, "");
      const f = item.file;
      return `${clean}|${f?.name ?? ""}|${f?.size ?? -1}|${f?.lastModified ?? -1}`;
    })
    .sort()
    .join("\n");
}

export function buildForzaMountSignature(forzaFiles) {
  return (forzaFiles || [])
    .map((item) => {
      const f = item.file || item;
      const kind = item.kind ?? "";
      const rel = item.relPath ?? "";
      return `${kind}|${rel}|${f?.name ?? ""}|${f?.size ?? -1}|${f?.lastModified ?? -1}`;
    })
    .join("\n");
}

export function buildMountSignature(gameFiles, forzaFiles) {
  return `${buildGameMountSignature(gameFiles)}\0${buildForzaMountSignature(forzaFiles)}`;
}

// --- Uncompressed binary OPFS directory bundle (`dsff-bundle-v1`) ---------------------------

const OPFS_BUNDLE_MAGIC = new TextEncoder().encode("dsff-bundle-v1\0\0"); // 16 bytes
const OPFS_BUNDLE_HEADER_SIZE = 20; // 16-byte magic + uint32 entryCount
const OPFS_BUNDLE_ENTRY_HEADER_SIZE = 16; // uint32 nameLen + float64 mtimeMs + uint32 dataLen

/**
 * Pack an array of `{ rel: string, mtimeMs: number, bytes: Uint8Array }` into a single
 * uncompressed binary bundle (`dsff-bundle-v1`) so multi-file OPFS cache dirs write/read in 1 I/O.
 */
export function encodeOpfsBundle(entries) {
  const encoder = new TextEncoder();
  const prepared = (entries || []).map((entry) => {
    const nameBytes = encoder.encode(String(entry.rel));
    const dataBytes = entry.bytes instanceof Uint8Array ? entry.bytes : new Uint8Array(entry.bytes);
    const mtimeMs = typeof entry.mtimeMs === "number" && Number.isFinite(entry.mtimeMs) ? entry.mtimeMs : Date.now();
    return { nameBytes, dataBytes, mtimeMs };
  });

  let totalBytes = OPFS_BUNDLE_HEADER_SIZE;
  for (const item of prepared) {
    totalBytes += OPFS_BUNDLE_ENTRY_HEADER_SIZE + item.nameBytes.byteLength + item.dataBytes.byteLength;
  }

  const out = new Uint8Array(totalBytes);
  const view = new DataView(out.buffer, out.byteOffset, out.byteLength);
  out.set(OPFS_BUNDLE_MAGIC, 0);
  view.setUint32(16, prepared.length, true);

  let pos = OPFS_BUNDLE_HEADER_SIZE;
  for (const item of prepared) {
    view.setUint32(pos, item.nameBytes.byteLength, true);
    view.setFloat64(pos + 4, item.mtimeMs, true);
    view.setUint32(pos + 12, item.dataBytes.byteLength, true);
    pos += OPFS_BUNDLE_ENTRY_HEADER_SIZE;
    out.set(item.nameBytes, pos);
    pos += item.nameBytes.byteLength;
    out.set(item.dataBytes, pos);
    pos += item.dataBytes.byteLength;
  }
  return out;
}

/**
 * Decode a `dsff-bundle-v1` binary bundle into `Array<{ rel: string, mtimeMs: number, bytes: Uint8Array }>`.
 * Returns `null` when the header is missing, corrupt, or truncated.
 */
export function decodeOpfsBundle(input) {
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
  if (bytes.byteLength < OPFS_BUNDLE_HEADER_SIZE) return null;
  for (let i = 0; i < OPFS_BUNDLE_MAGIC.length; i++) {
    if (bytes[i] !== OPFS_BUNDLE_MAGIC[i]) return null;
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const decoder = new TextDecoder("utf-8");
  const count = view.getUint32(16, true);
  const out = new Array(count);
  let pos = OPFS_BUNDLE_HEADER_SIZE;
  for (let i = 0; i < count; i++) {
    if (pos + OPFS_BUNDLE_ENTRY_HEADER_SIZE > bytes.byteLength) return null;
    const nameLen = view.getUint32(pos, true);
    const mtimeMs = view.getFloat64(pos + 4, true);
    const dataLen = view.getUint32(pos + 12, true);
    pos += OPFS_BUNDLE_ENTRY_HEADER_SIZE;
    if (pos + nameLen + dataLen > bytes.byteLength) return null;
    const rel = decoder.decode(bytes.subarray(pos, pos + nameLen));
    pos += nameLen;
    const data = bytes.subarray(pos, pos + dataLen);
    pos += dataLen;
    out[i] = { rel, mtimeMs, bytes: data };
  }
  if (pos !== bytes.byteLength) return null;
  return out;
}

/**
 * Recommended default Pyodide worker pool size based on logical CPU cores and device RAM.
 * Allows up to 6 workers on high-core/high-RAM machines (>= 8 cores & >= 8 GiB RAM),
 * while staying conservative on low-RAM or low-core devices.
 */
export function recommendedWorkerCount({
  hardwareConcurrency = typeof navigator !== "undefined" ? navigator.hardwareConcurrency : 4,
  deviceMemory = typeof navigator !== "undefined" ? navigator.deviceMemory : undefined,
} = {}) {
  const cores = Number.isFinite(hardwareConcurrency) && hardwareConcurrency > 0 ? Math.floor(hardwareConcurrency) : 4;
  // navigator.deviceMemory is absent in Firefox/Safari; default to 8 GiB when unreported.
  const ramGb = Number.isFinite(deviceMemory) && deviceMemory > 0 ? deviceMemory : 8;
  let maxCap;
  if (ramGb < 4) {
    maxCap = 1;
  } else if (ramGb < 8) {
    maxCap = 2;
  } else if (cores >= 8) {
    maxCap = 6;
  } else {
    maxCap = 4;
  }
  return Math.min(Math.max(1, cores - 1), maxCap);
}

/**
 * Apply `applyManager` deletes and file writes concurrently with bounded parallelism,
 * guaranteeing all deletes (including clean `dsfcars/generated` replacement) complete
 * before writes begin, and propagating the first error cleanly.
 */
export async function syncManagerFilesToGameSource(
  gameSource,
  { deletes = [], files = [], concurrency = 6 } = {},
) {
  const deleteList = [...(deletes || [])];
  if ((files || []).some((f) => f.path.startsWith("dsfcars/generated/"))) {
    deleteList.push("dsfcars/generated");
  }
  const uniqueDeletes = Array.from(new Set(deleteList));

  const runBatch = async (items, fn) => {
    if (!items.length) return;
    const pipe = new AsyncWritePipeline({ concurrency, maxPending: Math.max(concurrency * 2, 8) });
    let firstErr = null;
    for (const item of items) {
      if (firstErr) break;
      await pipe.enqueue(async () => {
        if (firstErr) return;
        try {
          await fn(item);
        } catch (err) {
          if (!firstErr) firstErr = err;
        }
      });
    }
    await pipe.drain();
    if (firstErr) throw firstErr;
  };

  await runBatch(uniqueDeletes, (rel) => gameSource.removePath(rel));
  await runBatch(files || [], (file) => gameSource.writeFile(file.path, file.bytes));
}

/**
 * Bounded async write pipeline so Pyodide conversion workers hand off disk writes and
 * immediately pull the next car while keeping in-flight write RAM tightly capped.
 */
export class AsyncWritePipeline {
  constructor({ concurrency = 2, maxPending = 4 } = {}) {
    this.concurrency = Math.max(1, concurrency);
    this.maxPending = Math.max(this.concurrency, maxPending);
    this.active = 0;
    this.queue = [];
    this.spaceWaiters = [];
    this.drainWaiters = [];
  }

  get pendingCount() {
    return this.active + this.queue.length;
  }

  async enqueue(taskFn) {
    while (this.pendingCount >= this.maxPending) {
      await new Promise((resolve) => this.spaceWaiters.push(resolve));
    }
    this.queue.push(taskFn);
    this._pump();
  }

  _pump() {
    while (this.active < this.concurrency && this.queue.length > 0) {
      const taskFn = this.queue.shift();
      this.active++;
      Promise.resolve()
        .then(() => taskFn())
        .catch(() => {})
        .finally(() => {
          this.active--;
          if (this.pendingCount < this.maxPending && this.spaceWaiters.length > 0) {
            const wake = this.spaceWaiters.shift();
            wake();
          }
          this._pump();
          if (this.active === 0 && this.queue.length === 0 && this.drainWaiters.length > 0) {
            const waiters = this.drainWaiters.splice(0);
            for (const resolve of waiters) resolve();
          }
        });
    }
  }

  async drain() {
    if (this.active === 0 && this.queue.length === 0) return;
    await new Promise((resolve) => this.drainWaiters.push(resolve));
  }
}

/**
 * Reusable warm pool for extra Pyodide build workers (slots 1..N-1) with idle timeout
 * reaping and deterministic teardown on reset, page unload, crash, or count reduction.
 */
export class WarmWorkerPool {
  constructor({
    createWorker,
    idleTimeoutMs = 180_000,
    // Browser timers require the Window receiver when called as methods.
    // An unbound timer throws during preboot and clears the discovered garage.
    setTimeoutFn = globalThis.setTimeout.bind(globalThis),
    clearTimeoutFn = globalThis.clearTimeout.bind(globalThis),
  }) {
    if (typeof createWorker !== "function") {
      throw new TypeError("WarmWorkerPool requires a createWorker callback");
    }
    this.createWorker = createWorker;
    this.idleTimeoutMs = Math.max(0, idleTimeoutMs);
    this._setTimeout = setTimeoutFn;
    this._clearTimeout = clearTimeoutFn;
    this.workers = [];
    this.inUse = false;
    this.idleTimer = null;
    this.maxIdleWorkers = null;
  }

  get size() {
    return this.workers.length;
  }

  _clearIdleTimer() {
    if (this.idleTimer !== null) {
      this._clearTimeout(this.idleTimer);
      this.idleTimer = null;
    }
  }

  _pruneDead() {
    this.workers = this.workers.filter((w) => w && !w.crashed && !w.terminated);
  }

  _scheduleIdleReap() {
    this._clearIdleTimer();
    if (this.inUse || this.workers.length === 0 || this.idleTimeoutMs <= 0) return;
    this.idleTimer = this._setTimeout(() => {
      this.idleTimer = null;
      if (!this.inUse) {
        this.terminateAll();
      }
    }, this.idleTimeoutMs);
  }

  /**
   * Acquire `neededCount` extra workers (reusing live warm ones and spawning the rest).
   * Returns `{ workers, reusedCount, spawnedCount }`.
   */
  acquire(neededCount) {
    this._clearIdleTimer();
    this._pruneDead();
    this.inUse = true;
    this.maxIdleWorkers = null;

    const target = Math.max(0, neededCount | 0);
    const reusedCount = Math.min(this.workers.length, target);
    let spawnedCount = 0;
    while (this.workers.length < target) {
      const slotIndex = this.workers.length + 1;
      const w = this.createWorker(slotIndex);
      this.workers.push(w);
      spawnedCount++;
    }
    return {
      workers: this.workers.slice(0, target),
      reusedCount,
      spawnedCount,
    };
  }

  /**
   * Release workers after a build finishes, pruning crashed/terminated workers, honoring
   * any pending lower count trim, and starting the idle reaper timer.
   */
  release() {
    this.inUse = false;
    this._pruneDead();
    for (const w of this.workers) {
      if (typeof w.onProgress === "function") w.onProgress = null;
    }
    if (this.maxIdleWorkers !== null) {
      const limit = this.maxIdleWorkers;
      this.maxIdleWorkers = null;
      this.trimTo(limit);
    }
    this._scheduleIdleReap();
  }

  /**
   * Immediately evict and terminate a single worker (e.g. after crash or init failure).
   */
  evict(worker) {
    const idx = this.workers.indexOf(worker);
    if (idx !== -1) this.workers.splice(idx, 1);
    try {
      worker?.terminate?.();
    } catch {
      // Ignore.
    }
    if (!this.inUse && this.workers.length === 0) {
      this._clearIdleTimer();
    }
  }

  /**
   * Lower the warm pool cap (e.g. when the user lowers the worker count selector).
   * Excess idle workers are terminated immediately; if a build is active, trimming is
   * applied as soon as `release()` runs.
   */
  trimTo(maxCount) {
    const cap = Math.max(0, maxCount | 0);
    if (this.inUse) {
      this.maxIdleWorkers = cap;
      return;
    }
    this._pruneDead();
    while (this.workers.length > cap) {
      const w = this.workers.pop();
      try {
        w?.terminate?.();
      } catch {
        // Ignore.
      }
    }
    if (this.workers.length === 0) {
      this._clearIdleTimer();
    }
  }

  /**
   * Deterministically terminate every worker in the pool and cancel the idle timer.
   */
  terminateAll() {
    this._clearIdleTimer();
    this.inUse = false;
    this.maxIdleWorkers = null;
    const doomed = this.workers.splice(0);
    for (const w of doomed) {
      try {
        w?.terminate?.();
      } catch {
        // Ignore.
      }
    }
  }
}

/**
 * Build an uncompressed (ZIP_STORED) Blob from `Array<{ path: string, data: Uint8Array | string }>`.
 * Ideal for `dsfcars` overlay downloads (car.sp, gui.sp, DDS and PNGs are already compressed).
 */
export function buildStoredZipBlob(entries) {
  const encoder = new TextEncoder();
  const localParts = [];
  const centralParts = [];
  let offset = 0;

  for (const entry of entries) {
    const normPath = entry.path.replaceAll("\\", "/").replace(/^\/+/, "");
    const nameBytes = encoder.encode(normPath);
    const payload = typeof entry.data === "string" ? encoder.encode(entry.data) : new Uint8Array(entry.data);
    const checksum = crc32(payload);
    const size = payload.byteLength;

    const lfh = new Uint8Array(30 + nameBytes.length);
    const lv = new DataView(lfh.buffer);
    lv.setUint32(0, 0x04034b50, true);
    lv.setUint16(4, 20, true); // version needed
    lv.setUint16(6, 0x0800, true); // UTF-8 filename flag
    lv.setUint16(8, 0, true); // method: stored
    lv.setUint32(14, checksum, true);
    lv.setUint32(18, size, true);
    lv.setUint32(22, size, true);
    lv.setUint16(26, nameBytes.length, true);
    lfh.set(nameBytes, 30);

    const cdh = new Uint8Array(46 + nameBytes.length);
    const cv = new DataView(cdh.buffer);
    cv.setUint32(0, 0x02014b50, true);
    cv.setUint16(4, 20, true);
    cv.setUint16(6, 20, true);
    cv.setUint16(8, 0x0800, true);
    cv.setUint16(10, 0, true);
    cv.setUint32(16, checksum, true);
    cv.setUint32(20, size, true);
    cv.setUint32(24, size, true);
    cv.setUint16(28, nameBytes.length, true);
    cv.setUint32(42, offset, true);
    cdh.set(nameBytes, 46);

    localParts.push(lfh, payload);
    centralParts.push(cdh);
    offset += lfh.byteLength + size;
  }

  let cdSize = 0;
  for (const c of centralParts) cdSize += c.byteLength;

  const eocd = new Uint8Array(22);
  const ev = new DataView(eocd.buffer);
  ev.setUint32(0, 0x06054b50, true);
  ev.setUint16(8, entries.length, true);
  ev.setUint16(10, entries.length, true);
  ev.setUint32(12, cdSize, true);
  ev.setUint32(16, offset, true);

  return new Blob([...localParts, ...centralParts, eocd], { type: "application/zip" });
}

export function createPackageDownloadBlob(bytes) {
  return new Blob([bytes], { type: "application/zip" });
}

export function collectTransferBuffers({ packages = [], unpackedCars = [] } = {}) {
  const transfer = [];
  const seenBuffers = new Set();
  const trackTransfer = (arr) => {
    if (
      arr instanceof Uint8Array &&
      arr.byteOffset === 0 &&
      arr.byteLength === arr.buffer.byteLength &&
      !seenBuffers.has(arr.buffer)
    ) {
      seenBuffers.add(arr.buffer);
      transfer.push(arr.buffer);
    }
  };
  for (const pkg of packages) trackTransfer(pkg.bytes);
  for (const car of unpackedCars) {
    for (const f of car.files || []) trackTransfer(f.bytes);
  }
  return transfer;
}

export function triggerDownload(blobOrUrl, filename) {
  const isUrl = typeof blobOrUrl === "string";
  const url = isUrl ? blobOrUrl : URL.createObjectURL(blobOrUrl);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  if (!isUrl) {
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  }
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  const units = ["B", "KiB", "MiB", "GiB"];
  let val = bytes;
  let u = 0;
  while (val >= 1024 && u < units.length - 1) {
    val /= 1024;
    u++;
  }
  return `${val.toFixed(u === 0 ? 0 : u >= 3 ? 2 : 1)} ${units[u]}`;
}
