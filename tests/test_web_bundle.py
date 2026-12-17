"""Unit tests for tools/web-builder/bundle.py, run-car.mjs XMA wiring, and web-builder CI."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import builder_version, dsfcar, install_ops, package, thirdparty

BUNDLE_PATH = REPO / "tools" / "web-builder" / "bundle.py"
WORKFLOW_PATH = REPO / ".github" / "workflows" / "web-builder.yml"
RUN_CAR_PATH = REPO / "tools" / "web-builder" / "run-car.mjs"


def _load_bundle():
    spec = importlib.util.spec_from_file_location("dsff_web_bundle_under_test", BUNDLE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_workflow_sections(text: str) -> dict[str, str]:
    """Validate basic YAML syntax and return top-level key -> block body."""
    lines = text.splitlines()
    sections: dict[str, list[str]] = {}
    current_key: str | None = None
    in_block_scalar_indent: int | None = None

    for lineno, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            if current_key is not None:
                sections[current_key].append(raw)
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if "\t" in raw[: indent + 1]:
            raise AssertionError(f"YAML line {lineno} uses tab indentation: {raw!r}")
        if in_block_scalar_indent is not None:
            if indent > in_block_scalar_indent:
                assert current_key is not None
                sections[current_key].append(raw)
                continue
            in_block_scalar_indent = None
        if indent == 0:
            match = re.match(r"^([A-Za-z0-9_-]+):(?:\s*(.*))?$", raw)
            if not match:
                raise AssertionError(f"YAML line {lineno} invalid top-level entry: {raw!r}")
            current_key = match.group(1)
            sections[current_key] = [raw]
            if (match.group(2) or "").strip() in ("|", ">", "|-", ">-"):
                in_block_scalar_indent = 0
            continue
        assert current_key is not None, f"YAML line {lineno} indented before any top-level key"
        if stripped.startswith("- "):
            rest = stripped[2:].strip()
            if rest.endswith(("|", ">", "|-", ">-")):
                in_block_scalar_indent = indent
        else:
            if ":" not in stripped:
                raise AssertionError(f"YAML line {lineno} missing ':' in mapping entry: {raw!r}")
            _, _, rhs = stripped.partition(":")
            if rhs.strip() in ("|", ">", "|-", ">-"):
                in_block_scalar_indent = indent
        sections[current_key].append(raw)

    return {k: "\n".join(v) for k, v in sections.items()}


class TestWebBundle(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bundle = _load_bundle()

    def test_bundle_allow_missing_manifest_and_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "web-dist"
            missing = root / "does-not-exist"
            manifest = self.bundle.build_bundle(
                out_dir,
                version="v0.4.0",
                asi=missing / "dsfcars.asi",
                accel_so=missing / "dsff_accel.so",
                xma_dir=missing / "xma",
                web_dir=missing / "web",
                require_all=False,
            )

            disk_manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest, disk_manifest)
            self.assertEqual(manifest["version"], "v0.4.0")
            self.assertEqual(manifest["builder"], "release v0.4.0")
            self.assertEqual(
                manifest["pyodide"],
                {
                    "version": "314.0.8",
                    "indexURL": "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/",
                    "platform": "emscripten_5_0_3",
                },
            )
            self.assertEqual(manifest["vanilla"]["dngvehicles_sha256"], install_ops.VANILLA_ARCHIVE_SHA256)

            asi_entry = manifest["runtime"]["dsfcars_asi"]
            self.assertEqual(asi_entry["path"], "plugins/dsfcars.asi")
            self.assertIsNone(asi_entry["download"])
            self.assertIsNone(asi_entry["sha256"])
            self.assertEqual(
                asi_entry["required_capabilities"],
                [
                    "archive.packages",
                    "archive.ids",
                    "archive.gui_pictures",
                    "lua.packages",
                    "lua.bootstrap",
                    "locale.strings",
                    "hud.fonts",
                    "archive.lamp_shaders_v3",
                ],
            )
            self.assertTrue(set(asi_entry["required_capabilities"]).issubset(dsfcar.CAPABILITIES))

            dnghook = thirdparty.TOOLS["dnghook"]
            self.assertEqual(
                manifest["runtime"]["dnghook"],
                {
                    "path": "plugins/DriverNGHook.asi",
                    "version": dnghook.version,
                    "url": dnghook.url,
                    "archive_sha256": dnghook.sha256,
                },
            )
            asi_loader = thirdparty.TOOLS["asi-loader"]
            self.assertEqual(
                manifest["runtime"]["asi_loader"],
                {
                    "names": list(install_ops.ASI_LOADER_NAMES),
                    "version": asi_loader.version,
                    "url": asi_loader.url,
                    "archive_sha256": asi_loader.sha256,
                },
            )
            self.assertEqual(manifest["runtime"]["vc_redist_x86_url"], install_ops.VC_REDIST_URL)

            assets = manifest["assets"]
            for absent_key in ("accel_so", "accel_stamp", "xma_wasm", "xma_mjs"):
                self.assertIsNone(assets[absent_key], absent_key)
            for present_key in ("dsfforza_zip", "xma_decode", "dsfcars_ini", "bootstrap_lua", "register_lua"):
                rel = assets[present_key]
                self.assertIsInstance(rel, str, present_key)
                self.assertTrue((out_dir / rel).is_file(), f"missing {rel}")

            decode_text = (out_dir / assets["xma_decode"]).read_text(encoding="utf-8")
            self.assertIn("./xma_wasm.mjs", decode_text)
            self.assertNotIn("../../out/xma-wasm/xma_wasm.mjs", decode_text)

            zip_path = out_dir / assets["dsfforza_zip"]
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
                self.assertIn("src/dsfforza/__init__.py", names)
                self.assertIn("VERSION", names)
                self.assertIn("research/forza-roster.tsv", names)
                self.assertIn("research/vehicles.tsv", names)
                self.assertIn("tools/asi/dsfcars.ini", names)
                self.assertIn("tools/game/lua/player/bootstrap.lua", names)
                self.assertIn("tools/game/lua/dsfcars/register.lua", names)
                self.assertTrue(any(n.startswith("tools/batches/") for n in names))
                refused_hits = [n for n in names if n.lower().endswith(package.REFUSED)]
                self.assertEqual(refused_hits, [])

                extracted = root / "extracted-repo"
                extracted.mkdir()
                (extracted / "VERSION").write_bytes(zf.read("VERSION"))
                self.assertEqual(builder_version.read(extracted), manifest["builder"])

    def test_bundle_require_all_fails_when_binaries_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing"
            with self.assertRaises(SystemExit) as ctx:
                self.bundle.build_bundle(
                    root / "out",
                    asi=missing / "dsfcars.asi",
                    accel_so=missing / "dsff_accel.so",
                    xma_dir=missing / "xma",
                    web_dir=missing / "web",
                    require_all=True,
                )
            msg = str(ctx.exception)
            for name in ("dsfcars.asi", "dsff_accel.so", "dsff_accel.wasm.build.json", "xma_wasm.mjs", "xma_wasm.wasm"):
                self.assertIn(name, msg)

    def test_bundle_require_all_succeeds_with_stubs_and_web_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            asi_path = root / "asi" / "dsfcars.asi"
            accel_so = root / "accel" / "dsff_accel.so"
            accel_stamp = root / "accel" / "dsff_accel.wasm.build.json"
            xma_dir = root / "xma"
            web_dir = root / "web"
            out_dir = root / "dist"

            asi_bytes = b"MZ-stub-dsfcars-asi-payload"
            asi_path.parent.mkdir(parents=True)
            asi_path.write_bytes(asi_bytes)

            accel_so.parent.mkdir(parents=True)
            accel_so.write_bytes(b"\x00asm\x01\x00\x00\x00")
            accel_stamp.write_text('{"abi": 8, "platform": "emscripten_5_0_3"}\n', encoding="utf-8")

            xma_dir.mkdir(parents=True)
            (xma_dir / "xma_wasm.mjs").write_text("export default async function () {}\n", encoding="utf-8")
            (xma_dir / "xma_wasm.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00")

            (web_dir / "js").mkdir(parents=True)
            (web_dir / "index.html").write_text("<!doctype html><title>Web Builder</title>\n", encoding="utf-8")
            (web_dir / "js" / "app.js").write_text("console.log('ready');\n", encoding="utf-8")

            manifest = self.bundle.build_bundle(
                out_dir,
                version="v0.5.0",
                asi=asi_path,
                accel_so=accel_so,
                xma_dir=xma_dir,
                web_dir=web_dir,
                require_all=True,
            )

            expected_sha = hashlib.sha256(asi_bytes).hexdigest().upper()
            self.assertEqual(manifest["runtime"]["dsfcars_asi"]["download"], "assets/dsfcars.asi")
            self.assertEqual(manifest["runtime"]["dsfcars_asi"]["sha256"], expected_sha)
            self.assertEqual((out_dir / "assets" / "dsfcars.asi").read_bytes(), asi_bytes)

            for key, rel in manifest["assets"].items():
                self.assertIsNotNone(rel, key)
                self.assertTrue((out_dir / rel).is_file(), f"missing {key}: {rel}")

            self.assertTrue((out_dir / "index.html").is_file())
            self.assertTrue((out_dir / "js" / "app.js").is_file())

            # Re-bundling without binaries clears stale binary copies from assets/.
            missing = root / "missing"
            manifest2 = self.bundle.build_bundle(
                out_dir,
                version="v0.5.0",
                asi=missing / "dsfcars.asi",
                accel_so=missing / "dsff_accel.so",
                xma_dir=missing / "xma",
                web_dir=web_dir,
                require_all=False,
            )
            self.assertIsNone(manifest2["runtime"]["dsfcars_asi"]["download"])
            self.assertIsNone(manifest2["assets"]["accel_so"])
            self.assertFalse((out_dir / "assets" / "dsfcars.asi").exists())
            self.assertFalse((out_dir / "assets" / "dsff_accel.so").exists())
            self.assertFalse((out_dir / "assets" / "xma_wasm.wasm").exists())

    def test_select_zip_files_refuses_prohibited_extensions(self) -> None:
        base = [*self.bundle.ZIP_FILES, "src/dsfforza/__init__.py"]
        for ext in (".iso", ".sp", ".fchunk", ".slt", ".xex", ".dat", ".chnk"):
            with self.subTest(ext=ext), self.assertRaises(SystemExit) as ctx:
                self.bundle.select_zip_files([*base, f"src/dsfforza/bad{ext}"])
            self.assertIn(f"bad{ext}", str(ctx.exception))

    def test_cli_main_allow_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "cli-dist"
            missing = root / "missing"
            rc = self.bundle.main(
                [
                    "--out",
                    str(out_dir),
                    "--asi",
                    str(missing / "dsfcars.asi"),
                    "--accel-so",
                    str(missing / "dsff_accel.so"),
                    "--xma-dir",
                    str(missing / "xma"),
                    "--web-dir",
                    str(missing / "web"),
                    "--allow-missing",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "manifest.json").is_file())
            self.assertTrue((out_dir / "assets" / "dsfforza.zip").is_file())

    def test_web_builder_workflow_yaml(self) -> None:
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        sections = _parse_workflow_sections(text)
        self.assertIn("name", sections)
        self.assertIn("on", sections)
        self.assertIn("jobs", sections)

        if importlib.util.find_spec("yaml") is not None:
            import yaml  # type: ignore[import-not-found]

            parsed = yaml.safe_load(text)
            self.assertIsInstance(parsed, dict)
            self.assertIn("jobs", parsed)

        self.assertIn("workflow_dispatch:", sections["on"])
        self.assertIn('tags: ["v*"]', sections["on"])
        self.assertNotIn("deploy_pages", text)
        jobs = sections["jobs"]
        for expected in (
            "build-asi:",
            "build-wasm:",
            "bundle:",
            "deploy-pages:",
            "runs-on: windows-latest",
            "runs-on: ubuntu-latest",
            r".\tools\asi\build.ps1 -Test -NoRun",
            "tools/accel/build-wasm.sh",
            "tools/xma-wasm/build.sh",
            "needs: [build-asi, build-wasm]",
            "tools/web-builder/bundle.py",
            "--require-all",
            "actions/upload-pages-artifact",
            "actions/deploy-pages",
            "pages: write",
            "id-token: write",
            "if: github.ref_type == 'tag'",
        ):
            self.assertIn(expected, jobs)
        self.assertEqual(jobs.count("if: github.ref_type == 'tag'"), 2)

    def test_run_car_mjs_wires_xma_wasm(self) -> None:
        text = RUN_CAR_PATH.read_text(encoding="utf-8")
        for needle in ("../xma-wasm/decode.mjs", "--no-xma-wasm", 'registerJsModule("dsff_xma"', "xma_wasm.mjs"):
            self.assertIn(needle, text)
        node = shutil.which("node")
        if node:
            res = subprocess.run([node, "--check", str(RUN_CAR_PATH)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_runtime_check_drops_dnghook_and_vc_redist_on_clean_install(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        runtime_check_url = (REPO / "web" / "runtime-check.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ canWriteUnpackedPackage, checkGameRuntime, checkPluginCapabilitiesForRequires }} from {json.dumps(runtime_check_url)};

function makeFile(data) {{
  const bytes = typeof data === "string" ? new TextEncoder().encode(data) : data;
  return {{
    size: bytes.byteLength,
    async arrayBuffer() {{ return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength); }},
    async text() {{ return new TextDecoder().decode(bytes); }},
    slice(start, end) {{ return makeFile(bytes.subarray(start, end)); }},
  }};
}}

function makeSource(entries) {{
  const map = new Map(Object.entries(entries).map(([k, v]) => [k.toLowerCase(), makeFile(v)]));
  return {{
    async exists(p) {{ return map.has(p.toLowerCase()); }},
    async pathExists(p) {{ return map.has(p.toLowerCase()); }},
    async getFile(p) {{ return map.get(p.toLowerCase()) ?? null; }},
  }};
}}

const spBytes = new TextEncoder().encode("vanilla-104-sp");
const spDigest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", spBytes)))
  .map((b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
const goodAsi = "MZ\\0DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages lua.bootstrap archive.lamp_shaders_v3\\0";
const oldAsi = "MZ\\0DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages archive.lamp_shaders\\0";
const goodAsiSha = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(goodAsi))))
  .map((b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();

const manifest = {{
  vanilla: {{ dngvehicles_sha256: spDigest }},
  runtime: {{
    dsfcars_asi: {{
      path: "plugins/dsfcars.asi",
      download: "assets/dsfcars.asi",
      sha256: goodAsiSha,
      required_capabilities: ["archive.packages", "archive.ids", "lua.packages", "lua.bootstrap", "archive.lamp_shaders_v3"],
    }},
    dnghook: {{ path: "plugins/DriverNGHook.asi", version: "0.7.2-fix2", url: "https://example.invalid/hook.7z" }},
    asi_loader: {{ names: ["dinput8.dll"], version: "v9.7.4", url: "https://example.invalid/loader.zip" }},
    vc_redist_x86_url: "https://example.invalid/vc_redist.x86.exe",
  }},
}};

const baseFiles = {{
  "Driver.exe": "MZ",
  "Install/dngvehicles.sp": spBytes,
  "plugins/dsfcars.asi": goodAsi,
  "dinput8.dll": "MZ InitializeASI",
  "plugins/dsfcars.ini": "[archive]\\npackages=1\\n",
  "Common/UserLuaScripts/bootstrap.lua": "-- dsfcars player bootstrap: registers the added cars with the game.\\n",
  "Common/UserLuaScripts/dsfcars/register.lua": "-- register\\n",
}};

// 1. Clean install: no DriverNGHook.asi, no VC++ x86 row.
const clean = await checkGameRuntime(makeSource(baseFiles), manifest);
assert.equal(clean.ok, true);
assert.deepEqual(clean.items.map((i) => i.id), ["vanilla_archive", "dsfcars_asi", "asi_loader", "text_runtime"]);

// 2. Third-party DriverNGHook.asi present: still no DriverNGHook or VC++ x86 row (dsfcars.asi coexists automatically).
const withHook = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/DriverNGHook.asi": "MZ" }}), manifest);
assert.equal(withHook.ok, true);
assert.deepEqual(withHook.items.map((i) => i.id), ["vanilla_archive", "dsfcars_asi", "asi_loader", "text_runtime"]);

// 3. Outdated dsfcars.asi (v1 lamp_shaders, missing lua.bootstrap & v2) and fallback default capabilities.
const outdated = await checkGameRuntime(makeSource({{
  "Driver.exe": "MZ",
  "Install/dngvehicles.sp": spBytes,
  "plugins/dsfcars.asi": oldAsi,
}}), {{ vanilla: manifest.vanilla, runtime: {{}} }});
assert.equal(outdated.ok, false);
assert.equal(outdated.items.some((i) => i.id === "dnghook" || i.id === "vc_redist"), false);
assert.equal(outdated.items.find((i) => i.id === "dsfcars_asi").status, "warn");
assert.match(outdated.items.find((i) => i.id === "dsfcars_asi").detail, /lua\\.bootstrap/);
assert.match(outdated.items.find((i) => i.id === "dsfcars_asi").detail, /archive\\.lamp_shaders_v3/);
assert.doesNotMatch(outdated.items.find((i) => i.id === "asi_loader").detail, /DriverNGHook/);

// 3b. P2 #1: Writable install compatibility gate blocks v2 ASI BEFORE any file is written,
// while allowing missing ASI (pre-install before copying plugin) and v3 ASI.
const v2Asi = "MZ\\0DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages lua.bootstrap archive.lamp_shaders_v2\\0";
const v2Check = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/dsfcars.asi": v2Asi }}), manifest);
assert.equal(v2Check.asiPresent, true);
assert.equal(v2Check.dsfcarsAsiReady, false);
const v3Members = new Map([["car.json", new TextEncoder().encode(JSON.stringify({{ requires: ["archive.packages", "archive.ids", "archive.lamp_shaders_v3"] }}))]]);
const v2Pre = checkPluginCapabilitiesForRequires(v2Check, manifest.runtime.dsfcars_asi.required_capabilities);
assert.equal(v2Pre.ok, false);
assert.deepEqual(v2Pre.missing, ["archive.lamp_shaders_v3"]);
const v2Write = canWriteUnpackedPackage(v2Check, v3Members);
assert.equal(v2Write.ok, false);
assert.match(v2Write.reason, /archive\\.lamp_shaders_v3/);
const cleanWrite = canWriteUnpackedPackage(clean, v3Members);
assert.equal(cleanWrite.ok, true);
const noAsiCheck = await checkGameRuntime(makeSource({{ "Driver.exe": "MZ", "Install/dngvehicles.sp": spBytes }}), manifest);
assert.equal(noAsiCheck.asiPresent, false);
assert.equal(canWriteUnpackedPackage(noAsiCheck, v3Members).ok, true);

// 4. Relative game/mod/repo paths in runtime-check messages use POSIX forward slashes.
const missingAndLegacy = await checkGameRuntime(makeSource({{
  "Driver.exe": "MZ",
  "Install/dngvehicles.sp": spBytes,
  "dsfforza": "dir",
  "dinput8.dll": "MZ other-dll",
}}), manifest);
assert.match(missingAndLegacy.items.find((i) => i.id === "legacy_layout").detail, /tools\\/install\\.ps1/);
assert.match(missingAndLegacy.items.find((i) => i.id === "dsfcars_asi").detail, /<game>\\/plugins\\/dsfcars\\.asi/);
assert.match(missingAndLegacy.items.find((i) => i.id === "asi_loader").detail, /plugins\\/\\*\\.asi/);
for (const item of missingAndLegacy.items) {{
  assert.doesNotMatch(item.detail, /\\\\/);
}}

const legacyCapAsi = "MZ\\0DSFFORZA-CAPABILITIES: archive.packages\\0";
const withLegacyCap = await checkGameRuntime(makeSource({{
  "Driver.exe": "MZ",
  "Install/dngvehicles.sp": spBytes,
  "plugins/dsfcars.asi": legacyCapAsi,
}}), manifest);
assert.match(withLegacyCap.items.find((i) => i.id === "dsfcars_asi").detail, /dsfforza\\/cars\\//);
assert.doesNotMatch(withLegacyCap.items.find((i) => i.id === "dsfcars_asi").detail, /\\\\/);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_dds_decode_js_matches_python_dxt5_and_dxt1_bit_for_bit(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        from dsfforza.formats import dds as dds_fmt

        # Build an 8x8 DXT5 DDS exercising both a0 > a1 and a0 <= a1 alpha modes and all color indices,
        # plus an 8x8 DXT1 DDS (c0 > c1 four-color mode).
        blocks_dxt5 = bytearray()
        # Block 0: a0=240 > a1=20, c0=0xF800 (red) > c1=0x001F (blue), all 16 indices varied
        blocks_dxt5 += bytes(
            [240, 20, 0x88, 0xC6, 0xFA, 0x10, 0x53, 0x9C, 0x00, 0xF8, 0x1F, 0x00, 0xE4, 0xB1, 0x6C, 0x39]
        )
        # Block 1: a0=40 <= a1=200 (6-entry + 0/255 alpha mode), c0=0x07E0 <= c1=0xFFE0 (still 4-color in DXT5!)
        blocks_dxt5 += bytes(
            [40, 200, 0xF8, 0x8D, 0x53, 0xCA, 0x71, 0x24, 0xE0, 0x07, 0xE0, 0xFF, 0x1B, 0x4E, 0xD2, 0x87]
        )
        # Block 2 & 3: encoded through dds.encode_dxt5 from a synthetic gradient
        grad = bytes((x * 37 + y * 53) & 255 for y in range(4) for x in range(8) for _ in range(1))
        rgba_half = bytearray(8 * 4 * 4)
        for i in range(8 * 4):
            rgba_half[4 * i : 4 * i + 4] = [grad[i], (grad[i] * 3) & 255, (255 - grad[i]) & 255, (i * 8) & 255]
        blocks_dxt5 += dds_fmt.encode_dxt5(rgba_half, 8, 4)
        dxt5_dds = dds_fmt.dds_header(8, 8, 1, fourcc=b"DXT5") + bytes(blocks_dxt5)
        w5, h5, py_rgba5 = dds_fmt.decode_dds(dxt5_dds)

        rgba_full = rgba_half + rgba_half
        dxt1_dds = dds_fmt.dds_file(rgba_full, 8, 8, mips=1, fourcc=b"DXT1")
        w1, h1, py_rgba1 = dds_fmt.decode_dds(dxt1_dds)

        dds_decode_url = (REPO / "web" / "dds-decode.js").resolve().as_uri()
        with tempfile.TemporaryDirectory() as tmp:
            p5 = Path(tmp) / "test5.dds"
            p1 = Path(tmp) / "test1.dds"
            p5.write_bytes(dxt5_dds)
            p1.write_bytes(dxt1_dds)
            script = f"""
