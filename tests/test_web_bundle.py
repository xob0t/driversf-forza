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
from dsfforza.build import builder_version, car_compression, dsfcar, install_ops, package, thirdparty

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
                    "hud.multi_emblem",
                    "archive.lamp_shaders_v4",
                    "archive.lamp_shaders_v5",
                    "archive.decal_shaders_v1",
                    "archive.trim_shaders_v1",
                    "archive.dash_shaders_v1",
                    "archive.rear_hubs_v1",
                    "archive.vehicle_buffer_v1",
                    "archive.vehicle_buffer_v2",
                    "archive.dash_shaders_v2",
                    "archive.dash_shaders_v3",
                    "archive.wheel_shaders_v1",
                    "archive.compressed_packages",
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
            on_cfg = parsed.get("on") if "on" in parsed else parsed.get(True)
            self.assertIsInstance(on_cfg, dict)
            self.assertEqual(on_cfg["push"], {"tags": ["v*"]})
            deploy_input = on_cfg["workflow_dispatch"]["inputs"]["deploy_pages"]
            self.assertEqual(deploy_input["type"], "boolean")
            self.assertIs(deploy_input["default"], False)
            upload_step = next(
                s for s in parsed["jobs"]["bundle"]["steps"] if s.get("name") == "Upload GitHub Pages artifact"
            )
            self.assertEqual(upload_step["if"], "github.ref_type == 'tag' || inputs.deploy_pages == true")
            self.assertEqual(
                parsed["jobs"]["deploy-pages"]["if"],
                "github.ref_type == 'tag' || inputs.deploy_pages == true",
            )

        on_section = sections["on"]
        self.assertIn("workflow_dispatch:", on_section)
        self.assertIn('tags: ["v*"]', on_section)
        self.assertNotIn("branches:", on_section)
        self.assertRegex(
            on_section,
            r"(?ms)workflow_dispatch:\s+inputs:\s+deploy_pages:.*?\btype:\s*boolean\b.*?\bdefault:\s*false\b",
        )
        jobs = sections["jobs"]
        deploy_cond = "if: github.ref_type == 'tag' || inputs.deploy_pages == true"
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
            deploy_cond,
        ):
            self.assertIn(expected, jobs)
        self.assertEqual(jobs.count(deploy_cond), 2)
        self.assertRegex(
            jobs,
            r"(?ms)- name: Upload GitHub Pages artifact\s+" + re.escape(deploy_cond),
        )
        self.assertRegex(
            jobs,
            r"(?ms)^  deploy-pages:\n(?:    [^\n]+\n)*?    " + re.escape(deploy_cond) + r"\b",
        )

    def test_run_car_mjs_wires_xma_wasm(self) -> None:
        text = RUN_CAR_PATH.read_text(encoding="utf-8")
        for needle in ("../xma-wasm/decode.mjs", "--no-xma-wasm", 'registerJsModule("dsff_xma"', "xma_wasm.mjs"):
            self.assertIn(needle, text)
        node = shutil.which("node")
        if node:
            res = subprocess.run([node, "--check", str(RUN_CAR_PATH)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_compression_selector_and_worker_job(self) -> None:
        html = (REPO / "web" / "index.html").read_text(encoding="utf-8")
        app = (REPO / "web" / "app.js").read_text(encoding="utf-8")
        worker = (REPO / "web" / "worker.js").read_text(encoding="utf-8")
        select = html.split('id="setting-car-compression"', 1)[1].split("</select>", 1)[0]
        modes = re.findall(r'<option value="([^"]+)"', select)
        self.assertEqual(modes[0], "deflate")
        self.assertCountEqual(modes, car_compression.CHOICES)
        self.assertIn("DSFZ v2", html)
        self.assertIn("wireCarCompression(dom.settingCarCompression)", app)
        self.assertIn("checkBuildCapabilities(state.checklist, state.carCompression)", app)
        self.assertIn("car_compression: state.carCompression", app)
        self.assertIn('py.globals.set("_dsff_job_json", JSON.stringify(job))', worker)
        self.assertIn("job = json.loads(_dsff_job_json)\nres = worker_py.build_car(job)", worker)
        self.assertEqual(re.findall(r"loadPackage\((.*?)\)", worker), ['["numpy", "pillow"]'])

        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        initial = app[app.index("const state = {") : app.index("// --- DOM refs")]
        wire = app[app.index("function wireCarCompression(") : app.index("function wireEvents(")]
        script = f"""
import assert from "node:assert/strict";
const options = {json.dumps(modes)}.map(value => ({{ value }}));
function openSettings() {{
  {initial}
  {wire}
  const select = {{ options, addEventListener(event, fn) {{ this[event] = fn; }} }};
  wireCarCompression(select);
  return {{ state, select }};
}}
const storage = new Map();
globalThis.localStorage = {{ getItem: key => storage.get(key) ?? null, setItem: (k, v) => storage.set(k, v) }};
assert.equal(openSettings().select.value, "deflate");
storage.set("dsfforza.carCompression", "unknown");
const {{ state, select }} = openSettings();
assert.equal(select.value, "deflate");
for (const {{ value }} of options) {{
  select.value = value;
  select.change();
  assert.equal(state.carCompression, value);
  assert.equal(storage.get("dsfforza.carCompression"), value);
  assert.equal(openSettings().select.value, value);
}}
delete globalThis.localStorage;
const blocked = openSettings();
assert.equal(blocked.select.value, "deflate");
blocked.select.value = "zstd-f1";
blocked.select.change();
assert.equal(blocked.state.carCompression, "zstd-f1");
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_runtime_check_drops_dnghook_and_vc_redist_on_clean_install(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        runtime_check_url = (REPO / "web" / "runtime-check.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ canWriteUnpackedPackage, checkBuildCapabilities, checkGameRuntime, checkPluginCapabilitiesForRequires }} from {json.dumps(runtime_check_url)};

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
const goodAsi = "MZ\\0DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages lua.bootstrap archive.lamp_shaders_v4\\0";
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
      required_capabilities: ["archive.packages", "archive.ids", "lua.packages", "lua.bootstrap", "archive.lamp_shaders_v4"],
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
assert.equal(clean.promptSetup, false);
assert.deepEqual(clean.asiRequiredCapabilities, manifest.runtime.dsfcars_asi.required_capabilities);
assert.deepEqual(clean.items.map((i) => i.id), ["vanilla_archive", "dsfcars_asi", "asi_loader", "text_runtime"]);

// 2. Third-party DriverNGHook.asi present: still no DriverNGHook or VC++ x86 row (dsfcars.asi coexists automatically).
const withHook = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/DriverNGHook.asi": "MZ" }}), manifest);
assert.equal(withHook.ok, true);
assert.deepEqual(withHook.items.map((i) => i.id), ["vanilla_archive", "dsfcars_asi", "asi_loader", "text_runtime"]);

// 3. Outdated dsfcars.asi (v1 lamp_shaders, missing lua.bootstrap & v4) and fallback default capabilities.
const outdated = await checkGameRuntime(makeSource({{
  "Driver.exe": "MZ",
  "Install/dngvehicles.sp": spBytes,
  "plugins/dsfcars.asi": oldAsi,
}}), {{ vanilla: manifest.vanilla, runtime: {{}} }});
assert.equal(outdated.ok, false);
assert.equal(outdated.promptSetup, true); // Also missing the loader and text runtime.
assert.equal(outdated.items.some((i) => i.id === "dnghook" || i.id === "vc_redist"), false);
assert.equal(outdated.items.find((i) => i.id === "dsfcars_asi").status, "warn");
assert.match(outdated.items.find((i) => i.id === "dsfcars_asi").detail, /lua\\.bootstrap/);
assert.match(outdated.items.find((i) => i.id === "dsfcars_asi").detail, /archive\\.lamp_shaders_v4/);
assert.doesNotMatch(outdated.items.find((i) => i.id === "asi_loader").detail, /DriverNGHook/);

// 3b. P2 #1: Writable install compatibility gate blocks v3 ASI BEFORE any file is written,
// while allowing missing ASI (pre-install before copying plugin) and v4 ASI.
const v3Asi = "MZ\\0DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages lua.bootstrap archive.lamp_shaders_v3\\0";
const v3Check = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/dsfcars.asi": v3Asi }}), manifest);
assert.equal(v3Check.asiPresent, true);
assert.equal(v3Check.dsfcarsAsiReady, false);
const v4Members = new Map([["car.json", new TextEncoder().encode(JSON.stringify({{ requires: ["archive.packages", "archive.ids", "archive.lamp_shaders_v4"] }}))]]);
const v3Pre = checkPluginCapabilitiesForRequires(v3Check, manifest.runtime.dsfcars_asi.required_capabilities);
assert.equal(v3Check.gameValid, true);
assert.equal(v3Check.ok, false);
assert.equal(v3Check.promptSetup, false); // Garage preview remains available without updating.
assert.equal(v3Pre.ok, false);
assert.deepEqual(v3Pre.missing, ["archive.lamp_shaders_v4"]);
const v3Write = canWriteUnpackedPackage(v3Check, v4Members);
assert.equal(v3Write.ok, false);
assert.match(v3Write.reason, /archive\\.lamp_shaders_v4/);
const cleanWrite = canWriteUnpackedPackage(clean, v4Members);
assert.equal(cleanWrite.ok, true);
const noAsiCheck = await checkGameRuntime(makeSource({{ "Driver.exe": "MZ", "Install/dngvehicles.sp": spBytes }}), manifest);
assert.equal(noAsiCheck.asiPresent, false);
assert.equal(canWriteUnpackedPackage(noAsiCheck, v4Members).ok, true);

// A plugin from before rear hubs passes the other checks. Reject it before a writable build.
const beforeHubs = goodAsi.replace("archive.lamp_shaders_v4",
  "archive.lamp_shaders_v4 archive.gui_pictures locale.strings hud.fonts archive.decal_shaders_v1 archive.trim_shaders_v1 archive.vehicle_buffer_v1 archive.dash_shaders_v1 archive.vehicle_buffer_v2 archive.dash_shaders_v2 archive.dash_shaders_v3 archive.compressed_packages");
const beforeCheck = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/dsfcars.asi": beforeHubs }}),
  {{ vanilla: manifest.vanilla, runtime: {{}} }});
const hub = "archive.rear_hubs_v1";
assert.deepEqual(beforeCheck.items.find((i) => i.id === "dsfcars_asi").missingCaps, [hub]);
assert.deepEqual(checkPluginCapabilitiesForRequires(beforeCheck, beforeCheck.asiRequiredCapabilities).missing, [hub]);
const hubMembers = new Map([["car.json", new TextEncoder().encode(JSON.stringify({{ requires: [hub] }}))]]);
assert.equal(canWriteUnpackedPackage(beforeCheck, hubMembers).ok, false);
assert.equal(canWriteUnpackedPackage(beforeCheck, v4Members).ok, true);
const withHubs = beforeHubs.replace("archive.trim_shaders_v1", "archive.trim_shaders_v1 " + hub);
const buffer = "archive.vehicle_buffer_v1";
const noBuffer = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/dsfcars.asi": withHubs.replace(buffer, "") }}),
  {{ vanilla: manifest.vanilla, runtime: {{}} }});
assert.deepEqual(noBuffer.items.find((i) => i.id === "dsfcars_asi").missingCaps, [buffer]);
const afterCheck = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/dsfcars.asi": withHubs }}),
  {{ vanilla: manifest.vanilla, runtime: {{}} }});
assert.equal(afterCheck.dsfcarsAsiReady, true);
assert.equal(checkPluginCapabilitiesForRequires(afterCheck, afterCheck.asiRequiredCapabilities).ok, true);
assert.equal(canWriteUnpackedPackage(afterCheck, hubMembers).ok, true);

const v2 = "archive.compressed_packages_v2";
const withV2 = {{ ...afterCheck, asiCapabilities: [...afterCheck.asiCapabilities, v2] }};
const v2Members = new Map([["car.json", new TextEncoder().encode(JSON.stringify({{ requires: [v2] }}))]]);
assert.equal(canWriteUnpackedPackage(afterCheck, v2Members).ok, false);
assert.equal(canWriteUnpackedPackage(withV2, v2Members).ok, true);
for (const mode of ["zstd-f1", "zstd"]) {{
  const blocked = checkBuildCapabilities(afterCheck, mode);
  assert.deepEqual(blocked.missing, [v2]);
  assert.match(blocked.reason, /DEFLATE/);
  assert.equal(checkBuildCapabilities(withV2, mode).ok, true);
  assert.equal(checkBuildCapabilities(noAsiCheck, mode).ok, true);
}}
for (const mode of ["off", "deflate"]) assert.equal(checkBuildCapabilities(afterCheck, mode).ok, true);

for (const cap of ["archive.vehicle_buffer_v2", "archive.dash_shaders_v2", "archive.dash_shaders_v3", "archive.compressed_packages"]) {{
  const legacy = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/dsfcars.asi": withHubs.replace(cap, "") }}),
    {{ vanilla: manifest.vanilla, runtime: {{}} }});
  const high = new Map([["car.json", new TextEncoder().encode(JSON.stringify({{ requires: [cap] }}))]]);
  assert.equal(canWriteUnpackedPackage(legacy, high).ok, false);
  assert.equal(canWriteUnpackedPackage(afterCheck, high).ok, true);
}}
const dash = "archive.dash_shaders_v1";
const noDash = withHubs.replace(dash, "");
const dashCheck = await checkGameRuntime(makeSource({{ ...baseFiles, "plugins/dsfcars.asi": noDash }}),
  {{ vanilla: manifest.vanilla, runtime: {{}} }});
assert.deepEqual(dashCheck.items.find((i) => i.id === "dsfcars_asi").missingCaps, [dash]);
const dashMembers = new Map([["car.json", new TextEncoder().encode(JSON.stringify({{ requires: [dash] }}))]]);
assert.equal(canWriteUnpackedPackage(dashCheck, dashMembers).ok, false);
assert.equal(canWriteUnpackedPackage(dashCheck, hubMembers).ok, true);
assert.equal(canWriteUnpackedPackage(afterCheck, dashMembers).ok, true);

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

        # Non-multiple-of-4 DXT5 (7x5 -> 2x2 blocks, exercising both a0 > a1 and a0 <= a1 plus edge clamping)
        dxt5_odd_dds = dds_fmt.dds_header(7, 5, 1, fourcc=b"DXT5") + bytes(blocks_dxt5)
        wo5, ho5, py_rgba_odd5 = dds_fmt.decode_dds(dxt5_odd_dds)

        # Non-multiple-of-4 DXT1 (5x7 -> 2x2 blocks, four-color c0 > c1)
        dxt1_odd_blocks = dxt1_dds[dds_fmt.DDS_HEADER_SIZE : dds_fmt.DDS_HEADER_SIZE + 4 * 8]
        dxt1_odd_dds = dds_fmt.dds_header(5, 7, 1, fourcc=b"DXT1") + dxt1_odd_blocks
        wo1, ho1, py_rgba_odd1 = dds_fmt.decode_dds(dxt1_odd_dds)

        # DXT1 3-color transparency (c0 <= c1): ci=3 must decode to RGBA(0, 0, 0, 0), ci=2 to midpoint with A=255.
        # Block 0: c0=0x001F (blue: 0,0,255) <= c1=0xF800 (red: 255,0,0), indices cycle 0,1,2,3 across row 0
        # Block 1: c0=0x07E0 == c1=0x07E0 (green: 0,255,0), indices cycle 3,2,1,0
        dxt1_alpha_blocks = bytes(
            [
                0x1F,
                0x00,
                0x00,
                0xF8,
                0xE4,
                0xE4,
                0xE4,
                0xE4,  # row-repeated [0, 1, 2, 3]
                0xE0,
                0x07,
                0xE0,
                0x07,
                0x1B,
                0x1B,
                0x1B,
                0x1B,  # row-repeated [3, 2, 1, 0]
            ]
        )
        dxt1_alpha_dds = dds_fmt.dds_header(6, 3, 1, fourcc=b"DXT1") + dxt1_alpha_blocks

        dds_decode_url = (REPO / "web" / "dds-decode.js").resolve().as_uri()
        with tempfile.TemporaryDirectory() as tmp:
            p5 = Path(tmp) / "test5.dds"
            p1 = Path(tmp) / "test1.dds"
            po5 = Path(tmp) / "test5_odd.dds"
            po1 = Path(tmp) / "test1_odd.dds"
            pa1 = Path(tmp) / "test1_alpha.dds"
            p5.write_bytes(dxt5_dds)
            p1.write_bytes(dxt1_dds)
            po5.write_bytes(dxt5_odd_dds)
            po1.write_bytes(dxt1_odd_dds)
            pa1.write_bytes(dxt1_alpha_dds)
            script = f"""
import assert from "node:assert/strict";
import fs from "node:fs";
import {{ decodeDds }} from {json.dumps(dds_decode_url)};

const b5 = fs.readFileSync({json.dumps(str(p5))});
const d5 = decodeDds(b5);
assert.equal(d5.width, {w5});
assert.equal(d5.height, {h5});
assert.deepEqual(Buffer.from(d5.rgba), Buffer.from({json.dumps(py_rgba5.hex())}, "hex"));

// Non-zero byteOffset subarray + reusable output buffer parity
const padded = new Uint8Array(b5.byteLength + 7);
padded.set(b5, 7);
const reuse = new Uint8ClampedArray({w5} * {h5} * 4);
const d5Reuse = decodeDds(padded.subarray(7), reuse);
assert.equal(d5Reuse.rgba, reuse);
assert.deepEqual(Buffer.from(d5Reuse.rgba), Buffer.from({json.dumps(py_rgba5.hex())}, "hex"));

const d1 = decodeDds(fs.readFileSync({json.dumps(str(p1))}));
assert.equal(d1.width, {w1});
assert.equal(d1.height, {h1});
assert.deepEqual(Buffer.from(d1.rgba), Buffer.from({json.dumps(py_rgba1.hex())}, "hex"));

// Non-multiple-of-4 DXT5 and DXT1
const do5 = decodeDds(fs.readFileSync({json.dumps(str(po5))}));
assert.equal(do5.width, {wo5});
assert.equal(do5.height, {ho5});
assert.deepEqual(Buffer.from(do5.rgba), Buffer.from({json.dumps(py_rgba_odd5.hex())}, "hex"));

const do1 = decodeDds(fs.readFileSync({json.dumps(str(po1))}));
assert.equal(do1.width, {wo1});
assert.equal(do1.height, {ho1});
assert.deepEqual(Buffer.from(do1.rgba), Buffer.from({json.dumps(py_rgba_odd1.hex())}, "hex"));

// DXT1 3-color transparency (6x3 edge-clamped, c0 < c1 and c0 == c1)
const da1 = decodeDds(fs.readFileSync({json.dumps(str(pa1))}));
assert.equal(da1.width, 6);
assert.equal(da1.height, 3);
const px = (x, y) => Array.from(da1.rgba.subarray((y * 6 + x) * 4, (y * 6 + x) * 4 + 4));
for (let y = 0; y < 3; y++) {{
  assert.deepEqual(px(0, y), [0, 0, 255, 255]);    // ci=0: c0 (blue)
  assert.deepEqual(px(1, y), [255, 0, 0, 255]);    // ci=1: c1 (red)
  assert.deepEqual(px(2, y), [127, 0, 127, 255]);  // ci=2: (c0+c1)>>1
  assert.deepEqual(px(3, y), [0, 0, 0, 0]);        // ci=3: transparent
  assert.deepEqual(px(4, y), [0, 0, 0, 0]);        // block 1 ci=3: transparent (c0==c1)
  assert.deepEqual(px(5, y), [0, 255, 0, 255]);    // block 1 ci=2: midpoint (green)
}}
"""
            res = subprocess.run(
                [node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False
            )
            self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_dds_decode_worker_pool_and_webp_png_fallback(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        from dsfforza.formats import dds as dds_fmt

        rgba = bytes([255, 0, 0, 200] * 16)
        dxt5_dds = dds_fmt.dds_file(rgba, 4, 4, mips=1, fourcc=b"DXT5")
        dds_decode_url = (REPO / "web" / "dds-decode.js").resolve().as_uri()
        thumb_worker_url = (REPO / "web" / "thumb-worker.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";

const ddsHex = {json.dumps(dxt5_dds.hex())};
const makeBuf = () => {{
  const b = Buffer.from(ddsHex, "hex");
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
}};

// 1. Main-thread fallback with OffscreenCanvas WebP -> PNG automatic fallback when WebP returns PNG
{{
  const calls = [];
  globalThis.ImageData = class ImageData {{
    constructor(data, width, height) {{ this.data = data; this.width = width; this.height = height; }}
  }};
  globalThis.OffscreenCanvas = class OffscreenCanvas {{
    constructor(w, h) {{ this.width = w; this.height = h; }}
    getContext() {{ return {{ putImageData() {{}} }}; }}
    async convertToBlob(opts) {{
      calls.push(opts.type);
      // Simulate browser that does not support WebP encode: returns image/png instead
      return new Blob([new Uint8Array([137, 80, 78, 71])], {{ type: "image/png" }});
    }}
  }};
  delete globalThis.Worker;
  const mod = await import({json.dumps(dds_decode_url)} + "?case=main");
  const blob1 = await mod.ddsBufferToBlob(makeBuf());
  const blob2 = await mod.ddsBufferToBlob(makeBuf());
  assert.equal(blob1.type, "image/png");
  assert.equal(blob2.type, "image/png");
  // First call tries image/webp (and detects PNG fallback); second skips WebP and requests image/png directly.
  assert.deepEqual(calls, ["image/webp", "image/png"]);
}}

// 2. thumb-worker.js reuses one OffscreenCanvas + ImageData and prefers WebP
{{
  let canvasCreates = 0;
  let imgDataCreates = 0;
  const encodeTypes = [];
  const posted = [];
  globalThis.self = {{
    postMessage(msg) {{ posted.push(msg); }},
    onmessage: null,
  }};
  globalThis.ImageData = class ImageData {{
    constructor(data, width, height) {{ imgDataCreates++; this.data = data; this.width = width; this.height = height; }}
  }};
  globalThis.OffscreenCanvas = class OffscreenCanvas {{
    constructor(w, h) {{ canvasCreates++; this.width = w; this.height = h; }}
    getContext() {{ return {{ putImageData() {{}} }}; }}
    async convertToBlob(opts) {{
      encodeTypes.push(opts.type);
      return new Blob([new Uint8Array([82, 73, 70, 70])], {{ type: opts.type }});
    }}
  }};
  await import({json.dumps(thumb_worker_url)});
  await globalThis.self.onmessage({{ data: {{ id: 1, buffer: makeBuf() }} }});
  await globalThis.self.onmessage({{ data: {{ id: 2, buffer: makeBuf() }} }});
  assert.equal(canvasCreates, 1);
  assert.equal(imgDataCreates, 1);
  assert.deepEqual(encodeTypes, ["image/webp", "image/webp"]);
  assert.equal(posted.length, 2);
  assert.equal(posted[0].id, 1);
  assert.equal(posted[0].blob.type, "image/webp");
  assert.equal(posted[1].id, 2);
  assert.equal(posted[1].blob.type, "image/webp");
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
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

    def test_web_worker_pack_single_dsfcar_requires_lamp_shaders_v4(self) -> None:
        """P1 #2: web/worker_py.py _pack_single_dsfcar() requires archive.lamp_shaders_v4 (not v1/v2/v3) for optics cars."""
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
            self.assertIn("archive.lamp_shaders_v4", manifest["requires"])
            self.assertNotIn("archive.lamp_shaders_v3", manifest["requires"])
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
            '"cache/fh1/trim_media"',
            '"cache/fm4/trim_media"',
            "mountSignature(",
            "parseOpfsMetaEntry(",
            "lastOpfsMtimesText",
            "lastOpfsEntryCount",
            "pushTransferableBuffer(",
            "member_names",
            "zipPromise",
        ):
            self.assertIn(needle, worker_text)
        for needle in (
            "workerInitPromises",
            "WarmWorkerPool",
            "AsyncWritePipeline",
            "writeStagedCarFiles",
            "commitStagedCarFiles",
            "discardStagedCarFiles",
            "deferLazyDownload",
            "buildStageId",
            "buildCarDsfcarBlob",
            "buildMountSignature",
            "readStoredZipMember",
            "seedThumbFromDds",
            "ddsBufferToBlob",
            "lastPrewarmSig",
            "unpack_only",
            "render_preview_png: false",
            "beforeunload",
            "applyManagerStatusToRoster(finalMgrStatus)",
            "wireRosterSelection",
            "state.lastSelectedKey = null",
            "ViewportThumbQueue",
            "PersistentThumbCache",
            "ddsFileToBlob",
            "getCarFile",
        ):
            self.assertIn(needle, app_text)

    def test_bundle_copies_thumb_worker_and_queue_modules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "web-dist"
            missing = root / "missing"
            self.bundle.build_bundle(
                out_dir,
                version="v0.5.0",
                asi=missing / "dsfcars.asi",
                accel_so=missing / "dsff_accel.so",
                xma_dir=missing / "xma",
                web_dir=REPO / "web",
                require_all=False,
            )
            for name in ("dds-decode.js", "thumb-worker.js", "thumb-queue.js", "fs-bridge.js", "app.js"):
                self.assertTrue((out_dir / name).is_file(), f"missing bundled web/{name}")

    def test_fs_bridge_get_car_file_caching_and_invalidation(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ DirectoryGameSource, FileListGameSource }} from {json.dumps(fs_bridge_url)};

