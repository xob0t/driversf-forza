// Verify WASM XMA2/FSB4 decoded WAVs against native vgmstream-cli.exe cached WAVs.
//
// Usage:
//   node tools/xma-wasm/verify-parity.mjs [fsb1.fsb fsb2.fsb ...]
//
// With no arguments, verifies a representative suite of FH1, FM4, FM4 DLC, mono 36 kHz,
// stereo 36 kHz, and stereo 48 kHz banks in out/cache/sound/.

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { createFsbDecoder, parseFsb4 } from "./decode.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");

function safeName(name) {
  return name.replace(/[^A-Za-z0-9_.-]/g, "_");
}

function sha256(buf) {
  return crypto.createHash("sha256").update(buf).digest("hex");
}

function findDefaultBanks() {
  const root = path.join(repo, "out", "cache", "sound");
  const candidates = [
    path.join(root, "fh1", "4T2_Esprit_Exh.fsb"),
    path.join(root, "fh1", "2RT2_RX7_Exh.fsb"),
    path.join(root, "fh1", "8N3_E92M3_08_Exh.fsb"),
    path.join(root, "fh1", "8S2_KoenigseggCCX_Exh.fsb"),
    path.join(root, "fh1", "10N2_GallardoS_Exh.fsb"),
    path.join(root, "fm4", "10D3_R15_EngAmb.fsb"),
  ];
  const dlcRoot = path.join(root, "fm4", "dlc");
  if (fs.existsSync(dlcRoot)) {
    for (const pack of fs.readdirSync(dlcRoot).sort()) {
      const packDir = path.join(dlcRoot, pack);
      if (!fs.statSync(packDir).isDirectory()) continue;
      const fsbs = fs.readdirSync(packDir).filter((f) => f.endsWith(".fsb")).sort();
      if (fsbs.length > 0) {
        candidates.push(path.join(packDir, fsbs[0]));
        break;
      }
    }
  }
  return candidates.filter((p) => fs.existsSync(p));
}

function findAllBanks() {
  const root = path.join(repo, "out", "cache", "sound");
  const out = [];
  function walk(dir) {
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, ent.name);
      if (ent.isDirectory()) walk(p);
      else if (ent.name.endsWith(".fsb") && fs.existsSync(p.slice(0, -4))) out.push(p);
    }
  }
  if (fs.existsSync(root)) walk(root);
  return out.sort();
}

const rawArgs = process.argv.slice(2);
const verifyAll = rawArgs.includes("--all");
const explicit = rawArgs.filter((a) => a !== "--all");
const banks = verifyAll
  ? findAllBanks()
  : explicit.length > 0
    ? explicit.map((p) => path.resolve(p))
    : findDefaultBanks();
if (banks.length === 0) {
  console.error("No FSB4 banks found to verify.");
  process.exit(1);
}

const wasmPath = path.join(repo, "out", "xma-wasm", "xma_wasm.wasm");
const mjsPath = path.join(repo, "out", "xma-wasm", "xma_wasm.mjs");
console.log(
  `WASM binary: ${fs.statSync(wasmPath).size} bytes (${(fs.statSync(wasmPath).size / 1024).toFixed(1)} KiB), ` +
    `JS glue: ${fs.statSync(mjsPath).size} bytes (${(fs.statSync(mjsPath).size / 1024).toFixed(1)} KiB)`,
);

const decoder = await createFsbDecoder();

let totalSubsongs = 0;
let exactShaMatches = 0;
let headerMatches = 0;
let totalSamples = 0;
let diffSamples = 0;
let globalMaxDiff = 0;
let totalMs = 0;

for (const fsbPath of banks) {
  const fsbBytes = fs.readFileSync(fsbPath);
  const meta = parseFsb4(fsbBytes);
  const wavDir = fsbPath.slice(0, -4);

  const t0 = performance.now();
  const decoded = decoder.decodeFsbBank(fsbBytes);
  const elapsedMs = performance.now() - t0;
  totalMs += elapsedMs;

  let bankExact = 0;
  let bankMaxDiff = 0;
  let bankDiffSamples = 0;
  let bankTotalSamples = 0;
  const formats = new Set(meta.subsongs.map((s) => `${s.rate}Hz/${s.channels}ch`));

  for (const entry of decoded) {
    const sub = meta.subsongs[entry.index];
    const refPath = path.join(wavDir, `${String(entry.index).padStart(2, "0")}_${safeName(entry.name)}.wav`);
    if (!fs.existsSync(refPath)) {
      throw new Error(`Missing native reference WAV: ${refPath}`);
    }
    const refBytes = fs.readFileSync(refPath);
    const gotBytes = entry.wavBytes;
    totalSubsongs += 1;

    if (refBytes.byteLength !== gotBytes.byteLength) {
      throw new Error(
        `Length mismatch on ${path.basename(fsbPath)} #${entry.index}: ref=${refBytes.byteLength} got=${gotBytes.byteLength}`,
      );
    }

    const refHdr = refBytes.subarray(0, 44);
    const gotHdr = gotBytes.subarray(0, 44);
    if (Buffer.compare(refHdr, gotHdr) === 0) {
      headerMatches += 1;
    }

    if (sha256(refBytes) === sha256(gotBytes)) {
      exactShaMatches += 1;
      bankExact += 1;
    }

    const nSamples = (refBytes.byteLength - 44) / 2;
    const refView = new DataView(refBytes.buffer, refBytes.byteOffset + 44, refBytes.byteLength - 44);
    const gotView = new DataView(gotBytes.buffer, gotBytes.byteOffset + 44, gotBytes.byteLength - 44);
    bankTotalSamples += nSamples;
    totalSamples += nSamples;

    for (let i = 0; i < nSamples; i++) {
      const d = Math.abs(refView.getInt16(i * 2, true) - gotView.getInt16(i * 2, true));
      if (d > 0) {
        diffSamples += 1;
        bankDiffSamples += 1;
        if (d > bankMaxDiff) bankMaxDiff = d;
        if (d > globalMaxDiff) globalMaxDiff = d;
      }
    }
  }

  if (!verifyAll || bankExact !== decoded.length) {
    const rel = path.relative(repo, fsbPath).replaceAll("\\", "/");
    console.log(
      `${rel}: ${decoded.length} subsongs [${[...formats].join(", ")}], ` +
        `${elapsedMs.toFixed(1)} ms, SHA-exact ${bankExact}/${decoded.length}, ` +
        `diff_samples ${bankDiffSamples}/${bankTotalSamples}, max_abs_diff=${bankMaxDiff}`,
    );
  }
}

console.log(
  `\nTOTAL: ${banks.length} banks, ${totalSubsongs} subsongs, ${totalMs.toFixed(1)} ms ` +
    `(${(totalMs / totalSubsongs).toFixed(2)} ms/subsong), ` +
    `WAV header exact ${headerMatches}/${totalSubsongs}, ` +
    `SHA-256 exact ${exactShaMatches}/${totalSubsongs}, ` +
    `diff_samples ${diffSamples}/${totalSamples}, max_abs_diff=${globalMaxDiff}`,
);