import assert from "node:assert/strict";
import fs from "node:fs";
import {{ decodeDds }} from {json.dumps(dds_decode_url)};

const d5 = decodeDds(fs.readFileSync({json.dumps(str(p5))}));
assert.equal(d5.width, {w5});
assert.equal(d5.height, {h5});
assert.deepEqual(Buffer.from(d5.rgba), Buffer.from({json.dumps(py_rgba5.hex())}, "hex"));

const d1 = decodeDds(fs.readFileSync({json.dumps(str(p1))}));
assert.equal(d1.width, {w1});
assert.equal(d1.height, {h1});
assert.deepEqual(Buffer.from(d1.rgba), Buffer.from({json.dumps(py_rgba1.hex())}, "hex"));
"""
            res = subprocess.run(
                [node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False
            )
            self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_fs_bridge_persists_game_and_forza_handles(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";

const store = new Map();
globalThis.indexedDB = {{
  open() {{
    const req = {{ result: null, onupgradeneeded: null, onsuccess: null, onerror: null }};
    queueMicrotask(() => {{
      const db = {{
        objectStoreNames: {{ contains: () => true }},
        createObjectStore() {{}},
        transaction() {{
          const tx = {{ oncomplete: null, onerror: null }};
          return {{
            set oncomplete(fn) {{ tx.oncomplete = fn; }},
            get oncomplete() {{ return tx.oncomplete; }},
            set onerror(fn) {{ tx.onerror = fn; }},
            objectStore() {{
              return {{
                get(k) {{
                  const r = {{ result: store.get(k), onsuccess: null, onerror: null }};
                  queueMicrotask(() => r.onsuccess?.());
                  return r;
                }},
                put(v, k) {{
                  store.set(k, v);
                  queueMicrotask(() => tx.oncomplete?.());
                }},
                delete(k) {{
                  store.delete(k);
                  queueMicrotask(() => tx.oncomplete?.());
                }},
              }};
            }},
          }};
        }},
      }};
      req.result = db;
      req.onsuccess?.();
    }});
    return req;
  }},
}};

const mod = await import({json.dumps(fs_bridge_url)});

const mkHandle = (id, name, perm = "prompt") => ({{
  id,
  name,
  async isSameEntry(other) {{ return other?.id === id; }},
  async queryPermission() {{ return perm; }},
  async requestPermission() {{ return perm === "denied" ? "denied" : "granted"; }},
}});

const gameH = mkHandle("g1", "Driver San Francisco", "granted");
assert.equal(await mod.saveGameHandle(gameH), true);
const loadedGame = await mod.loadGameHandle();
assert.equal(loadedGame.name, "Driver San Francisco");
assert.equal(loadedGame.handle.id, "g1");
assert.equal(await mod.queryHandlePermission(loadedGame.handle, "readwrite"), "granted");

const forza1 = mkHandle("f1", "ForzaISOs", "prompt");
const forza1Dup = mkHandle("f1", "ForzaISOs", "granted");
const forza2 = mkHandle("f2", "FM4_DLC", "denied");
await mod.addSavedForzaHandle(forza1);
await mod.addSavedForzaHandle(forza2);
await mod.addSavedForzaHandle(forza1Dup);

const savedForza = await mod.loadSavedForzaHandles();
assert.equal(savedForza.length, 2);
assert.deepEqual(savedForza.map((x) => x.name), ["FM4_DLC", "ForzaISOs"]);
assert.equal(await mod.requestHandlePermission(forza1, "read"), true);
assert.equal(await mod.requestHandlePermission(forza2, "read"), false);

await mod.clearSavedForzaHandles();
assert.deepEqual(await mod.loadSavedForzaHandles(), []);
await mod.clearGameHandle();
assert.equal(await mod.loadGameHandle(), null);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_web_worker_pack_single_dsfcar_requires_lamp_shaders_v3(self) -> None:
        """P1 #2: web/worker_py.py _pack_single_dsfcar() requires archive.lamp_shaders_v3 (not v1/v2) for optics cars."""
        import importlib.util
        import io
        import struct

        from tests.test_dsfcar import vehc as make_vehc

        from dsfforza.convert import lamp_shaders as ls
        from dsfforza.formats import chnk
        from dsfforza.formats.vehicles import VSCT_RECORD

        spec = importlib.util.spec_from_file_location("web_worker_py", REPO / "web" / "worker_py.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def _leaf(tag: str, data: bytes) -> chnk.Entry:
            return chnk.Entry(
                tag=tag, offset=0, size=len(data), version=0, align_log2=4, name="", name_raw=b"", payload=data
            )

        def _cont(tag: str, kids: list[chnk.Entry]) -> chnk.Entry:
            return chnk.Entry(
                tag=tag,
                offset=0,
                size=0,
                version=0,
                align_log2=4,
                name="",
                name_raw=b"",
                chunk_version=3,
                children=kids,
            )

        marh_data = bytearray(40)
        struct.pack_into("<I", marh_data, 0, next(iter(ls.COLOUR_PASSES)))
        marh_data[16:24] = ls.UID_LENS_MUL
        full_v = make_vehc(304)
        full_v.children.append(
            _cont("MDXN", [_cont("DRSP", [_cont("MACO", [_cont("MARC", [_leaf("MARH", bytes(marh_data))])])])])
        )
        records = b"".join(VSCT_RECORD.pack(266, 1, 2, 3, b"host", *range(6)) for _ in range(3))
        buf = io.BytesIO()
        chnk.write_chunk(buf, None, [full_v, make_vehc(None), make_vehc(None), _leaf("VSCT", records)])
        car_sp = buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "test.dsfcar"
            entry = {
                "game": "FH1",
                "media": "TEST_Car_12",
                "spool_id": 304,
                "host": 266,
                "name": "Test Car (2012)",
                "year": 2012,
                "handling": {"bars": {"speed": 0.5, "strength": 0.5, "drift": 0.5}},
            }
            t_info = {"make": "Test", "model": "Car", "family": "Test", "year": 2012}
            manifest, _ = mod._pack_single_dsfcar(
                entry, t_info, "Test", car_sp, {}, out_path, version=1, builder="test"
            )
            self.assertIn("archive.lamp_shaders_v3", manifest["requires"])
            self.assertNotIn("archive.lamp_shaders_v2", manifest["requires"])
            self.assertNotIn("archive.lamp_shaders", manifest["requires"])

    def test_web_js_files_pass_node_syntax_check(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        js_files = sorted((REPO / "web").glob("*.js"))
        self.assertTrue(js_files, "expected JS modules under web/")
        for path in js_files:
            with self.subTest(file=path.name):
                res = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, f"{path.name}: {res.stderr}")

    def test_fs_bridge_collect_worker_files_options_and_concurrency(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ DirectoryGameSource, FileListGameSource }} from {json.dumps(fs_bridge_url)};

