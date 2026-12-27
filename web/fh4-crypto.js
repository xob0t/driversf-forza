/**
 * Clean-room browser decryptor for Forza Horizon 4 `media/stripped/gamedbRC.slt`.
 *
 * Implements the Arxan TFIT white-box AES-256-CBC + AES-128-CMAC + CustomCRC32
 * `ObfuscationStream` algorithm documented in `research/fh4-gamedb.md`, reading the
 * shared key/table blob `src/dsfforza/formats/fh4_gamedb_keys.bin` (173,004 bytes).
 */

export const FH4_KEYS_MAGIC = "FH4DBK01";
export const FH4_KEYS_SIZE = 173004;
export const FH4_HEADER_SIZE = 36;
export const FH4_CHUNK_DATA_SIZE = 0x20000;
export const FH4_CHUNK_MAC_SIZE = 16;
export const FH4_CHUNK_STRIDE = FH4_CHUNK_DATA_SIZE + FH4_CHUNK_MAC_SIZE;

const DEC_ROUNDS = 17;
const MAC_ROUNDS = 13;
const POOL_TABLES = 84;
const POOL_BYTES = POOL_TABLES * 1024;

const PLAIN_ORDER = new Uint8Array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]);
const DEC_INNER_ORDER = new Uint8Array([0, 7, 10, 13, 1, 4, 11, 14, 2, 5, 8, 15, 3, 6, 9, 12]);
const MAC_INNER_ORDER = new Uint8Array([0, 5, 10, 15, 3, 4, 9, 14, 2, 7, 8, 13, 1, 6, 11, 12]);
const SQLITE_MAGIC = [
  0x53, 0x51, 0x4c, 0x69, 0x74, 0x65, 0x20, 0x66,
  0x6f, 0x72, 0x6d, 0x61, 0x74, 0x20, 0x33, 0x00,
];

function buildCrcTables() {
  const crc32Table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) {
      c = c & 1 ? (0xedb88320 ^ (c >>> 1)) >>> 0 : c >>> 1;
    }
    crc32Table[n] = c;
  }
  const crcMap = new Uint8Array(256);
  for (let b = 0; b < 128; b++) {
    crcMap[b] = b >= 65 && b <= 90 ? b + 32 : b;
  }
  // Signed-char lookup underflow reads crc32Table[224..255] in little-endian byte order.
  const dv = new DataView(crcMap.buffer, 128, 128);
  for (let i = 0; i < 32; i++) {
    dv.setUint32(i * 4, crc32Table[224 + i], true);
  }
  return { crc32Table, crcMap };
}

function cmacSubkeyShift(block) {
  const out = new Uint8Array(16);
  const carry = (block[0] & 0x80) !== 0;
  for (let i = 0; i < 15; i++) {
    out[i] = ((block[i] << 1) | (block[i + 1] >>> 7)) & 0xff;
  }
  out[15] = ((block[15] << 1) ^ (carry ? 0x87 : 0)) & 0xff;
  return out;
}

function readU32LEArray(bytes, byteOffset, count) {
  const out = new Uint32Array(count);
  const dv = new DataView(bytes.buffer, bytes.byteOffset + byteOffset, count * 4);
  for (let i = 0; i < count; i++) {
    out[i] = dv.getUint32(i * 4, true);
  }
  return out;
}

function buildRoundTables(poolU32, slotsBytes, rounds) {
  // Flat array of length `rounds * 16`, each element a 256-entry Uint32Array view.
  const tables = new Array(rounds * 16);
  for (let i = 0; i < rounds * 16; i++) {
    const tIdx = slotsBytes[i];
    tables[i] = poolU32.subarray(tIdx * 256, (tIdx + 1) * 256);
  }
  return tables;
}

const _TMP_BLOCK = new Uint8Array(16);

