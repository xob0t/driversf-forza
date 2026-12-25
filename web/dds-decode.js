// Zero-dependency DDS (DXT5 / DXT1) decoder + off-thread Web Worker pool for installed car `picture.dds` thumbnails.
// Exact integer math matching src/dsfforza/formats/xds.py::decode_rgba (with BC1 1-bit transparency when c0 <= c1).

const DDS_MAGIC = 0x20534444; // "DDS "
const DDS_HEADER_SIZE = 128;

const LUT5 = new Uint8Array(32);
for (let i = 0; i < 32; i++) LUT5[i] = ((i * 255) / 31) | 0;
const LUT6 = new Uint8Array(64);
for (let i = 0; i < 64; i++) LUT6[i] = ((i * 255) / 63) | 0;

const IS_LITTLE_ENDIAN = new Uint8Array(new Uint16Array([0x00ff]).buffer)[0] === 0xff;

// Module-level scratch palettes (Int32Array stays unboxed 32-bit int in V8; reused across calls).
const SCRATCH_CPAL = new Int32Array(4);
const SCRATCH_APAL = new Int32Array(8);

function decodeDxt5LittleEndian(bytes, width, height, blocksW, blocksH, rgba32) {
  const cPal = SCRATCH_CPAL;
  const aPal = SCRATCH_APAL;
  const fullBlocksW = width >> 2;
  const fullBlocksH = height >> 2;
  let pos = DDS_HEADER_SIZE;

  for (let by = 0; by < blocksH; by++) {
    const pyBase = by << 2;
    const fullY = by < fullBlocksH;
    const rowBaseY = pyBase * width;

    for (let bx = 0; bx < blocksW; bx++) {
      const a0 = bytes[pos];
      const a1 = bytes[pos + 1];
      aPal[0] = a0 << 24;
      aPal[1] = a1 << 24;
      if (a0 > a1) {
        // Exact floor(n / 7) for n <= 7 * 255 = 1785 via (n * 9363) >>> 16.
        aPal[2] = (((6 * a0 + a1) * 9363) >>> 16) << 24;
        aPal[3] = (((5 * a0 + 2 * a1) * 9363) >>> 16) << 24;
        aPal[4] = (((4 * a0 + 3 * a1) * 9363) >>> 16) << 24;
        aPal[5] = (((3 * a0 + 4 * a1) * 9363) >>> 16) << 24;
        aPal[6] = (((2 * a0 + 5 * a1) * 9363) >>> 16) << 24;
        aPal[7] = (((a0 + 6 * a1) * 9363) >>> 16) << 24;
      } else {
        // Exact floor(n / 5) for n <= 5 * 255 = 1275 via (n * 52429) >>> 18.
        aPal[2] = (((4 * a0 + a1) * 52429) >>> 18) << 24;
        aPal[3] = (((3 * a0 + 2 * a1) * 52429) >>> 18) << 24;
        aPal[4] = (((2 * a0 + 3 * a1) * 52429) >>> 18) << 24;
        aPal[5] = (((a0 + 4 * a1) * 52429) >>> 18) << 24;
        aPal[6] = 0;
        aPal[7] = -16777216; // 0xff000000 as Int32
      }

      const aLo = bytes[pos + 2] | (bytes[pos + 3] << 8) | (bytes[pos + 4] << 16);
      const aHi = bytes[pos + 5] | (bytes[pos + 6] << 8) | (bytes[pos + 7] << 16);

      const c0 = bytes[pos + 8] | (bytes[pos + 9] << 8);
      const c1 = bytes[pos + 10] | (bytes[pos + 11] << 8);
      const r0 = LUT5[(c0 >> 11) & 31];
      const g0 = LUT6[(c0 >> 5) & 63];
      const b0 = LUT5[c0 & 31];
      const r1 = LUT5[(c1 >> 11) & 31];
      const g1 = LUT6[(c1 >> 5) & 63];
      const b1 = LUT5[c1 & 31];

      // Exact floor(n / 3) for n <= 3 * 255 = 765 via (n * 43691) >>> 17.
      cPal[0] = r0 | (g0 << 8) | (b0 << 16);
      cPal[1] = r1 | (g1 << 8) | (b1 << 16);
      cPal[2] =
        (((2 * r0 + r1) * 43691) >>> 17) |
        ((((2 * g0 + g1) * 43691) >>> 17) << 8) |
        ((((2 * b0 + b1) * 43691) >>> 17) << 16);
      cPal[3] =
        (((r0 + 2 * r1) * 43691) >>> 17) |
        ((((g0 + 2 * g1) * 43691) >>> 17) << 8) |
        ((((b0 + 2 * b1) * 43691) >>> 17) << 16);

      const cBits =
        bytes[pos + 12] |
        (bytes[pos + 13] << 8) |
        (bytes[pos + 14] << 16) |
        (bytes[pos + 15] << 24);

      const pxBase = bx << 2;
      if (fullY && bx < fullBlocksW) {
        let row = rowBaseY + pxBase;
        rgba32[row] = cPal[cBits & 3] | aPal[aLo & 7];
        rgba32[row + 1] = cPal[(cBits >>> 2) & 3] | aPal[(aLo >>> 3) & 7];
        rgba32[row + 2] = cPal[(cBits >>> 4) & 3] | aPal[(aLo >>> 6) & 7];
        rgba32[row + 3] = cPal[(cBits >>> 6) & 3] | aPal[(aLo >>> 9) & 7];

        row += width;
        rgba32[row] = cPal[(cBits >>> 8) & 3] | aPal[(aLo >>> 12) & 7];
        rgba32[row + 1] = cPal[(cBits >>> 10) & 3] | aPal[(aLo >>> 15) & 7];
        rgba32[row + 2] = cPal[(cBits >>> 12) & 3] | aPal[(aLo >>> 18) & 7];
        rgba32[row + 3] = cPal[(cBits >>> 14) & 3] | aPal[(aLo >>> 21) & 7];

        row += width;
        rgba32[row] = cPal[(cBits >>> 16) & 3] | aPal[aHi & 7];
        rgba32[row + 1] = cPal[(cBits >>> 18) & 3] | aPal[(aHi >>> 3) & 7];
        rgba32[row + 2] = cPal[(cBits >>> 20) & 3] | aPal[(aHi >>> 6) & 7];
        rgba32[row + 3] = cPal[(cBits >>> 22) & 3] | aPal[(aHi >>> 9) & 7];

        row += width;
        rgba32[row] = cPal[(cBits >>> 24) & 3] | aPal[(aHi >>> 12) & 7];
        rgba32[row + 1] = cPal[(cBits >>> 26) & 3] | aPal[(aHi >>> 15) & 7];
        rgba32[row + 2] = cPal[(cBits >>> 28) & 3] | aPal[(aHi >>> 18) & 7];
        rgba32[row + 3] = cPal[(cBits >>> 30) & 3] | aPal[(aHi >>> 21) & 7];
      } else {
        const maxTy = Math.min(4, height - pyBase);
        const maxTx = Math.min(4, width - pxBase);
        for (let ty = 0; ty < maxTy; ty++) {
          const row = rowBaseY + ty * width + pxBase;
          const tRow = ty << 2;
          for (let tx = 0; tx < maxTx; tx++) {
            const t = tRow + tx;
            const ci = (cBits >>> (t << 1)) & 3;
            const ai = t < 8 ? (aLo >>> (t * 3)) & 7 : (aHi >>> ((t - 8) * 3)) & 7;
            rgba32[row + tx] = cPal[ci] | aPal[ai];
          }
        }
      }
      pos += 16;
    }
  }
}