function makeFileHandle(name, content, tracker) {{
  const bytes = typeof content === "string" ? new TextEncoder().encode(content) : content;
  return {{
    kind: "file",
    name,
    async getFile() {{
      tracker.inFlight++;
      if (tracker.inFlight > tracker.maxInFlight) tracker.maxInFlight = tracker.inFlight;
      tracker.byName.set(name, (tracker.byName.get(name) || 0) + 1);
      await new Promise((r) => setTimeout(r, 2));
      tracker.inFlight--;
      return new File([bytes], name, {{ lastModified: 1700000000000 }});
    }},
  }};
}}

function makeDirHandle(name, children) {{
  const map = new Map(Object.entries(children));
  return {{
    kind: "directory",
    name,
    async getFileHandle(childName) {{
      const h = map.get(childName);
      if (!h || h.kind !== "file") throw new DOMException("not found", "NotFoundError");
      return h;
    }},
    async getDirectoryHandle(childName) {{
      const h = map.get(childName);
      if (!h || h.kind !== "directory") throw new DOMException("not found", "NotFoundError");
      return h;
    }},
    async *entries() {{
      for (const [k, v] of map.entries()) yield [k, v];
    }},
  }};
}}

function buildTree(asiCaps, carCount = 36) {{
  const tracker = {{ inFlight: 0, maxInFlight: 0, byName: new Map() }};
  const cars = {{
    "manager.json": makeFileHandle("manager.json", '{{}}', tracker),
  }};
  for (let i = 0; i < carCount; i++) {{
    const key = `forza.fh1.CAR_${{String(i).padStart(2, "0")}}`;
    cars[key] = makeDirHandle(key, {{
      "car.json": makeFileHandle("car.json", `{{"key":"${{key}}"}}`, tracker),
      "car.sp": makeFileHandle("car.sp", "HUGE-SP", tracker),
      "picture.dds": makeFileHandle("picture.dds", "DDS-PIC-DATA", tracker),
      "badge.png": makeFileHandle("badge.png", "PNG-BADGE", tracker),
      "plate.png": makeFileHandle("plate.png", "PNG-PLATE", tracker),
      "emblem.dds": makeFileHandle("emblem.dds", "DDS-EMBLEM-DATA", tracker),
    }});
  }}
  const asiBytes = asiCaps == null ? "MZ-OLD" : `MZ\\0DSFCARS-CAPABILITIES: ${{asiCaps}}\\0`;
  const root = makeDirHandle("Driver San Francisco", {{
    Install: makeDirHandle("Install", {{
      "dngvehicles.sp": makeFileHandle("dngvehicles.sp", "SP", tracker),
      "gui.sp": makeFileHandle("gui.sp", "GUI", tracker),
    }}),
    media: makeDirHandle("media", {{
      "Fonts.fchunk": makeFileHandle("Fonts.fchunk", "FONTS", tracker),
    }}),
    Locale: makeDirHandle("Locale", {{
      English: makeDirHandle("English", {{
        "global.fchunk": makeFileHandle("global.fchunk", "LOC", tracker),
      }}),
    }}),
    plugins: makeDirHandle("plugins", {{
      "dsfcars.asi": makeFileHandle("dsfcars.asi", asiBytes, tracker),
    }}),
    dsfcars: makeDirHandle("dsfcars", {{
      cars: makeDirHandle("cars", cars),
      traffic: makeDirHandle("traffic", {{
        "san_franciscoAI.fchunk.slots": makeFileHandle("san_franciscoAI.fchunk.slots", "35", tracker),
      }}),
    }}),
  }});
  return {{ source: new DirectoryGameSource(root, "readwrite"), tracker }};
}}

