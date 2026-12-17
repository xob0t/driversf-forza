// Lightweight ES module worker (zero Pyodide) for off-thread DDS -> WebP/PNG thumbnail encoding.

import { decodeDds } from "./dds-decode.js";

const WEBP_QUALITY = 0.9;

let canvas = null;
let ctx = null;
let reusableImageData = null;
let preferredMime = "image/webp";

async function encodeBlob() {
  if (preferredMime === "image/webp") {
    try {
      const blob = await canvas.convertToBlob({ type: "image/webp", quality: WEBP_QUALITY });
      if (blob.type !== "image/webp") {
        preferredMime = "image/png";
      }
      return blob;
    } catch {
      preferredMime = "image/png";
    }
  }
  return canvas.convertToBlob({ type: "image/png" });
}

self.onmessage = async (event) => {
  const { id, buffer } = event.data || {};
  if (typeof OffscreenCanvas === "undefined") {
    self.postMessage({ id, unsupported: true, buffer }, buffer instanceof ArrayBuffer ? [buffer] : []);
    return;
  }
  try {
    const { width, height, rgba } = decodeDds(buffer, reusableImageData?.data ?? null);
    if (
      !reusableImageData ||
      reusableImageData.width !== width ||
      reusableImageData.height !== height ||
      reusableImageData.data !== rgba
    ) {
      reusableImageData = new ImageData(rgba, width, height);
    }
    if (!canvas) {
      canvas = new OffscreenCanvas(width, height);
      ctx = canvas.getContext("2d");
    } else if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    ctx.putImageData(reusableImageData, 0, 0);
    const blob = await encodeBlob();
    self.postMessage({ id, blob });
  } catch (err) {
    self.postMessage({ id, error: err?.message || String(err) });
  }
};