function decodeDxt1LittleEndian(bytes, width, height, blocksW, blocksH, rgba32) {
  const cPal = SCRATCH_CPAL;
  const fullBlocksW = width >> 2;
  const fullBlocksH = height >> 2;
  let pos = DDS_HEADER_SIZE;

  for (let by = 0; by < blocksH; by++) {
    const pyBase = by << 2;
    const fullY = by < fullBlocksH;
    const rowBaseY = pyBase * width;

    for (let bx = 0; bx < blocksW; bx++) {
      const c0 = bytes[pos] | (bytes[pos + 1] << 8);
      const c1 = bytes[pos + 2] | (bytes[pos + 3] << 8);
      const r0 = LUT5[(c0 >> 11) & 31];
      const g0 = LUT6[(c0 >> 5) & 63];
      const b0 = LUT5[c0 & 31];
      const r1 = LUT5[(c1 >> 11) & 31];
      const g1 = LUT6[(c1 >> 5) & 63];
      const b1 = LUT5[c1 & 31];

      cPal[0] = r0 | (g0 << 8) | (b0 << 16) | -16777216;
      cPal[1] = r1 | (g1 << 8) | (b1 << 16) | -16777216;
      if (c0 > c1) {
        cPal[2] =
          (((2 * r0 + r1) * 43691) >>> 17) |
          ((((2 * g0 + g1) * 43691) >>> 17) << 8) |
          ((((2 * b0 + b1) * 43691) >>> 17) << 16) |
          -16777216;
        cPal[3] =
          (((r0 + 2 * r1) * 43691) >>> 17) |
          ((((g0 + 2 * g1) * 43691) >>> 17) << 8) |
          ((((b0 + 2 * b1) * 43691) >>> 17) << 16) |
          -16777216;
      } else {
        cPal[2] = ((r0 + r1) >> 1) | (((g0 + g1) >> 1) << 8) | (((b0 + b1) >> 1) << 16) | -16777216;
        cPal[3] = 0;
      }

      const cBits =
        bytes[pos + 4] |
        (bytes[pos + 5] << 8) |
        (bytes[pos + 6] << 16) |
        (bytes[pos + 7] << 24);

      const pxBase = bx << 2;
      if (fullY && bx < fullBlocksW) {
        let row = rowBaseY + pxBase;
        rgba32[row] = cPal[cBits & 3];
        rgba32[row + 1] = cPal[(cBits >>> 2) & 3];
        rgba32[row + 2] = cPal[(cBits >>> 4) & 3];
        rgba32[row + 3] = cPal[(cBits >>> 6) & 3];

        row += width;
        rgba32[row] = cPal[(cBits >>> 8) & 3];
        rgba32[row + 1] = cPal[(cBits >>> 10) & 3];
        rgba32[row + 2] = cPal[(cBits >>> 12) & 3];
        rgba32[row + 3] = cPal[(cBits >>> 14) & 3];

        row += width;
        rgba32[row] = cPal[(cBits >>> 16) & 3];
        rgba32[row + 1] = cPal[(cBits >>> 18) & 3];
        rgba32[row + 2] = cPal[(cBits >>> 20) & 3];
        rgba32[row + 3] = cPal[(cBits >>> 22) & 3];

        row += width;
        rgba32[row] = cPal[(cBits >>> 24) & 3];
        rgba32[row + 1] = cPal[(cBits >>> 26) & 3];
        rgba32[row + 2] = cPal[(cBits >>> 28) & 3];
        rgba32[row + 3] = cPal[(cBits >>> 30) & 3];
      } else {
        const maxTy = Math.min(4, height - pyBase);
        const maxTx = Math.min(4, width - pxBase);
        for (let ty = 0; ty < maxTy; ty++) {
          const row = rowBaseY + ty * width + pxBase;
          const tRow = ty << 2;
          for (let tx = 0; tx < maxTx; tx++) {
            rgba32[row + tx] = cPal[(cBits >>> ((tRow + tx) << 1)) & 3];
          }
        }
      }
      pos += 8;
    }
  }
}