// 1. Bounded concurrency + includeCarImages: false (discover mode)
{{
  const {{ source, tracker }} = buildTree("archive.gui_pictures locale.strings hud.fonts", 36);
  const files = await source.collectWorkerFiles({{ includeCarImages: false, concurrency: 8 }});
  assert.ok(tracker.maxInFlight > 1, `expected parallel scans, got maxInFlight=${{tracker.maxInFlight}}`);
  assert.ok(tracker.maxInFlight <= 8, `expected bounded concurrency <= 8, got ${{tracker.maxInFlight}}`);
  assert.equal(tracker.byName.get("car.json"), 36);
  for (const skipped of ["picture.dds", "badge.png", "plate.png", "emblem.dds", "car.sp"]) {{
    assert.equal(tracker.byName.get(skipped) || 0, 0, `${{skipped}} should not be fetched when includeCarImages=false`);
  }}
  const carPaths = files.filter((f) => f.path.startsWith("dsfcars/cars/forza."));
  assert.equal(carPaths.length, 36);
  assert.ok(carPaths.every((f) => f.path.endsWith("/car.json")));
}}

// 2. includeCars: false (prewarm / prepareBuild mode)
{{
  const {{ source, tracker }} = buildTree("archive.gui_pictures locale.strings hud.fonts", 12);
  const files = await source.collectWorkerFiles({{ includeCars: false }});
  assert.equal(tracker.byName.get("car.json") || 0, 0);
  assert.equal(tracker.byName.get("manager.json") || 0, 0);
  assert.equal(files.filter((f) => f.path.startsWith("dsfcars/cars/")).length, 0);
  assert.ok(files.some((f) => f.path === "Install/dngvehicles.sp"));
}}