function makeFileHandle(name, content) {{
  let data = typeof content === "string" ? new TextEncoder().encode(content) : content;
  return {{
    kind: "file",
    name,
    async getFile() {{ return new File([data], name, {{ lastModified: 1700000000000 }}); }},
    async createWritable() {{
      return {{
        async write(next) {{
          data = typeof next === "string" ? new TextEncoder().encode(next) : new Uint8Array(next);
        }},
        async close() {{}},
      }};
    }},
  }};
}}

function makeDirHandle(name, initialChildren = {{}}, counters = {{ dirLookups: 0, entriesScans: 0 }}) {{
  const map = new Map(Object.entries(initialChildren));
  let stale = false;
  return {{
    kind: "directory",
    name,
    _map: map,
    _markStale() {{ stale = true; }},
    async getFileHandle(childName, opts = {{}}) {{
      if (stale) throw new DOMException("stale", "NotFoundError");
      let h = map.get(childName);
      if (!h && opts.create) {{
        h = makeFileHandle(childName, "");
        map.set(childName, h);
      }}
      if (!h || h.kind !== "file") throw new DOMException("not found", "NotFoundError");
      return h;
    }},
    async getDirectoryHandle(childName, opts = {{}}) {{
      counters.dirLookups++;
      if (stale) throw new DOMException("stale", "NotFoundError");
      let h = map.get(childName);
      if (!h && opts.create) {{
        h = makeDirHandle(childName, {{}}, counters);
        map.set(childName, h);
      }}
      if (!h || h.kind !== "directory") throw new DOMException("not found", "NotFoundError");
      return h;
    }},
    async removeEntry(childName) {{
      const h = map.get(childName);
      if (h?._markStale) h._markStale();
      map.delete(childName);
    }},
    async *entries() {{
      counters.entriesScans++;
      if (stale) throw new DOMException("stale", "NotFoundError");
      for (const [k, v] of map.entries()) yield [k, v];
    }},
  }};
}}

// 1. DirectoryGameSource caches dsfcars/cars + per-car handles and avoids walking root repeatedly
{{
  const rootCounters = {{ dirLookups: 0, entriesScans: 0 }};
  const carsCounters = {{ dirLookups: 0, entriesScans: 0 }};
  const carA = makeDirHandle("forza.fh1.CAR_A", {{ "picture.dds": makeFileHandle("picture.dds", "DDS-A") }});
  const carB = makeDirHandle("forza.fh1.CAR_B", {{ "picture.dds": makeFileHandle("picture.dds", "DDS-B") }});
  const carsDir = makeDirHandle("cars", {{ "forza.fh1.CAR_A": carA, "forza.fh1.CAR_B": carB }}, carsCounters);
  const dsfcarsDir = makeDirHandle("dsfcars", {{ cars: carsDir }}, rootCounters);
  const root = makeDirHandle("Driver San Francisco", {{ dsfcars: dsfcarsDir }}, rootCounters);

  const src = new DirectoryGameSource(root, "readwrite");
  const fA1 = await src.getCarFile("forza.fh1.CAR_A", "picture.dds");
  assert.equal(await fA1.text(), "DDS-A");
  assert.equal(rootCounters.dirLookups, 2); // root->dsfcars, dsfcars->cars
  assert.equal(carsCounters.dirLookups, 1); // cars->CAR_A

  // Second read of CAR_A hits cached per-car handle: 0 root lookups, 0 cars lookups!
  const fA2 = await src.getCarFile("forza.fh1.CAR_A", "picture.dds");
  assert.equal(await fA2.text(), "DDS-A");
  assert.equal(rootCounters.dirLookups, 2);
  assert.equal(carsCounters.dirLookups, 1);

  // Reading CAR_B reuses cached carsDir (0 extra root lookups, only 1 cars lookup)
  const fB = await src.getCarFile("forza.fh1.CAR_B", "picture.dds");
  assert.equal(await fB.text(), "DDS-B");
  assert.equal(rootCounters.dirLookups, 2);
  assert.equal(carsCounters.dirLookups, 2);

  // Missing car and missing file return null cleanly
  assert.equal(await src.getCarFile("forza.fh1.MISSING", "picture.dds"), null);
  assert.equal(await src.getCarFile("forza.fh1.CAR_A", "missing.dds"), null);

  // removeCarDir invalidates cached handle and removes the directory
  await src.removeCarDir("forza.fh1.CAR_A");
  assert.equal(await src.getCarFile("forza.fh1.CAR_A", "picture.dds"), null);

  // writeFile creates a new car dir and caches it immediately
  await src.writeFile("dsfcars/cars/forza.fh1.CAR_C/picture.dds", "DDS-C");
  const beforeC = rootCounters.dirLookups;
  const fC = await src.getCarFile("forza.fh1.CAR_C", "picture.dds");
  assert.equal(await fC.text(), "DDS-C");
  assert.equal(rootCounters.dirLookups, beforeC);

  // External directory replacement (stale cached handle) invalidates and retries once from root
  const freshCarB = makeDirHandle("forza.fh1.CAR_B", {{ "picture.dds": makeFileHandle("picture.dds", "DDS-B-NEW") }});
  carB._markStale();
  carsDir._map.set("forza.fh1.CAR_B", freshCarB);
  const fBNew = await src.getCarFile("forza.fh1.CAR_B", "picture.dds");
  assert.equal(await fBNew.text(), "DDS-B-NEW");
}}

// 2. collectWorkerFiles pre-seeds per-car handles so getCarFile does 0 directory walks
{{
  const rootCounters = {{ dirLookups: 0, entriesScans: 0 }};
  const carsCounters = {{ dirLookups: 0, entriesScans: 0 }};
  const car0 = makeDirHandle("forza.fh1.CAR_0", {{
    "car.json": makeFileHandle("car.json", '{{}}'),
    "picture.dds": makeFileHandle("picture.dds", "DDS-0"),
  }});
  const carsDir = makeDirHandle("cars", {{ "forza.fh1.CAR_0": car0 }}, carsCounters);
  const root = makeDirHandle("DSF", {{
    dsfcars: makeDirHandle("dsfcars", {{ cars: carsDir }}, rootCounters),
  }}, rootCounters);
  const src = new DirectoryGameSource(root, "readwrite");
  await src.collectWorkerFiles({{ includeCarImages: false }});
  const rootBefore = rootCounters.dirLookups;
  const carsBefore = carsCounters.dirLookups;
  const pic = await src.getCarFile("forza.fh1.CAR_0", "picture.dds");
  assert.equal(await pic.text(), "DDS-0");
  assert.equal(rootCounters.dirLookups, rootBefore);
  assert.equal(carsCounters.dirLookups, carsBefore);
}}

