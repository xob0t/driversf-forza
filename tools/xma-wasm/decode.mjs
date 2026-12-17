// Emscripten WASM FSB4/XMA2 audio decoder wrapper for Node and browser Web Workers.
//
// Usage:
//   import { createFsbDecoder, parseFsb4 } from "./decode.mjs";
//   const decoder = await createFsbDecoder(); // loads out/xma-wasm/xma_wasm.mjs by default
//   const wavBytes = decoder.decodeFsbSubsong(fsbBytes, 0);
//   const subsongs = decoder.decodeFsbBank(fsbBytes); // [{ index, name, wavBytes }, ...]
//
// Single-threaded, no pthreads/SharedArrayBuffer required (works on plain GitHub Pages).

const FSB_FLAG_BASICHEADERS = 0x02;
const FSB_FLAG_MPEG_PADDED4 = 0x40;
const FSOUND_DUPLICATE = 0x00008000;
const FSOUND_XMA = 0x01000000;
const FSOUND_8BITS = 0x00000008;
const FSOUND_16BITS = 0x00000010;

function toUint8Array(input) {
  if (input instanceof Uint8Array) return input;
  if (ArrayBuffer.isView(input)) return new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
  if (input instanceof ArrayBuffer) return new Uint8Array(input);
  throw new TypeError("expected Uint8Array, ArrayBufferView, or ArrayBuffer");
}

function readAscii(bytes, start, maxLen) {
  let end = start;
  const limit = Math.min(bytes.length, start + maxLen);
  while (end < limit && bytes[end] !== 0) end++;
  let out = "";
  for (let i = start; i < end; i++) {
    const c = bytes[i];
    out += c < 128 ? String.fromCharCode(c) : "\ufffd";
  }
  return out;
}

/**
 * Parse an FSB4 header and subsong table, matching `dsfforza.formats.forza_audio.parse_fsb`
 * and vgmstream's `src/meta/fsb.c` (including `FMOD_FSB_SOURCE_MPEG_PADDED4` 32-byte alignment
 * and `FSOUND_DUPLICATE` entries).
 */
export function parseFsb4(fsbInput) {
  const bytes = toUint8Array(fsbInput);
  if (bytes.byteLength < 0x30) {
    throw new Error(`FSB4 buffer too short (${bytes.byteLength} bytes)`);
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (bytes[0] !== 0x46 || bytes[1] !== 0x53 || bytes[2] !== 0x42 || bytes[3] !== 0x34) {
    throw new Error("not an FSB4 bank");
  }

  const count = view.getUint32(4, true);
  const headerBytes = view.getUint32(8, true);
  const dataBytes = view.getUint32(12, true);
  const version = view.getUint32(16, true);
  const flags = view.getUint32(20, true);

  let pos = 0x30;
  let dataOffset = 0x30 + headerBytes;
  let prevDataOffset = dataOffset;
  let prevRate = -1;
  let first = null;
  const subsongs = [];

  for (let i = 0; i < count; i++) {
    let sub;
    if ((flags & FSB_FLAG_BASICHEADERS) && first !== null) {
      const samples = view.getUint32(pos, true);
      const size = view.getUint32(pos + 4, true);
      let hsize = 8;
      if (first.mode & FSOUND_XMA) {
        const seekSize = view.getUint32(pos + 0x14, true);
        hsize += 0x10 + seekSize;
      }
      sub = {
        index: i,
        name: `#${i}`,
        samples,
        size,
        loopStart: 0,
        loopEnd: samples > 0 ? samples - 1 : 0,
        mode: first.mode,
        rate: first.rate,
        decodeRate: first.rate,
        channels: first.channels,
        offset: dataOffset,
        headerSize: hsize,
      };
      pos += hsize;
    } else {
      const hsize = view.getUint16(pos, true);
      const name = readAscii(bytes, pos + 2, 30);
      const samples = view.getUint32(pos + 32, true);
      const size = view.getUint32(pos + 36, true);
      const loopStart = view.getUint32(pos + 40, true);
      const loopEnd = view.getUint32(pos + 44, true);
      const mode = view.getUint32(pos + 48, true);
      const rate = view.getInt32(pos + 52, true);
      const channels = view.getUint16(pos + 62, true);
      const isDup = (mode & FSOUND_DUPLICATE) !== 0;
      sub = {
        index: i,
        name,
        samples,
        size,
        loopStart,
        loopEnd,
        mode,
        rate,
        decodeRate: isDup && prevRate > 0 ? prevRate : rate,
        channels,
        offset: isDup ? prevDataOffset : dataOffset,
        headerSize: hsize,
      };
      pos += hsize;
    }

    if (first === null) first = sub;
    subsongs.push(sub);

    if ((sub.mode & FSOUND_DUPLICATE) === 0) {
      prevRate = sub.rate;
      prevDataOffset = dataOffset;
      dataOffset += sub.size;
      if ((flags & FSB_FLAG_MPEG_PADDED4) && (dataOffset % 0x20) !== 0) {
        dataOffset += 0x20 - (dataOffset % 0x20);
      }
    }
  }

  return { version, flags, headerBytes, dataBytes, subsongs };
}

function buildPcmWav(pcmBytes, channels, rate, bitsPerSample) {
  const wav = new Uint8Array(44 + pcmBytes.byteLength);
  const view = new DataView(wav.buffer);
  const blockAlign = (channels * bitsPerSample) >> 3;
  wav.set([0x52, 0x49, 0x46, 0x46], 0); // RIFF
  view.setUint32(4, 36 + pcmBytes.byteLength, true);
  wav.set([0x57, 0x41, 0x56, 0x45], 8); // WAVE
  wav.set([0x66, 0x6d, 0x74, 0x20], 12); // fmt
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, channels, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * blockAlign, true);
  view.setUint16(32, blockAlign, true);
  view.setUint16(34, bitsPerSample, true);
  wav.set([0x64, 0x61, 0x74, 0x61], 36); // data
  view.setUint32(40, pcmBytes.byteLength, true);
  wav.set(pcmBytes, 44);
  return wav;
}