// 3. includeCarImages: "auto" with full virtual GUI plugin -> stubs picture/badge/plate, real car.json + emblem.dds
{{
  const {{ source, tracker }} = buildTree("archive.packages archive.gui_pictures locale.strings hud.fonts", 16);
  const files = await source.collectWorkerFiles({{ includeCarImages: "auto", concurrency: 8 }});
  assert.equal(tracker.byName.get("car.json"), 16);
  assert.equal(tracker.byName.get("emblem.dds"), 16);
  assert.equal(tracker.byName.get("picture.dds") || 0, 0);
  assert.equal(tracker.byName.get("badge.png") || 0, 0);
  assert.equal(tracker.byName.get("plate.png") || 0, 0);
  const byPath = new Map(files.map((f) => [f.path, f.file]));
  assert.equal(byPath.get("dsfcars/cars/forza.fh1.CAR_00/picture.dds").size, 0);
  assert.equal(byPath.get("dsfcars/cars/forza.fh1.CAR_00/badge.png").size, 0);
  assert.equal(byPath.get("dsfcars/cars/forza.fh1.CAR_00/plate.png").size, 0);
  assert.ok(byPath.get("dsfcars/cars/forza.fh1.CAR_00/car.json").size > 0);
  assert.ok(byPath.get("dsfcars/cars/forza.fh1.CAR_00/emblem.dds").size > 0);
}}