function processBlock(state, tables, keys, rounds, innerOrder) {
  const tmp = _TMP_BLOCK;
  for (let r = 0; r < rounds; r++) {
    const order = r <= 1 || r === rounds - 1 ? PLAIN_ORDER : innerOrder;
    const tBase = r * 16;
    const kBase = r * 4;
    let a = order[0], b = order[1], c = order[2], d = order[3];
    let val = tables[tBase + a][state[a]] ^ tables[tBase + b][state[b]] ^ tables[tBase + c][state[c]] ^ tables[tBase + d][state[d]] ^ keys[kBase];
    tmp[0] = val & 0xff;
    tmp[1] = (val >>> 8) & 0xff;
    tmp[2] = (val >>> 16) & 0xff;
    tmp[3] = (val >>> 24) & 0xff;

    a = order[4]; b = order[5]; c = order[6]; d = order[7];
    val = tables[tBase + a][state[a]] ^ tables[tBase + b][state[b]] ^ tables[tBase + c][state[c]] ^ tables[tBase + d][state[d]] ^ keys[kBase + 1];
    tmp[4] = val & 0xff;
    tmp[5] = (val >>> 8) & 0xff;
    tmp[6] = (val >>> 16) & 0xff;
    tmp[7] = (val >>> 24) & 0xff;

    a = order[8]; b = order[9]; c = order[10]; d = order[11];
    val = tables[tBase + a][state[a]] ^ tables[tBase + b][state[b]] ^ tables[tBase + c][state[c]] ^ tables[tBase + d][state[d]] ^ keys[kBase + 2];
    tmp[8] = val & 0xff;
    tmp[9] = (val >>> 8) & 0xff;
    tmp[10] = (val >>> 16) & 0xff;
    tmp[11] = (val >>> 24) & 0xff;

    a = order[12]; b = order[13]; c = order[14]; d = order[15];
    val = tables[tBase + a][state[a]] ^ tables[tBase + b][state[b]] ^ tables[tBase + c][state[c]] ^ tables[tBase + d][state[d]] ^ keys[kBase + 3];
    tmp[12] = val & 0xff;
    tmp[13] = (val >>> 8) & 0xff;
    tmp[14] = (val >>> 16) & 0xff;
    tmp[15] = (val >>> 24) & 0xff;

    state[0] = tmp[0]; state[1] = tmp[1]; state[2] = tmp[2]; state[3] = tmp[3];
    state[4] = tmp[4]; state[5] = tmp[5]; state[6] = tmp[6]; state[7] = tmp[7];
    state[8] = tmp[8]; state[9] = tmp[9]; state[10] = tmp[10]; state[11] = tmp[11];
    state[12] = tmp[12]; state[13] = tmp[13]; state[14] = tmp[14]; state[15] = tmp[15];
  }
}

export function parseFh4KeyBlob(raw) {
  const bytes = raw instanceof Uint8Array ? raw : new Uint8Array(raw);
  if (bytes.byteLength !== FH4_KEYS_SIZE) {
    throw new Error(`Invalid FH4 key blob size: ${bytes.byteLength} (expected ${FH4_KEYS_SIZE})`);
  }
  let magic = "";
  for (let i = 0; i < 8; i++) magic += String.fromCharCode(bytes[i]);
  if (magic !== FH4_KEYS_MAGIC) {
    throw new Error(`Invalid FH4 key blob magic: ${magic}`);
  }
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const seed = dv.getUint32(8, true);

  let off = 12;
  const decPool = readU32LEArray(bytes, off, POOL_TABLES * 256);
  off += POOL_BYTES;
  const decSlots = bytes.subarray(off, off + DEC_ROUNDS * 16);
  off += DEC_ROUNDS * 16;
  const decKeys = readU32LEArray(bytes, off, DEC_ROUNDS * 4);
  off += DEC_ROUNDS * 16;

  const macPool = readU32LEArray(bytes, off, POOL_TABLES * 256);
  off += POOL_BYTES;
  const macSlots = bytes.subarray(off, off + MAC_ROUNDS * 16);
  off += MAC_ROUNDS * 16;
  const macKeys = readU32LEArray(bytes, off, MAC_ROUNDS * 4);

  const decTables = buildRoundTables(decPool, decSlots, DEC_ROUNDS);
  const macTables = buildRoundTables(macPool, macSlots, MAC_ROUNDS);

  const zero = new Uint8Array(16);
  processBlock(zero, macTables, macKeys, MAC_ROUNDS, MAC_INNER_ORDER);
  const macK1 = cmacSubkeyShift(zero);
  const macK2 = cmacSubkeyShift(macK1);
  const { crc32Table, crcMap } = buildCrcTables();

  return { seed, decTables, decKeys, macTables, macKeys, macK1, macK2, crc32Table, crcMap };
}