function decodeBytewise(bytes, width, height, blocksW, blocksH, isDxt5, rgba) {
  const blockSize = isDxt5 ? 16 : 8;
  const rPal = new Uint8Array(4);
  const gPal = new Uint8Array(4);
  const bPal = new Uint8Array(4);
  const aPal = new Uint8Array(8);
  let pos = DDS_HEADER_SIZE;

  for (let by = 0; by < blocksH; by++) {
    const pyBase = by << 2;
    for (let bx = 0; bx < blocksW; bx++) {
      const pxBase = bx << 2;
      let aLo = 0;
      let aHi = 0;

      if (isDxt5) {
        const a0 = bytes[pos];
        const a1 = bytes[pos + 1];
        aPal[0] = a0;
        aPal[1] = a1;
        if (a0 > a1) {
          aPal[2] = ((6 * a0 + 1 * a1) / 7) | 0;
          aPal[3] = ((5 * a0 + 2 * a1) / 7) | 0;
          aPal[4] = ((4 * a0 + 3 * a1) / 7) | 0;
          aPal[5] = ((3 * a0 + 4 * a1) / 7) | 0;
          aPal[6] = ((2 * a0 + 5 * a1) / 7) | 0;
          aPal[7] = ((1 * a0 + 6 * a1) / 7) | 0;
        } else {
          aPal[2] = ((4 * a0 + 1 * a1) / 5) | 0;
          aPal[3] = ((3 * a0 + 2 * a1) / 5) | 0;
          aPal[4] = ((2 * a0 + 3 * a1) / 5) | 0;
          aPal[5] = ((1 * a0 + 4 * a1) / 5) | 0;
          aPal[6] = 0;
          aPal[7] = 255;
        }
        aLo = bytes[pos + 2] | (bytes[pos + 3] << 8) | (bytes[pos + 4] << 16);
        aHi = bytes[pos + 5] | (bytes[pos + 6] << 8) | (bytes[pos + 7] << 16);
      }

      const cOff = isDxt5 ? pos + 8 : pos;
      const c0 = bytes[cOff] | (bytes[cOff + 1] << 8);
      const c1 = bytes[cOff + 2] | (bytes[cOff + 3] << 8);
      const r0 = LUT5[(c0 >> 11) & 31];
      const g0 = LUT6[(c0 >> 5) & 63];
      const b0 = LUT5[c0 & 31];
      const r1 = LUT5[(c1 >> 11) & 31];
      const g1 = LUT6[(c1 >> 5) & 63];
      const b1 = LUT5[c1 & 31];

      rPal[0] = r0;
      gPal[0] = g0;
      bPal[0] = b0;
      rPal[1] = r1;
      gPal[1] = g1;
      bPal[1] = b1;

      const fourColor = isDxt5 || c0 > c1;
      if (fourColor) {
        rPal[2] = ((2 * r0 + r1) / 3) | 0;
        gPal[2] = ((2 * g0 + g1) / 3) | 0;
        bPal[2] = ((2 * b0 + b1) / 3) | 0;
        rPal[3] = ((r0 + 2 * r1) / 3) | 0;
        gPal[3] = ((g0 + 2 * g1) / 3) | 0;
        bPal[3] = ((b0 + 2 * b1) / 3) | 0;
      } else {
        rPal[2] = (r0 + r1) >> 1;
        gPal[2] = (g0 + g1) >> 1;
        bPal[2] = (b0 + b1) >> 1;
        rPal[3] = 0;
        gPal[3] = 0;
        bPal[3] = 0;
      }

      const cBits =
        bytes[cOff + 4] |
        (bytes[cOff + 5] << 8) |
        (bytes[cOff + 6] << 16) |
        (bytes[cOff + 7] << 24);

      for (let ty = 0; ty < 4; ty++) {
        const py = pyBase + ty;
        if (py >= height) break;
        const rowOff = py * width;
        for (let tx = 0; tx < 4; tx++) {
          const px = pxBase + tx;
          if (px >= width) break;
          const t = (ty << 2) + tx;
          const ci = (cBits >>> (t << 1)) & 3;
          const dst = (rowOff + px) << 2;
          rgba[dst] = rPal[ci];
          rgba[dst + 1] = gPal[ci];
          rgba[dst + 2] = bPal[ci];
          if (isDxt5) {
            const ai = t < 8 ? (aLo >>> (t * 3)) & 7 : (aHi >>> ((t - 8) * 3)) & 7;
            rgba[dst + 3] = aPal[ai];
          } else {
            rgba[dst + 3] = !fourColor && ci === 3 ? 0 : 255;
          }
        }
      }
      pos += blockSize;
    }
  }
}