// 4. includeCarImages: "auto" with partial virtual GUI (pictures only, no hud.fonts)
{{
  const {{ source, tracker }} = buildTree("archive.packages archive.gui_pictures", 4);
  const files = await source.collectWorkerFiles({{ includeCarImages: "auto" }});
  assert.equal(tracker.byName.get("picture.dds") || 0, 0);
  assert.equal(tracker.byName.get("badge.png"), 4);
  assert.equal(tracker.byName.get("plate.png"), 4);
  assert.equal(tracker.byName.get("emblem.dds"), 4);
  const byPath = new Map(files.map((f) => [f.path, f.file]));
  assert.equal(byPath.get("dsfcars/cars/forza.fh1.CAR_00/picture.dds").size, 0);
  assert.ok(byPath.get("dsfcars/cars/forza.fh1.CAR_00/badge.png").size > 0);
}}

// 5. includeCarImages: "auto" with legacy plugin (no virtual GUI caps) -> full getFile() on all 5 files
{{
  const {{ source, tracker }} = buildTree("archive.packages archive.ids lua.packages", 4);
  const files = await source.collectWorkerFiles({{ includeCarImages: "auto" }});
  for (const name of ["car.json", "picture.dds", "badge.png", "plate.png", "emblem.dds"]) {{
    assert.equal(tracker.byName.get(name), 4, `legacy plugin must fetch real ${{name}}`);
  }}
  const byPath = new Map(files.map((f) => [f.path, f.file]));
  assert.ok(byPath.get("dsfcars/cars/forza.fh1.CAR_00/picture.dds").size > 0);
}}