// 3. FileListGameSource.getCarFile works case-insensitively and handles missing cars
{{
  const mkFile = (rel, txt) => {{
    const f = new File([txt], rel.split("/").pop());
    Object.defineProperty(f, "webkitRelativePath", {{ value: `DSF/${{rel}}` }});
    return f;
  }};
  const src = new FileListGameSource([
    mkFile("dsfcars/cars/forza.fh1.CAR_00/picture.dds", "DDS-LIST"),
  ]);
  const hit = await src.getCarFile("FORZA.FH1.CAR_00", "PICTURE.DDS");
  assert.equal(await hit.text(), "DDS-LIST");
  assert.equal(await src.getCarFile("forza.fh1.NOPE", "picture.dds"), null);
  await assert.rejects(() => src.removeCarDir("forza.fh1.CAR_00"), /read-only/i);
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_viewport_thumb_queue_and_persistent_cache(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        queue_url = (REPO / "web" / "thumb-queue.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{
  PersistentThumbCache,
  THUMB_CACHE_NAME,
  ViewportThumbQueue,
}} from {json.dumps(queue_url)};

// --- 1. ViewportThumbQueue: visible prioritized strictly ahead of off-screen + fast-scroll drop ---
{{
  const started = [];
  const gates = new Map();
  let inFlight = 0;
  let maxInFlight = 0;

  const q = new ViewportThumbQueue({{
    concurrency: 2,
    load: (key) => {{
      started.push(key);
      inFlight++;
      if (inFlight > maxInFlight) maxInFlight = inFlight;
      return new Promise((resolve) => {{
        gates.set(key, () => {{
          inFlight--;
          resolve();
        }});
      }});
    }},
  }});

  // Enqueue off-screen first, then visible in the same turn -> visible MUST start first
  q.enqueueOffscreen("off-1");
  q.enqueueOffscreen("off-2");
  q.markVisible("vis-1");
  q.markVisible("vis-2");
  q.markVisible("vis-3");
  q.markVisible("vis-4");
  // Fast scroll: vis-3 and vis-4 scroll out before starting; new visible vis-99 enters
  q.markHidden("vis-3");
  q.markHidden("vis-4");
  q.markVisible("vis-99");

  await Promise.resolve(); // allow microtask drain
  assert.deepEqual(started, ["vis-1", "vis-2"]);
  assert.equal(maxInFlight, 2);

  // Finish vis-1 -> vis-99 starts (vis-3 & vis-4 were dropped, off-1 & off-2 still behind visible!)
  gates.get("vis-1")();
  await new Promise((r) => setTimeout(r, 5));
  assert.deepEqual(started, ["vis-1", "vis-2", "vis-99"]);

  // Finish vis-2 and vis-99 -> off-1 and off-2 finally drain
  gates.get("vis-2")();
  gates.get("vis-99")();
  await new Promise((r) => setTimeout(r, 5));
  assert.deepEqual(started, ["vis-1", "vis-2", "vis-99", "off-1", "off-2"]);
  assert.equal(maxInFlight, 2);
  gates.get("off-1")();
  gates.get("off-2")();
  await new Promise((r) => setTimeout(r, 5));
  assert.equal(q.activeCount, 0);

  // clear() advances generation and allows re-enqueuing same key immediately even if old run is still active
  const seenGens = [];
  let releaseOld = null;
  const q2 = new ViewportThumbQueue({{
    concurrency: 2,
    load: (key, gen) => {{
      seenGens.push([key, gen]);
      if (gen === 0) return new Promise((r) => {{ releaseOld = r; }});
    }},
  }});
  q2.markVisible("car-1");
  await Promise.resolve();
  assert.deepEqual(seenGens, [["car-1", 0]]);
  q2.clear();
  q2.markVisible("car-1");
  await Promise.resolve();
  assert.deepEqual(seenGens, [["car-1", 0], ["car-1", 1]]);
  releaseOld();
  await new Promise((r) => setTimeout(r, 5));
  assert.equal(q2.activeCount, 0);
}}

// --- 2. PersistentThumbCache: hit, stamp invalidation, overwrite, delete, folder scoping, error safety ---
{{
  const buckets = new Map();
  const fakeCaches = {{
    async open(name) {{
      if (!buckets.has(name)) buckets.set(name, new Map());
      const map = buckets.get(name);
      return {{
        async match(url) {{ return map.get(url) ?? undefined; }},
        async put(url, res) {{ map.set(url, res); }},
        async delete(url) {{ return map.delete(url); }},
      }};
    }},
    async delete(name) {{ return buckets.delete(name); }},
  }};

  const cache = new PersistentThumbCache({{ cachesApi: fakeCaches, origin: "https://example.test" }});
  const blob1 = new Blob([new Uint8Array([1, 2, 3, 4])], {{ type: "image/webp" }});
  assert.equal(await cache.put("readwrite:DSF", "forza.fh1.A", "100:1000", blob1), true);
  assert.equal(buckets.has(THUMB_CACHE_NAME), true);

  // Matching stamp -> cache hit
  const hit = await cache.get("readwrite:DSF", "forza.fh1.A", "100:1000");
  assert.ok(hit);
  assert.equal(hit.type, "image/webp");
  assert.deepEqual(Array.from(new Uint8Array(await hit.arrayBuffer())), [1, 2, 3, 4]);

  // Different folder scope -> miss
  assert.equal(await cache.get("readwrite:OtherDSF", "forza.fh1.A", "100:1000"), null);

  // Changed stamp (rebuilt car) -> miss, and put overwrites in place without leaking old keys
  assert.equal(await cache.get("readwrite:DSF", "forza.fh1.A", "104:2000"), null);
  const blob2 = new Blob([new Uint8Array([9, 8, 7])], {{ type: "image/webp" }});
  assert.equal(await cache.put("readwrite:DSF", "forza.fh1.A", "104:2000", blob2), true);
  assert.equal(buckets.get(THUMB_CACHE_NAME).size, 1);
  const hit2 = await cache.get("readwrite:DSF", "forza.fh1.A", "104:2000");
  assert.deepEqual(Array.from(new Uint8Array(await hit2.arrayBuffer())), [9, 8, 7]);

  // Delete evicts removed car
  assert.equal(await cache.delete("readwrite:DSF", "forza.fh1.A"), true);
  assert.equal(await cache.get("readwrite:DSF", "forza.fh1.A", "104:2000"), null);

  // Restricted/throwing caches API never throws
  const broken = new PersistentThumbCache({{
    cachesApi: {{ async open() {{ throw new Error("SecurityError"); }} }},
  }});
  assert.equal(await broken.get("s", "k", "1:1"), null);
  assert.equal(await broken.put("s", "k", "1:1", blob1), false);
  assert.equal(await broken.delete("s", "k"), false);
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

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

    def test_lazy_dsfcar_builder_and_single_member_zip_reader(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        from tests.test_dsfcar import car_sp, dds, manifest, png

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = "forza.fh1.LAZY_Test_12"
            sp_bytes = car_sp(root / "src.sp", car=1, host=205)
            pic_bytes = dds()
            badge_bytes = png(58, 58)
            plate_bytes = png(98, 34)
            emblem_bytes = dds()
            m = manifest(key=key, version=1)
            m["car"].update(model_id=1, host=205, sha256=dsfcar.sha256(sp_bytes))
            m["images"] = {
                "picture": dsfcar.PICTURE,
                "badge": dsfcar.BADGE,
                "plate": dsfcar.PLATE,
                "emblem": dsfcar.EMBLEM,
            }
            car_dir = root / "dsfcars" / "cars" / key
            car_dir.mkdir(parents=True)
            (car_dir / dsfcar.MANIFEST).write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")
            (car_dir / dsfcar.CAR).write_bytes(sp_bytes)
            (car_dir / dsfcar.PICTURE).write_bytes(pic_bytes)
            (car_dir / dsfcar.BADGE).write_bytes(badge_bytes)
            (car_dir / dsfcar.PLATE).write_bytes(plate_bytes)
            (car_dir / dsfcar.EMBLEM).write_bytes(emblem_bytes)

            out_dsfcar = root / f"{key}.dsfcar"
            fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
            script = f"""
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import {{ buildCarDsfcarBlob, readStoredZipMember }} from {json.dumps(fs_bridge_url)};

const carDir = {json.dumps(str(car_dir))};
const fakeSource = {{
  async getCarFile(_key, name) {{
    const p = path.join(carDir, name);
    if (!fs.existsSync(p)) return null;
    const buf = fs.readFileSync(p);
    return new File([buf], name, {{ lastModified: 1700000000000 }});
  }},
}};

const blob = await buildCarDsfcarBlob(fakeSource, {json.dumps(key)});
const zipBytes = new Uint8Array(await blob.arrayBuffer());
fs.writeFileSync({json.dumps(str(out_dsfcar))}, zipBytes);

// readStoredZipMember reads only picture.dds (and works case-insensitively) without unpacking car.sp
const picExact = readStoredZipMember(zipBytes, "picture.dds");
const picUpper = readStoredZipMember(zipBytes, "PICTURE.DDS");
assert.deepEqual(Buffer.from(picExact), fs.readFileSync(path.join(carDir, "picture.dds")));
assert.deepEqual(Buffer.from(picUpper), Buffer.from(picExact));
assert.equal(readStoredZipMember(zipBytes, "missing.dds"), null);
"""
            res = subprocess.run(
                [node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False
            )
            self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")
            # The JS-packed lazy .dsfcar must pass full Python dsfcar.validate()!
            self.assertEqual(dsfcar.validate(out_dsfcar), [])
            read_m, read_sp, read_imgs = dsfcar.read(out_dsfcar)
            self.assertEqual(read_m["key"], key)
            self.assertEqual(read_sp, sp_bytes)
            self.assertEqual(read_imgs[dsfcar.PICTURE], pic_bytes)
            self.assertEqual(read_imgs[dsfcar.BADGE], badge_bytes)
            self.assertEqual(read_imgs[dsfcar.PLATE], plate_bytes)
            self.assertEqual(read_imgs[dsfcar.EMBLEM], emblem_bytes)

    def test_warm_worker_pool_lifecycle_and_mount_signature(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ WarmWorkerPool, buildMountSignature }} from {json.dumps(fs_bridge_url)};

// Browser timers reject the worker pool as their receiver. Exercise the
// defaults used at the end of discovery and on the next acquire.
const originalTimers = {{ setTimeout, clearTimeout }};
let cancelled = false;
try {{
  globalThis.setTimeout = function () {{ assert.equal(this, globalThis); return 42; }};
  globalThis.clearTimeout = function (id) {{
    assert.equal(this, globalThis);
    assert.equal(id, 42);
    cancelled = true;
  }};
  const warm = new WarmWorkerPool({{ createWorker: () => ({{}}) }});
  warm.acquire(1);
  warm.release();
  warm.acquire(1);
  assert(cancelled);
}} finally {{
  Object.assign(globalThis, originalTimers);
}}

// Fake timer harness for deterministic idle-reaper testing
let nextTimerId = 1;
const timers = new Map();
const fakeSetTimeout = (fn, ms) => {{
  const id = nextTimerId++;
  timers.set(id, {{ fn, ms }});
  return id;
}};
const fakeClearTimeout = (id) => {{
  timers.delete(id);
}};

let spawned = 0;
const makeWorker = (slotIndex) => ({{
  id: ++spawned,
  slotIndex,
  terminated: false,
  crashed: false,
  onProgress: () => {{}},
  terminate() {{ this.terminated = true; }},
}});

const pool = new WarmWorkerPool({{
  createWorker: makeWorker,
  idleTimeoutMs: 180_000,
  setTimeoutFn: fakeSetTimeout,
  clearTimeoutFn: fakeClearTimeout,
}});

// 1. First acquire spawns 2 extra workers
const b1 = pool.acquire(2);
assert.equal(b1.reusedCount, 0);
assert.equal(b1.spawnedCount, 2);
assert.equal(b1.workers.length, 2);
assert.equal(timers.size, 0);

// 2. Release keeps workers warm, clears onProgress, and schedules idle reaper (180s)
pool.release();
assert.equal(pool.size, 2);
assert.equal(b1.workers[0].onProgress, null);
assert.equal(timers.size, 1);
assert.equal([...timers.values()][0].ms, 180_000);

// 3. Repeat build cancels idle timer and reuses both warm workers (0 spawns!)
const b2 = pool.acquire(2);
assert.equal(timers.size, 0);
assert.equal(b2.reusedCount, 2);
assert.equal(b2.spawnedCount, 0);
assert.equal(b2.workers[0], b1.workers[0]);
assert.equal(b2.workers[1], b1.workers[1]);

// 4. Lowering worker count while in-use defers trim until release()
pool.trimTo(1);
assert.equal(pool.size, 2);
assert.equal(b2.workers[1].terminated, false);
pool.release();
assert.equal(pool.size, 1);
assert.equal(b2.workers[0].terminated, false);
assert.equal(b2.workers[1].terminated, true);

// 5. Acquiring 3 workers reuses the 1 warm worker and spawns 2 new ones
const b3 = pool.acquire(3);
assert.equal(b3.reusedCount, 1);
assert.equal(b3.spawnedCount, 2);
assert.equal(b3.workers[0], b1.workers[0]);

// 6. Crash/eviction removes dead worker so it is never reused
b3.workers[1].crashed = true;
pool.evict(b3.workers[1]);
assert.equal(b3.workers[1].terminated, true);
assert.equal(pool.size, 2);
pool.release();
assert.equal(pool.size, 2);

// 7. Lowering worker count while idle terminates excess immediately
pool.trimTo(1);
assert.equal(pool.size, 1);
assert.equal(b3.workers[2].terminated, true);

// 8. Idle timeout reaper fires and terminates remaining warm worker
assert.equal(timers.size, 1);
const reaper = [...timers.values()][0];
timers.clear();
reaper.fn();
assert.equal(pool.size, 0);
assert.equal(b3.workers[0].terminated, true);

// 9. terminateAll() deterministically tears down workers and cancels idle timer
const b4 = pool.acquire(2);
pool.release();
assert.equal(pool.size, 2);
assert.equal(timers.size, 1);
pool.terminateAll();
assert.equal(pool.size, 0);
assert.equal(timers.size, 0);
assert.ok(b4.workers.every((w) => w.terminated));

// 10. buildMountSignature is order-independent for gameFiles, order-sensitive for forzaFiles
const fA = {{ name: "a.sp", size: 10, lastModified: 100 }};
const fB = {{ name: "b.sp", size: 20, lastModified: 200 }};
const iso1 = {{ file: {{ name: "FH1.iso", size: 500, lastModified: 300 }} }};
const iso2 = {{ file: {{ name: "FM4.iso", size: 600, lastModified: 400 }} }};
assert.equal(
  buildMountSignature([{{ path: "Install/a.sp", file: fA }}, {{ path: "Install/b.sp", file: fB }}], [iso1, iso2]),
  buildMountSignature([{{ path: "Install/b.sp", file: fB }}, {{ path: "Install/a.sp", file: fA }}], [iso1, iso2]),
);
assert.notEqual(
  buildMountSignature([{{ path: "Install/a.sp", file: fA }}], [iso1, iso2]),
  buildMountSignature([{{ path: "Install/a.sp", file: fA }}], [iso2, iso1]),
);
assert.notEqual(
  buildMountSignature([{{ path: "Install/a.sp", file: fA }}], [iso1]),
  buildMountSignature([{{ path: "Install/a.sp", file: {{ ...fA, lastModified: 101 }} }}], [iso1]),
);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_parallel_write_car_files_and_async_write_pipeline(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ AsyncWritePipeline, DirectoryGameSource, FileListGameSource }} from {json.dumps(fs_bridge_url)};

// --- 1. DirectoryGameSource.writeCarFiles parallel writes, handle reuse, pictureStamp, stale recovery ---
{{
  const writeTracker = {{ inFlight: 0, maxInFlight: 0 }};
  const rootCounters = {{ dirLookups: 0 }};
  const carsCounters = {{ dirLookups: 0 }};

  function makeFileHandle(name, mtime = 1700000001234) {{
    let data = new Uint8Array();
    return {{
      kind: "file",
      name,
      async getFile() {{ return new File([data], name, {{ lastModified: mtime }}); }},
      async createWritable() {{
        return {{
          async write(next) {{
            writeTracker.inFlight++;
            if (writeTracker.inFlight > writeTracker.maxInFlight) writeTracker.maxInFlight = writeTracker.inFlight;
            await new Promise((r) => setTimeout(r, 5));
            data = typeof next === "string" ? new TextEncoder().encode(next) : new Uint8Array(next);
            writeTracker.inFlight--;
          }},
          async close() {{}},
        }};
      }},
    }};
  }}

  function makeDirHandle(name, initial = {{}}, counters = {{ dirLookups: 0 }}) {{
    const map = new Map(Object.entries(initial));
    let stale = false;
    return {{
      kind: "directory",
      name,
      _map: map,
      _markStale() {{ stale = true; }},
      async getFileHandle(childName, opts = {{}}) {{
        if (stale) throw new DOMException("stale", "NotFoundError");
        let h = map.get(childName);
        if (!h && opts.create) {{
          h = makeFileHandle(childName);
          map.set(childName, h);
        }}
        if (!h || h.kind !== "file") throw new DOMException("not found", "NotFoundError");
        return h;
      }},
      async getDirectoryHandle(childName, opts = {{}}) {{
        counters.dirLookups++;
        if (stale) throw new DOMException("stale", "NotFoundError");
        let h = map.get(childName);
        if (!h && opts.create) {{
          h = makeDirHandle(childName, {{}}, counters);
          map.set(childName, h);
        }}
        if (!h || h.kind !== "directory") throw new DOMException("not found", "NotFoundError");
        return h;
      }},
      async *entries() {{
        if (stale) throw new DOMException("stale", "NotFoundError");
        for (const [k, v] of map.entries()) yield [k, v];
      }},
    }};
  }}

  const carsDir = makeDirHandle("cars", {{}}, carsCounters);
  const root = makeDirHandle(
    "DSF",
    {{ dsfcars: makeDirHandle("dsfcars", {{ cars: carsDir }}, rootCounters) }},
    rootCounters,
  );
  const src = new DirectoryGameSource(root, "readwrite");

  const members = new Map([
    ["car.json", new TextEncoder().encode('{{"key":"forza.fh1.CAR_1"}}')],
    ["car.sp", new Uint8Array([1, 2, 3, 4, 5])],
    ["picture.dds", new Uint8Array(128)],
    ["badge.png", new Uint8Array([9, 8])],
    ["plate.png", new Uint8Array([7, 6])],
    ["emblem.dds", new Uint8Array(64)],
  ]);

  const res1 = await src.writeCarFiles("forza.fh1.CAR_1", members);
  assert.ok(writeTracker.maxInFlight > 1, `expected parallel writes, got maxInFlight=${{writeTracker.maxInFlight}}`);
  assert.equal(res1.pictureStamp, "128:1700000001234");
  const rootAfterFirst = rootCounters.dirLookups;
  const carsAfterFirst = carsCounters.dirLookups;

  // Second write to same car hits cached directory handle (0 root/cars lookups)
  const res2 = await src.writeCarFiles("forza.fh1.CAR_1", members);
  assert.equal(res2.pictureStamp, "128:1700000001234");
  assert.equal(rootCounters.dirLookups, rootAfterFirst);
  assert.equal(carsCounters.dirLookups, carsAfterFirst);

  // Stale cached car handle recovers once cleanly
  const oldCarDir = carsDir._map.get("forza.fh1.CAR_1");
  oldCarDir._markStale();
  carsDir._map.set("forza.fh1.CAR_1", makeDirHandle("forza.fh1.CAR_1"));
  const res3 = await src.writeCarFiles("forza.fh1.CAR_1", members);
  assert.equal(res3.pictureStamp, "128:1700000001234");

  // Read-only FileListGameSource refuses writeCarFiles
  const ro = new FileListGameSource([]);
  await assert.rejects(() => ro.writeCarFiles("forza.fh1.CAR_1", members), /read-only/i);
}}

// --- 2. AsyncWritePipeline concurrency, backpressure, error isolation, and clean drain ---
{{
  const pipe = new AsyncWritePipeline({{ concurrency: 2, maxPending: 3 }});
  let active = 0;
  let maxActive = 0;
  const completed = [];
  const gates = [];

  const mkTask = (id, shouldThrow = false) => async () => {{
    active++;
    if (active > maxActive) maxActive = active;
    await new Promise((resolve) => gates.push(resolve));
    active--;
    if (shouldThrow) throw new Error(`fail-${{id}}`);
    completed.push(id);
  }};

  // First 3 enqueues return immediately (2 active + 1 queued == maxPending 3)
  await pipe.enqueue(mkTask(1));
  await pipe.enqueue(mkTask(2, true)); // error inside task must not stall pipeline or drain
  await pipe.enqueue(mkTask(3));
  assert.equal(pipe.pendingCount, 3);
  assert.equal(maxActive, 2);

  // 4th enqueue blocks on backpressure until one task finishes
  let fourthAccepted = false;
  const fourthPromise = pipe.enqueue(mkTask(4)).then(() => {{ fourthAccepted = true; }});
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(fourthAccepted, false);

  // Release task 1 -> task 3 starts, task 4 is accepted into queue
  gates.shift()();
  await fourthPromise;
  assert.equal(fourthAccepted, true);
  assert.equal(maxActive, 2);

  // Start drain() and release remaining gates
  let drained = false;
  const drainPromise = pipe.drain().then(() => {{ drained = true; }});
  assert.equal(drained, false);
  while (gates.length > 0 || !drained) {{
    while (gates.length > 0) gates.shift()();
    await new Promise((r) => setTimeout(r, 5));
  }}
  await drainPromise;
  assert.equal(pipe.pendingCount, 0);
  assert.deepEqual(completed.sort(), [1, 3, 4]);
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_seed_thumb_from_dds_populates_car_thumbs_and_cache(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        queue_url = (REPO / "web" / "thumb-queue.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ PersistentThumbCache, ViewportThumbQueue, seedThumbFromDds }} from {json.dumps(queue_url)};

const buckets = new Map();
const fakeCaches = {{
  async open(name) {{
    if (!buckets.has(name)) buckets.set(name, new Map());
    const map = buckets.get(name);
    return {{
      async match(url) {{ return map.get(url) ?? undefined; }},
      async put(url, res) {{ map.set(url, res); }},
      async delete(url) {{ return map.delete(url); }},
    }};
  }},
  async delete(name) {{ return buckets.delete(name); }},
}};

const thumbCache = new PersistentThumbCache({{ cachesApi: fakeCaches, origin: "https://example.test" }});
const thumbQueue = new ViewportThumbQueue({{ concurrency: 1, load: () => new Promise(() => {{}}) }});
const carThumbs = new Map([["forza.fh1.CAR_1", {{ stamp: "old", url: "blob:old" }}]]);
const revoked = [];
let urlSeq = 0;

thumbQueue.visibleQueue.add("forza.fh1.CAR_1");
const fakeWebp = new Blob([new Uint8Array([82, 73, 70, 70])], {{ type: "image/webp" }});

const out = await seedThumbFromDds({{
  ddsBuffer: new ArrayBuffer(16),
  key: "forza.fh1.CAR_1",
  stamp: "131200:1700000001234",
  scope: "readwrite:DSF",
  decodeDdsToBlob: async () => fakeWebp,
  thumbCache,
  carThumbs,
  thumbQueue,
  createObjectUrl: () => `blob:new-${{++urlSeq}}`,
  revokeObjectUrl: (u) => revoked.push(u),
}});

assert.equal(out.blob, fakeWebp);
assert.equal(out.garageUrl, "blob:new-1");
assert.deepEqual(revoked, ["blob:old"]);
assert.equal(thumbQueue.visibleQueue.has("forza.fh1.CAR_1"), false);
assert.deepEqual(carThumbs.get("forza.fh1.CAR_1"), {{
  stamp: "131200:1700000001234",
  url: "blob:new-1",
}});

// PersistentThumbCache was seeded under the exact stamp -> instant cache hit with zero re-decode!
await new Promise((r) => setTimeout(r, 5));
const hit = await thumbCache.get("readwrite:DSF", "forza.fh1.CAR_1", "131200:1700000001234");
assert.ok(hit);
assert.equal(hit.type, "image/webp");
assert.deepEqual(Array.from(new Uint8Array(await hit.arrayBuffer())), [82, 73, 70, 70]);

// Stale guard skips mutating carThumbs/thumbCache if workspace switched mid-decode
const staleOut = await seedThumbFromDds({{
  ddsBuffer: new ArrayBuffer(16),
  key: "forza.fh1.CAR_2",
  stamp: "131200:999",
  scope: "readwrite:DSF",
  decodeDdsToBlob: async () => fakeWebp,
  thumbCache,
  carThumbs,
  thumbQueue,
  isStale: () => true,
  createObjectUrl: () => `blob:new-${{++urlSeq}}`,
  revokeObjectUrl: (u) => revoked.push(u),
}});
assert.equal(staleOut.garageUrl, null);
assert.equal(carThumbs.has("forza.fh1.CAR_2"), false);
assert.equal(await thumbCache.get("readwrite:DSF", "forza.fh1.CAR_2", "131200:999"), null);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_runtime_check_memoizes_sha256_and_parallelizes_checks(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        runtime_check_url = (REPO / "web" / "runtime-check.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";

const lsStore = new Map();
globalThis.localStorage = {{
  getItem(k) {{ return lsStore.has(k) ? lsStore.get(k) : null; }},
  setItem(k, v) {{ lsStore.set(k, String(v)); }},
  removeItem(k) {{ lsStore.delete(k); }},
}};

const mod = await import({json.dumps(runtime_check_url)});
const {{ checkGameRuntime, clearSha256Cache }} = mod;
clearSha256Cache();

let spReads = 0;
let pathInFlight = 0;
let maxPathInFlight = 0;
let loaderInFlight = 0;
let maxLoaderInFlight = 0;

function makeTrackedFile(name, data, lastModified, onRead = null) {{
  const bytes = typeof data === "string" ? new TextEncoder().encode(data) : data;
  return {{
    name,
    size: bytes.byteLength,
    lastModified,
    async arrayBuffer() {{
      onRead?.();
      return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
    }},
    async text() {{ return new TextDecoder().decode(bytes); }},
    slice(start, end) {{ return makeTrackedFile(name, bytes.subarray(start, end), lastModified); }},
  }};
}}

const spBytes = new TextEncoder().encode("vanilla-104-sp-content-for-memoization");
const spDigest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", spBytes)))
  .map((b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
const manifest = {{
  vanilla: {{ dngvehicles_sha256: spDigest }},
  runtime: {{
    asi_loader: {{ names: ["dinput8.dll", "winmm.dll", "version.dll", "d3d9.dll"] }},
  }},
}};

function makeSource(spFile) {{
  const loaderFiles = new Map([
    ["winmm.dll", makeTrackedFile("winmm.dll", "MZ random-dll", 100)],
    ["version.dll", makeTrackedFile("version.dll", "MZ InitializeASI", 100)],
  ]);
  return {{
    async exists(p) {{ return p.toLowerCase() === "driver.exe"; }},
    async pathExists() {{
      pathInFlight++;
      if (pathInFlight > maxPathInFlight) maxPathInFlight = pathInFlight;
      await new Promise((r) => setTimeout(r, 4));
      pathInFlight--;
      return false;
    }},
    async getFile(p) {{
      const low = p.toLowerCase();
      if (low === "install/dngvehicles.sp") return spFile;
      if (low.endsWith(".dll")) {{
        loaderInFlight++;
        if (loaderInFlight > maxLoaderInFlight) maxLoaderInFlight = loaderInFlight;
        await new Promise((r) => setTimeout(r, 4));
        loaderInFlight--;
        return loaderFiles.get(low) ?? null;
      }}
      return null;
    }},
  }};
}}

// 1. Cold check hashes dngvehicles.sp once and runs LEGACY_PATHS + ASI_LOADER_NAMES in parallel.
const spFile1 = makeTrackedFile("dngvehicles.sp", spBytes, 1700000000000, () => {{ spReads++; }});
const r1 = await checkGameRuntime(makeSource(spFile1), manifest);
assert.equal(r1.items.find((i) => i.id === "vanilla_archive").status, "ok");
assert.equal(r1.items.find((i) => i.id === "asi_loader").badge, "Installed (version.dll)");
assert.equal(spReads, 1);
assert.ok(maxPathInFlight > 1, `expected parallel LEGACY_PATHS checks, got maxPathInFlight=${{maxPathInFlight}}`);
assert.ok(maxLoaderInFlight > 1, `expected parallel ASI_LOADER_NAMES checks, got maxLoaderInFlight=${{maxLoaderInFlight}}`);

// 2. Second check with the same immutable File snapshot hits WeakMap cache (0 extra arrayBuffer reads).
const r2 = await checkGameRuntime(makeSource(spFile1), manifest);
assert.equal(r2.items.find((i) => i.id === "vanilla_archive").status, "ok");
assert.equal(spReads, 1);

// 3. Different File snapshot with identical (name, size, lastModified) but modified bytes MUST re-hash and warn!
const modifiedBytes = new TextEncoder().encode("MODIFIED-sp-content-with-same-len-1234");
assert.equal(modifiedBytes.byteLength, spBytes.byteLength);
const spFileModified = makeTrackedFile("dngvehicles.sp", modifiedBytes, 1700000000000, () => {{ spReads++; }});
const r3 = await checkGameRuntime(makeSource(spFileModified), manifest);
assert.equal(r3.items.find((i) => i.id === "vanilla_archive").status, "warn");
assert.equal(r3.items.find((i) => i.id === "vanilla_archive").badge, "Modified");
assert.equal(spReads, 2);

// 4. Explicit clearSha256Cache() forces re-hashing even on the original File snapshot.
clearSha256Cache();
const r4 = await checkGameRuntime(makeSource(spFile1), manifest);
assert.equal(r4.items.find((i) => i.id === "vanilla_archive").status, "ok");
assert.equal(spReads, 3);

// 5. Private mode / throwing localStorage never breaks checkGameRuntime or clearSha256Cache.
globalThis.localStorage = {{
  getItem() {{ throw new Error("SecurityError"); }},
  setItem() {{ throw new Error("QuotaExceededError"); }},
  removeItem() {{ throw new Error("SecurityError"); }},
}};
clearSha256Cache();
const r5 = await checkGameRuntime(makeSource(spFile1), manifest);
assert.equal(r5.items.find((i) => i.id === "vanilla_archive").status, "ok");
assert.equal(spReads, 4);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_crc32_slice_by_8_matches_zlib_bit_for_bit_and_zip_valid(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        import zlib

        # Deterministic test payloads covering lengths 0..33 (every mod-8 remainder) + 256 KiB payload.
        cases = []
        for length in [*range(34), 1023, 1024, 1025, 65537]:
            buf = bytes(((i * 131 + 17) ^ (i >> 3)) & 0xFF for i in range(length))
            cases.append((length, buf.hex(), zlib.crc32(buf) & 0xFFFFFFFF))

        big = bytes(((i * 73 + 41) ^ ((i >> 5) * 19)) & 0xFF for i in range(256 * 1024))
        big_crc = zlib.crc32(big) & 0xFFFFFFFF
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        with tempfile.TemporaryDirectory() as tmp:
            cases_path = Path(tmp) / "cases.json"
            big_path = Path(tmp) / "big.bin"
            zip_path = Path(tmp) / "out.zip"
            cases_path.write_text(json.dumps(cases), encoding="utf-8")
            big_path.write_bytes(big)
            script = f"""
import assert from "node:assert/strict";
import fs from "node:fs";
import {{ buildStoredZipBlob, crc32 }} from {json.dumps(fs_bridge_url)};

const cases = JSON.parse(fs.readFileSync({json.dumps(str(cases_path))}, "utf-8"));
for (const [len, hex, expected] of cases) {{
  const buf = new Uint8Array(Buffer.from(hex, "hex"));
  assert.equal(crc32(buf), expected, `crc32 mismatch for len=${{len}}`);
  // Non-zero byteOffset subarray check
  const padded = new Uint8Array(buf.length + 5);
  padded.set(buf, 5);
  assert.equal(crc32(padded.subarray(5)), expected, `subarray crc32 mismatch for len=${{len}}`);
}}

const bigBytes = new Uint8Array(fs.readFileSync({json.dumps(str(big_path))}));
assert.equal(crc32(bigBytes), {big_crc});

const blob = buildStoredZipBlob([
  {{ path: "a/hello.txt", data: "Hello Forza!" }},
  {{ path: "b/big.bin", data: bigBytes }},
]);
fs.writeFileSync({json.dumps(str(zip_path))}, new Uint8Array(await blob.arrayBuffer()));
"""
            res = subprocess.run(
                [node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False
            )
            self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")
            with zipfile.ZipFile(zip_path) as zf:
                self.assertIsNone(zf.testzip())
                self.assertEqual(zf.read("a/hello.txt"), b"Hello Forza!")
                self.assertEqual(zf.read("b/big.bin"), big)

    def test_scan_forza_sources_bounded_parallelism_and_ignored_skip(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ DirectoryGameSource }} from {json.dumps(fs_bridge_url)};

const tracker = {{ inFlight: 0, maxInFlight: 0, opened: [] }};

function makeFileHandle(name, payload) {{
  return {{
    kind: "file",
    name,
    async getFile() {{
      tracker.inFlight++;
      if (tracker.inFlight > tracker.maxInFlight) tracker.maxInFlight = tracker.inFlight;
      tracker.opened.push(name);
      await new Promise((r) => setTimeout(r, 4));
      tracker.inFlight--;
      return new File([payload], name, {{ lastModified: 1700000000000 }});
    }},
  }};
}}

function makeDirHandle(name, children) {{
  const map = new Map(Object.entries(children));
  return {{
    kind: "directory",
    name,
    async getDirectoryHandle(child) {{
      const h = map.get(child);
      if (!h || h.kind !== "directory") throw new DOMException("not found", "NotFoundError");
      return h;
    }},
    async *entries() {{
      for (const [k, v] of map.entries()) yield [k, v];
    }},
  }};
}}

const stfsPayload = new Uint8Array(0x2000);
stfsPayload.set(new TextEncoder().encode("LIVE"), 0);
const junkPayload = new Uint8Array(0x2000);

const sourcesChildren = {{}};
for (let i = 0; i < 16; i++) {{
  sourcesChildren[`DLC_PACK_${{String(i).padStart(2, "0")}}`] = makeFileHandle(`DLC_PACK_${{String(i).padStart(2, "0")}}`, stfsPayload);
}}
sourcesChildren["readme.txt"] = makeFileHandle("readme.txt", junkPayload);
sourcesChildren["dinput8.dll"] = makeFileHandle("dinput8.dll", junkPayload);

const root = makeDirHandle("Driver San Francisco", {{
  dsfcars: makeDirHandle("dsfcars", {{ sources: makeDirHandle("sources", sourcesChildren) }}),
  "Driver.exe": makeFileHandle("Driver.exe", junkPayload),
}});

const src = new DirectoryGameSource(root, "readwrite");
const found = await src.scanForzaSources({{ concurrency: 6 }});
assert.equal(found.length, 16);
assert.ok(found.every((f) => f.kind === "stfs"));
assert.ok(tracker.maxInFlight > 1, `expected parallel Forza probing, got maxInFlight=${{tracker.maxInFlight}}`);
assert.ok(tracker.maxInFlight <= 6, `expected bounded concurrency <= 6, got ${{tracker.maxInFlight}}`);
assert.equal(tracker.opened.includes("readme.txt"), false, "ignored .txt should skip getFile()");
assert.equal(tracker.opened.includes("dinput8.dll"), false, "ignored .dll should skip getFile()");
assert.equal(tracker.opened.includes("Driver.exe"), false, "ignored .exe should skip getFile()");
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_opfs_bundle_roundtrip_backward_compat_and_split_mounts(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        worker_url = (REPO / "web" / "worker.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ decodeOpfsBundle, encodeOpfsBundle }} from {json.dumps(fs_bridge_url)};
import {{
  mountUserFiles,
  opfsBundleRelPath,
  resetWorkerMountState,
  resetWorkerOpfsState,
  syncDamageHostFromOpfs,
  syncFromOpfs,
  syncNewDamageHostFilesToOpfs,
  syncToOpfs,
}} from {json.dumps(worker_url)};

// --- 1. dsff-bundle-v1 encode/decode round-trip + corruption rejection ---
{{
  const sample = [
    {{ rel: "sub/a.bin", mtimeMs: 1700000001234, bytes: new Uint8Array([1, 2, 3, 4]) }},
    {{ rel: "empty.z", mtimeMs: 1700000005678, bytes: new Uint8Array(0) }},
    {{ rel: "unicode-λ.dat", mtimeMs: 1700000009999, bytes: new Uint8Array([255, 0, 128]) }},
  ];
  const packed = encodeOpfsBundle(sample);
  const unpacked = decodeOpfsBundle(packed);
  assert.equal(unpacked.length, 3);
  for (let i = 0; i < sample.length; i++) {{
    assert.equal(unpacked[i].rel, sample[i].rel);
    assert.equal(unpacked[i].mtimeMs, sample[i].mtimeMs);
    assert.deepEqual(Array.from(unpacked[i].bytes), Array.from(sample[i].bytes));
  }}
  assert.equal(decodeOpfsBundle(packed.subarray(0, packed.length - 1)), null);
  const badMagic = packed.slice();
  badMagic[0] ^= 0xff;
  assert.equal(decodeOpfsBundle(badMagic), null);
}}

// --- 2. Mock MEMFS & Mock OPFS for packed sync + damage-host LRU + legacy unpacked backward compat ---
function makeMemfs() {{
  const dirs = new Set(["/"]);
  const files = new Map(); // path -> {{ bytes: Uint8Array, mtimeMs: number }}
  const mounts = [];
  const mountLog = [];
  const unmountLog = [];
  const norm = (p) => "/" + String(p).split("/").filter(Boolean).join("/");
  return {{
    _files: files,
    _mountLog: mountLog,
    _unmountLog: unmountLog,
    filesystems: {{ WORKERFS: "WORKERFS" }},
    mkdirTree(p) {{
      const parts = norm(p).split("/").filter(Boolean);
      let cur = "";
      for (const part of parts) {{
        cur += "/" + part;
        dirs.add(cur);
      }}
    }},
    writeFile(p, bytes) {{
      const np = norm(p);
      const parent = np.slice(0, np.lastIndexOf("/")) || "/";
      this.mkdirTree(parent);
      const copy = new Uint8Array(bytes.byteLength);
      copy.set(bytes);
      files.set(np, {{ bytes: copy, mtimeMs: Date.now() }});
    }},
    readFile(p) {{
      const rec = files.get(norm(p));
      if (!rec) throw new Error("ENOENT " + p);
      return rec.bytes;
    }},
    utime(p, _atime, mtime) {{
      const rec = files.get(norm(p));
      if (rec) rec.mtimeMs = mtime;
    }},
    unlink(p) {{
      files.delete(norm(p));
    }},
    rmdir(p) {{
      dirs.delete(norm(p));
    }},
    readdir(p) {{
      const np = norm(p);
      if (!dirs.has(np)) throw new Error("ENOENT dir " + p);
      const prefix = np === "/" ? "/" : np + "/";
      const names = new Set();
      for (const k of [...dirs, ...files.keys()]) {{
        if (!k.startsWith(prefix)) continue;
        const rest = k.slice(prefix.length);
        if (!rest) continue;
        names.add(rest.split("/")[0]);
      }}
      return [".", "..", ...names];
    }},
    stat(p) {{
      const np = norm(p);
      if (files.has(np)) {{
        const rec = files.get(np);
        return {{ mode: 0o100644, size: rec.bytes.byteLength, mtime: new Date(rec.mtimeMs) }};
      }}
      if (dirs.has(np)) {{
        return {{ mode: 0o040755, size: 0, mtime: new Date(0) }};
      }}
      throw new Error("ENOENT " + p);
    }},
    lstat(p) {{ return this.stat(p); }},
    isFile(mode) {{ return (mode & 0o170000) === 0o100000; }},
    isDir(mode) {{ return (mode & 0o170000) === 0o040000; }},
    mount(_type, opts, mp) {{
      mounts.push(mp);
      mountLog.push({{ mp, names: opts.files.map((f) => f.name) }});
    }},
    unmount(mp) {{
      unmountLog.push(mp);
    }},
  }};
}}

function makeOpfsDir(name, stats) {{
  const children = new Map();
  return {{
    kind: "directory",
    name,
    _children: children,
    async getDirectoryHandle(child, opts = {{}}) {{
      let h = children.get(child);
      if (!h && opts.create) {{
        h = makeOpfsDir(child, stats);
        children.set(child, h);
      }}
      if (!h || h.kind !== "directory") throw new DOMException("not found", "NotFoundError");
      return h;
    }},
    async getFileHandle(child, opts = {{}}) {{
      let h = children.get(child);
      if (!h && opts.create) {{
        let data = new Uint8Array(0);
        h = {{
          kind: "file",
          name: child,
          async getFile() {{
            stats.reads++;
            stats.readInFlight++;
            if (stats.readInFlight > stats.maxReadInFlight) stats.maxReadInFlight = stats.readInFlight;
            await new Promise((r) => setTimeout(r, 2));
            stats.readInFlight--;
            return new File([data], child, {{ lastModified: 1700000000000 }});
          }},
          async createSyncAccessHandle() {{
            stats.writes++;
            return {{
              truncate(n) {{ data = data.slice(0, n); }},
              write(bytes) {{ data = new Uint8Array(bytes); }},
              flush() {{ stats.flushes++; }},
              close() {{}},
            }};
          }},
        }};
        children.set(child, h);
      }}
      if (!h || h.kind !== "file") throw new DOMException("not found", "NotFoundError");
      return h;
    }},
    async removeEntry(child) {{
      children.delete(child);
    }},
    async *entries() {{
      for (const [k, v] of children.entries()) yield [k, v];
    }},
  }};
}}

// Packed sync: 10 glass-donors -> 1 bundle; 40 damage-host files -> pruned to 32 individual lazy per-host OPFS files, 0 flush() calls!
{{
  const stats = {{ writes: 0, flushes: 0, reads: 0, readInFlight: 0, maxReadInFlight: 0 }};
  const opfsRoot = makeOpfsDir("root", stats);
  const fs1 = makeMemfs();
  for (let i = 0; i < 10; i++) {{
    const p = `/repo/out/cache/glass-donors/d_${{i}}.bin`;
    fs1.writeFile(p, new Uint8Array([i, i + 1, i + 2]));
    fs1.utime(p, 1700000000000 + i * 1000, 1700000000000 + i * 1000);
  }}
  for (let i = 0; i < 40; i++) {{
    const p = `/repo/out/cache/damage-host/v1/host_${{String(i).padStart(2, "0")}}.z`;
    fs1.writeFile(p, new Uint8Array([i, 99]));
    fs1.utime(p, 1700000000000 + i * 1000, 1700000000000 + i * 1000);
  }}
  fs1.writeFile("/repo/out/cache/car-texts.json", new TextEncoder().encode('{{"ok":true}}'));

  resetWorkerOpfsState();
  const written = await syncToOpfs(fs1, opfsRoot);
  assert.equal(written, 2); // car-texts.json + glass-donors bundle (damage-host is synced lazily, not via syncToOpfs)
  assert.equal(stats.flushes, 0, "sync.flush() must not be called before sync.close()");
  assert.ok(opfsRoot._children.get(".bundles")._children.has("cache__glass-donors.bin"));
  assert.equal(opfsRoot._children.get(".bundles")._children.has("cache__damage-host.bin"), false);

  // Lazy damage-host sync persists and prunes to 32 newest individual OPFS files (08..39).
  const dhWritten = await syncNewDamageHostFilesToOpfs(fs1, new Map(), opfsRoot);
  assert.equal(dhWritten, 32);
  assert.ok(opfsRoot._children.get("cache")._children.get("damage-host")._children.get("v1")._children.has("host_39.z"));

  // Restore into a fresh MEMFS: general syncFromOpfs skips damage-host, then syncDamageHostFromOpfs restores lazily.
  const fs2 = makeMemfs();
  resetWorkerOpfsState();
  await syncFromOpfs(fs2, opfsRoot);
  for (let i = 0; i < 10; i++) {{
    const p = `/repo/out/cache/glass-donors/d_${{i}}.bin`;
    assert.deepEqual(Array.from(fs2.readFile(p)), [i, i + 1, i + 2]);
    assert.equal(fs2.stat(p).mtime.getTime(), 1700000000000 + i * 1000);
  }}
  assert.equal(fs2._files.has("/repo/out/cache/damage-host/v1/host_39.z"), false, "syncFromOpfs must not eagerly restore damage-host");
  await syncDamageHostFromOpfs(fs2, opfsRoot);
  assert.equal(fs2._files.has("/repo/out/cache/damage-host/v1/host_00.z"), false, "oldest damage-host should be pruned");
  assert.equal(fs2._files.has("/repo/out/cache/damage-host/v1/host_07.z"), false);
  assert.equal(fs2._files.has("/repo/out/cache/damage-host/v1/host_08.z"), true);
  assert.equal(fs2._files.has("/repo/out/cache/damage-host/v1/host_39.z"), true);
  assert.equal(new TextDecoder().decode(fs2.readFile("/repo/out/cache/car-texts.json")), '{{"ok":true}}');
}}

// Backward compatibility: legacy unpacked OPFS files (no .bundles dir) restore concurrently!
{{
  const stats = {{ writes: 0, flushes: 0, reads: 0, readInFlight: 0, maxReadInFlight: 0 }};
  const opfsRoot = makeOpfsDir("legacy-root", stats);
  const cacheDir = await opfsRoot.getDirectoryHandle("cache", {{ create: true }});
  const gdDir = await cacheDir.getDirectoryHandle("glass-donors", {{ create: true }});
  for (let i = 0; i < 12; i++) {{
    const fh = await gdDir.getFileHandle(`old_${{i}}.bin`, {{ create: true }});
    const sync = await fh.createSyncAccessHandle();
    sync.write(new Uint8Array([42, i]));
    sync.close();
  }}
  const fsLegacy = makeMemfs();
  resetWorkerOpfsState();
  await syncFromOpfs(fsLegacy, opfsRoot);
  assert.ok(stats.maxReadInFlight > 1, `expected parallel legacy restore, got maxReadInFlight=${{stats.maxReadInFlight}}`);
  for (let i = 0; i < 12; i++) {{
    assert.deepEqual(Array.from(fsLegacy.readFile(`/repo/out/cache/glass-donors/old_${{i}}.bin`)), [42, i]);
  }}
}}

// --- 3. Split /game vs /forza mount signatures ---
{{
  const fsM = makeMemfs();
  resetWorkerMountState();
  const game1 = [{{ path: "Install/dngvehicles.sp", file: new File(["sp1"], "dngvehicles.sp", {{ lastModified: 10 }}) }}];
  const game2 = [{{ path: "Install/dngvehicles.sp", file: new File(["sp2"], "dngvehicles.sp", {{ lastModified: 20 }}) }}];
  const forza1 = [{{ file: new File(["iso1"], "FH1.iso", {{ lastModified: 100 }}) }}];
  const forza2 = [{{ file: new File(["iso2"], "FM4.iso", {{ lastModified: 200 }}) }}];

  const p1 = await mountUserFiles(fsM, game1, forza1);
  assert.deepEqual(p1, ["/repo/assets/main/FH1.iso"]);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/repo/assets/main").length, 1);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/game/Install").length, 1);

  // applyManager style call (changed /game + preserveForza: true) MUST NOT unmount/remount /repo/assets/main!
  const p2 = await mountUserFiles(fsM, game2, null, {{ preserveForza: true }});
  assert.deepEqual(p2, ["/repo/assets/main/FH1.iso"]);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/game/Install").length, 2);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/repo/assets/main").length, 1);
  assert.equal(fsM._unmountLog.includes("/repo/assets/main"), false);

  // Subsequent mount with changed /game and SAME forza1 STILL skips remounting /repo/assets/main!
  await mountUserFiles(fsM, game1, forza1);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/game/Install").length, 3);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/repo/assets/main").length, 1);

  // Changing forzaFiles remounts ONLY /repo/assets/main, leaving /game untouched!
  const p4 = await mountUserFiles(fsM, game1, forza2);
  assert.deepEqual(p4, ["/repo/assets/main/FM4.iso"]);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/game/Install").length, 3);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/repo/assets/main").length, 2);

  // Split /game base vs /game/dsfcars/cars: changing dsfcars/cars MUST NOT remount /game/Install!
  const gameWithCar1 = [
    ...game1,
    {{ path: "dsfcars/cars/manager.json", file: new File(['{{"cars":{{}}}}'], "manager.json", {{ lastModified: 1 }}) }},
    {{ path: "dsfcars/cars/forza.fh1.CarA/car.json", file: new File(['{{"key":"a"}}'], "car.json", {{ lastModified: 2 }}) }},
  ];
  const gameWithCar2 = [
    ...game1,
    {{ path: "dsfcars/cars/manager.json", file: new File(['{{"cars":{{"b":1}}}}'], "manager.json", {{ lastModified: 3 }}) }},
    {{ path: "dsfcars/cars/forza.fh1.CarB/car.json", file: new File(['{{"key":"b"}}'], "car.json", {{ lastModified: 4 }}) }},
  ];
  await mountUserFiles(fsM, gameWithCar1, null, {{ preserveForza: true }});
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/game/Install").length, 3);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/game/dsfcars/cars/forza.fh1.CarA").length, 1);
  await mountUserFiles(fsM, gameWithCar2, null, {{ preserveForza: true }});
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/game/Install").length, 3);
  assert.equal(fsM._mountLog.filter((m) => m.mp === "/game/dsfcars/cars/forza.fh1.CarB").length, 1);
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_concurrent_manager_sync_thumb_throttle_and_worker_sizing(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        thumb_queue_url = (REPO / "web" / "thumb-queue.js").resolve().as_uri()
        dds_decode_url = (REPO / "web" / "dds-decode.js").resolve().as_uri()
        from dsfforza.formats import dds as dds_fmt

        dxt5_hex = dds_fmt.dds_file(bytes([10, 20, 30, 255] * 16), 4, 4, mips=1, fourcc=b"DXT5").hex()
        script = f"""
import assert from "node:assert/strict";
import {{ recommendedWorkerCount, syncManagerFilesToGameSource }} from {json.dumps(fs_bridge_url)};
import {{ ViewportThumbQueue }} from {json.dumps(thumb_queue_url)};

// --- 1. syncManagerFilesToGameSource: parallel deletes BEFORE parallel writes + error propagation ---
{{
  let delActive = 0, maxDelActive = 0, writesStartedDuringDeletes = 0;
  let wrActive = 0, maxWrActive = 0;
  const deleted = [];
  const written = [];
  const fakeSource = {{
    async removePath(rel) {{
      delActive++;
      if (delActive > maxDelActive) maxDelActive = delActive;
      await new Promise((r) => setTimeout(r, 4));
      deleted.push(rel);
      delActive--;
    }},
    async writeFile(rel, bytes) {{
      if (delActive > 0) writesStartedDuringDeletes++;
      wrActive++;
      if (wrActive > maxWrActive) maxWrActive = wrActive;
      await new Promise((r) => setTimeout(r, 4));
      written.push([rel, bytes.byteLength]);
      wrActive--;
    }},
  }};

  const files = Array.from({{ length: 10 }}, (_, i) => ({{
    path: i < 5 ? `dsfcars/generated/f${{i}}.bin` : `dsfcars/cars/f${{i}}.txt`,
    bytes: new Uint8Array([i]),
  }}));
  await syncManagerFilesToGameSource(fakeSource, {{
    deletes: ["dsfcars/cars/old_a", "dsfcars/cars/old_b", "dsfcars/cars/old_c"],
    files,
    concurrency: 4,
  }});
  assert.equal(writesStartedDuringDeletes, 0, "all deletes must complete before writes start");
  assert.ok(maxDelActive > 1, `expected parallel deletes, got ${{maxDelActive}}`);
  assert.ok(maxWrActive > 1 && maxWrActive <= 4, `expected bounded parallel writes (1..4), got ${{maxWrActive}}`);
  assert.ok(deleted.includes("dsfcars/generated"), "dsfcars/generated must be cleaned before writing generated files");
  assert.equal(written.length, 10);

  // Error during write propagates cleanly
  const failingSource = {{
    async removePath() {{}},
    async writeFile(rel) {{
      if (rel === "bad.txt") throw new Error("disk full");
    }},
  }};
  await assert.rejects(
    () => syncManagerFilesToGameSource(failingSource, {{ files: [{{ path: "ok.txt", bytes: new Uint8Array(1) }}, {{ path: "bad.txt", bytes: new Uint8Array(1) }}] }}),
    /disk full/,
  );
}}

// --- 2. ViewportThumbQueue pause/resume ---
{{
  const started = [];
  const q = new ViewportThumbQueue({{
    concurrency: 2,
    load: (key) => {{ started.push(key); }},
  }});
  q.pause();
  assert.equal(q.paused, true);
  q.markVisible("car-a");
  q.markVisible("car-b");
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(started, [], "paused queue must not start thumbnail loads");
  q.resume();
  assert.equal(q.paused, false);
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(started, ["car-a", "car-b"]);
}}

// --- 3. ThumbWorkerPool pause/resume ---
{{
  let decoded = 0;
  globalThis.ImageData = class ImageData {{
    constructor(data, width, height) {{ this.data = data; this.width = width; this.height = height; }}
  }};
  globalThis.OffscreenCanvas = class OffscreenCanvas {{
    constructor(w, h) {{ this.width = w; this.height = h; }}
    getContext() {{ return {{ putImageData() {{}} }}; }}
    async convertToBlob() {{
      decoded++;
      return new Blob([new Uint8Array([82, 73, 70, 70])], {{ type: "image/webp" }});
    }}
  }};
  delete globalThis.Worker;
  const ddsMod = await import({json.dumps(dds_decode_url)} + "?pause=1");
  const ddsBuf = Buffer.from({json.dumps(dxt5_hex)}, "hex");
  const mk = () => ddsBuf.buffer.slice(ddsBuf.byteOffset, ddsBuf.byteOffset + ddsBuf.byteLength);

  ddsMod.pauseThumbWorkers();
  assert.equal(ddsMod.isThumbPoolPaused(), true);
  const p1 = ddsMod.ddsBufferToBlob(mk());
  const p2 = ddsMod.ddsBufferToBlob(mk());
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(decoded, 0, "paused ThumbWorkerPool must defer decodes");
  ddsMod.resumeThumbWorkers();
  assert.equal(ddsMod.isThumbPoolPaused(), false);
  const [b1, b2] = await Promise.all([p1, p2]);
  assert.equal(decoded, 2);
  assert.equal(b1.type, "image/webp");
  assert.equal(b2.type, "image/webp");
}}

// --- 4. Smart default worker pool sizing ---
{{
  assert.equal(recommendedWorkerCount({{ hardwareConcurrency: 16, deviceMemory: 16 }}), 6);
  assert.equal(recommendedWorkerCount({{ hardwareConcurrency: 8, deviceMemory: 8 }}), 6);
  assert.equal(recommendedWorkerCount({{ hardwareConcurrency: 8, deviceMemory: undefined }}), 6);
  assert.equal(recommendedWorkerCount({{ hardwareConcurrency: 6, deviceMemory: 8 }}), 4);
  assert.equal(recommendedWorkerCount({{ hardwareConcurrency: 4, deviceMemory: 8 }}), 3);
  assert.equal(recommendedWorkerCount({{ hardwareConcurrency: 8, deviceMemory: 4 }}), 2);
  assert.equal(recommendedWorkerCount({{ hardwareConcurrency: 4, deviceMemory: 2 }}), 1);
  assert.equal(recommendedWorkerCount({{ hardwareConcurrency: 2, deviceMemory: 8 }}), 1);
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_worker_and_run_car_drop_threadpoolctl_package(self) -> None:
        worker_text = (REPO / "web" / "worker.js").read_text(encoding="utf-8")
        run_car_text = RUN_CAR_PATH.read_text(encoding="utf-8")
        app_text = (REPO / "web" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn('"threadpoolctl"', worker_text.split("loadPackage(")[1].split(")")[0])
        self.assertNotIn('"threadpoolctl"', run_car_text.split("loadPackage(")[1].split(")")[0])
        for needle in (
            '"cache/damage-host"',
            '"cache/car-texts.json"',
            "backdropPrepare",
            "backdropChunk",
            "backdropFinalize",
            "prewarmPlan",
            "prewarmTask",
            "preserveForza",
        ):
            self.assertIn(needle, worker_text)
        for needle in (
            "prebootDiscoveryWorker",
            "runParallelPrewarm",
            "syncManagerFilesToGameSource",
            "pauseThumbWorkers",
            "resumeThumbWorkers",
            "recommendedWorkerCount",
            "clearSha256Cache",
            "Promise.allSettled",
            "state.opfsAvailable",
        ):
            self.assertIn(needle, app_text)

    def test_backdrop_chunk_js_pyodide_boundary_no_jsnull_and_opfs_short_write(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        worker_text = (REPO / "web" / "worker.js").read_text(encoding="utf-8")
        # Ensure worker.js never passes raw JS null into Pyodide globals for optional backdrop refs
        # and checks explicit meta["has_ref_rgb"] / meta["has_ref_known"] flags.
        self.assertIn("has_ref_rgb: hasRefRgb", worker_text)
        self.assertIn("has_ref_known: hasRefKnown", worker_text)
        self.assertIn('if meta["has_ref_rgb"] else None', worker_text)
        self.assertIn('if meta["has_ref_known"] else None', worker_text)
        self.assertIn("hasRefRgb ? ref_rgb_bytes : undefined", worker_text)
        self.assertIn("hasRefKnown ? ref_known_bytes : undefined", worker_text)

        # 1. Execute handleBackdropChunk across 2 consecutive chunks through a strict JS/Pyodide
        # boundary where JS null becomes a Python JsNull sentinel (NOT None, no .to_bytes()) and
        # capture the exact Python snippet + globals passed to runPython, then execute that snippet
        # in Python 3 against a stubbed worker_py.backdrop_chunk.
        worker_url = (REPO / "web" / "worker.js").resolve().as_uri()
        chunk_script = f"""
import assert from "node:assert/strict";
globalThis.self = {{ postMessage() {{}} }};
import {{ handleBackdropChunk }} from {json.dumps(worker_url)};

const calls = [];
const globalsMap = new Map();
const fakePy = {{
  globals: {{
    set(k, v) {{ globalsMap.set(k, v); }},
    delete(k) {{ globalsMap.delete(k); }},
  }},
  runPython(code) {{
    // Record exact JS types bound into py.globals (null vs undefined vs Uint8Array).
    const snapshot = {{}};
    for (const [k, v] of globalsMap.entries()) {{
      if (v === null) snapshot[k] = {{ kind: "jsnull" }};
      else if (v === undefined) snapshot[k] = {{ kind: "none" }};
      else if (v instanceof Uint8Array) snapshot[k] = {{ kind: "bytes", data: Array.from(v) }};
      else snapshot[k] = {{ kind: "str", data: String(v) }};
    }}
    calls.push({{ code, snapshot }});
    const meta = JSON.parse(globalsMap.get("_dsff_bd_meta"));
    const packed = new Uint8Array([meta.indices[0] & 0xff]);
    return {{
      get(i) {{
        if (i === 0) return JSON.stringify({{ indices: meta.indices, recalls: [1.0] }});
        return {{ toJs() {{ return packed; }}, destroy() {{}} }};
      }},
      destroy() {{}},
    }};
  }},
}};

// Chunk 1: includes ref_rgb_bytes and ref_known_bytes.
await handleBackdropChunk(1, {{
  indices: [0],
  sids_list: [[10]],
  dds_blob: new Uint8Array([1, 2, 3]),
  dds_lengths: [3],
  glyph_bits: new Uint8Array([0xff]),
  width: 8,
  height: 1,
  ref_id: 1,
  ref_rgb_bytes: new Uint8Array([10, 20, 30]),
  ref_known_bytes: new Uint8Array([1]),
}}, fakePy);

// Chunk 2: omits ref_rgb_bytes / ref_known_bytes (undefined) -> must never bind jsnull.
await handleBackdropChunk(2, {{
  indices: [1],
  sids_list: [[20]],
  dds_blob: new Uint8Array([4, 5, 6]),
  dds_lengths: [3],
  glyph_bits: new Uint8Array([0x0f]),
  width: 8,
  height: 1,
  ref_id: 1,
  ref_rgb_bytes: undefined,
  ref_known_bytes: undefined,
}}, fakePy);

// Chunk 3: even if a caller passes explicit JS null, worker.js converts it to undefined (None).
await handleBackdropChunk(3, {{
  indices: [2],
  sids_list: [[30]],
  dds_blob: new Uint8Array([7, 8, 9]),
  dds_lengths: [3],
  glyph_bits: new Uint8Array([0x01]),
  width: 8,
  height: 1,
  ref_id: 1,
  ref_rgb_bytes: null,
  ref_known_bytes: null,
}}, fakePy);

for (const c of calls) {{
  assert.notEqual(c.snapshot._dsff_bd_ref_rgb.kind, "jsnull");
  assert.notEqual(c.snapshot._dsff_bd_ref_known.kind, "jsnull");
}}
console.log(JSON.stringify(calls));
"""
        chunk_res = subprocess.run(
            [node, "--input-type=module", "-e", chunk_script], capture_output=True, text=True, check=False
        )
        self.assertEqual(chunk_res.returncode, 0, f"{chunk_res.stdout}\n{chunk_res.stderr}")
        recorded_calls = json.loads(chunk_res.stdout)
        self.assertEqual(len(recorded_calls), 3)

        import sys
        from unittest import mock

        # Execute the exact captured Python code from worker.js in Python 3 with a real JsNull
        # sentinel for any "jsnull" binding and real JsProxy(.to_bytes()) for Uint8Array bindings.
        class _JsNull:
            """Mimics pyodide.ffi.jsnull: not None, no .to_bytes() method."""

        class _JsBytesProxy:
            def __init__(self, data: list[int]) -> None:
                self._b = bytes(data)

            def to_bytes(self) -> bytes:
                return self._b

        seen_refs: list[tuple[bytes | None, bytes | None, int | None]] = []

        class _FakeWorkerPy:
            @staticmethod
            def backdrop_chunk(
                _game, _cache, indices, _sids, _dds, _lens, _glyphs, _w, _h, *, ref_rgb_bytes, ref_known_bytes, ref_id
            ):
                seen_refs.append((ref_rgb_bytes, ref_known_bytes, ref_id))
                return {"indices": indices, "recalls": [1.0], "packed_masks": b"\x01"}

        for call in recorded_calls:
            ns = {}
            for k, desc in call["snapshot"].items():
                if desc["kind"] == "jsnull":
                    ns[k] = _JsNull()
                elif desc["kind"] == "none":
                    ns[k] = None
                elif desc["kind"] == "bytes":
                    ns[k] = _JsBytesProxy(desc["data"])
                else:
                    ns[k] = desc["data"]
            with mock.patch.dict(sys.modules, {"worker_py": _FakeWorkerPy}):
                exec(compile(call["code"], "<worker.js:handleBackdropChunk>", "exec"), ns)
        self.assertEqual(seen_refs, [(b"\x0a\x14\x1e", b"\x01", 1), (None, None, 1), (None, None, 1)])

        # 2. Verify OPFS short write throws without deleting loose damage-host files or corrupting metadata.
        script = f"""
import assert from "node:assert/strict";
import {{ syncToOpfs, syncFromOpfs, syncSubsetToOpfsNoMtimes, mergeOpfsMeta, resetWorkerOpfsState }} from {json.dumps(worker_url)};

function makeMemfs() {{
  const files = new Map();
  return {{
    _files: files,
    mkdirTree() {{}},
    writeFile(p, b) {{ files.set(p, {{ bytes: new Uint8Array(b), mtime: new Date(1700000000000) }}); }},
    readFile(p) {{ return files.get(p).bytes; }},
    stat(p) {{
      if (files.has(p)) return {{ mode: 0o100644, size: files.get(p).bytes.byteLength, mtime: files.get(p).mtime }};
      const pref = p.endsWith("/") ? p : p + "/";
      for (const k of files.keys()) if (k.startsWith(pref)) return {{ mode: 0o040755, size: 0, mtime: new Date() }};
      throw new Error("ENOENT: " + p);
    }},
    isDir(m) {{ return (m & 0o170000) === 0o040000; }},
    isFile(m) {{ return (m & 0o170000) === 0o100000; }},
    readdir(p) {{
      const pref = p.endsWith("/") ? p : p + "/";
      const out = new Set();
      for (const k of files.keys()) {{
        if (!k.startsWith(pref)) continue;
        out.add(k.slice(pref.length).split("/")[0]);
      }}
      return [...out];
    }},
    utime(p, _a, m) {{ if (files.has(p)) files.get(p).mtime = new Date(m); }},
    unlink(p) {{ files.delete(p); }},
  }};
}}

let failBundleShortWrite = true;
function makeOpfsDir(name) {{
  const dirs = new Map();
  const files = new Map();
  const self = {{
    kind: "directory",
    name,
    _dirs: dirs,
    _files: files,
    async getDirectoryHandle(child, opts = {{}}) {{
      if (dirs.has(child)) return dirs.get(child);
      if (opts.create) {{
        const d = makeOpfsDir(child);
        dirs.set(child, d);
        return d;
      }}
      throw new Error("NotFoundError");
    }},
    async getFileHandle(child, opts = {{}}) {{
      if (!files.has(child)) {{
        if (!opts.create) throw new Error("NotFoundError");
        files.set(child, {{ bytes: new Uint8Array(0), lastModified: Date.now() }});
      }}
      return {{
        kind: "file",
        name: child,
        async getFile() {{
          const rec = files.get(child);
          return {{
            size: rec.bytes.byteLength,
            lastModified: rec.lastModified,
            async arrayBuffer() {{ return rec.bytes.slice().buffer; }},
            async text() {{ return new TextDecoder().decode(rec.bytes); }},
          }};
        }},
        async createSyncAccessHandle() {{
          return {{
            truncate(sz) {{ files.get(child).bytes = files.get(child).bytes.slice(0, sz); }},
            write(buf) {{
              if (failBundleShortWrite && child.endsWith(".bin")) {{
                const half = Math.floor(buf.byteLength / 2);
                files.get(child).bytes = new Uint8Array(buf.slice(0, half));
                return half;
              }}
              files.get(child).bytes = new Uint8Array(buf);
              files.get(child).lastModified = Date.now();
              return buf.byteLength;
            }},
            getSize() {{ return files.get(child).bytes.byteLength; }},
            close() {{}},
          }};
        }},
      }};
    }},
    async removeEntry(child) {{ dirs.delete(child); files.delete(child); }},
    async *entries() {{
      for (const [k, d] of dirs.entries()) yield [k, d];
      for (const [k] of files.entries()) yield [k, await self.getFileHandle(k)];
    }},
  }};
  return self;
}}

const root = makeOpfsDir("root");
// Pre-seed loose glass-donors file on OPFS and verify bundle short-write + corrupt-bundle recovery.
const cdir = await root.getDirectoryHandle("cache", {{ create: true }});
const gddir = await cdir.getDirectoryHandle("glass-donors", {{ create: true }});
const lfh = await gddir.getFileHandle("donor_1.pkl", {{ create: true }});
const lsync = await lfh.createSyncAccessHandle();
lsync.write(new Uint8Array([9, 8, 7]));
lsync.close();

const fs1 = makeMemfs();
fs1.writeFile("/repo/out/cache/glass-donors/donor_1.pkl", new Uint8Array([9, 8, 7]));
resetWorkerOpfsState();

// Short write on bundle must reject AND keep loose dir intact!
await assert.rejects(() => syncToOpfs(fs1, root), /OPFS short write/);
assert.equal(cdir._dirs.has("glass-donors"), true, "loose dir must remain after failed bundle write");

// Once write succeeds, bundle + mtimes commit.
failBundleShortWrite = false;
await syncToOpfs(fs1, root);

// Corrupting the bundle on OPFS invalidates fingerprint and removes the broken bundle cleanly on restore.
const bdir = await root.getDirectoryHandle(".bundles");
bdir._files.get("cache__glass-donors.bin").bytes = new Uint8Array([0, 1, 2, 3]);
const fs2 = makeMemfs();
resetWorkerOpfsState();
await syncFromOpfs(fs2, root);
assert.equal(bdir._files.has("cache__glass-donors.bin"), false, "corrupt bundle should be removed on decode failure");

// Subsequent syncToOpfs from intact MEMFS must rewrite the removed bundle even though .mtimes.json still
// holds the previous fingerprint!
const rewritten = await syncToOpfs(fs1, root);
assert.ok(rewritten > 0, "expected syncToOpfs to rewrite removed bundle");
assert.equal(bdir._files.has("cache__glass-donors.bin"), true, "removed bundle must be recreated");

// syncSubsetToOpfsNoMtimes must propagate OPFS write failures (never swallow them as missing MEMFS files).
fs1.writeFile("/repo/out/cache/host-survey.json", new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]));
const failingRoot = makeOpfsDir("short-json-root");
const origGetFileHandle = failingRoot.getFileHandle.bind(failingRoot);
const cSub = await failingRoot.getDirectoryHandle("cache", {{ create: true }});
cSub.getFileHandle = async (child, opts) => {{
  const fh = await origGetFileHandle(child, opts);
  return {{
    ...fh,
    async createSyncAccessHandle() {{
      const s = await fh.createSyncAccessHandle();
      return {{ ...s, write() {{ return 2; }} }};
    }},
  }};
}};
await assert.rejects(
  () => syncSubsetToOpfsNoMtimes(fs1, ["cache/host-survey.json"], [], failingRoot),
  /OPFS short write/,
);

// mergeOpfsMeta with non-empty updates must reject when OPFS is unavailable (not silently return 0).
await assert.rejects(
  () => mergeOpfsMeta(fs1, {{ "cache/host-survey.json": {{ mtimeMs: 1, size: 8 }} }}, null),
  /OPFS cache root disappeared/,
);

// mergeOpfsMeta must also reject if the cache dir was cleared/deleted between task persistence and merge
// (i.e. target task output is missing or truncated in the existing root) without writing .mtimes.json.
const clearedRoot = makeOpfsDir("cleared-root");
await assert.rejects(
  () => mergeOpfsMeta(fs1, {{ "cache/host-survey.json": {{ mtimeMs: 1, size: 8 }} }}, clearedRoot),
  /missing or truncated/,
);
assert.equal(clearedRoot._files.has(".mtimes.json"), false, "must not commit dangling metadata for missing files");
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_dsfforza_zip_uses_zip_stored_and_runtime_check_detects_middle_byte_edit(self) -> None:
        """PR #934 #3: runtime-check never skips full SHA-256 via localStorage head+tail spot-checks;
        modifying a single middle byte (offset 102400) with identical metadata and head/tail 64 KiB
        is caught cleanly, while identical File object identity hits the in-memory WeakMap."""
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "dist"
            missing = Path(tmp) / "missing"
            self.bundle.build_bundle(
                out_dir,
                version="v0.5.0",
                asi=missing / "dsfcars.asi",
                accel_so=missing / "dsff_accel.so",
                xma_dir=missing / "xma",
                web_dir=REPO / "web",
                require_all=False,
            )
            with zipfile.ZipFile(out_dir / "assets" / "dsfforza.zip") as zf:
                for info in zf.infolist():
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED, f"{info.filename} should be ZIP_STORED")

        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        rt_url = (REPO / "web" / "runtime-check.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
const store = new Map();
globalThis.localStorage = {{
  getItem(k) {{ return store.has(k) ? store.get(k) : null; }},
  setItem(k, v) {{ store.set(k, String(v)); }},
  removeItem(k) {{ store.delete(k); }},
}};
import {{ checkGameRuntime, clearSha256Cache }} from {json.dumps(rt_url)};

let fullReads = 0;
function makeBigFile(bytes, lastModified = 1700000000000) {{
  return {{
    name: "dngvehicles.sp",
    size: bytes.byteLength,
    lastModified,
    async arrayBuffer() {{
      fullReads++;
      return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
    }},
    slice(start, end) {{
      const sub = bytes.subarray(start, end);
      return {{
        async arrayBuffer() {{ return sub.buffer.slice(sub.byteOffset, sub.byteOffset + sub.byteLength); }},
      }};
    }},
  }};
}}

const big = new Uint8Array(200 * 1024);
for (let i = 0; i < big.length; i++) big[i] = (i * 31 + 7) & 0xff;
const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", big)))
  .map((b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
const manifest = {{ vanilla: {{ dngvehicles_sha256: digest }}, runtime: {{ asi_loader: {{ names: [] }} }} }};
const mkSrc = (f) => ({{
  async exists() {{ return true; }},
  async pathExists() {{ return false; }},
  async getFile(p) {{ return p.toLowerCase() === "install/dngvehicles.sp" ? f : null; }},
}});

// 1. Same File object identity hits in-memory WeakMap cache (1 full read across 2 checks).
const origFile = makeBigFile(big, 1700000000000);
const r1 = await checkGameRuntime(mkSrc(origFile), manifest);
assert.equal(r1.items.find((i) => i.id === "vanilla_archive").status, "ok");
assert.equal(fullReads, 1);
const r1Again = await checkGameRuntime(mkSrc(origFile), manifest);
assert.equal(r1Again.items.find((i) => i.id === "vanilla_archive").status, "ok");
assert.equal(fullReads, 1);

// 2. Modified middle byte (offset 102400) with identical name/size/lastModified AND identical
// first 64 KiB and last 64 KiB MUST compute the true different SHA-256 and warn (never falsely ok)!
const midMod = big.slice();
midMod[102400] ^= 0xff;
const modDigest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", midMod)))
  .map((b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
assert.notEqual(modDigest, digest);
const r2 = await checkGameRuntime(mkSrc(makeBigFile(midMod, 1700000000000)), manifest);
const item2 = r2.items.find((i) => i.id === "vanilla_archive");
assert.equal(item2.status, "warn");
assert.ok(item2.detail.includes(modDigest.slice(0, 12)), item2.detail);
assert.equal(fullReads, 2);
assert.equal(store.size, 0, "must not persist skip-full-hash entries in localStorage");

clearSha256Cache();
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_package_download_blob_survives_arraybuffer_transfer(self) -> None:
        """PR #934 #2: retaining the download Blob before transferring package bytes to the worker
        prevents ArrayBuffer neutering from breaking individual .dsfcar downloads."""
        app_text = (REPO / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("res.dsfcar_blob = createPackageDownloadBlob(res.dsfcar_bytes)", app_text)
        self.assertIn("res.car_sound_ids_b64 ?? null", app_text)

        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ MessageChannel }} from "node:worker_threads";
import {{ createPackageDownloadBlob, collectTransferBuffers }} from {json.dumps(fs_bridge_url)};

const original = new Uint8Array(4096);
for (let i = 0; i < original.length; i++) original[i] = (i * 13 + 5) & 0xff;
const expected = original.slice();

const res = {{ key: "forza.fh1.TEST_CAR", dsfcar_bytes: original }};
res.dsfcar_blob = createPackageDownloadBlob(res.dsfcar_bytes);

const packages = [{{ name: `${{res.key}}.dsfcar`, bytes: res.dsfcar_bytes }}];
const transfer = collectTransferBuffers({{ packages }});
assert.equal(transfer.length, 1);

const ch = new MessageChannel();
const received = await new Promise((resolve) => {{
  ch.port2.once("message", (msg) => resolve(msg));
  ch.port1.postMessage({{ packages }}, transfer);
}});
ch.port1.close();
ch.port2.close();

// Original Uint8Array's buffer is now neutered (detached, length 0).
assert.equal(res.dsfcar_bytes.byteLength, 0);
assert.equal(received.packages[0].bytes.byteLength, expected.byteLength);

// Download callback using res.dsfcar_blob still produces exact intact .dsfcar bytes!
const downloaded = new Uint8Array(await res.dsfcar_blob.arrayBuffer());
assert.equal(downloaded.byteLength, expected.byteLength);
assert.deepEqual(downloaded, expected);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_worker_unpack_stored_zip_to_fs(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        import io as _io
        import zipfile as _zipfile

        # 1. Valid ZIP_STORED archive with nested dirs & empty dir.
        buf_stored = _io.BytesIO()
        with _zipfile.ZipFile(buf_stored, "w", _zipfile.ZIP_STORED) as z:
            z.writestr("src/dsfforza/__init__.py", b"VERSION = '1'\n")
            z.writestr("src/dsfforza/nested/mod.py", bytes(range(256)))
            z.writestr("empty_dir/", b"")
        # 2. Compressed ZIP_DEFLATED archive (must return false -> Python fallback).
        buf_deflated = _io.BytesIO()
        with _zipfile.ZipFile(buf_deflated, "w", _zipfile.ZIP_DEFLATED) as z:
            z.writestr("src/a.py", b"hello" * 100)
        # 3. Path-traversal entry (must return false).
        buf_bad = _io.BytesIO()
        with _zipfile.ZipFile(buf_bad, "w", _zipfile.ZIP_STORED) as z:
            z.writestr("../escape.py", b"nope")
        # 4. PR #934 #11: corrupted member payload byte without updating CRC-32 (must return false and write nothing).
        corrupt_bytes = bytearray(buf_stored.getvalue())
        marker = b"VERSION = '1'\n"
        pos = corrupt_bytes.index(marker)
        corrupt_bytes[pos] ^= 0xFF
        # 5. PR #934 #11: unsupported general-purpose bit flag (bit 3 data descriptor) must return false.
        flagged_bytes = bytearray(buf_stored.getvalue())
        cd_sig_pos = flagged_bytes.index(b"PK\x01\x02")
        flagged_bytes[cd_sig_pos + 8] |= 0x08
        # 5b. PR #934 Round 2: mismatched local vs central UTF-8 flag (0x0800) must return false.
        flag_mismatch_bytes = bytearray(buf_stored.getvalue())
        cd_sig_pos2 = flag_mismatch_bytes.index(b"PK\x01\x02")
        flag_mismatch_bytes[cd_sig_pos2 + 9] |= 0x08  # bit 11 in central only
        # 5c. PR #934 Round 2: unsupported flags 0x0020 and 0x0040 (even if matching) must return false.
        unsupported_20 = bytearray(buf_stored.getvalue())
        unsupported_20[6] |= 0x20
        unsupported_20[unsupported_20.index(b"PK\x01\x02") + 8] |= 0x20
        unsupported_40 = bytearray(buf_stored.getvalue())
        unsupported_40[6] |= 0x40
        unsupported_40[unsupported_40.index(b"PK\x01\x02") + 8] |= 0x40
        # 6. PR #934 #11: local/central filename mismatch must return false.
        mismatch_bytes = bytearray(buf_stored.getvalue())
        local_name_pos = mismatch_bytes.index(b"src/dsfforza/__init__.py")
        mismatch_bytes[local_name_pos] = ord("X")

        worker_url = (REPO / "web" / "worker.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
globalThis.self = {{ postMessage() {{}} }};
import {{ unpackStoredZipToFs }} from {json.dumps(worker_url)};

const dirs = new Set();
const files = new Map();
const fakeFS = {{
  mkdirTree(d) {{ dirs.add(d); }},
  writeFile(p, bytes) {{ files.set(p, Buffer.from(bytes)); }},
}};

const stored = new Uint8Array(Buffer.from({json.dumps(buf_stored.getvalue().hex())}, "hex"));
assert.equal(unpackStoredZipToFs(fakeFS, stored, "/repo"), true);
assert.equal(files.get("/repo/src/dsfforza/__init__.py").toString("utf8"), "VERSION = '1'\\n");
assert.equal(files.get("/repo/src/dsfforza/nested/mod.py").length, 256);
assert.equal(files.get("/repo/src/dsfforza/nested/mod.py")[255], 255);
assert.ok(dirs.has("/repo/empty_dir"));

const deflated = new Uint8Array(Buffer.from({json.dumps(buf_deflated.getvalue().hex())}, "hex"));
assert.equal(unpackStoredZipToFs(fakeFS, deflated, "/repo2"), false);

const bad = new Uint8Array(Buffer.from({json.dumps(buf_bad.getvalue().hex())}, "hex"));
assert.equal(unpackStoredZipToFs(fakeFS, bad, "/repo3"), false);

for (const [label, hex] of [
  ["corrupt-crc", {json.dumps(bytes(corrupt_bytes).hex())}],
  ["bad-flags", {json.dumps(bytes(flagged_bytes).hex())}],
  ["flag-mismatch", {json.dumps(bytes(flag_mismatch_bytes).hex())}],
  ["unsupported-0x20", {json.dumps(bytes(unsupported_20).hex())}],
  ["unsupported-0x40", {json.dumps(bytes(unsupported_40).hex())}],
  ["name-mismatch", {json.dumps(bytes(mismatch_bytes).hex())}],
]) {{
  const written = new Map();
  const spyFS = {{
    mkdirTree() {{}},
    writeFile(p, b) {{ written.set(p, b); }},
  }};
  const arr = new Uint8Array(Buffer.from(hex, "hex"));
  assert.equal(unpackStoredZipToFs(spyFS, arr, "/reject"), false, label);
  assert.equal(written.size, 0, `${{label}} must not write any files before validation fails`);
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_worker_damage_host_opfs_lazy_restore_and_legacy_bundle_migration(self) -> None:
        """PR #934 #13: syncFromOpfs excludes cache/damage-host, migrates legacy
        .bundles/cache__damage-host.bin once into loose files and removes it + .mtimes.json entry,
        and syncDamageHostFromOpfs restores damage-host lazily."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        worker_url = (REPO / "web" / "worker.js").resolve().as_uri()
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
globalThis.self = {{ postMessage() {{}} }};
import {{ encodeOpfsBundle }} from {json.dumps(fs_bridge_url)};
import {{
  syncFromOpfs,
  syncDamageHostFromOpfs,
  resetWorkerOpfsState,
  opfsBundleRelPath,
}} from {json.dumps(worker_url)};

function makeMemfs() {{
  const files = new Map();
  return {{
    _files: files,
    mkdirTree() {{}},
    writeFile(p, b) {{ files.set(p, {{ bytes: new Uint8Array(b), mtime: new Date(1700000000000) }}); }},
    readFile(p) {{ return files.get(p).bytes; }},
    stat(p) {{
      if (files.has(p)) return {{ mode: 0o100644, size: files.get(p).bytes.byteLength, mtime: files.get(p).mtime }};
      const pref = p.endsWith("/") ? p : p + "/";
      for (const k of files.keys()) if (k.startsWith(pref)) return {{ mode: 0o040755, size: 0, mtime: new Date() }};
      throw new Error("ENOENT: " + p);
    }},
    isDir(m) {{ return (m & 0o170000) === 0o040000; }},
    isFile(m) {{ return (m & 0o170000) === 0o100000; }},
    readdir(p) {{
      const pref = p.endsWith("/") ? p : p + "/";
      const out = new Set();
      for (const k of files.keys()) {{
        if (!k.startsWith(pref)) continue;
        out.add(k.slice(pref.length).split("/")[0]);
      }}
      return [...out];
    }},
    utime(p, _a, m) {{ if (files.has(p)) files.get(p).mtime = new Date(m); }},
    unlink(p) {{ files.delete(p); }},
  }};
}}

function makeOpfsDir(name) {{
  const dirs = new Map();
  const files = new Map();
  const self = {{
    kind: "directory",
    name,
    _dirs: dirs,
    _files: files,
    async getDirectoryHandle(child, opts = {{}}) {{
      if (dirs.has(child)) return dirs.get(child);
      if (opts.create) {{
        const d = makeOpfsDir(child);
        dirs.set(child, d);
        return d;
      }}
      throw new Error("NotFoundError");
    }},
    async getFileHandle(child, opts = {{}}) {{
      if (!files.has(child)) {{
        if (!opts.create) throw new Error("NotFoundError");
        files.set(child, {{ bytes: new Uint8Array(0), lastModified: Date.now() }});
      }}
      return {{
        kind: "file",
        name: child,
        async getFile() {{
          const rec = files.get(child);
          return {{
            size: rec.bytes.byteLength,
            lastModified: rec.lastModified,
            async arrayBuffer() {{ return rec.bytes.slice().buffer; }},
            async text() {{ return new TextDecoder().decode(rec.bytes); }},
          }};
        }},
        async createSyncAccessHandle() {{
          return {{
            truncate(sz) {{ files.get(child).bytes = files.get(child).bytes.slice(0, sz); }},
            write(buf) {{
              files.get(child).bytes = new Uint8Array(buf);
              files.get(child).lastModified = Date.now();
              return buf.byteLength;
            }},
            getSize() {{ return files.get(child).bytes.byteLength; }},
            close() {{}},
          }};
        }},
      }};
    }},
    async removeEntry(child) {{ dirs.delete(child); files.delete(child); }},
    async *entries() {{
      for (const [k, d] of dirs.entries()) yield [k, d];
      for (const [k] of files.entries()) yield [k, await self.getFileHandle(k)];
    }},
  }};
  return self;
}}

const root = makeOpfsDir("root");
// Seed a legacy .bundles/cache__damage-host.bin and .mtimes.json entry + a normal shared file.
const bdir = await root.getDirectoryHandle(".bundles", {{ create: true }});
const bundleBytes = encodeOpfsBundle([
  {{ rel: "host_205.z", mtimeMs: 1700000001000, bytes: new Uint8Array([1, 2, 3, 4]) }},
]);
const bfh = await bdir.getFileHandle("cache__damage-host.bin", {{ create: true }});
const bsync = await bfh.createSyncAccessHandle();
bsync.write(bundleBytes);
bsync.close();

const cdir = await root.getDirectoryHandle("cache", {{ create: true }});
const sfh = await cdir.getFileHandle("host-survey.json", {{ create: true }});
const ssync = await sfh.createSyncAccessHandle();
ssync.write(new TextEncoder().encode("{{}}"));
ssync.close();

const bundleKey = opfsBundleRelPath("cache/damage-host");
const mtimes = {{
  "cache/host-survey.json": {{ mtimeMs: 1700000000000, size: 2 }},
  [bundleKey]: {{ mtimeMs: 1700000000000, size: bundleBytes.byteLength }},
}};
const mfh = await root.getFileHandle(".mtimes.json", {{ create: true }});
const msync = await mfh.createSyncAccessHandle();
msync.write(new TextEncoder().encode(JSON.stringify(mtimes)));
msync.close();

const fs1 = makeMemfs();
resetWorkerOpfsState();
await syncFromOpfs(fs1, root);

// 1. General syncFromOpfs restored host-survey.json, migrated & removed legacy bundle, and did NOT eagerly
// restore cache/damage-host/host_205.z into MEMFS!
assert.ok(fs1._files.has("/repo/out/cache/host-survey.json"));
assert.equal(fs1._files.has("/repo/out/cache/damage-host/host_205.z"), false);
assert.equal(bdir._files.has("cache__damage-host.bin"), false, "legacy bundle must be deleted");
const dhDir = await cdir.getDirectoryHandle("damage-host");
assert.equal(dhDir._files.has("host_205.z"), true, "legacy bundle entry must be migrated to loose file");
const updatedMtimes = JSON.parse(await (await (await root.getFileHandle(".mtimes.json")).getFile()).text());
assert.equal(Object.prototype.hasOwnProperty.call(updatedMtimes, bundleKey), false, "legacy mtimes key must be removed");

// 2. Lazy syncDamageHostFromOpfs restores the migrated host_205.z into MEMFS on demand.
const restored = await syncDamageHostFromOpfs(fs1, root);
assert.equal(restored, 1);
assert.deepEqual(Array.from(fs1._files.get("/repo/out/cache/damage-host/host_205.z").bytes), [1, 2, 3, 4]);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_directory_game_source_staged_car_files_commit_and_discard(self) -> None:
        """PR #934 Round 2 #3: DirectoryGameSource stages writable car installs under
        dsfcars/.staging/<key>/ so live dsfcars/cars/<key>/ is untouched on discard and updated
        cleanly on commit."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ DirectoryGameSource }} from {json.dumps(fs_bridge_url)};

function makeDir(name) {{
  const dirs = new Map();
  const files = new Map();
  const self = {{
    kind: "directory",
    name,
    _dirs: dirs,
    _files: files,
    async getDirectoryHandle(child, opts = {{}}) {{
      if (dirs.has(child)) return dirs.get(child);
      if (opts.create) {{
        const d = makeDir(child);
        dirs.set(child, d);
        return d;
      }}
      const err = new Error("NotFoundError: " + child);
      err.name = "NotFoundError";
      throw err;
    }},
    async getFileHandle(child, opts = {{}}) {{
      if (!files.has(child)) {{
        if (!opts.create) {{
          const err = new Error("NotFoundError: " + child);
          err.name = "NotFoundError";
          throw err;
        }}
        files.set(child, {{ bytes: new Uint8Array(0), lastModified: 1700000000000 }});
      }}
      return {{
        kind: "file",
        name: child,
        async getFile() {{
          const rec = files.get(child);
          return {{
            name: child,
            size: rec.bytes.byteLength,
            lastModified: rec.lastModified,
            async arrayBuffer() {{ return rec.bytes.slice().buffer; }},
          }};
        }},
        async createWritable() {{
          let next = new Uint8Array(0);
          return {{
            async write(data) {{ next = new Uint8Array(data); }},
            async close() {{ files.set(child, {{ bytes: next, lastModified: 1700000001000 }}); }},
          }};
        }},
      }};
    }},
    async removeEntry(child, opts = {{}}) {{
      const d = dirs.get(child);
      if (d && !opts.recursive && (d._dirs.size > 0 || d._files.size > 0)) {{
        const err = new Error("InvalidModificationError: directory not empty: " + child);
        err.name = "InvalidModificationError";
        throw err;
      }}
      dirs.delete(child);
      files.delete(child);
    }},
    async *entries() {{
      for (const [k, d] of dirs.entries()) yield [k, d];
      for (const [k] of files.entries()) yield [k, await self.getFileHandle(k)];
    }},
  }};
  return self;
}}

const root = makeDir("DriverSF");
const src = new DirectoryGameSource(root, "readwrite");
const enc = (s) => new TextEncoder().encode(s);
const dec = async (rel) => {{
  const f = await src.getFile(rel);
  return f ? new TextDecoder().decode(await f.arrayBuffer()) : null;
}};

// Seed existing live install.
await src.writeCarFiles("forza.fh1.CarA", new Map([
  ["car.json", enc("old-manifest")],
  ["car.sp", enc("old-sp")],
]));

// 1. Stage upgrade and discard -> live files MUST remain untouched, .staging removed.
await src.writeStagedCarFiles("forza.fh1.CarA", new Map([
  ["car.json", enc("new-manifest")],
  ["car.sp", enc("new-sp")],
]), "build-1");
assert.equal(await dec("dsfcars/cars/forza.fh1.CarA/car.sp"), "old-sp");
assert.equal(await dec("dsfcars/.staging/build-1/forza.fh1.CarA/car.sp"), "new-sp");
await src.discardStagedCarFiles(["forza.fh1.CarA"], "build-1");
assert.equal(await dec("dsfcars/cars/forza.fh1.CarA/car.sp"), "old-sp");
assert.equal(await dec("dsfcars/.staging/build-1/forza.fh1.CarA/car.sp"), null);
assert.equal(await src.exists("dsfcars/.staging"), false);

// 2. Concurrent builds on the same key are isolated by stageId and verify car.sp SHA-256 on commit.
const shaHex = async (bytes) => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)))
  .map((b) => b.toString(16).padStart(2, "0")).join("");
const srcA = new DirectoryGameSource(root, "readwrite");
const srcB = new DirectoryGameSource(root, "readwrite");
const spA = enc("sp-A");
const spB = enc("sp-B");
const shaA = await shaHex(spA);
const shaB = await shaHex(spB);

await srcA.writeStagedCarFiles("forza.fh1.CarA", new Map([
  ["car.json", enc("m-A")],
  ["car.sp", spA],
  ["picture.dds", enc("pic-A")],
]), "build-A");
await srcB.writeStagedCarFiles("forza.fh1.CarA", new Map([
  ["car.json", enc("m-B")],
  ["car.sp", spB],
]), "build-B");

// Commit A with wrong expected digest fails BEFORE modifying live files.
await assert.rejects(
  () => srcA.commitStagedCarFiles(["forza.fh1.CarA"], {{
    stageId: "build-A",
    expectedCarSpSha256: new Map([["forza.fh1.CarA", shaB]]),
  }}),
  /Staged car\\.sp changed/,
);
assert.equal(await dec("dsfcars/cars/forza.fh1.CarA/car.sp"), "old-sp");

// Commit A with its verified digest promotes sp-A without touching build-B's staging dir.
const stampsA = await srcA.commitStagedCarFiles(["forza.fh1.CarA"], {{
  stageId: "build-A",
  expectedCarSpSha256: new Map([["forza.fh1.CarA", shaA]]),
}});
assert.equal(stampsA.has("forza.fh1.CarA"), true);
assert.equal(await dec("dsfcars/cars/forza.fh1.CarA/car.sp"), "sp-A");
assert.equal(await dec("dsfcars/.staging/build-B/forza.fh1.CarA/car.sp"), "sp-B");

// Commit B promotes sp-B (without picture.dds), prunes stale picture.dds from the live car dir,
// and removes empty .staging cleanly.
await srcB.commitStagedCarFiles(["forza.fh1.CarA"], {{
  stageId: "build-B",
  expectedCarSpSha256: new Map([["forza.fh1.CarA", shaB]]),
}});
assert.equal(await dec("dsfcars/cars/forza.fh1.CarA/car.sp"), "sp-B");
assert.equal(await dec("dsfcars/cars/forza.fh1.CarA/picture.dds"), null, "stale picture.dds must be pruned on upgrade");
assert.equal(await src.exists("dsfcars/.staging"), false);

// 3. Committing missing staged files rejects explicitly instead of silently succeeding.
await assert.rejects(
  () => srcA.commitStagedCarFiles(["forza.fh1.CarA"], {{ stageId: "build-missing" }}),
  /Missing staged directory/,
);

// 4. Failed partial writeStagedCarFiles waits for in-flight sibling writes to close before
// discarding, and non-recursive parent removal never deletes another build's staging dir.
const failRoot = makeDir("FailRoot");
const busyFiles = new Set();
const origGetDir = failRoot.getDirectoryHandle.bind(failRoot);
failRoot.getDirectoryHandle = async (child, opts) => {{
  const d = await origGetDir(child, opts);
  if (child === "dsfcars") {{
    const origStage = d.getDirectoryHandle.bind(d);
    d.getDirectoryHandle = async (c2, o2) => {{
      const s = await origStage(c2, o2);
      if (c2 === ".staging") {{
        const origId = s.getDirectoryHandle.bind(s);
        s.getDirectoryHandle = async (c3, o3) => {{
          const idDir = await origId(c3, o3);
          if (c3 === "build-partial") {{
            const origKey = idDir.getDirectoryHandle.bind(idDir);
            idDir.getDirectoryHandle = async (c4, o4) => {{
              const kDir = await origKey(c4, o4);
              const origFile = kDir.getFileHandle.bind(kDir);
              kDir.getFileHandle = async (fname, fo) => {{
                if (fname === "car.json") throw new Error("disk full on car.json");
                const fh = await origFile(fname, fo);
                const origCW = fh.createWritable.bind(fh);
                fh.createWritable = async () => {{
                  const w = await origCW();
                  busyFiles.add(fname);
                  return {{
                    async write(data) {{
                      await new Promise((r) => setTimeout(r, 15));
                      await w.write(data);
                    }},
                    async close() {{
                      await w.close();
                      busyFiles.delete(fname);
                    }},
                  }};
                }};
                return fh;
              }};
              return kDir;
            }};
            const origRem = idDir.removeEntry.bind(idDir);
            idDir.removeEntry = async (name, ro) => {{
              if (busyFiles.size > 0) throw new Error("NoModificationAllowedError: file busy");
              return origRem(name, ro);
            }};
          }}
          return idDir;
        }};
      }}
      return s;
    }};
  }}
  return d;
}};
const failSrc = new DirectoryGameSource(failRoot, "readwrite");
// Seed an unrelated concurrent build B in the same .staging parent.
await failSrc.writeStagedCarFiles("forza.fh1.CarB", new Map([
  ["car.sp", enc("keep-B")],
  ["car.json", enc("keep-mB")],
]), "build-concurrent-B");
await assert.rejects(
  () => failSrc.writeStagedCarFiles("forza.fh1.CarA", new Map([
    ["car.sp", enc("partial-sp")],
    ["car.json", enc("manifest")],
  ]), "build-partial"),
  /disk full/,
);
assert.equal(busyFiles.size, 0, "sibling write must finish and close before cleanup");
assert.equal(await failSrc.exists("dsfcars/.staging/build-partial/forza.fh1.CarA/car.sp"), false);
assert.equal(await failSrc.exists("dsfcars/.staging/build-partial"), false);
// Concurrent build B's staged files MUST survive non-recursive parent cleanup untouched!
assert.equal(await failSrc.exists("dsfcars/.staging/build-concurrent-B/forza.fh1.CarB/car.sp"), true);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_writable_stream_aborts_instead_of_committing_on_write_error(self) -> None:
        """Issue #1086: writeFile, writeCarFiles, writeStagedCarFiles, and worker.js opfsWriteFile
        must call abort() (never close()) when writable.write() rejects, preserving live files
        and propagating the original write error."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        worker_url = (REPO / "web" / "worker.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ DirectoryGameSource }} from {json.dumps(fs_bridge_url)};
import {{ syncSubsetToOpfsNoMtimes }} from {json.dumps(worker_url)};

function makeSwapDir(name, failPredicate) {{
  const dirs = new Map();
  const files = new Map();
  const events = [];
  const makeNode = (dirName, prefix) => {{
    const localDirs = new Map();
    const localFiles = new Map();
    const node = {{
      kind: "directory",
      name: dirName,
      _dirs: localDirs,
      _files: localFiles,
      async getDirectoryHandle(child, opts = {{}}) {{
        if (localDirs.has(child)) return localDirs.get(child);
        if (opts.create) {{
          const d = makeNode(child, prefix ? `${{prefix}}/${{child}}` : child);
          localDirs.set(child, d);
          return d;
        }}
        const err = new Error("NotFoundError: " + child);
        err.name = "NotFoundError";
        throw err;
      }},
      async getFileHandle(child, opts = {{}}) {{
        const rel = prefix ? `${{prefix}}/${{child}}` : child;
        if (!localFiles.has(child)) {{
          if (!opts.create) {{
            const err = new Error("NotFoundError: " + child);
            err.name = "NotFoundError";
            throw err;
          }}
          localFiles.set(child, {{ bytes: new Uint8Array(0), lastModified: 1 }});
        }}
        return {{
          kind: "file",
          name: child,
          async getFile() {{
            const rec = localFiles.get(child);
            return {{
              name: child,
              size: rec.bytes.byteLength,
              lastModified: rec.lastModified,
              async arrayBuffer() {{ return rec.bytes.slice().buffer; }},
            }};
          }},
          async createWritable() {{
            // File System Access API swap-file semantics: close() commits swap over live file,
            // abort() discards swap without touching live file.
            let swap = new Uint8Array(0);
            return {{
              async write(data) {{
                if (failPredicate(rel)) {{
                  throw new DOMException("Quota exceeded for " + rel, "QuotaExceededError");
                }}
                swap = new Uint8Array(data);
              }},
              async close() {{
                events.push({{ op: "close", rel }});
                localFiles.set(child, {{ bytes: swap, lastModified: 2 }});
              }},
              async abort() {{
                events.push({{ op: "abort", rel }});
                // Even if abort() rejects, the original write error must not be masked.
                throw new Error("abort cleanup failed");
              }},
            }};
          }},
        }};
      }},
      async removeEntry(child) {{
        localDirs.delete(child);
        localFiles.delete(child);
      }},
      async *entries() {{
        for (const [k, d] of localDirs.entries()) yield [k, d];
        for (const [k] of localFiles.entries()) yield [k, await node.getFileHandle(k)];
      }},
    }};
    return node;
  }};
  const root = makeNode(name, "");
  root._events = events;
  return root;
}}

const enc = (s) => new TextEncoder().encode(s);
const dec = async (src, rel) => new TextDecoder().decode(await (await src.getFile(rel)).arrayBuffer());

// 1-3. DirectoryGameSource: writeFile, writeCarFiles, writeStagedCarFiles
let failRel = null;
const root = makeSwapDir("Game", (rel) => rel === failRel);
const src = new DirectoryGameSource(root, "readwrite");
await src.writeFile("dsfcars/cars/manager.json", enc("LIVE-MANAGER"));
await src.writeCarFiles("forza.fh1.CarA", new Map([["car.sp", enc("LIVE-SP")], ["car.json", enc("LIVE-JSON")]]));
root._events.length = 0;

// writeFile write failure must abort, never close, preserve LIVE-MANAGER, and propagate QuotaExceededError.
failRel = "dsfcars/cars/manager.json";
await assert.rejects(() => src.writeFile("dsfcars/cars/manager.json", enc("NEW")), /Quota exceeded/);
assert.equal(await dec(src, "dsfcars/cars/manager.json"), "LIVE-MANAGER");
assert.deepEqual(root._events, [{{ op: "abort", rel: "dsfcars/cars/manager.json" }}]);

// writeCarFiles write failure must abort, never close, preserve LIVE-SP.
root._events.length = 0;
failRel = "dsfcars/cars/forza.fh1.CarA/car.sp";
await assert.rejects(
  () => src.writeCarFiles("forza.fh1.CarA", new Map([["car.sp", enc("TRUNC")]])),
  /Quota exceeded/,
);
assert.equal(await dec(src, "dsfcars/cars/forza.fh1.CarA/car.sp"), "LIVE-SP");
assert.deepEqual(root._events, [{{ op: "abort", rel: "dsfcars/cars/forza.fh1.CarA/car.sp" }}]);

// writeStagedCarFiles write failure must abort, never close, and propagate original error.
root._events.length = 0;
failRel = "dsfcars/.staging/s1/forza.fh1.CarA/car.sp";
await assert.rejects(
  () => src.writeStagedCarFiles("forza.fh1.CarA", new Map([["car.sp", enc("TRUNC")]]), "s1"),
  /Quota exceeded/,
);
assert.deepEqual(root._events, [{{ op: "abort", rel: "dsfcars/.staging/s1/forza.fh1.CarA/car.sp" }}]);

// 4. worker.js opfsWriteFile createWritable() fallback branch (no createSyncAccessHandle)
let opfsFail = false;
const opfsRoot = makeSwapDir("opfs", (rel) => opfsFail && rel === "cache/host-survey.json");
const cacheDir = await opfsRoot.getDirectoryHandle("cache", {{ create: true }});
const seedHandle = await cacheDir.getFileHandle("host-survey.json", {{ create: true }});
const seedW = await seedHandle.createWritable();
await seedW.write(enc("LIVE-OPFS"));
await seedW.close();
opfsRoot._events.length = 0;

const memfs = {{
  files: new Map([["/repo/out/cache/host-survey.json", enc("NEW-OPFS")]]),
  stat(p) {{
    const b = this.files.get(p);
    if (!b) throw new Error("ENOENT");
    return {{ mode: 0o100644, mtime: new Date(1000), size: b.byteLength }};
  }},
  isFile(mode) {{ return (mode & 0o170000) === 0o100000; }},
  readFile(p) {{ return this.files.get(p); }},
}};
opfsFail = true;
await assert.rejects(
  () => syncSubsetToOpfsNoMtimes(memfs, ["cache/host-survey.json"], [], opfsRoot),
  /Quota exceeded/,
);
assert.deepEqual(opfsRoot._events, [{{ op: "abort", rel: "cache/host-survey.json" }}]);
const stillLive = new TextDecoder().decode(await (await (await cacheDir.getFileHandle("host-survey.json")).getFile()).arrayBuffer());
assert.equal(stillLive, "LIVE-OPFS");
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_collect_worker_files_mounts_traffic_ai_ini_and_compat_emblems(self) -> None:
        """Issues #1087 & #1090: both DirectoryGameSource and FileListGameSource mount
        media/san_franciscoAI.fchunk, plugins/dsfcars.ini, and dsfcars/cars/emblem_compat_*.dds."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ DirectoryGameSource, FileListGameSource }} from {json.dumps(fs_bridge_url)};

function makeFileHandle(name, content) {{
  const bytes = new TextEncoder().encode(content);
  return {{
    kind: "file",
    name,
    async getFile() {{ return new File([bytes], name, {{ lastModified: 1700000000000 }}); }},
  }};
}}
function makeDirHandle(name, children) {{
  const map = new Map(Object.entries(children));
  return {{
    kind: "directory",
    name,
    async getFileHandle(c) {{
      const h = map.get(c);
      if (!h || h.kind !== "file") throw new DOMException("not found", "NotFoundError");
      return h;
    }},
    async getDirectoryHandle(c) {{
      const h = map.get(c);
      if (!h || h.kind !== "directory") throw new DOMException("not found", "NotFoundError");
      return h;
    }},
    async *entries() {{ for (const e of map.entries()) yield e; }},
  }};
}}

const dirSrc = new DirectoryGameSource(
  makeDirHandle("DSF", {{
    media: makeDirHandle("media", {{
      "san_franciscoAI.fchunk": makeFileHandle("san_franciscoAI.fchunk", "AIEX"),
    }}),
    plugins: makeDirHandle("plugins", {{
      "dsfcars.asi": makeFileHandle("dsfcars.asi", "MZ\\0DSFCARS-CAPABILITIES: archive.gui_pictures hud.fonts\\0"),
      "dsfcars.ini": makeFileHandle("dsfcars.ini", "[traffic]\\nruntime_pool=0\\n"),
    }}),
    dsfcars: makeDirHandle("dsfcars", {{
      cars: makeDirHandle("cars", {{
        "manager.json": makeFileHandle("manager.json", "{{}}"),
        "emblem_compat_1.dds": makeFileHandle("emblem_compat_1.dds", "DDS1"),
        "EMBLEM_COMPAT_2.DDS": makeFileHandle("EMBLEM_COMPAT_2.DDS", "DDS2"),
        "unrelated.dds": makeFileHandle("unrelated.dds", "SKIP"),
        "forza.fh1.CarA": makeDirHandle("forza.fh1.CarA", {{
          "car.json": makeFileHandle("car.json", "{{}}"),
        }}),
      }}),
    }}),
  }}),
  "readwrite",
);

function mkListFile(relPath, text) {{
  const f = new File([text], relPath.split("/").pop());
  Object.defineProperty(f, "webkitRelativePath", {{ value: `DSF/${{relPath}}` }});
  return f;
}}
const listSrc = new FileListGameSource([
  mkListFile("media/san_franciscoAI.fchunk", "AIEX"),
  mkListFile("plugins/dsfcars.asi", "MZ\\0DSFCARS-CAPABILITIES: archive.gui_pictures hud.fonts\\0"),
  mkListFile("plugins/dsfcars.ini", "[traffic]\\nruntime_pool=0\\n"),
  mkListFile("dsfcars/cars/manager.json", "{{}}"),
  mkListFile("dsfcars/cars/emblem_compat_1.dds", "DDS1"),
  mkListFile("dsfcars/cars/EMBLEM_COMPAT_2.DDS", "DDS2"),
  mkListFile("dsfcars/cars/unrelated.dds", "SKIP"),
  mkListFile("dsfcars/cars/forza.fh1.CarA/car.json", "{{}}"),
]);

for (const [label, src] of [["DirectoryGameSource", dirSrc], ["FileListGameSource", listSrc]]) {{
  const auto = new Set((await src.collectWorkerFiles({{ includeCarImages: "auto" }})).map((f) => f.path));
  assert.ok(auto.has("media/san_franciscoAI.fchunk"), `${{label}}: missing san_franciscoAI.fchunk`);
  assert.ok(auto.has("plugins/dsfcars.ini"), `${{label}}: missing dsfcars.ini`);
  assert.ok(auto.has("dsfcars/cars/emblem_compat_1.dds"), `${{label}}: missing emblem_compat_1.dds`);
  assert.ok(auto.has("dsfcars/cars/emblem_compat_2.dds"), `${{label}}: missing normalized emblem_compat_2.dds`);
  assert.ok(!auto.has("dsfcars/cars/unrelated.dds"), `${{label}}: must not mount unrelated top-level dds`);

  // includeCarImages: false skips compat emblems, includeCars: false skips all dsfcars/cars/*.
  const noImgs = new Set((await src.collectWorkerFiles({{ includeCarImages: false }})).map((f) => f.path));
  assert.ok(!noImgs.has("dsfcars/cars/emblem_compat_1.dds"), `${{label}}: skip compat emblems when includeCarImages=false`);
  const noCars = new Set((await src.collectWorkerFiles({{ includeCars: false }})).map((f) => f.path));
  assert.ok(!noCars.has("dsfcars/cars/emblem_compat_1.dds"), `${{label}}: skip compat emblems when includeCars=false`);
  assert.ok(noCars.has("media/san_franciscoAI.fchunk"), `${{label}}: keep san_franciscoAI.fchunk`);
  assert.ok(noCars.has("plugins/dsfcars.ini"), `${{label}}: keep dsfcars.ini`);
}}
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_dds_decode_main_thread_serializes_concurrent_fallback_and_races(self) -> None:
        """Issue #1088: concurrent main-thread DDS decodes must not race on sharedMainCanvas /
        sharedMainImageData across async WebP->PNG convertToBlob fallback; worker.js must not
        publish py before init finishes; app.js guards checklist generation and preboot cache clear."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")
        from dsfforza.formats import dds as dds_fmt

        red_dds = dds_fmt.dds_file(bytes([255, 0, 0, 255] * 16), 4, 4, mips=1, fourcc=b"DXT5")
        blue_dds = dds_fmt.dds_file(bytes([0, 0, 255, 255] * 16), 4, 4, mips=1, fourcc=b"DXT5")
        dds_decode_url = (REPO / "web" / "dds-decode.js").resolve().as_uri()

        script = f"""
import assert from "node:assert/strict";

const toBuf = (hex) => {{
  const b = Buffer.from(hex, "hex");
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
}};
const redHex = {json.dumps(red_dds.hex())};
const blueHex = {json.dumps(blue_dds.hex())};

let inFlightEncodes = 0;
let maxInFlightEncodes = 0;
globalThis.ImageData = class ImageData {{
  constructor(data, width, height) {{ this.data = data; this.width = width; this.height = height; }}
}};
globalThis.OffscreenCanvas = class OffscreenCanvas {{
  constructor(w, h) {{ this.width = w; this.height = h; this.lastPixel = null; }}
  getContext() {{
    const canvas = this;
    return {{
      putImageData(imgData) {{
        // Snapshot the current first pixel placed onto the shared canvas.
        canvas.lastPixel = Array.from(imgData.data.subarray(0, 4));
      }},
    }};
  }}
  async convertToBlob(opts) {{
    inFlightEncodes++;
    if (inFlightEncodes > maxInFlightEncodes) maxInFlightEncodes = inFlightEncodes;
    await new Promise((r) => setTimeout(r, 10));
    const snap = this.lastPixel.slice();
    inFlightEncodes--;
    if (opts.type === "image/webp") {{
      throw new Error("WebP unsupported");
    }}
    return new Blob([new Uint8Array(snap)], {{ type: "image/png" }});
  }}
}};
delete globalThis.Worker;

const mod = await import({json.dumps(dds_decode_url)} + "?case=concurrent-race");
const [blobRed, blobBlue] = await Promise.all([
  mod.ddsBufferToBlob(toBuf(redHex)),
  mod.ddsBufferToBlob(toBuf(blueHex)),
]);
const pxRed = Array.from(new Uint8Array(await blobRed.arrayBuffer()));
const pxBlue = Array.from(new Uint8Array(await blobBlue.arrayBuffer()));
assert.equal(maxInFlightEncodes, 1, "main-thread canvas encodes must be serialized");
assert.deepEqual(pxRed, [255, 0, 0, 255], "first call must encode red pixels even after WebP->PNG fallback");
assert.deepEqual(pxBlue, [0, 0, 255, 255], "second call must encode blue pixels");

// Verify queue recovers cleanly after a corrupt-buffer rejection.
await assert.rejects(() => mod.ddsBufferToBlob(new ArrayBuffer(8)), /DDS file too short/);
const blobAfterErr = await mod.ddsBufferToBlob(toBuf(redHex));
assert.deepEqual(Array.from(new Uint8Array(await blobAfterErr.arrayBuffer())), [255, 0, 0, 255]);
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

        # Verify worker.js only publishes `py` after init finishes (not immediately on loadPyodide).
        worker_text = (REPO / "web" / "worker.js").read_text(encoding="utf-8")
        self.assertNotIn("py = await loadPyodide(", worker_text)
        self.assertIn("const instance = await loadPyodide(", worker_text)
        self.assertIn("py = instance;\n  return { ok: true, runtime: runtimeInfo };", worker_text)

        # Verify app.js guards checklist generation/source across folder switches and terminates
        # a prebooting (not-yet-initialized) discoveryWorker on Clear Cache.
        app_text = (REPO / "web" / "app.js").read_text(encoding="utf-8")
        for needle in (
            "checklistGeneration: 0",
            "checklistInFlight: null",
            "if (checklist?.gameValid) return runDiscover();",
            "gen !== state.checklistGeneration || state.gameSource !== gs",
            "const prebooting = state.discoveryWorker;",
            "prebooting.terminate();",
        ):
            self.assertIn(needle, app_text)

    def test_fh4_sources_dynamic_filters_and_worker_mount(self) -> None:
        """Dynamic source filters read roster labels with no hardcoded games in index.html;
        fs-bridge detects FH4 media trees, SQLite DBs, and reader; worker.js mounts FH4
        archives lazily via flat WORKERFS buckets + MEMFS symlinks."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node not found")

        html = (REPO / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<div id="filter-source" role="group" aria-label="Filter by source" hidden></div>', html)
        self.assertNotIn('<button data-value="FH1"', html)
        self.assertNotIn('<button data-value="FM4"', html)
        self.assertNotIn('<button data-value="DLC"', html)

        fs_bridge_url = (REPO / "web" / "fs-bridge.js").resolve().as_uri()
        worker_url = (REPO / "web" / "worker.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{ File }} from "node:buffer";
globalThis.File = File;

const fsBridge = await import({json.dumps(fs_bridge_url)});
const workerMod = await import({json.dumps(worker_url)});

// 1. Dynamic source labels from roster (no hardcoded game list).
assert.deepEqual(fsBridge.availableSources([]), []);
assert.deepEqual(
  fsBridge.availableSources([
    {{ source_label: "FM4" }},
    {{ source_label: "FH4" }},
    {{ source_label: "DLC" }},
    {{ source_label: "FH4" }},
    {{ source_label: "" }},
    {{ source_label: "FH1" }},
  ]),
  ["DLC", "FH1", "FH4", "FM4"],
);

// 2. Canonical FH4 media allowlist preserves MEMFS case and skips irrelevant folders.
assert.equal(fsBridge.canonicalFh4MediaRelPath("Cars/FOR_MustangSVTCobraR_93.zip"), "media/cars/FOR_MustangSVTCobraR_93.zip");
assert.equal(fsBridge.canonicalFh4MediaRelPath("cars/_library/Scene/Tires/tire_c.zip"), "media/cars/_library/scene/tires/tire_c.zip");
assert.equal(fsBridge.canonicalFh4MediaRelPath("_library/MaterialsPG/characters.zip"), "media/_library/materialspg/characters.zip");
assert.equal(fsBridge.canonicalFh4MediaRelPath("Stripped/StringTables/en.zip"), "media/stripped/stringtables/EN.zip");
assert.equal(fsBridge.canonicalFh4MediaRelPath("stripped/rc12hires.zip"), "media/stripped/RC12HiRes.zip");
assert.equal(fsBridge.canonicalFh4MediaRelPath("UI/fonts.zip"), "media/ui/Fonts.zip");
assert.equal(fsBridge.canonicalFh4MediaRelPath("UI/Textures/HiRes/Data_Bound/anthem.zip"), "media/ui/textures/hires/data_bound/Anthem.zip");
assert.equal(fsBridge.canonicalFh4MediaRelPath("audio/banks.zip"), null);
assert.equal(fsBridge.canonicalFh4MediaRelPath("tracks/edinburgh.zip"), null);

// 3. probeForzaFile detects SQLite 3 DBs and carbin_importer.py without breaking STFS/XISO.
const sqliteBytes = new Uint8Array(4096);
sqliteBytes.set(new TextEncoder().encode("SQLite format 3\\0"), 0);
const dbFile = new File([sqliteBytes], "fh4_gamedb.slt", {{ lastModified: 100 }});
assert.equal(await fsBridge.probeForzaFile(dbFile), "fh4_db");
const readerFile = new File([new Uint8Array(12000)], "carbin_importer.py", {{ lastModified: 200 }});
assert.equal(await fsBridge.probeForzaFile(readerFile), "fh4_reader");
const plainZip = new File([new Uint8Array(4096)], "FOR_Car_93.zip", {{ lastModified: 300 }});
assert.equal(await fsBridge.probeForzaFile(plainZip), null);

// 4. probePickedForzaFiles collects FH4 media tree via webkitRelativePath + DB.
const makePicked = (name, rel, data = new Uint8Array(64)) => {{
  const f = new File([data], name, {{ lastModified: 10 }});
  Object.defineProperty(f, "webkitRelativePath", {{ value: rel }});
  return f;
}};
const picked = await fsBridge.probePickedForzaFiles([
  makePicked("FOR_MustangSVTCobraR_93.zip", "ForzaHorizon4/media/cars/FOR_MustangSVTCobraR_93.zip"),
  makePicked("EN.zip", "ForzaHorizon4/media/stripped/stringtables/EN.zip"),
  makePicked("Anthem.zip", "ForzaHorizon4/media/ui/textures/hires/data_bound/Anthem.zip"),
  makePicked("track.zip", "ForzaHorizon4/media/tracks/track.zip"),
  dbFile,
], "picked/fh4");
assert.deepEqual(
  picked.map((x) => [x.kind, x.relPath || x.name]),
  [
    ["fh4_media", "media/cars/FOR_MustangSVTCobraR_93.zip"],
    ["fh4_media", "media/stripped/stringtables/EN.zip"],
    ["fh4_media", "media/ui/textures/hires/data_bound/Anthem.zip"],
    ["fh4_db", "fh4_gamedb.slt"],
  ],
);

// 5. worker.js mountUserFiles mounts FH4 archives in flat WORKERFS buckets + MEMFS symlinks
//    so nested media/cars/ + media/cars/_library/ share no overlapping WORKERFS mounts.
const mounts = [];
const symlinks = [];
const dirs = new Set();
const fakeFS = {{
  filesystems: {{ WORKERFS: "WORKERFS" }},
  mkdirTree(p) {{ dirs.add(p); }},
  mount(type, opts, p) {{ mounts.push({{ type, p, names: opts.files.map((f) => f.name) }}); }},
  unmount() {{}},
  lstat() {{ throw new Error("ENOENT"); }},
  symlink(target, link) {{ symlinks.push([target, link]); }},
}};
workerMod.resetWorkerMountState();
const mounted = await workerMod.mountUserFiles(fakeFS, [], [
  {{ kind: "fh4_media", relPath: "media/cars/FOR_MustangSVTCobraR_93.zip", file: makePicked("FOR_MustangSVTCobraR_93.zip", "x") }},
  {{ kind: "fh4_media", relPath: "media/cars/_library/Materials.zip", file: makePicked("Materials.zip", "x") }},
  {{ kind: "fh4_media", relPath: "media/_library/Materials.zip", file: makePicked("Materials.zip", "x") }},
  {{ kind: "fh4_db", name: "fh4_gamedb.slt", file: dbFile }},
]);
assert.deepEqual(mounted, ["/repo/assets/main/fh4_gamedb.slt", "/repo/assets/fh4/media/cars"]);
// Materials.zip appears twice -> must split cleanly into 2 flat WORKERFS buckets without colliding.
const rawMounts = mounts.filter((m) => m.p.startsWith("/repo/assets/.fh4_raw/"));
assert.equal(rawMounts.length, 2);
assert.equal(symlinks.length, 3);
assert.ok(symlinks.some(([, link]) => link === "/repo/assets/fh4/media/cars/FOR_MustangSVTCobraR_93.zip"));
assert.ok(symlinks.some(([, link]) => link === "/repo/assets/fh4/media/cars/_library/Materials.zip"));
assert.ok(symlinks.some(([, link]) => link === "/repo/assets/fh4/media/_library/Materials.zip"));
"""
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"{res.stdout}\n{res.stderr}")

    def test_fh4_reader_is_opt_in_and_sha256_checked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_zip = root / "dsfforza.zip"
            minimal = list(self.bundle.ZIP_FILES)
            self.bundle.build_dsfforza_zip(out_zip, "v0.0.1", "0" * 40, files=minimal)
            with zipfile.ZipFile(out_zip) as zf:
                self.assertNotIn(self.bundle.FH4_READER_REL, zf.namelist())

            bad_reader = root / "carbin_importer.py"
            bad_reader.write_text("# wrong hash\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                self.bundle.build_dsfforza_zip(out_zip, "v0.0.1", "0" * 40, files=minimal, fh4_reader=bad_reader)


if __name__ == "__main__":
    unittest.main()