function cmacCompute(data, kb) {
  const len = data.byteLength;
  if (len === 0) throw new Error("Cannot compute CMAC of empty input");
  const rem = len % 16;
  const lastStart = rem === 0 ? len - 16 : len - rem;

  const chain = new Uint8Array(16);
  const { macTables, macKeys } = kb;
  for (let off = 0; off < lastStart; off += 16) {
    for (let i = 0; i < 16; i++) chain[i] ^= data[off + i];
    processBlock(chain, macTables, macKeys, MAC_ROUNDS, MAC_INNER_ORDER);
  }

  const last = new Uint8Array(16);
  let subkey;
  if (rem === 0) {
    last.set(data.subarray(lastStart, lastStart + 16));
    subkey = kb.macK1;
  } else {
    last.set(data.subarray(lastStart));
    last[rem] = 0x80;
    subkey = kb.macK2;
  }
  for (let i = 0; i < 16; i++) chain[i] ^= last[i] ^ subkey[i];
  processBlock(chain, macTables, macKeys, MAC_ROUNDS, MAC_INNER_ORDER);
  return chain;
}

function bytesEqual(a, b) {
  if (a.byteLength !== b.byteLength) return false;
  for (let i = 0; i < a.byteLength; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function parseHeader(header, totalSize, kb) {
  if (header.byteLength < FH4_HEADER_SIZE || totalSize <= FH4_HEADER_SIZE) return null;
  const bodyLen = totalSize - FH4_HEADER_SIZE;
  if (bodyLen % FH4_CHUNK_STRIDE !== 0) return null;
  const chunkCount = bodyLen / FH4_CHUNK_STRIDE;
  const dv = new DataView(header.buffer, header.byteOffset, FH4_HEADER_SIZE);
  const padSize = dv.getUint32(16, true);
  if (padSize > FH4_CHUNK_DATA_SIZE) return null;
  const dataBytes = chunkCount * FH4_CHUNK_DATA_SIZE;
  if (dataBytes >= 0x100000000) return null;

  const integrity = new Uint8Array(24);
  const idv = new DataView(integrity.buffer);
  idv.setUint32(0, dataBytes, true);
  integrity.set(header.subarray(0, 16), 4);
  idv.setUint32(20, padSize, true);

  const expected = cmacCompute(integrity, kb);
  if (!bytesEqual(expected, header.subarray(20, 36))) return null;
  return { baseIv: header.subarray(0, 16), padSize, chunkCount };
}

export function isEncryptedFh4GameDbHeader(headerBytes, totalSize, keyBlobOrParsed) {
  const kb = keyBlobOrParsed?.decTables ? keyBlobOrParsed : parseFh4KeyBlob(keyBlobOrParsed);
  const hdr = headerBytes instanceof Uint8Array ? headerBytes : new Uint8Array(headerBytes);
  return parseHeader(hdr, totalSize, kb) !== null;
}

function deobfuscateChunk(chunk, byteOffset, kb) {
  const { seed, crc32Table, crcMap } = kb;
  const inc = (seed + 1) >>> 0;
  let step = (seed + Math.imul(inc, byteOffset >>> 2)) >>> 0;
  const len = chunk.byteLength;
  for (let i = 0; i < len; i += 4) {
    let r = 0xffffffff;
    r = (r >>> 8) ^ crc32Table[(r ^ crcMap[step & 0xff]) & 0xff];
    r = (r >>> 8) ^ crc32Table[(r ^ crcMap[(step >>> 8) & 0xff]) & 0xff];
    r = (r >>> 8) ^ crc32Table[(r ^ crcMap[(step >>> 16) & 0xff]) & 0xff];
    r = (r >>> 8) ^ crc32Table[(r ^ crcMap[(step >>> 24) & 0xff]) & 0xff];
    const h = (~r) >>> 0;
    chunk[i] ^= h & 0xff;
    chunk[i + 1] ^= (h >>> 8) & 0xff;
    chunk[i + 2] ^= (h >>> 16) & 0xff;
    chunk[i + 3] ^= (h >>> 24) & 0xff;
    step = (step + inc) >>> 0;
  }
}

export function decryptFh4GameDb(encBytes, keyBlobOrParsed, { verifyChunkMacs = true, onProgress = null } = {}) {
  const data = encBytes instanceof Uint8Array ? encBytes : new Uint8Array(encBytes);
  const kb = keyBlobOrParsed?.decTables ? keyBlobOrParsed : parseFh4KeyBlob(keyBlobOrParsed);
  const parsed = parseHeader(data.subarray(0, FH4_HEADER_SIZE), data.byteLength, kb);
  if (!parsed) {
    throw new Error("Not a valid encrypted FH4 GameDB (header framing or CMAC mismatch)");
  }
  const { baseIv, padSize, chunkCount } = parsed;
  const outLen = chunkCount * FH4_CHUNK_DATA_SIZE - padSize;
  const out = new Uint8Array(outLen);
  const prev = new Uint8Array(16);
  prev.set(baseIv);

  const block = new Uint8Array(16);
  const chunkBuf = new Uint8Array(FH4_CHUNK_DATA_SIZE);
  const { decTables, decKeys } = kb;

  for (let b = 0; b < chunkCount; b++) {
    const chunkOff = FH4_HEADER_SIZE + b * FH4_CHUNK_STRIDE;
    for (let pos = 0; pos < FH4_CHUNK_DATA_SIZE; pos += 16) {
      const ct = data.subarray(chunkOff + pos, chunkOff + pos + 16);
      block.set(ct);
      processBlock(block, decTables, decKeys, DEC_ROUNDS, DEC_INNER_ORDER);
      for (let i = 0; i < 16; i++) chunkBuf[pos + i] = block[i] ^ prev[i];
      prev.set(ct);
    }

    const ctMac = data.subarray(chunkOff + FH4_CHUNK_DATA_SIZE, chunkOff + FH4_CHUNK_STRIDE);
    block.set(ctMac);
    processBlock(block, decTables, decKeys, DEC_ROUNDS, DEC_INNER_ORDER);
    for (let i = 0; i < 16; i++) block[i] ^= prev[i];
    prev.set(ctMac);

    if (verifyChunkMacs) {
      const computed = cmacCompute(chunkBuf, kb);
      if (!bytesEqual(computed, block)) {
        throw new Error(`FH4 GameDB chunk ${b} CMAC mismatch`);
      }
    }

    deobfuscateChunk(chunkBuf, b * FH4_CHUNK_DATA_SIZE, kb);
    const writeLen = b === chunkCount - 1 ? FH4_CHUNK_DATA_SIZE - padSize : FH4_CHUNK_DATA_SIZE;
    out.set(chunkBuf.subarray(0, writeLen), b * FH4_CHUNK_DATA_SIZE);
    if (onProgress && (b === chunkCount - 1 || (b & 15) === 15)) {
      onProgress(b + 1, chunkCount);
    }
  }

  for (let i = 0; i < SQLITE_MAGIC.length; i++) {
    if (out[i] !== SQLITE_MAGIC[i]) {
      throw new Error("Decrypted FH4 GameDB does not begin with a SQLite 3 header");
    }
  }
  return out;
}