/**
 * Decode a DXT5 (BC3) or DXT1 (BC1) DDS ArrayBuffer/Uint8Array into `{ width, height, rgba }`.
 * Optionally writes into a caller-provided `Uint8ClampedArray` (`outRgba`) when its size matches.
 */
export function decodeDds(input, outRgba = null) {
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
  if (bytes.byteLength < DDS_HEADER_SIZE) {
    throw new Error("DDS file too short");
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (view.getUint32(0, true) !== DDS_MAGIC) {
    throw new Error("Invalid DDS magic");
  }
  const height = view.getUint32(12, true);
  const width = view.getUint32(16, true);
  if (!width || !height || width > 4096 || height > 4096) {
    throw new Error(`Unsupported DDS dimensions: ${width}x${height}`);
  }
  const fourcc = String.fromCharCode(bytes[84], bytes[85], bytes[86], bytes[87]);
  const isDxt5 = fourcc === "DXT5";
  const isDxt1 = fourcc === "DXT1";
  if (!isDxt5 && !isDxt1) {
    throw new Error(`Unsupported DDS format: ${fourcc}`);
  }

  const blockSize = isDxt5 ? 16 : 8;
  const blocksW = Math.max(1, (width + 3) >> 2);
  const blocksH = Math.max(1, (height + 3) >> 2);
  const needed = DDS_HEADER_SIZE + blocksW * blocksH * blockSize;
  if (bytes.byteLength < needed) {
    throw new Error("Truncated DDS payload");
  }

  const byteCount = width * height * 4;
  const rgba =
    outRgba instanceof Uint8ClampedArray && outRgba.byteLength === byteCount && outRgba.byteOffset === 0
      ? outRgba
      : new Uint8ClampedArray(byteCount);
  if (IS_LITTLE_ENDIAN) {
    const rgba32 = new Int32Array(rgba.buffer, 0, width * height);
    if (isDxt5) {
      decodeDxt5LittleEndian(bytes, width, height, blocksW, blocksH, rgba32);
    } else {
      decodeDxt1LittleEndian(bytes, width, height, blocksW, blocksH, rgba32);
    }
  } else {
    decodeBytewise(bytes, width, height, blocksW, blocksH, isDxt5, rgba);
  }

  return { width, height, rgba };
}

// --- Off-thread Web Worker pool + main-thread fallback --------------------------------------

const THUMB_WEBP_QUALITY = 0.9;
const WORKER_IDLE_MS = 30_000;

let preferredMainMime = "image/webp";
let sharedMainCanvas = null;
let sharedMainCtx = null;
let sharedMainImageData = null;
let mainDecodeQueue = Promise.resolve();

async function encodeCanvasToBlob(canvas, isOffscreen) {
  if (isOffscreen) {
    if (preferredMainMime === "image/webp") {
      try {
        const blob = await canvas.convertToBlob({ type: "image/webp", quality: THUMB_WEBP_QUALITY });
        if (blob.type !== "image/webp") preferredMainMime = "image/png";
        return blob;
      } catch {
        preferredMainMime = "image/png";
      }
    }
    return canvas.convertToBlob({ type: "image/png" });
  }

  const toBlob = (mime, quality) =>
    new Promise((resolve, reject) => {
      canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("Canvas toBlob failed"))), mime, quality);
    });

  if (preferredMainMime === "image/webp") {
    try {
      const blob = await toBlob("image/webp", THUMB_WEBP_QUALITY);
      if (blob.type !== "image/webp") preferredMainMime = "image/png";
      return blob;
    } catch {
      preferredMainMime = "image/png";
    }
  }
  return toBlob("image/png");
}

