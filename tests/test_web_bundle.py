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
                ["archive.packages", "archive.ids", "lua.packages", "lua.bootstrap", "archive.lamp_shaders"],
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
        ):
            self.assertIn(expected, jobs)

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
import {{ checkGameRuntime }} from {json.dumps(runtime_check_url)};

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
const goodAsi = "MZ\\0DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages lua.bootstrap archive.lamp_shaders\\0";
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
      required_capabilities: ["archive.packages", "archive.ids", "lua.packages", "lua.bootstrap", "archive.lamp_shaders"],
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

// 2. Third-party DriverNGHook.asi present: non-blocking VC++ x86 info row appears.
const withHook = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/DriverNGHook.asi": "MZ" }}), manifest);
assert.equal(withHook.ok, true);
assert.deepEqual(withHook.items.map((i) => i.id), ["vanilla_archive", "dsfcars_asi", "asi_loader", "vc_redist", "text_runtime"]);
assert.equal(withHook.items.find((i) => i.id === "vc_redist").status, "info");

// 3. Outdated dsfcars.asi (missing lua.bootstrap) and missing loader: no DriverNGHook requirement.
const outdated = await checkGameRuntime(makeSource({{
  "Driver.exe": "MZ",
  "Install/dngvehicles.sp": spBytes,
  "plugins/dsfcars.asi": oldAsi,
}}), manifest);
assert.equal(outdated.ok, false);
assert.equal(outdated.items.some((i) => i.id === "dnghook" || i.id === "vc_redist"), false);
assert.equal(outdated.items.find((i) => i.id === "dsfcars_asi").status, "warn");
assert.match(outdated.items.find((i) => i.id === "dsfcars_asi").detail, /lua\\.bootstrap/);
assert.doesNotMatch(outdated.items.find((i) => i.id === "asi_loader").detail, /DriverNGHook/);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