/**
 * Resolve default URL for the compiled Emscripten module (`../../out/xma-wasm/xma_wasm.mjs`).
 */
export function defaultModuleUrl() {
  return new URL("../../out/xma-wasm/xma_wasm.mjs", import.meta.url).href;
}

/**
 * Create a reusable WASM FSB4/XMA2 decoder instance.
 *
 * @param {object} [options]
 * @param {string|URL} [options.moduleUrl] - URL or path to the Emscripten ES6 module (`xma_wasm.mjs`).
 * @param {Function} [options.moduleFactory] - Already-imported Emscripten module factory function.
 * @param {object} [options.moduleArgs] - Optional Emscripten module overrides (e.g. `locateFile`, `wasmBinary`).
 */
export async function createFsbDecoder(options = {}) {
  let factory = options.moduleFactory;
  if (!factory) {
    const url = options.moduleUrl ? String(options.moduleUrl) : defaultModuleUrl();
    const mod = await import(url);
    factory = mod.default;
  }
  const wasm = await factory(options.moduleArgs ?? {});

  function decodeSubsongRaw(bytes, sub) {
    if (sub.offset + sub.size > bytes.byteLength) {
      throw new Error(
        `subsong #${sub.index} (${sub.name}) out of bounds: ${sub.offset}+${sub.size} > ${bytes.byteLength}`,
      );
    }
    const stream = bytes.subarray(sub.offset, sub.offset + sub.size);

    if ((sub.mode & FSOUND_XMA) === 0) {
      if (sub.mode & FSOUND_8BITS) {
        return buildPcmWav(stream, sub.channels, sub.rate, 8);
      }
      if (sub.mode & FSOUND_16BITS) {
        return buildPcmWav(stream, sub.channels, sub.rate, 16);
      }
      throw new Error(`unsupported non-XMA FSB4 codec mode 0x${sub.mode.toString(16)} on #${sub.index}`);
    }

    const inPtr = wasm._xma_alloc(stream.byteLength);
    const outLenPtr = wasm._xma_alloc(4);
    if (!inPtr || !outLenPtr) {
      if (inPtr) wasm._xma_free(inPtr);
      if (outLenPtr) wasm._xma_free(outLenPtr);
      throw new Error("WASM memory allocation failed");
    }

    let wavPtr = 0;
    try {
      wasm.HEAPU8.set(stream, inPtr);
      const isXma1 = 0;
      wavPtr = wasm._xma_decode_subsong_wav(
        inPtr,
        stream.byteLength,
        sub.channels,
        sub.decodeRate,
        sub.samples,
        isXma1,
        outLenPtr,
      );
      if (!wavPtr) {
        throw new Error(`WASM XMA2 decode failed on subsong #${sub.index} (${sub.name})`);
      }
      const wavSize = wasm.HEAPU32[outLenPtr >>> 2];
      // Copy out of WASM heap before freeing
      return wasm.HEAPU8.slice(wavPtr, wavPtr + wavSize);
    } finally {
      if (wavPtr) wasm._xma_free(wavPtr);
      wasm._xma_free(outLenPtr);
      wasm._xma_free(inPtr);
    }
  }

  function decodeFsbSubsong(fsbInput, subsongIndex) {
    const bytes = toUint8Array(fsbInput);
    const fsb = parseFsb4(bytes);
    if (subsongIndex < 0 || subsongIndex >= fsb.subsongs.length) {
      throw new RangeError(`subsong index ${subsongIndex} out of range (0..${fsb.subsongs.length - 1})`);
    }
    return decodeSubsongRaw(bytes, fsb.subsongs[subsongIndex]);
  }

  function decodeFsbBank(fsbInput) {
    const bytes = toUint8Array(fsbInput);
    const fsb = parseFsb4(bytes);
    return fsb.subsongs.map((sub) => ({
      index: sub.index,
      name: sub.name,
      wavBytes: decodeSubsongRaw(bytes, sub),
    }));
  }

  return {
    wasm,
    parseFsb4,
    decodeFsbSubsong,
    decodeFsbBank,
  };
}

let _defaultDecoderPromise = null;

async function getDefaultDecoder(options) {
  if (options) return createFsbDecoder(options);
  if (!_defaultDecoderPromise) {
    _defaultDecoderPromise = createFsbDecoder();
  }
  return _defaultDecoderPromise;
}

export async function decodeFsbSubsong(fsbInput, subsongIndex, options) {
  const decoder = await getDefaultDecoder(options);
  return decoder.decodeFsbSubsong(fsbInput, subsongIndex);
}

export async function decodeFsbBank(fsbInput, options) {
  const decoder = await getDefaultDecoder(options);
  return decoder.decodeFsbBank(fsbInput);
}