async function decodeDdsToBlobMainThreadImpl(buffer) {
  const { width, height, rgba } = decodeDds(buffer, sharedMainImageData?.data ?? null);
  if (
    !sharedMainImageData ||
    sharedMainImageData.width !== width ||
    sharedMainImageData.height !== height ||
    sharedMainImageData.data !== rgba
  ) {
    sharedMainImageData = new ImageData(rgba, width, height);
  }

  if (typeof OffscreenCanvas !== "undefined") {
    if (!sharedMainCanvas) {
      sharedMainCanvas = new OffscreenCanvas(width, height);
      sharedMainCtx = sharedMainCanvas.getContext("2d");
    } else if (sharedMainCanvas.width !== width || sharedMainCanvas.height !== height) {
      sharedMainCanvas.width = width;
      sharedMainCanvas.height = height;
    }
    sharedMainCtx.putImageData(sharedMainImageData, 0, 0);
    return encodeCanvasToBlob(sharedMainCanvas, true);
  }

  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  ctx.putImageData(sharedMainImageData, 0, 0);
  return encodeCanvasToBlob(canvas, false);
}

function decodeDdsToBlobMainThread(buffer) {
  const run = () => decodeDdsToBlobMainThreadImpl(buffer);
  const next = mainDecodeQueue.then(run, run);
  mainDecodeQueue = next.catch(() => {});
  return next;
}

