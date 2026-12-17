# driversf-forza Web Builder (`web/`)

Zero-build-step static browser app that converts Xbox 360 Forza (FH1 / FM4 / FM4 DLC) cars into Driver: San Francisco PC 1.04 car packages (`.dsfcar`) using Pyodide WebAssembly, entirely client-side.

## Local Run

1. Build the static bundle (`manifest.json` and `assets/`):

   ```powershell
   uv run python tools/web-builder/bundle.py --out out/web-site
   ```

2. Serve the output directory over HTTP (ES modules and Web Workers require HTTP, not `file://`):

   ```powershell
   python -m http.server 8080 --directory out/web-site
   ```

3. Open `http://localhost:8080` in Chromium (Chrome, Edge, or Brave for direct game-folder installs via File System Access API; Firefox and Safari work in read-only mode with ZIP overlay downloads).

## Architecture

- `index.html`, `styles.css`, `app.js` — UI, roster filtering, Screen Wake Lock, and Pyodide Web Worker pool orchestration.
- `fs-bridge.js` — File System Access API (`showDirectoryPicker`) + `<input webkitdirectory>` fallback, XISO/STFS header scanner, and zero-dependency stored ZIP reader/writer.
- `runtime-check.js` — Instant browser-side game integrity check (Web Crypto SHA-256 on `Install/dngvehicles.sp`, `DSFCARS-CAPABILITIES:` scan on `plugins/dsfcars.asi` including built-in `lua.bootstrap`, ASI loader check, optional VC++ x86 reminder only when a third-party `DriverNGHook.asi` is present, and one-click Lua/INI installer).
- `worker.js` — Dedicated ES Module Web Worker running Pyodide 314.0.8, lazy `WORKERFS` mounts, OPFS shared cache persistence, optional `dsff_accel.so` C++17 WASM accelerator, and optional `xma_wasm` FSB4/XMA2 audio decoder.
- `worker_py.py` — Pure Python worker API (`discover`, `prewarm`, `build_car`, `apply_manager`), unit-tested under CPython (`tests/test_web_worker_py.py`) and verified in Pyodide.
