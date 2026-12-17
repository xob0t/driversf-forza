// Zero-dependency DDS (DXT5 / DXT1) decoder for installed car `picture.dds` thumbnails.
// Exact integer math matching src/dsfforza/formats/xds.py::decode_rgba.

const DDS_MAGIC = 0x20534444; // "DDS "
const DDS_HEADER_SIZE = 128;

const LUT5 = new Uint8Array(32);
for (let i = 0; i < 32; i++) LUT5[i] = ((i * 255) / 31) | 0;
const LUT6 = new Uint8Array(64);
for (let i = 0; i < 64; i++) LUT6[i] = ((i * 255) / 63) | 0;

/**
 * Decode a DXT5 (BC3) or DXT1 (BC1) DDS ArrayBuffer/Uint8Array into `{ width, height, rgba }`.
 */
export function decodeDds(input) {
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

  const rgba = new Uint8ClampedArray(width * height * 4);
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

  return { width, height, rgba };
}

/**
 * Decode a browser `File` containing a DXT5/DXT1 DDS into an object URL (`blob:...`).
 */
export async function ddsFileToObjectUrl(file) {
  const buf = await file.arrayBuffer();
  const { width, height, rgba } = decodeDds(buf);
  const imgData = new ImageData(rgba, width, height);

  if (typeof OffscreenCanvas !== "undefined") {
    const canvas = new OffscreenCanvas(width, height);
    const ctx = canvas.getContext("2d");
    ctx.putImageData(imgData, 0, 0);
    const blob = await canvas.convertToBlob({ type: "image/png" });
    return URL.createObjectURL(blob);
  }

  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  ctx.putImageData(imgData, 0, 0);
  const blob = await new Promise((resolve, reject) => {
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("Canvas toBlob failed"))), "image/png");
  });
  return URL.createObjectURL(blob);
}