// 6. FileListGameSource (read-only ZIP overlay fallback) honors the same options
{{
  function mkListFile(relPath, text) {{
    const f = new File([text], relPath.split("/").pop());
    Object.defineProperty(f, "webkitRelativePath", {{ value: `DSF/${{relPath}}` }});
    return f;
  }}
  const src = new FileListGameSource([
    mkListFile("Install/dngvehicles.sp", "SP"),
    mkListFile("plugins/dsfcars.asi", "MZ\\0DSFCARS-CAPABILITIES: archive.gui_pictures hud.fonts\\0"),
    mkListFile("dsfcars/cars/manager.json", '{{}}'),
    mkListFile("dsfcars/cars/forza.fh1.CAR_00/car.json", '{{}}'),
    mkListFile("dsfcars/cars/forza.fh1.CAR_00/picture.dds", "DDS-PIC"),
    mkListFile("dsfcars/cars/forza.fh1.CAR_00/badge.png", "PNG-BADGE"),
    mkListFile("dsfcars/cars/forza.fh1.CAR_00/plate.png", "PNG-PLATE"),
    mkListFile("dsfcars/cars/forza.fh1.CAR_00/emblem.dds", "DDS-EMB"),
  ]);
  const noImgs = await src.collectWorkerFiles({{ includeCarImages: false }});
  assert.deepEqual(
    noImgs.filter((f) => f.path.startsWith("dsfcars/cars/forza.")).map((f) => f.path),
    ["dsfcars/cars/forza.fh1.CAR_00/car.json"],
  );
  const noCars = await src.collectWorkerFiles({{ includeCars: false }});
  assert.equal(noCars.filter((f) => f.path.startsWith("dsfcars/cars/")).length, 0);
  const autoFiles = new Map((await src.collectWorkerFiles({{ includeCarImages: "auto" }})).map((f) => [f.path, f.file]));
  assert.equal(autoFiles.get("dsfcars/cars/forza.fh1.CAR_00/picture.dds").size, 0);
  assert.equal(autoFiles.get("dsfcars/cars/forza.fh1.CAR_00/badge.png").size, 0);
  assert.equal(autoFiles.get("dsfcars/cars/forza.fh1.CAR_00/plate.png").size, 0);
  assert.ok(autoFiles.get("dsfcars/cars/forza.fh1.CAR_00/emblem.dds").size > 0);
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_web_worker_and_app_perf_wiring(self) -> None:
        worker_text = (REPO / "web" / "worker.js").read_text(encoding="utf-8")
        app_text = (REPO / "web" / "app.js").read_text(encoding="utf-8")
        for needle in (
            '"cache/fh1/dash_media"',
            '"cache/fm4/dash_media"',
            "mountSignature(",
            "parseOpfsMetaEntry(",
            "lastOpfsMtimesText",
            "zipPromise",
        ):
            self.assertIn(needle, worker_text)
        for needle in (
            "workerInitPromises",
            "applyManagerStatusToRoster(finalMgrStatus)",
            "wireRosterSelection",
            "state.lastSelectedKey = null",
        ):
            self.assertIn(needle, app_text)

    def test_roster_selection_range_and_dom_interactions(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        selection_url = (REPO / "web" / "roster-selection.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ applyRosterSelection, wireRosterSelection }} from {json.dumps(selection_url)};

const canSelect = (c) => Boolean((c.on_disc && c.source) || c.installed);

// --- 1. Pure range-selection semantics ---
{{
  const roster = [
    {{ key: "c0", on_disc: true, source: "fh1" }},
    {{ key: "c1", on_disc: false, source: null, installed: false }}, // non-selectable
    {{ key: "c2", on_disc: true, source: "fh1" }},
    {{ key: "c3", on_disc: false, source: null, installed: true }},  // installed-only, selectable
    {{ key: "c4", on_disc: true, source: "fm4" }},
    {{ key: "c5", on_disc: true, source: "fm4" }},
  ];
  const selected = new Set();

  // Plain click on c0 sets anchor
  let res = applyRosterSelection({{
    filteredRoster: roster,
    selectedKeys: selected,
    lastSelectedKey: null,
    targetKey: "c0",
    checked: true,
    shiftKey: false,
    canSelect,
  }});
  assert.deepEqual(res.affectedKeys, ["c0"]);
  assert.equal(res.lastSelectedKey, "c0");
  assert.deepEqual([...selected], ["c0"]);

  // Forward Shift+click to c4 selects c0, c2, c3, c4 (skipping non-selectable c1)
  res = applyRosterSelection({{
    filteredRoster: roster,
    selectedKeys: selected,
    lastSelectedKey: res.lastSelectedKey,
    targetKey: "c4",
    checked: true,
    shiftKey: true,
    canSelect,
  }});
  assert.deepEqual(res.affectedKeys, ["c0", "c2", "c3", "c4"]);
  assert.equal(res.lastSelectedKey, "c4");
  assert.deepEqual([...selected], ["c0", "c2", "c3", "c4"]);

  // Reverse Shift+click unchecking from c4 back to c2 unchecks c2, c3, c4 (keeps c0)
  res = applyRosterSelection({{
    filteredRoster: roster,
    selectedKeys: selected,
    lastSelectedKey: res.lastSelectedKey,
    targetKey: "c2",
    checked: false,
    shiftKey: true,
    canSelect,
  }});
  assert.deepEqual(res.affectedKeys, ["c2", "c3", "c4"]);
  assert.equal(res.lastSelectedKey, "c2");
  assert.deepEqual([...selected], ["c0"]);

  // Reverse Shift+click checking from c5 back to c3
  res = applyRosterSelection({{
    filteredRoster: roster,
    selectedKeys: selected,
    lastSelectedKey: "c5",
    targetKey: "c3",
    checked: true,
    shiftKey: true,
    canSelect,
  }});
  assert.deepEqual(res.affectedKeys, ["c3", "c4", "c5"]);
  assert.equal(res.lastSelectedKey, "c3");
  assert.deepEqual([...selected].sort(), ["c0", "c3", "c4", "c5"]);

  // Missing anchor fallback: toggles only targetKey and sets anchor
  res = applyRosterSelection({{
    filteredRoster: roster,
    selectedKeys: selected,
    lastSelectedKey: null,
    targetKey: "c2",
    checked: true,
    shiftKey: true,
    canSelect,
  }});
  assert.deepEqual(res.affectedKeys, ["c2"]);
  assert.equal(res.lastSelectedKey, "c2");
  assert.ok(selected.has("c2"));

  // Filtered-out anchor fallback: toggles only targetKey and updates anchor
  res = applyRosterSelection({{
    filteredRoster: roster.slice(2),
    selectedKeys: selected,
    lastSelectedKey: "c0",
    targetKey: "c4",
    checked: false,
    shiftKey: true,
    canSelect,
  }});
  assert.deepEqual(res.affectedKeys, ["c4"]);
  assert.equal(res.lastSelectedKey, "c4");
  assert.equal(selected.has("c4"), false);
  assert.equal(selected.has("c2"), true);
  assert.equal(selected.has("c3"), true);

  // Non-selectable target is a no-op and preserves anchor
  res = applyRosterSelection({{
    filteredRoster: roster,
    selectedKeys: selected,
    lastSelectedKey: "c4",
    targetKey: "c1",
    checked: true,
    shiftKey: true,
    canSelect,
  }});
  assert.deepEqual(res.affectedKeys, []);
  assert.equal(res.lastSelectedKey, "c4");
  assert.equal(selected.has("c1"), false);
}}

// --- 2. Minimal DOM harness modeling real browser checkbox/label activation ---
class FakeClassList {{
  constructor(initial = []) {{ this._set = new Set(initial); }}
  contains(c) {{ return this._set.has(c); }}
  add(c) {{ this._set.add(c); }}
  remove(c) {{ this._set.delete(c); }}
  toggle(c, force) {{
    if (force === undefined) {{
      if (this._set.has(c)) {{ this._set.delete(c); return false; }}
      this._set.add(c); return true;
    }}
    if (force) this._set.add(c);
    else this._set.delete(c);
    return Boolean(force);
  }}
}}

function matchesSimple(el, sel) {{
  for (const part of sel.split(",").map((s) => s.trim())) {{
    if (part === "[data-key]" && el.dataset.key !== undefined) return true;
    if (part === ".row-chk" && el.classList.contains("row-chk")) return true;
    if (part === ".row-actions" && el.classList.contains("row-actions")) return true;
    if (part === "label.card-check" && el.tagName === "LABEL" && el.classList.contains("card-check")) return true;
    if (part === "button" && el.tagName === "BUTTON") return true;
    if (part === "button[data-act]" && el.tagName === "BUTTON" && el.dataset.act !== undefined) return true;
  }}
  return false;
}}

class FakeEl {{
  constructor(tag, {{ classes = [], dataset = {{}}, disabled = false, checked = false }} = {{}}) {{
    this.tagName = tag.toUpperCase();
    this.classList = new FakeClassList(classes);
    this.dataset = {{ ...dataset }};
    this.disabled = disabled;
    this.checked = checked;
    this.parentElement = null;
    this.children = [];
    this._listeners = new Map();
  }}
  append(...kids) {{
    for (const k of kids) {{ k.parentElement = this; this.children.push(k); }}
    return this;
  }}
  closest(sel) {{
    let cur = this;
    while (cur) {{
      if (matchesSimple(cur, sel)) return cur;
      cur = cur.parentElement;
    }}
    return null;
  }}
  querySelectorAll(sel) {{
    const out = [];
    const walk = (node) => {{
      for (const ch of node.children) {{
        if (matchesSimple(ch, sel)) out.push(ch);
        walk(ch);
      }}
    }};
    walk(this);
    return out;
  }}
  querySelector(sel) {{
    return this.querySelectorAll(sel)[0] ?? null;
  }}
  addEventListener(type, fn) {{
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }}
  dispatchEvent(ev) {{
    ev.target = this;
    let cur = this;
    while (cur) {{
      for (const fn of cur._listeners.get(ev.type) || []) fn(ev);
      cur = cur.parentElement;
    }}
    return !ev.defaultPrevented;
  }}
}}

function makeEvent(type, {{ shiftKey = false }} = {{}}) {{
  return {{
    type,
    shiftKey,
    defaultPrevented: false,
    preventDefault() {{ this.defaultPrevented = true; }},
  }};
}}

// Simulate browser pointer mousedown + click (including native checkbox toggle/revert & label forwarding).
function pointerClick(target, {{ shiftKey = false }} = {{}}) {{
  const md = makeEvent("mousedown", {{ shiftKey }});
  target.dispatchEvent(md);

  if (target.tagName === "INPUT" && target.classList.contains("row-chk")) {{
    if (target.disabled) {{
      const ck = makeEvent("click", {{ shiftKey }});
      target.dispatchEvent(ck);
      return {{ mousedown: md, click: ck }};
    }}
    const prev = target.checked;
    target.checked = !prev;
    const ck = makeEvent("click", {{ shiftKey }});
    const ok = target.dispatchEvent(ck);
    if (!ok) {{
      target.checked = prev; // HTML spec: prevented checkbox click reverts checkedness
    }} else {{
      target.dispatchEvent(makeEvent("change"));
    }}
    return {{ mousedown: md, click: ck }};
  }}

  const ck = makeEvent("click", {{ shiftKey }});
  const ok = target.dispatchEvent(ck);
  const label = target.closest("label.card-check");
  if (ok && label) {{
    // HTML spec: uncanceled click on <label> synthesizes a click on the checkbox without shiftKey.
    const chk = label.querySelector(".row-chk");
    if (chk && !chk.disabled) pointerClick(chk, {{ shiftKey: false }});
  }}
  return {{ mousedown: md, click: ck }};
}}

function buildView(mode, cars) {{
  const rosterView = new FakeEl("div");
  const container = new FakeEl(mode === "grid" ? "div" : "tbody");
  rosterView.append(container);
  const refs = new Map();
  for (const car of cars) {{
    const selectable = canSelect(car);
    const item = new FakeEl(mode === "grid" ? "article" : "tr", {{
      classes: selectable ? ["selectable"] : [],
      dataset: {{ key: car.key }},
    }});
    const chk = new FakeEl("input", {{ classes: ["row-chk"], disabled: !selectable }});
    const body = new FakeEl(mode === "grid" ? "div" : "td");
    const thumbImg = new FakeEl("img");
    body.append(thumbImg);
    let label = null;
    if (mode === "grid") {{
      label = new FakeEl("label", {{ classes: ["card-check"] }});
      label.append(chk);
      item.append(label, body);
    }} else {{
      const tdChk = new FakeEl("td");
      tdChk.append(chk);
      item.append(tdChk, body);
    }}
    const actions = new FakeEl("details", {{ classes: ["menu", "row-actions"] }});
    const summary = new FakeEl("summary");
    const actBtn = new FakeEl("button", {{ dataset: {{ act: "disable" }} }});
    actions.append(summary, actBtn);
    item.append(actions);
    container.append(item);
    refs.set(car.key, {{ item, chk, label, body, thumbImg, summary, actBtn }});
  }}
  return {{ rosterView, refs }};
}}

// --- 3. Grid view DOM interactions (card, label.card-check, .row-chk, actions, keyboard) ---
{{
  const cars = [
    {{ key: "g0", on_disc: true, source: "fh1" }},
    {{ key: "g1", on_disc: false, source: null, installed: false }}, // disabled
    {{ key: "g2", on_disc: true, source: "fh1" }},
    {{ key: "g3", on_disc: true, source: "fh1" }},
    {{ key: "g4", on_disc: true, source: "fh1" }},
  ];
  const {{ rosterView, refs }} = buildView("grid", cars);
  const state = {{ filteredRoster: cars, selectedKeys: new Set(), lastSelectedKey: null }};
  let changeCalls = 0;
  const rowActions = [];
  wireRosterSelection({{
    rosterView,
    state,
    canSelect,
    onSelectionChange: () => {{ changeCalls++; }},
    onRowAction: (act, key) => {{ rowActions.push([act, key]); }},
  }});

  // Plain click on g0 card body
  let ev = pointerClick(refs.get("g0").body);
  assert.equal(ev.mousedown.defaultPrevented, false);
  assert.deepEqual([...state.selectedKeys], ["g0"]);
  assert.equal(state.lastSelectedKey, "g0");
  assert.equal(refs.get("g0").chk.checked, true);
  assert.equal(refs.get("g0").item.classList.contains("row-selected"), true);
  assert.equal(changeCalls, 1);

  // Shift+click on g3 card body selects g0, g2, g3 (skips disabled g1) and prevents text selection
  ev = pointerClick(refs.get("g3").body, {{ shiftKey: true }});
  assert.equal(ev.mousedown.defaultPrevented, true);
  assert.deepEqual([...state.selectedKeys].sort(), ["g0", "g2", "g3"]);
  assert.equal(state.lastSelectedKey, "g3");
  assert.equal(refs.get("g1").chk.checked, false);
  assert.equal(refs.get("g1").item.classList.contains("row-selected"), false);
  assert.equal(refs.get("g2").chk.checked, true);
  assert.equal(refs.get("g2").item.classList.contains("row-selected"), true);
  assert.equal(refs.get("g3").chk.checked, true);
  assert.equal(changeCalls, 2);

  // Shift+click on g4 label.card-check extends range without double-toggle
  ev = pointerClick(refs.get("g4").label, {{ shiftKey: true }});
  assert.equal(ev.mousedown.defaultPrevented, true);
  assert.equal(ev.click.defaultPrevented, true);
  assert.deepEqual([...state.selectedKeys].sort(), ["g0", "g2", "g3", "g4"]);
  assert.equal(state.lastSelectedKey, "g4");
  assert.equal(refs.get("g4").chk.checked, true);
  assert.equal(changeCalls, 3);

  // Shift+click directly on g2 .row-chk (currently checked -> unchecks range g2..g4) once (no double-toggle)
  ev = pointerClick(refs.get("g2").chk, {{ shiftKey: true }});
  assert.equal(ev.mousedown.defaultPrevented, true);
  assert.equal(ev.click.defaultPrevented, false);
  assert.deepEqual([...state.selectedKeys], ["g0"]);
  assert.equal(state.lastSelectedKey, "g2");
  for (const k of ["g2", "g3", "g4"]) {{
    assert.equal(refs.get(k).chk.checked, false);
    assert.equal(refs.get(k).item.classList.contains("row-selected"), false);
  }}
  assert.equal(changeCalls, 4);

  // Clicking non-selectable g1 card/label/chk does nothing and does not prevent mousedown
  for (const target of [refs.get("g1").body, refs.get("g1").label, refs.get("g1").chk]) {{
    ev = pointerClick(target, {{ shiftKey: true }});
    assert.equal(ev.mousedown.defaultPrevented, false);
  }}
  assert.deepEqual([...state.selectedKeys], ["g0"]);
  assert.equal(state.lastSelectedKey, "g2");
  assert.equal(changeCalls, 4);

  // Clicking .row-actions summary and action button do not touch selection
  ev = pointerClick(refs.get("g3").summary, {{ shiftKey: true }});
  assert.equal(ev.mousedown.defaultPrevented, false);
  pointerClick(refs.get("g3").actBtn);
  assert.deepEqual(rowActions, [["disable", "g3"]]);
  assert.deepEqual([...state.selectedKeys], ["g0"]);
  assert.equal(changeCalls, 4);

  // Keyboard Space / direct change event on .row-chk (without pointer click)
  const kbChk = refs.get("g3").chk;
  kbChk.checked = true;
  kbChk.dispatchEvent(makeEvent("change"));
  assert.deepEqual([...state.selectedKeys].sort(), ["g0", "g3"]);
  assert.equal(state.lastSelectedKey, "g3");
  assert.equal(refs.get("g3").item.classList.contains("row-selected"), true);
  assert.equal(changeCalls, 5);

  // Existing thumbnail DOM nodes were never recreated/replaced
  assert.equal(refs.get("g0").body.children[0], refs.get("g0").thumbImg);
}}

// --- 4. List view DOM interactions (tr/td body, direct .row-chk, actions) ---
{{
  const cars = [
    {{ key: "l0", on_disc: true, source: "fm4" }},
    {{ key: "l1", on_disc: true, source: "fm4" }},
    {{ key: "l2", on_disc: false, source: null, installed: false }}, // disabled
    {{ key: "l3", on_disc: true, source: "fm4" }},
  ];
  const {{ rosterView, refs }} = buildView("list", cars);
  const state = {{ filteredRoster: cars, selectedKeys: new Set(), lastSelectedKey: null }};
  let changeCalls = 0;
  const rowActions = [];
  wireRosterSelection({{
    rosterView,
    state,
    canSelect,
    onSelectionChange: () => {{ changeCalls++; }},
    onRowAction: (act, key) => {{ rowActions.push([act, key]); }},
  }});

  // Plain click on l3 .row-chk directly
  pointerClick(refs.get("l3").chk);
  assert.deepEqual([...state.selectedKeys], ["l3"]);
  assert.equal(state.lastSelectedKey, "l3");
  assert.equal(changeCalls, 1);

  // Reverse Shift+click on l0 row body selects l0, l1, l3 (skips disabled l2)
  const ev = pointerClick(refs.get("l0").body, {{ shiftKey: true }});
  assert.equal(ev.mousedown.defaultPrevented, true);
  assert.deepEqual([...state.selectedKeys].sort(), ["l0", "l1", "l3"]);
  assert.equal(state.lastSelectedKey, "l0");
  assert.equal(refs.get("l2").chk.checked, false);
  assert.equal(refs.get("l1").chk.checked, true);
  assert.equal(refs.get("l1").item.classList.contains("row-selected"), true);
  assert.equal(changeCalls, 2);

  // Row action button works without toggling row selection
  pointerClick(refs.get("l1").actBtn);
  assert.deepEqual(rowActions, [["disable", "l1"]]);
  assert.deepEqual([...state.selectedKeys].sort(), ["l0", "l1", "l3"]);
  assert.equal(changeCalls, 2);
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