function toTransferableBuffer(input) {
  if (input instanceof ArrayBuffer) return input;
  if (ArrayBuffer.isView(input)) {
    return input.byteOffset === 0 && input.byteLength === input.buffer.byteLength
      ? input.buffer
      : input.buffer.slice(input.byteOffset, input.byteOffset + input.byteLength);
  }
  throw new TypeError("Expected ArrayBuffer or ArrayBufferView");
}

function desiredPoolSize() {
  const cores = typeof navigator !== "undefined" ? navigator.hardwareConcurrency || 4 : 4;
  return Math.min(4, Math.max(2, Math.floor(cores / 2)));
}

class ThumbWorkerPool {
  constructor() {
    this.workers = []; // Array<{ worker, busy, pending: Map<number, { resolve, reject }> }>
    this.queue = []; // Array<{ buffer, resolve, reject }>
    this.nextId = 1;
    this.disabled = false;
    this.paused = false;
    this.maxConcurrency = null;
    this.idleTimer = null;
  }

  _effectivePoolSize() {
    const base = desiredPoolSize();
    return this.maxConcurrency === null ? base : Math.max(1, Math.min(base, this.maxConcurrency));
  }

  pause() {
    this.paused = true;
    this._clearIdleTimer();
  }

  resume() {
    if (!this.paused) return;
    this.paused = false;
    this._drain();
  }

  setMaxConcurrency(limit) {
    this.maxConcurrency = limit == null ? null : Math.max(1, limit | 0);
    if (!this.paused) this._drain();
  }

  canUseWorkers() {
    return (
      !this.disabled &&
      typeof Worker !== "undefined" &&
      typeof OffscreenCanvas !== "undefined" &&
      typeof document !== "undefined"
    );
  }

  _clearIdleTimer() {
    if (this.idleTimer !== null) {
      clearTimeout(this.idleTimer);
      this.idleTimer = null;
    }
  }

  _scheduleIdleReap() {
    this._clearIdleTimer();
    if (!this.workers.length) return;
    if (this.queue.length > 0 || this.workers.some((s) => s.busy)) return;
    this.idleTimer = setTimeout(() => {
      this.idleTimer = null;
      if (this.queue.length === 0 && !this.workers.some((s) => s.busy)) {
        this.terminate();
      }
    }, WORKER_IDLE_MS);
  }

  _spawnSlot() {
    let worker;
    try {
      worker = new Worker(new URL("./thumb-worker.js", import.meta.url), { type: "module" });
    } catch {
      this.disabled = true;
      return null;
    }
    const slot = { worker, busy: false, pending: new Map() };
    worker.onmessage = (event) => {
      const msg = event.data || {};
      const req = slot.pending.get(msg.id);
      if (!req) return;
      slot.pending.delete(msg.id);
      slot.busy = slot.pending.size > 0;
      if (msg.unsupported) {
        // Worker lacks OffscreenCanvas; permanently fall back to main thread and decode returned buffer.
        this.disabled = true;
        const idx = this.workers.indexOf(slot);
        if (idx !== -1) this.workers.splice(idx, 1);
        try {
          worker.terminate();
        } catch {
          // Ignore.
        }
        decodeDdsToBlobMainThread(msg.buffer).then(req.resolve, req.reject);
        this._drain();
        return;
      }
      if (msg.error) {
        req.reject(new Error(msg.error));
      } else {
        req.resolve(msg.blob);
      }
      this._drain();
    };
    worker.onerror = (err) => {
      const idx = this.workers.indexOf(slot);
      if (idx !== -1) this.workers.splice(idx, 1);
      try {
        worker.terminate();
      } catch {
        // Ignore.
      }
      const pending = Array.from(slot.pending.values());
      slot.pending.clear();
      slot.busy = false;
      const error = new Error(err?.message || "Thumbnail worker crashed");
      for (const req of pending) req.reject(error);
      if (!this.workers.length && this.queue.length > 0) {
        // Worker module failed to load/run; fall back to main thread for remaining queued items.
        this.disabled = true;
        const queued = this.queue.splice(0);
        for (const item of queued) {
          decodeDdsToBlobMainThread(item.buffer).then(item.resolve, item.reject);
        }
        return;
      }
      this._drain();
    };
    this.workers.push(slot);
    return slot;
  }

