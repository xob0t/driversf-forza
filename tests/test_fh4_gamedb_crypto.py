"""Offline unit tests for FH4 gamedbRC.slt TFIT + ObfuscationStream decryption (Python and JS)."""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from dsfforza import REPO
from dsfforza.formats import fh4_gamedb_crypto


def _synthetic_valid_header(chunk_count: int = 1, pad_size: int = 0x2000) -> bytes:
    """Build a synthetic 36-byte FH4 TFIT header with a valid header CMAC."""
    kb = fh4_gamedb_crypto._load_keys()
    base_iv = bytes(range(16))
    data_bytes = chunk_count * fh4_gamedb_crypto.CHUNK_DATA_SIZE
    integrity = struct.pack("<I", data_bytes) + base_iv + struct.pack("<I", pad_size)
    header_mac = fh4_gamedb_crypto._cmac_compute(integrity, kb)
    return base_iv + struct.pack("<I", pad_size) + header_mac


class TestFh4GameDbCrypto(unittest.TestCase):
    def test_key_blob_loads_and_matches_crc_derivation(self) -> None:
        raw = fh4_gamedb_crypto.KEYS_PATH.read_bytes()
        self.assertEqual(len(raw), fh4_gamedb_crypto.KEYS_SIZE)
        self.assertEqual(raw[:8], fh4_gamedb_crypto.KEYS_MAGIC)
        kb = fh4_gamedb_crypto._load_keys()
        self.assertEqual(kb.seed, 0x86218FA4)
        self.assertEqual(kb.dec_tables.shape, (17, 16, 256))
        self.assertEqual(kb.mac_tables.shape, (13, 16, 256))
        self.assertEqual(kb.crc_map[ord("A")], ord("a"))
        self.assertEqual(kb.crc_map[ord("z")], ord("z"))
        # Signed-char underflow maps indices 128..255 to crc32_table[224..255] LE
        expected_tail = struct.pack("<32I", *(int(x) for x in kb.crc32_table[224:256]))
        self.assertEqual(bytes(kb.crc_map[128:]), expected_tail)

    def test_header_validation_and_chunk_mac_rejection(self) -> None:
        hdr = _synthetic_valid_header(chunk_count=1, pad_size=0x2000)
        blob = hdr + bytes(fh4_gamedb_crypto.CHUNK_STRIDE)

        self.assertTrue(fh4_gamedb_crypto.is_encrypted_fh4_gamedb(blob))
        # Plaintext SQLite is rejected as encrypted
        self.assertFalse(fh4_gamedb_crypto.is_encrypted_fh4_gamedb(fh4_gamedb_crypto.SQLITE_MAGIC + bytes(100)))
        # Truncated or bad stride rejected
        self.assertFalse(fh4_gamedb_crypto.is_encrypted_fh4_gamedb(blob[:-1]))
        # Tampered header MAC rejected
        bad_hdr = bytearray(blob)
        bad_hdr[35] ^= 0x01
        self.assertFalse(fh4_gamedb_crypto.is_encrypted_fh4_gamedb(bytes(bad_hdr)))

        # Valid header but zeroed ciphertext fails chunk 0 CMAC verification
        with self.assertRaisesRegex(ValueError, "chunk 0 CMAC mismatch"):
            fh4_gamedb_crypto.decrypt_bytes(blob)

    def test_file_detection_and_plaintext_passthrough(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dsff-fh4-crypto-") as tmp:
            root = Path(tmp)
            plain = root / "plain.slt"
            plain.write_bytes(fh4_gamedb_crypto.SQLITE_MAGIC + bytes(128))
            self.assertFalse(fh4_gamedb_crypto.is_encrypted_fh4_gamedb(plain))
            self.assertEqual(fh4_gamedb_crypto.ensure_decrypted(plain), plain)

            enc = root / "gamedbRC.slt"
            enc.write_bytes(_synthetic_valid_header(1, 0x100) + bytes(fh4_gamedb_crypto.CHUNK_STRIDE))
            self.assertTrue(fh4_gamedb_crypto.is_encrypted_fh4_gamedb(enc))

            garbage = root / "garbage.slt"
            garbage.write_bytes(b"not sqlite and not tfit" * 10)
            self.assertFalse(fh4_gamedb_crypto.is_encrypted_fh4_gamedb(garbage))
            with self.assertRaises(ValueError):
                fh4_gamedb_crypto.ensure_decrypted(garbage)

    def test_js_crypto_fs_bridge_and_worker_auto_decrypt_cache(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        hdr_hex = _synthetic_valid_header(chunk_count=1, pad_size=0x2000).hex()
        crypto_url = (REPO / "web" / "fh4-crypto.js").resolve().as_uri()
        bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        worker_url = (REPO / "web" / "worker.js").resolve().as_uri()
        keys_path = (REPO / "src" / "dsfforza" / "formats" / "fh4_gamedb_keys.bin").resolve().as_posix()

        script = f"""
import assert from "node:assert/strict";
import fs from "node:fs";
import * as fh4Crypto from {crypto_url!r};
import * as bridge from {bridge_url!r};
import * as workerMod from {worker_url!r};

const keyBytes = new Uint8Array(fs.readFileSync({keys_path!r}));
const kb = fh4Crypto.parseFh4KeyBlob(keyBytes);
assert.equal(kb.seed, 0x86218fa4);

// 1. JS header CMAC validation matches Python's synthetic header
const hdr = Uint8Array.from(Buffer.from({hdr_hex!r}, "hex"));
const syntheticSize = fh4Crypto.FH4_HEADER_SIZE + fh4Crypto.FH4_CHUNK_STRIDE;
assert.equal(fh4Crypto.isEncryptedFh4GameDbHeader(hdr, syntheticSize, kb), true);
const badHdr = new Uint8Array(hdr);
badHdr[35] ^= 1;
assert.equal(fh4Crypto.isEncryptedFh4GameDbHeader(badHdr, syntheticSize, kb), false);

// Tampered chunk fails CMAC in JS too
const fakeEnc = new Uint8Array(syntheticSize);
fakeEnc.set(hdr, 0);
assert.throws(() => fh4Crypto.decryptFh4GameDb(fakeEnc, kb), /chunk 0 CMAC mismatch/);

// 2. fs-bridge recognizes media/stripped/gamedbRC.slt and standalone encrypted .slt
assert.equal(bridge.canonicalFh4MediaRelPath("stripped/gamedbrc.slt"), "media/stripped/gamedbRC.slt");
const fakeFile = new File([fakeEnc], "gamedbRC.slt", {{ lastModified: 1700000000000 }});
assert.equal(await bridge.probeForzaFile(fakeFile), "fh4_db_encrypted");

// 3. worker.js reuses cached decrypted /repo/out/db/fh4_gamedb.slt when stamp matches
const files = new Map();
files.set("/repo/src/dsfforza/formats/fh4_gamedb_keys.bin", keyBytes);
files.set("/repo/out/db/fh4_gamedb.slt", new TextEncoder().encode("SQLite format 3\\0dummy"));
files.set(
  "/repo/out/db/fh4_gamedb.stamp.json",
  new TextEncoder().encode(JSON.stringify({{ name: "gamedbRC.slt", size: fakeFile.size, lastModified: fakeFile.lastModified }})),
);
const fakeFS = {{
  filesystems: {{ WORKERFS: "WORKERFS" }},
  isFile() {{ return true; }},
  mkdirTree() {{}},
  mount() {{}},
  unmount() {{}},
  lstat() {{ throw new Error("ENOENT"); }},
  stat(p) {{
    if (!files.has(p)) throw new Error("ENOENT");
    return {{ mode: 0o100644, size: files.get(p).byteLength }};
  }},
  readFile(p) {{
    if (!files.has(p)) throw new Error("ENOENT");
    return files.get(p);
  }},
  writeFile(p, data) {{ files.set(p, new Uint8Array(data)); }},
  symlink() {{}},
}};
workerMod.resetWorkerMountState();
const mounted = await workerMod.mountUserFiles(fakeFS, [], [
  {{ kind: "fh4_media", relPath: "media/cars/FOR_MustangSVTCobraR_93.zip", file: new File(["x"], "FOR_MustangSVTCobraR_93.zip", {{ lastModified: 1 }}) }},
  {{ kind: "fh4_media", relPath: "media/stripped/gamedbRC.slt", file: fakeFile }},
]);
assert.ok(mounted.includes("/repo/assets/fh4/media/cars"));
assert.ok(mounted.includes("/repo/out/db/fh4_gamedb.slt"));
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
