// Viewport-first thumbnail loading queue and Cache Storage persistence for installed car thumbnails.

export const THUMB_CACHE_NAME = "dsfforza-thumbs-v1";
const STAMP_HEADER = "X-DSFF-Stamp";

/**
 * Priority queue that always schedules currently visible thumbnails ahead of off-screen ones,
 * and drops queued visible items that scroll out of view before they start loading.
 */
export class ViewportThumbQueue {
  /**
   * @param {object} opts
   * @param {number} [opts.concurrency=8]
   * @param {(key: string, generation: number) => Promise<void> | void} opts.load
   */
  constructor({ concurrency = 8, load }) {
    if (typeof load !== "function") {
      throw new TypeError("ViewportThumbQueue requires a load callback");
    }
    this.concurrency = Math.max(1, concurrency);
    this.load = load;
    this.visible = new Set();
    this.visibleQueue = new Set();
    this.offscreenQueue = new Set();
    this.inFlight = new Map(); // key -> token
    this.activeCount = 0;
    this.generation = 0;
    this._drainScheduled = false;
    this._paused = false;
  }

  get paused() {
    return this._paused;
  }

  /**
   * Pause starting new thumbnail loads (e.g. while Pyodide car-build workers use the CPU).
   */
  pause() {
    this._paused = true;
  }

  /**
   * Resume draining queued thumbnail loads immediately.
   */
  resume() {
    if (!this._paused) return;
    this._paused = false;
    this._scheduleDrain();
  }

  /**
   * Mark a key as visible in the viewport and schedule it ahead of off-screen work.
   */
  markVisible(key) {
    if (!key) return;
    this.visible.add(key);
    this.offscreenQueue.delete(key);
    if (!this.inFlight.has(key)) {
      this.visibleQueue.add(key);
      this._scheduleDrain();
    }
  }

  /**
   * Mark a key as no longer visible; drops it from the pending visible queue if it has not started.
   */
  markHidden(key) {
    if (!key) return;
    this.visible.delete(key);
    this.visibleQueue.delete(key);
  }

  /**
   * Enqueue a low-priority off-screen key (used when IntersectionObserver is unavailable).
   */
  enqueueOffscreen(key) {
    if (!key || this.inFlight.has(key) || this.visibleQueue.has(key)) return;
    this.offscreenQueue.add(key);
    this._scheduleDrain();
  }

  /**
   * Cancel any queued or tracked state for a single key (e.g. car removed or rebuilt).
   */
  cancel(key) {
    if (!key) return;
    this.visible.delete(key);
    this.visibleQueue.delete(key);
    this.offscreenQueue.delete(key);
    this.inFlight.delete(key);
  }

  /**
   * Clear all pending work and advance the generation counter so in-flight stale loads can be ignored.
   */
  clear() {
    this.generation++;
    this.visible.clear();
    this.visibleQueue.clear();
    this.offscreenQueue.clear();
    this.inFlight.clear();
  }

  _scheduleDrain() {
    if (this._drainScheduled) return;
    this._drainScheduled = true;
    queueMicrotask(() => {
      this._drainScheduled = false;
      this.drain();
    });
  }

  _takeNext() {
    const vis = this.visibleQueue.values().next();
    if (!vis.done) {
      this.visibleQueue.delete(vis.value);
      return vis.value;
    }
    const off = this.offscreenQueue.values().next();
    if (!off.done) {
      this.offscreenQueue.delete(off.value);
      return off.value;
    }
    return null;
  }

  drain() {
    if (this._paused) return;
    while (this.activeCount < this.concurrency) {
      const key = this._takeNext();
      if (key == null) break;
      if (this.inFlight.has(key)) continue;
      const gen = this.generation;
      const token = { key, gen };
      this.inFlight.set(key, token);
      this.activeCount++;
      let result;
      try {
        result = this.load(key, gen);
      } catch (err) {
        result = Promise.reject(err);
      }
      Promise.resolve(result)
        .catch(() => {})
        .finally(() => {
          this.activeCount--;
          if (this.inFlight.get(key) === token) {
            this.inFlight.delete(key);
          }
          this.drain();
        });
    }
  }
}

/**
 * Build a stable synthetic Cache Storage URL for a `(folderScope, carKey)` thumbnail.
 */
