// End-to-end Pyodide 314.0.8 test harness with live WASM XMA2/FSB4 decoding (zero WAV cache).
//
// Usage:
//   node tools/xma-wasm/test-pyodide.mjs \
//     --job <native work/<media>.job.json> \
//     --cache <dir> \
//     --out <dir> \
//     [--pyodide <dir holding pyodide.mjs>] \
//     [--module <path to xma_wasm.mjs>] \
//     [--no-wasm]
//
// Mounts the repo, disc images, vanilla archive, and DSF_GAME_DIR into Pyodide via NODEFS
// (no out/tools-dl mount), registers the Emscripten WASM XMA2 decoder as JS module `dsff_xma`
// (unless --no-wasm), runs `web_worker.main`, and prints the resulting .chnk SHA-256 and
// WASM decode stats.

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { createFsbDecoder } from "./decode.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");

function parseArgs(argv) {
  const opts = { wasm: true };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--no-wasm") {
      opts.wasm = false;
    } else if (a.startsWith("--")) {
      opts[a.slice(2)] = argv[++i];
    }
  }
  return opts;
}

const args = parseArgs(process.argv.slice(2));
if (!args.job || !args.cache || !args.out) {
  console.error("Usage: node tools/xma-wasm/test-pyodide.mjs --job <job.json> --cache <dir> --out <dir> [--no-wasm]");
  process.exit(2);
}

const pyodideDir = path.resolve(args.pyodide ?? path.join(repo, "out", "web-builder", "node_modules", "pyodide"));
const out = path.resolve(args.out);
const cacheDir = path.resolve(args.cache);
fs.mkdirSync(out, { recursive: true });
fs.mkdirSync(cacheDir, { recursive: true });

const real = (p) => fs.realpathSync.native(p);
const gameDir = process.env.DSF_GAME_DIR;
if (!gameDir) throw new Error("DSF_GAME_DIR is not set");

const mounts = [
  ["/repo/src", path.join(repo, "src")],
  ["/repo/tools", path.join(repo, "tools")],
  ["/repo/research", path.join(repo, "research")],
  ["/repo/out/db", path.join(repo, "out", "db")],
  ["/repo/out/lua-src", path.join(repo, "out", "lua-src")],
  ["/repo/out/cache", cacheDir],
  ["/repo/out/vanilla", real(path.join(repo, "out", "vanilla"))],
  ["/assets", real(path.join(repo, "assets"))],
  ["/game", real(gameDir)],
  ["/work", out],
];

const job = JSON.parse(fs.readFileSync(args.job, "utf-8"));
const norm = (p) => p.replaceAll("\\", "/").toLowerCase();
const prefixes = [
  [norm(job.cache), "/repo/out/cache"],
  [norm(job.dsf).replace(/\/install\/dngvehicles\.sp$/, ""), "/repo/out/vanilla"],
  [norm(job.game_dir), "/game"],
  ...mounts.filter(([g]) => g === "/assets").map(([g, h]) => [norm(h), g]),
  [norm(path.join(repo, "assets")), "/assets"],
];
const guest = (p) => {
  if (typeof p !== "string" || !p) return p;
  const n = norm(p);
  for (const [host, g] of prefixes) {
    if (n.startsWith(host)) return g + p.replaceAll("\\", "/").slice(host.length);
  }
  return p;
};

const media = job.media;
const guestJob = {
  ...job,
  dsf: guest(job.dsf),
  game_dir: "/game",
  cache: "/repo/out/cache",
  isos: job.isos.map(guest),
  source: { ...job.source, iso: guest(job.source.iso), package: guest(job.source.package) },
  sound_dir: "/work/sound",
  chunk: `/work/work/${media}.chnk`,
  report: `/work/work/${media}.json`,
  fingerprint: false,
};
fs.mkdirSync(path.join(out, "work"), { recursive: true });
fs.writeFileSync(path.join(out, "job.json"), JSON.stringify(guestJob, null, 1));

const wasmStats = { enabled: args.wasm, banksDecoded: 0, subsongsDecoded: 0, decodeMs: 0 };
let xmaBridge = null;
if (args.wasm) {
  const moduleUrl = args.module ? pathToFileURL(path.resolve(args.module)).href : undefined;
  const decoder = await createFsbDecoder(moduleUrl ? { moduleUrl } : {});
  xmaBridge = {
    decodeFsbBank(fsbBytes) {
      const t0 = performance.now();
      const entries = decoder.decodeFsbBank(fsbBytes);
      wasmStats.banksDecoded += 1;
      wasmStats.subsongsDecoded += entries.length;
      wasmStats.decodeMs += performance.now() - t0;
      return entries;
    },
    decodeFsbSubsong(fsbBytes, subsongIndex) {
      const t0 = performance.now();
      const wav = decoder.decodeFsbSubsong(fsbBytes, subsongIndex);
      wasmStats.subsongsDecoded += 1;
      wasmStats.decodeMs += performance.now() - t0;
      return wav;
    },
  };
}

const started = performance.now();
const { loadPyodide } = await import(pathToFileURL(path.join(pyodideDir, "pyodide.mjs")).href);
const log = fs.createWriteStream(path.join(out, "pyodide.log"));
const py = await loadPyodide({
  indexURL: pyodideDir + path.sep,
  stdout: (s) => log.write(s + "\n"),
  stderr: (s) => log.write(s + "\n"),
});
const bootSeconds = (performance.now() - started) / 1000;
await py.loadPackage(["numpy", "pillow", "threadpoolctl"], { messageCallback: (m) => log.write(m + "\n") });
const packagesSeconds = (performance.now() - started) / 1000 - bootSeconds;

const FS = py.FS;
const NODEFS = FS.filesystems.NODEFS;
for (const [g, h] of mounts) {
  FS.mkdirTree(g);
  FS.mount(NODEFS, { root: h }, g);
}

if (xmaBridge) {
  py.registerJsModule("dsff_xma", xmaBridge);
}

const convertStarted = performance.now();
let code;
try {
  code = py.runPython(`
import sys
sys.path.insert(0, "/repo/tools/web-builder")
import web_worker
web_worker.main("/work/job.json")
`);
} catch (error) {
  log.write(String(error) + "\n");
  code = "exception";
}
const convertSeconds = (performance.now() - convertStarted) / 1000;

const chunkPath = path.join(out, "work", `${media}.chnk`);
let chunkSha256 = null;
let chunkBytes = null;
if (fs.existsSync(chunkPath)) {
  const buf = fs.readFileSync(chunkPath);
  chunkBytes = buf.byteLength;
  chunkSha256 = crypto.createHash("sha256").update(buf).digest("hex");
}

const result = {
  media,
  code,
  seconds: {
    boot: +bootSeconds.toFixed(1),
    packages: +packagesSeconds.toFixed(1),
    convert: +convertSeconds.toFixed(1),
  },
  wasmXma: {
    ...wasmStats,
    decodeMs: +wasmStats.decodeMs.toFixed(1),
  },
  wasmHeapEnd: py._module.HEAPU8.byteLength,
  chunkBytes,
  chunkSha256,
};

fs.writeFileSync(path.join(out, "xma-pyodide-result.json"), JSON.stringify(result, null, 2));
await new Promise((resolve) => log.end(resolve));
console.log(JSON.stringify(result, null, 2));
process.exitCode = code === 0 ? 0 : 1;
process.exit();