  _pickSlot() {
    const cap = this._effectivePoolSize();
    const busyCount = this.workers.reduce((n, s) => n + (s.busy ? 1 : 0), 0);
    if (busyCount >= cap) return null;
    const idle = this.workers.find((s) => !s.busy);
    if (idle) return idle;
    if (this.workers.length < cap) {
      return this._spawnSlot();
    }
    return null;
  }

  _drain() {
    if (this.paused) return;
    while (this.queue.length > 0) {
      if (!this.canUseWorkers()) {
        const queued = this.queue.splice(0);
        for (const item of queued) {
          decodeDdsToBlobMainThread(item.buffer).then(item.resolve, item.reject);
        }
        return;
      }
      const slot = this._pickSlot();
      if (!slot) {
        if (!this.canUseWorkers()) continue;
        return;
      }
      const item = this.queue.shift();
      const id = this.nextId++;
      slot.busy = true;
      slot.pending.set(id, { resolve: item.resolve, reject: item.reject });
      try {
        slot.worker.postMessage({ id, buffer: item.buffer }, [item.buffer]);
      } catch (err) {
        slot.pending.delete(id);
        slot.busy = slot.pending.size > 0;
        item.reject(err);
      }
    }
    this._scheduleIdleReap();
  }

  decodeToBlob(buffer) {
    if (!this.paused && !this.canUseWorkers()) {
      return decodeDdsToBlobMainThread(buffer);
    }
    this._clearIdleTimer();
    return new Promise((resolve, reject) => {
      this.queue.push({ buffer, resolve, reject });
      if (!this.paused) this._drain();
    });
  }

  terminate() {
    this._clearIdleTimer();
    const workers = this.workers.splice(0);
    for (const slot of workers) {
      for (const req of slot.pending.values()) {
        req.reject(new Error("Thumbnail worker terminated"));
      }
      slot.pending.clear();
      try {
        slot.worker.terminate();
      } catch {
        // Ignore.
      }
    }
    const queued = this.queue.splice(0);
    for (const item of queued) {
      item.reject(new Error("Thumbnail worker pool terminated"));
    }
  }
}

const thumbWorkerPool = new ThumbWorkerPool();

/**
 * Decode a DXT5/DXT1 DDS `ArrayBuffer` (or typed array) into a WebP (or PNG fallback) `Blob`,
 * using the off-thread thumbnail worker pool when available.
 */
export async function ddsBufferToBlob(input) {
  const buffer = toTransferableBuffer(input);
  return thumbWorkerPool.decodeToBlob(buffer);
}

/**
 * Decode a browser `File` containing a DXT5/DXT1 DDS into a WebP (or PNG fallback) `Blob`.
 */
export async function ddsFileToBlob(file) {
  const buf = await file.arrayBuffer();
  return thumbWorkerPool.decodeToBlob(buf);
}

/**
 * Decode a browser `File` containing a DXT5/DXT1 DDS into an object URL (`blob:...`).
 */
export async function ddsFileToObjectUrl(file) {
  const blob = await ddsFileToBlob(file);
  return URL.createObjectURL(blob);
}

/**
 * Pause starting new thumbnail decodes (queues incoming requests until `resumeThumbWorkers()`).
 */
export function pauseThumbWorkers() {
  thumbWorkerPool.pause();
}

/**
 * Resume queued thumbnail decodes immediately.
 */
export function resumeThumbWorkers() {
  thumbWorkerPool.resume();
}

/**
 * Cap active thumbnail worker concurrency (pass `null` to restore default pool sizing).
 */
export function setThumbWorkerConcurrency(limit) {
  thumbWorkerPool.setMaxConcurrency(limit);
}

/**
 * Return whether the thumbnail worker pool is currently paused.
 */
export function isThumbPoolPaused() {
  return thumbWorkerPool.paused;
}

/**
 * Terminate any live off-thread thumbnail workers.
 */
export function terminateThumbWorkers() {
  thumbWorkerPool.terminate();
}