export function buildThumbCacheUrl(folderScope, key, origin = null) {
  let base = origin;
  if (!base && typeof globalThis.location?.origin === "string" && /^https?:\/\//i.test(globalThis.location.origin)) {
    base = globalThis.location.origin;
  }
  if (!base) base = "https://dsfforza-thumbs.local";
  return `${base.replace(/\/+$/, "")}/__dsfforza_thumbs__/v1/${encodeURIComponent(folderScope || "default")}/${encodeURIComponent(key)}`;
}

/**
 * Safe Cache Storage wrapper for decoded WebP/PNG car thumbnails.
 * Keys entries by folder scope + car key, validating freshness via `X-DSFF-Stamp` (`size:lastModified`).
 */
export class PersistentThumbCache {
  constructor({ cacheName = THUMB_CACHE_NAME, cachesApi = null, origin = null } = {}) {
    this.cacheName = cacheName;
    this._cachesApi = cachesApi;
    this._origin = origin;
    this._openPromise = null;
    this._disabled = false;
  }

  _api() {
    if (this._cachesApi !== null) return this._cachesApi;
    return typeof globalThis.caches !== "undefined" ? globalThis.caches : null;
  }

  async _open() {
    if (this._disabled) return null;
    const api = this._api();
    if (!api || typeof api.open !== "function") {
      this._disabled = true;
      return null;
    }
    if (!this._openPromise) {
      this._openPromise = Promise.resolve()
        .then(() => api.open(this.cacheName))
        .catch(() => {
          this._disabled = true;
          this._openPromise = null;
          return null;
        });
    }
    return this._openPromise;
  }

  async get(folderScope, key, expectedStamp) {
    try {
      const cache = await this._open();
      if (!cache) return null;
      const url = buildThumbCacheUrl(folderScope, key, this._origin);
      const res = await cache.match(url);
      if (!res) return null;
      if (res.headers?.get?.(STAMP_HEADER) !== String(expectedStamp)) return null;
      const blob = await res.blob();
      return blob && blob.size > 0 ? blob : null;
    } catch {
      return null;
    }
  }

  async put(folderScope, key, stamp, blob) {
    if (!blob || !blob.size || typeof Response === "undefined") return false;
    try {
      const cache = await this._open();
      if (!cache) return false;
      const url = buildThumbCacheUrl(folderScope, key, this._origin);
      const res = new Response(blob, {
        status: 200,
        headers: {
          "Content-Type": blob.type || "image/webp",
          [STAMP_HEADER]: String(stamp),
        },
      });
      await cache.put(url, res);
      return true;
    } catch {
      return false;
    }
  }

  async delete(folderScope, key) {
    try {
      const cache = await this._open();
      if (!cache) return false;
      const url = buildThumbCacheUrl(folderScope, key, this._origin);
      return Boolean(await cache.delete(url));
    } catch {
      return false;
    }
  }

  async clearAll() {
    this._openPromise = null;
    try {
      const api = this._api();
      if (!api || typeof api.delete !== "function") return false;
      return Boolean(await api.delete(this.cacheName));
    } catch {
      return false;
    }
  }
}

/**
 * Decode an in-memory `picture.dds` buffer into a WebP/PNG Blob (off-thread via
 * `decodeDdsToBlob`) and optionally seed `carThumbs` + `thumbCache` with the exact
 * on-disk `stamp` so returning to the garage is an instant cache hit with zero re-decode.
 */
export async function seedThumbFromDds({
  ddsBuffer,
  key = null,
  stamp = null,
  scope = "default",
  decodeDdsToBlob,
  thumbCache = null,
  carThumbs = null,
  thumbQueue = null,
  isStale = () => false,
  createObjectUrl = (blob) => URL.createObjectURL(blob),
  revokeObjectUrl = (url) => URL.revokeObjectURL(url),
}) {
  const blob = await decodeDdsToBlob(ddsBuffer);
  if (isStale()) return { blob, garageUrl: null };
  let garageUrl = null;
  if (key && stamp) {
    if (thumbCache) {
      thumbCache.put(scope, key, stamp, blob).catch(() => {});
    }
    if (thumbQueue) {
      thumbQueue.cancel(key);
    }
    if (carThumbs) {
      garageUrl = createObjectUrl(blob);
      const prev = carThumbs.get(key);
      if (prev?.url) revokeObjectUrl(prev.url);
      carThumbs.set(key, { stamp, url: garageUrl });
    }
  }
  return { blob, garageUrl };
}
