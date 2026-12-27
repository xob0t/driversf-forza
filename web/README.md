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

## View a car in 3D

Choose your DSF game folder. Select **3D view** on an installed car in
the garage or on a successful build in the build report. To preview a
local `.dsfcar` or `car.sp` without installing it, open the game folder
menu and choose **View local car in 3D**. Shared textures and materials
come from the original `Install/dngvehicles.sp` in that folder.
An outdated car plugin can block installation. You can still use the
viewer without updating the plugin.

The opening view matches the garage thumbnail's angle and perspective.
Drag to orbit, scroll or pinch to zoom, and Shift-drag to pan. Use the
camera buttons for orthogonal directions, **Wireframe** to see triangle
edges and **Reset view** to return to the starting angle. With the canvas
focused, use arrow keys, +, - and Home. Escape closes the viewer.

Choose **Cockpit** or press **C** with the canvas focused to sit in the
driver's seat. Drag or use the arrow keys to look around, scroll or pinch
to zoom, and use **Reset view** or Home to look forward again. Toggle
**Cockpit** off to restore your previous exterior angle and zoom. The
cockpit uses the package's parked camera and static instruments. Older
packages may still show gauges or materials from their original build.

Choose **Unlit** or press **U** with the canvas focused to inspect base
colours and textures without studio shading or reflections. Toggle it
again to restore studio lighting. The camera, paint and wireframe setting
stay in place. Each car opens with studio lighting.

Select a swatch in **Paint colour**. The panel shows the selected entry
and its finish. Use arrow keys on the swatches or press **[** and **]**
with the canvas focused to cycle through the palette. The colours wrap in
package order. Changing paint leaves the camera and wireframe in place.
Reopening starts at the first colour. Nothing is saved to the car.

The WebGL 2 preview runs locally and shows the packaged exterior or cockpit at rest
under studio lighting. It needs neither a VM nor a capture. Use the
[headless renderer](../research/headless.md) to check actual D3D9 shader
output at a recorded camera. See [viewer details](../research/web-builder.md#interactive-model-viewer)
for differences.

## Car compression

Built `car.sp` files use lossless format-level `DSFZ` (DEFLATE) compression by
default (~82% smaller for direct installs, ZIP overlays, and `.dsfcar` exports,
decompressed on the fly by `dsfcars.asi`). Open **Settings** -> **Car
compression** to switch between **DEFLATE** and **Off (uncompressed)**.

## Architecture

- `index.html`, `styles.css`, `app.js` — UI, roster filtering, Screen Wake Lock, and Pyodide Web Worker pool orchestration.
- `fs-bridge.js` — File System Access API (`showDirectoryPicker`) + `<input webkitdirectory>` fallback, XISO/STFS header scanner, and zero-dependency stored ZIP reader/writer.
- `runtime-check.js` — Instant browser-side game integrity check (Web Crypto SHA-256 on `Install/dngvehicles.sp`, `DSFCARS-CAPABILITIES:` scan on `plugins/dsfcars.asi` including built-in `lua.bootstrap`, ASI loader check, and one-click Lua/INI installer).
- `worker.js` — Dedicated ES Module Web Worker running Pyodide 314.0.8, lazy `WORKERFS` mounts, OPFS shared cache persistence, optional `dsff_accel.so` C++17 WASM accelerator, and optional `xma_wasm` FSB4/XMA2 audio decoder.
- `worker_py.py` — Pure Python worker API (`discover`, `prewarm`, `build_car`, `apply_manager`), unit-tested under CPython (`tests/test_web_worker_py.py`) and verified in Pyodide.
