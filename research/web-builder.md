# Web builder: the converter in the player's browser (Pyodide)

Updated: 2026-12-22

Can the converter run in a static web page, in Pyodide, on the player's own files (the
Forza discs and the DSF game folder), so players don't have to install uv and Python
and their files stay on their PC? This note covers the inputs, the dependencies, the
execution model, the outputs, the static bundle and runtime checklist design, the Node/Pyodide
prototype with measurements, and an estimate. The scripts live in `tools/web-builder/`,
`tools/xma-wasm/`, and `tools/accel/`.

## Answer

**Yes — every converter blocker is resolved.** Full per-car conversion (including `--damage`,
digital dashes, live Forza XMA2 engine sound directly from the discs, and `--gui` garage
pictures) runs end to end in Pyodide 314.0.8 (Python 3.14.2, numpy 2.4.6, Pillow 12.2.0)
with **zero numpy shims**, **zero native subprocesses**, and **no `out/tools-dl` mount**,
accelerated by the compiled C++17 WASM side module (`dsff_accel.so`) and single-threaded
FFmpeg XMA2 WASM decoder (`xma_wasm.wasm`) — neither requiring COOP/COEP headers or
`SharedArrayBuffer`, so the site runs on plain GitHub Pages.

### Milestone status (`#621`)

| Piece | PR / Location | Status | Key result |
| --- | --- | --- | --- |
| Seek-mode CHNK / AKPK I/O (no whole-file `mmap`) | #718 (`formats/chnk.py`, `convert/engine_sound.py`) | Done | `WWiseDefault.pck` 1.19 GB -> 2.25 MB; wasm heap 1.84 GB -> 338 MB (`VW_Beetle_04`) / 584 MB (`VIP_Viper_13`) |
| `.dsfcar` builder version tracking | #722 (`build/dsfcar.py`, `build/car_manager.py`) | Done | Records `source.builder` in `car.json`; `car_manager` reports builder version |
| Zero-shim `wasm32` NumPy + cached-WAV-first sound | #723 (`convert/`, `game/car_render.py`, `tests/test_wasm32_intp.py`) | Done | `--damage`, digital dashes, and `--gui` run with zero numpy shims; native x64 byte-identical |
| WASM XMA1/XMA2 (FSB4) decoder + Pyodide bridge | #724 (`tools/xma-wasm/`, `tools/web-builder/web_worker.py`) | Done | 306.2 KiB `xma_wasm.wasm` (FFmpeg `n5.1.6`); **12,170 / 12,170** exact SHA-256 parity across 881 banks (0 sample diffs) |
| WASM C++17 accelerator (`dsff_accel.so`) | #725 (`tools/accel/build-wasm.{ps1,sh}`, `src/dsfforza/_accel.py`) | Done | 140.6 KiB `SIDE_MODULE=1` (`emscripten_5_0_3`); **12.4 s** `VW_Beetle_04` (1.87x) / **26.5 s** `VIP_Viper_13` (4.09x); bit-exact vs pure Python |
| Static bundle + CI Pages workflow + `run-car.mjs` XMA wiring | `tools/web-builder/bundle.py`, `.github/workflows/web-builder.yml`, `run-car.mjs` | Done | Packages `web/`, `manifest.json`, `assets/dsfforza.zip`, `dsff_accel.so`, `xma_wasm.{mjs,wasm}`, `dsfcars.asi`, Lua/INI |
| Static browser UI & Web Worker orchestration | `web/` (sibling PR) | In progress | Single-directory game-folder UX, runtime checklist, OPFS cache, worker pool |

Summary of key points:

- **Disc reads are no problem.** The ISO, STFS and Forza zip readers already read by
  seek and read. Emscripten mounts the user's files lazily (WORKERFS in a browser, NODEFS
  in Node), so the 8.3 GB discs work unchanged. A car reads 47 to 105 MiB of them.
- **Blocker 1, wasm32 numpy (`--damage`, zero shims): resolved (#723).** `np.intp` is int32
  on wasm32. Count and index arrays meeting `np.repeat` and `ufunc.reduceat` across
  `convert/` and `game/car_render.py` now use `np.intp` (preserving `int64` for chunk
  prefix sums and bit-packed keys). `VW_Beetle_04@fh1`, `VIP_Viper_13@fh1` (digital dash),
  `BMW_M3GTR_05@fm4` (all with `--damage`) and `--gui` run cleanly with zero numpy shims,
  while native x64 outputs stay 100% byte-identical.
- **Blocker 2, engine sound from the discs (`vgmstream-cli.exe`): resolved (#724).**
  `tools/xma-wasm/` compiles a stripped single-threaded FFmpeg `n5.1.6` (`libavcodec` +
  `libavutil`, `xma1`/`xma2` decoders only) into `xma_wasm.wasm` (306.2 KiB / 313,585 B)
  and `xma_wasm.mjs` (56.4 KiB / 57,804 B). `decode.mjs` parses FSB4 headers and exposes
  `decodeFsbBank` / `decodeFsbSubsong`, registered in Pyodide via
  `pyodide.registerJsModule("dsff_xma", ...)` -> `forza_audio.set_bank_decoder(...)`.
  Across all 881 cached FSB4 banks (12,170 subsongs, 731,529,472 PCM samples), WASM
  matches native `vgmstream-cli.exe` **12,170 / 12,170 exact SHA-256** with **0 differing
  samples** (`max_abs_diff = 0`) in 16.49 s (1.36 ms/subsong). On `VW_Beetle_04`, a cold
  zero-WAV-cache Pyodide run decodes `4T2_Esprit_Exh.fsb` in 40.7 ms and produces the exact
  same `.chnk` SHA-256 as a cached-WAV run.
- **Speed and memory (#718, #725).** Removing whole-file `mmap` kept the wasm32 heap to
  338 MB on `VW_Beetle_04` and 584 MB on both `VIP_Viper_13` and `BMW_M3GTR_05` (well below
  the 4 GB wasm32 limit). Compiling the C++17 accelerator to `dsff_accel.so` (140.6 KiB,
  strict IEEE-754 `-fno-fast-math -ffp-contract=off`) cut warm `--damage` conversion to
  **12.4 s** on `VW_Beetle_04` (1.87x) and **26.5 s** on `VIP_Viper_13` (4.09x), and cut
  cold `--gui` from 743.8 s to **345.1 s** (~2.16x), with 100% byte-identical output to
  pure-Python Pyodide.
- **Output vs native x64.** Same size and CHNK tree: 3,531/3,533 leaves identical on
  `VW_Beetle_04`, 3,607/3,611 on `VIP_Viper_13`, and 4,061/4,066 on `BMW_M3GTR_05` (only
  DXT textures and vertex buffers differ slightly from wasm libm / non-SIMD float paths;
  garage pictures differ by 3 to 13 single-LSB pixels out of 131,072). Native builds with
  Pyodide's numpy and Pillow versions match native master byte for byte.
- **Install steps that stay outside the browser.** Writing into the game folder works
  directly in Chromium (File System Access API); Firefox and Safari download a zip to
  unpack. Two OS-level checks cannot run in a browser: detecting a running `Driver.exe`
  process and checking the Windows registry for the VC++ 2015-2022 x86 runtime.

## 1. Inputs

What one `port_batch` worker reads in Pyodide (after #718 seek-mode I/O and #724 WASM XMA2):

| Input | Size on this PC | Read per car | Browser access |
| --- | --- | --- | --- |
| Forza discs `assets/*.iso` (FH1, FM4 x2, FH2) | 8.14 GiB each | 47 MiB (warm cache) to 64 MiB (cold: the car's zip extracted), over 4 images, 300 to 550 reads | File/Blob by slice (WORKERFS); fine |
| FM4 DLC packages (16 STFS files) | 2.2 GB | headers only (identification) | same |
| `out/vanilla/Install/dngvehicles.sp` (or `<game>/Install/dngvehicles.sp`) | 483 MB | 47.2 MB warm (4,815 seek/reads) to 938 MB cold (first-use surveys; no whole-file `mmap`) | same; lazy seek/read (`_read_chunk_lazy_root`) |
| `<game>/Media/WWiseDefault.pck` | 1.19 GB | 2.25 MB (18 seek/reads) once when `vanilla-banks.json` is built | same; AKPK header/LUT seek/read (`pck_ids`) |
| `<game>/media/SfxMisc.fchunk` | 5 MB | 5 MB | same |
| `out/db/<game>_gamedb.slt` | 2 to 3 MB | sqlite pages | made by `dsff game_data prepare` from the disc (pure Python) |
| `out/lua-src/.../vehiclestats.lua` | small | whole | made by `dsff game_data prepare` from the game's Lua chunk (pure Python, no Java) |
| `out/cache/<game>/<media>/` | about 7 MB per car | whole | written by the worker itself (extraction from the disc) |
| `out/cache` shared files: `host-survey.json`, `dsf-fleet.json`, `damage-host/`, `sound/vanilla-banks.json` | under 1 MB each, `damage-host` 4 MB per host | whole | made from the vanilla archive and game folder on first use (Pyodide makes all of them) |
| `out/cache/sound/<game>/<bank>/*.wav` | 0.1 to 0.2 MB per loop | the car's banks | decoded in-process by `xma_wasm.wasm` (`dsff_xma` bridge, #724); cached WAVs reused if present |
| `research/*.tsv`, `tools/batches/*.txt`, `src/dsfforza/data/paint_grade.json` | small | some | repo files: bundled in `assets/dsfforza.zip` |
| `out/tools-dl/` (vgmstream, DriverNGHook, ASI loader) | 18 MB | not mounted or needed on the build path | vgmstream replaced by `xma_wasm.wasm`; DriverNGHook/ASI loader tracked in `manifest.json` |
| `_ref/` | 37 MB | nothing on the build path | n/a |

The whole `out/cache` on this PC is 14 GB, but nearly all of it is per-car extraction
(fh1 2.3 GB, fm4 7.6 GB), decoded sound (1.6 GB) and damage hosts (2.5 GB). A browser
build keeps shared caches in OPFS (the origin's private file system) or rebuilds them on
demand.

**ISO reads by slice: already the case.** `formats/xiso.py` reads through `read_at`
(seek and read) and `XIso.open` gives zipfile a seekable view of one file. `formats/stfs.py`
reads blocks, and `formats/forzazip.py` and `lzx.py` are pure Python. Under Emscripten,
`Path(iso).open("rb")` on a WORKERFS mount reads `File.slice()` ranges, so no ISO
refactor is needed. Note that WORKERFS only works in a Web Worker (it uses FileReaderSync).

**Whole-file `mmap` copies: removed (#718).** Emscripten's `mmap` allocates heap and
copies the entire file through `stream_ops.read`. Both hotspots now bypass `mmap` on
`sys.platform == "emscripten"`:

- `formats/chnk.py` `_mapped` and `port_batch.MultiStream.mapped_part` return `None`;
  `_read_chunk_lazy_root` parses root + depth-1 entries into `_LazyEntry` nodes via
  `os.pread` with a 4 KiB window (avoiding Python 3.14's 128 KiB `BufferedReader`
  read-ahead on random header seeks).
- `convert/engine_sound.py` `pck_ids` reads AKPK headers, LUTs, and `BKHD`/`DIDX`/`HIRC`
  headers by seek/read, skipping `DATA` payloads (`1.19 GB -> 2.25 MB`).

## 2. Dependencies

Third-party packages (`pyproject.toml`, `uv.lock`), as the build path imports them:

| Package | Used by the build path | Pyodide 314.0.8 |
| --- | --- | --- |
| numpy | everywhere | ships (2.4.6) |
| Pillow | `digital_dash`, `dash_scene` (conversion), `gui_assets` (pictures) | ships (12.2.0) |
| threadpoolctl | `gui_assets.one_blas_thread` | ships (3.6.0) |
| rich | `install_display` only (the installer's console) | not needed |
| truststore | `thirdparty` downloads only | not needed (the browser does TLS) |
| lupa, capstone, ruff | test / RE / dev groups | not needed |

Standard library modules the build path imports that Pyodide treats specially: `sqlite3`,
`lzma`, `mmap` and `ctypes` all import (checked in Pyodide). `multiprocessing`,
`concurrent.futures` and `subprocess` import, but processes can't be started.

Native programs, compiled libraries, and process calls on the build path:

| What | Where | In a browser |
| --- | --- | --- |
| XMA2 to WAV decoding (`vgmstream-cli.exe` natively) | `formats/forza_audio.decode_bank`, from `engine_sound._decoded` | **resolved (#724):** `assets/xma_wasm.{mjs,wasm}` (306.2 KiB, single-threaded Emscripten 5.0.3 + stripped FFmpeg `n5.1.6`) via `assets/decode.mjs` and `py.registerJsModule("dsff_xma", ...)` |
| C++17 accelerator (`dsff_accel.dll` natively) | `src/dsfforza/_accel.py` | **resolved (#725):** `assets/dsff_accel.so` (140.6 KiB `SIDE_MODULE=1`, `emscripten_5_0_3`) + `dsff_accel.wasm.build.json`, preloaded via `py._module.loadDynamicLibrary` and opened with `ctypes.CDLL` |
| worker processes (`python -m dsfforza.build.port_batch _worker`) | `port_batch.run_workers` | a Web Worker per car, each with its own Pyodide ("Execution model") |
| `upvh lint-many` processes | `port_batch` after the merge | runs in-process (`dsfforza.formats.upvh` is pure Python) |
| garage-picture render processes | `gui_assets` `Renders` with `jobs > 1` | `jobs=1` runs in-process (accelerated by `dsff_accel.so`) |
| job pool, job objects, priority (`ctypes`, `msvcrt`) | `build/jobpool.py`, `gentle.py`, `port_batch.lower_priority` | not needed; `lower_priority` is a no-op stub (no `os.nice` in Emscripten) |
| `git` (`carstore`, `builder_version`, `package`) | the car store and the builder version | not needed: `assets/dsfforza.zip` carries `VERSION`, so `builder_version.read()` returns `release <version>` |
| renderers | `game/car_render.py` (numpy + `dsff_accel.so`) | runs |
| the C++ plugin `dsfcars.asi` | built by MSVC (`tools/asi/build.ps1`) | not built in the browser; bundled at `assets/dsfcars.asi` with SHA-256 and required capabilities in `manifest.json` |
| DriverNGHook 0.7.2-fix2 (.7z), Ultimate ASI Loader | pinned in `build/thirdparty.py`, `.7z` unpacked by `formats/sevenzip.py` (pure Python) | pinned URLs and SHA-256 hashes shipped in `manifest.json`; user can drop downloaded archives if GitHub Releases blocks cross-origin `fetch` |

## 3. Execution model

`port_batch` runs a process per car (`run_workers`), each holding a slot of the job pool,
and the job pool itself uses file locks and Windows job objects. In a browser:

- **A Web Worker per car slot, each with its own Pyodide.** One bare instance with numpy,
  Pillow and threadpoolctl loaded: ~1.5 s to start, ~0.4 s for packages (from browser cache),
  ~51 MiB wasm heap. With #718's seek-mode I/O, a converting worker's wasm heap stays at
  338 MB on `VW_Beetle_04` and 584 MB on `VIP_Viper_13` / `BMW_M3GTR_05` (about 0.8 to
  1.25 GB total process commit per worker). The pool size should be capped by memory
  (typically 2 to 4 workers on a 16 GB PC).
- **Reuse a worker across cars.** `chnk.read_root` caches the parsed vanilla archive per
  worker, so reusing a worker across cars avoids re-parsing `dngvehicles.sp` and re-loading
  Pyodide, `dsff_accel.so`, and `xma_wasm.wasm`.
- **Single-threaded WASM, no COOP/COEP required.** Both `dsff_accel.so` (`SIDE_MODULE=1`)
  and `xma_wasm.wasm` are built single-threaded without pthreads or `SharedArrayBuffer`, so
  the static bundle works on standard GitHub Pages without custom HTTP response headers.
- **No shared file system between workers.** WORKERFS mounts are per worker and read-only.
  Shared caches (`host-survey.json`, `vanilla-banks.json`, `damage-host/`, `gamedb`,
  `vehiclestats.lua`) live in OPFS, built once before the worker pool starts.

## 4. Outputs, static bundle & single-directory UX

What a build produces and installs (`build/car_manager.py`, `build/install_ops.py`):

| Output | Size | Browser |
| --- | --- | --- |
| per-car work chunk `work/<media>.chnk` | 2.2 MB (Beetle) | worker output |
| per-car package `packages/<key>.dsfcar` (zip: car.sp, picture.dds, emblem.dds, badge.png, plate.png, `car.json` with `source.builder`) | 2.5 MB (Beetle, PT Cruiser) | `build/dsfcar.py` / `car_package.py` are pure Python (#722 records `source.builder`) |
| merged `dngvehicles.sp` | 466 MB for 2 cars; 4.39 GB for 721 cars (past 4 GiB limit) | not needed: `.dsfcar` packages replace it (`research/car-packages.md`) |
| `dsfcars\cars\`, `dsfcars\generated\` (gui.sp, Fonts.fchunk, global.fchunk), `packages.lua` | packages plus ~85 MB | `car_manager.py` is pure Python |
| hook, loader, plugin: `plugins\DriverNGHook.asi`, `dinput8.dll`, `plugins\dsfcars.asi` + `.ini` | 1 to 2 MB | plain file copies (or zip download) |
| Lua: `Common\UserLuaScripts\bootstrap.lua`, `dsfcars\register.lua` | small | plain file copies (bundled in `assets/`) |
| `dsfcars-backup\` (originals, `install.json` with SHA-256 of each file) | small | hashing and copying in JS/Python |

### Static bundle contract & CI (`tools/web-builder/bundle.py`, `.github/workflows/web-builder.yml`)

`tools/web-builder/bundle.py` assembles a self-contained static directory (`--out out/web-dist`,
with optional `--serve [port]` for local testing):

- Copies the static app files from `web/` (when present) into `<out>/`.
- Builds `assets/dsfforza.zip` containing `src/dsfforza/`, `research/forza-roster.tsv`,
  `research/vehicles.tsv`, `tools/batches/`, `tools/game/lua/`, `tools/asi/dsfcars.ini`,
  `tools/web-builder/web_worker.py`, and `VERSION` (`<version> <commit>`), refusing the
  same game/Forza/binary asset extensions as `package.py` (`package.REFUSED`).
- Copies `tools/xma-wasm/decode.mjs` to `assets/decode.mjs` with its default module URL
  rewritten to `./xma_wasm.mjs`, plus `assets/dsfcars.ini`, `assets/bootstrap.lua`, and
  `assets/register.lua`.
- Copies prebuilt binaries when present (`assets/dsfcars.asi`, `assets/dsff_accel.so`,
  `assets/dsff_accel.wasm.build.json`, `assets/xma_wasm.{mjs,wasm}`), recording `null` in
  `manifest.json` when omitted during local dev, or failing loudly under `--require-all`
  (used by CI).
- Writes `manifest.json` carrying `version`, `builder` (matching `builder_version.read()` on
  the zip's `VERSION`), `pyodide` (`314.0.8` / `emscripten_5_0_3`), `vanilla.dngvehicles_sha256`
  (from `install_ops.VANILLA_ARCHIVE_SHA256`), `runtime` (`dsfcars_asi` SHA-256 and required
  capabilities, `dnghook` and `asi_loader` pinned versions/URLs/SHA-256s from `thirdparty.py`
  and `install_ops.ASI_LOADER_NAMES`, plus `vc_redist_x86_url`), and `assets`.

`.github/workflows/web-builder.yml` runs on `v*` tag pushes and `workflow_dispatch`:
1. `build-asi` (`windows-latest`): compiles `out/asi/dsfcars.asi` via `.\tools\asi\build.ps1 -Test -NoRun`.
2. `build-wasm` (`ubuntu-latest`): caches Emscripten `5.0.3`, runs `tools/accel/build-wasm.sh`
   and `tools/xma-wasm/build.sh`, and uploads `dsff_accel.so`, `dsff_accel.wasm.build.json`,
   and `xma_wasm.{mjs,wasm}`.
3. `bundle` (`ubuntu-latest`): downloads both artifacts, runs `bundle.py --require-all`,
   uploads the `web-builder` artifact, and (on `v*` tags or `deploy_pages=true`) publishes
   to GitHub Pages via `actions/upload-pages-artifact` + `actions/deploy-pages`.

### Single-directory UX & runtime checklist

Instead of splitting "build" and "install" into separate desktop scripts, the browser flow
anchors on **one game-folder pick** (`showDirectoryPicker({mode: "readwrite"})` in Chromium;
read-only folder + zip download fallback in Firefox/Safari) plus the player's Forza ISO/DLC
files (`<input type="file">`):

1. **Game folder inspection & runtime checklist** (driven by `manifest.json`):
   - Verifies `Driver.exe` and `Install/dngvehicles.sp` (1.04 SHA-256 check).
   - Checks `plugins/dsfcars.asi` (existence, SHA-256, and required capabilities:
     `archive.packages`, `archive.ids`, `lua.packages`, `lua.bootstrap`, `archive.lamp_shaders_v3`)
     and offers `assets/dsfcars.asi` + writes `assets/dsfcars.ini` (with `packages=1`) when missing
     or outdated. Because `dsfcars.asi` with `lua.bootstrap` (#729) bootstraps Lua itself with a
     static CRT, neither `DriverNGHook.asi` nor the VC++ 2015-2022 x86 runtime is required on
     clean installs.
   - Checks for an ASI loader (`install_ops.ASI_LOADER_NAMES`) and shows a direct download link
     for Ultimate ASI Loader when missing.
   - Ensures `Common/UserLuaScripts/bootstrap.lua` and `Common/UserLuaScripts/dsfcars/register.lua`
     match the bundled Lua files (chaining any foreign `bootstrap.lua`).
   - Reminds the user to close `Driver.exe` before writing (no `DriverNGHook.asi` or VC++ x86
     runtime row is shown, since `dsfcars.asi` bootstraps Lua itself and stands down automatically
     if a third-party `DriverNGHook.asi` is present).
2. **Car selection, build & direct install**:
   - Lists available Forza cars from the picked ISOs/DLCs and already-installed `.dsfcar`
     packages (with `source.builder` version comparison from #722 to flag outdated cars).
   - Converts selected cars in the Pyodide Web Worker pool (using `dsff_accel.so` +
     `xma_wasm.wasm`) and writes `.dsfcar` packages + `car_manager` outputs directly into
     `dsfcars/` (or bundles them into a zip on non-Chromium browsers).

Two browser-platform points still need real-browser testing once `web/` is wired up:
whether Chromium's system-folder blocklist refuses a game installed under
`C:\Program Files (x86)`, and whether Safe Browsing warns on writing `.asi` / `.dll` files.

## 5. Prototype

Scripts (`tools/web-builder/`, `tools/xma-wasm/`):

- `run-car.mjs`: loads Pyodide 314.0.8 in Node and mounts the repo's `src`, `tools`,
  `research`, `out/db`, `out/lua-src`, `out/accel` (when present), a cache folder,
  `out/vanilla`, `assets/` and `DSF_GAME_DIR` with NODEFS (no `out/tools-dl` mount). It
  automatically preloads `out/accel/dsff_accel.so` (unless `DSFFORZA_NO_ACCEL=1`) and
  registers `out/xma-wasm/xma_wasm.mjs` via `tools/xma-wasm/decode.mjs` as JS module
  `dsff_xma` (unless `--no-xma-wasm`), so `run-car.mjs` exercises both WASM modules
  together. Writes `web-stats-js.json`: times, wasm heap, WASM XMA decode stats, Node's
  peak RSS, and bytes read per file.
- `web_worker.py`: runs inside Pyodide. Disables only `port_batch.lower_priority` (zero
  numpy shims), calls `install_xma_decoder()` to wire `dsff_xma` into
  `forza_audio.set_bank_decoder`, calls `port_batch.worker(job)`, and writes `worker.log`
  and `web-stats.json`.
- `bundle.py`: builds the self-contained static web-builder directory (`manifest.json` +
  `assets/` + `web/`) and optionally serves it locally (`--serve [port]`).
- `pool_run.py`: runs any command in a job-pool slot and reports its peak commit
  (`PeakProcessMemoryUsed` of jobpool's job object, the measure `port_batch.WORKER_RAM` uses).
- `seed_cache.py`: copies the `out/cache` files a native car read (needs an older build's
  `work/<media>.fp.json`) into a fresh cache folder for warm/cold comparisons.
- `chnk_diff.py`: lists CHNK leaves that differ between two builds.
- `tools/xma-wasm/test-pyodide.mjs` and `verify-parity.mjs`: standalone zero-WAV-cache
  Pyodide test and 881-bank / 12,170-subsong vgmstream parity suite.

Steps (from the worktree, in PowerShell or bash; Pyodide is installed under `out/`, not in
the repo):

```
npm install --prefix out/web-builder pyodide@314.0.8
.\tools\accel\build-wasm.ps1
.\tools\xma-wasm\build.ps1
uv run dsff port_batch build --out out/native-bench --car VW_Beetle_04@fh1 --no-store --jobs 1
uv run python tools/web-builder/pool_run.py --label web-full -- node tools/web-builder/run-car.mjs --job out/native-bench/work/VW_Beetle_04.job.json --cache out/web-builder/cache-cold-1 --out out/web-builder/run-cold
uv run python tools/web-builder/chnk_diff.py out/native-bench/work/VW_Beetle_04.chnk out/web-builder/run-cold/work/VW_Beetle_04.chnk
```

### Shims

`web_worker.py` changes nothing in the converter and carries **no numpy shims**. It wraps
only:

1. `port_batch.lower_priority`: there is no `os.nice` in Emscripten, and a Web Worker has
   no priority.

The earlier 2026-11-14 prototype shimmed `np.repeat` and `ufunc.reduceat` for int64 count
and index arrays and failed on `--damage` in `damage.uv.lookup_many`. Both are fixed in
the converter and renderer (`np.intp` counts/indices, `int64` chunk prefix sums, and
32-bit `intp` unit tests in `tests/test_wasm32_intp.py`).

### Harness setup found on the way

- `out/lua-src` (`vehiclestats.lua`) has to be there, or `host_select.survey` knows no
  vanilla car's model or engine and picks another host (275 instead of 258, score 36
  instead of 84). A player's install makes it (`dsff game_data prepare`); a web builder
  must too.
- `engine_sound._decoded` checks complete cached WAV folders and any registered
  `forza_audio` bank decoder callback (`dsff_xma`) before `vgmstream_path`, so
  `out/tools-dl` is never mounted or needed in Pyodide.

### Measurements

#### 1. Accelerated Pyodide 314.0.8 with `dsff_accel.so` (#725, 2026-12-17)

Default port options (`--damage`), zero numpy shims, `dsff_accel.so` (140.6 KiB / 140,640 B,
Emscripten 5.0.3 `SIDE_MODULE=1`, `-O2 -fno-fast-math -ffp-contract=off`), Ryzen 5800X3D,
each run in a job-pool slot:

| Workload | Pure-Python Pyodide | With `dsff_accel.so` | Speedup | wasm heap | Peak commit |
| --- | ---: | ---: | ---: | ---: | ---: |
| `VW_Beetle_04@fh1` (warm, `--damage`) | 23.2 s | **12.4 s** | **1.87x** | 338.1 MB | 794.7 MB |
| `VIP_Viper_13@fh1` (warm, digital dash, `--damage`) | 108.5 s | **26.5 s** | **4.09x** | 584.3 MB | 1,241.7 MB |
| `--gui` (2 cars, warm `backdrop-v3`, `jobs=1`) | 9.4 s | **8.6 s** | **1.09x** | 356.0 MB | 805.5 MB |
| `--gui` (2 cars, cold `backdrop-v3` across 142 vanilla cars, `jobs=1`) | 743.8 s* | **345.1 s** | **~2.16x** | 1,115.2 MB | 2,292.3 MB |

*Baseline cold `--gui` figure is from the 3-car unaccelerated run below.*
Kernel parity (`tests/test_accel.py` inside Pyodide with `DSFFORZA_REQUIRE_ACCEL=1`):
**22 / 22 tests OK** in 0.870 s (all 14 kernel parity suites bit-exact).

#### 2. Live WASM XMA2 audio decoding (`xma_wasm.wasm`, #724, 2026-12-17)

Emscripten 5.0.3 + stripped FFmpeg `n5.1.6` (`xma_wasm.wasm` 306.2 KiB / 313,585 B,
`xma_wasm.mjs` 56.4 KiB / 57,804 B):

| Check | Scope | Result | Time |
| --- | --- | --- | ---: |
| Focused suite (`verify-parity.mjs`) | 7 banks, 97 subsongs (FH1, FM4, FM4 DLC, 36/48 kHz, mono/stereo) | **97 / 97** exact SHA-256, 0 / 7,665,536 sample diffs | 179.9 ms (1.86 ms/subsong) |
| Full cached roster (`verify-parity.mjs --all`) | 881 banks, 12,170 subsongs | **12,170 / 12,170** exact SHA-256, 0 / 731,529,472 sample diffs (`max_abs_diff = 0`) | 16.49 s (1.36 ms/subsong) |
| End-to-end Pyodide (`VW_Beetle_04@fh1 --damage`, zero WAV cache, no `dsff_accel.so`) | Live decode of `4T2_Esprit_Exh.fsb` (16 subsongs) from FH1 ISO | `.chnk` SHA-256 `b16ff1b8...` **byte-identical** to cached-WAV baseline | 40.7 ms audio / 49.0 s total (338 MB heap, 835 MB commit) |

#### 3. Pre-accelerator zero-shim baseline (#718 + #723, 2026-12-17, no `dsff_accel.so`)

Default options (`--damage`), zero numpy shims, no `out/tools-dl` mount (cached WAVs):

| Run | Convert time | Peak commit | wasm heap | Bytes read | CHNK leaves vs native |
| --- | ---: | ---: | ---: | ---: | --- |
| `VW_Beetle_04@fh1` (cold cache) | 69.4 s | 802 MB | 338 MB | 1.03 GB | 3,531 / 3,533 identical (1 DXTC, 1 VXDT) |
| `VW_Beetle_04@fh1` (warm cache) | 34.3 s | 794 MB | 338 MB | 123 MB | 3,531 / 3,533 identical (byte-identical to cold) |
| `VIP_Viper_13@fh1` (digital dash) | 174.9 s | 1.24 GB | 584 MB | 164 MB | 3,607 / 3,611 identical (2 DXTC, 2 VXDT) |
| `BMW_M3GTR_05@fm4` (FM4) | 146.9 s | 1.24 GB | 584 MB | 216 MB | 4,061 / 4,066 identical (1 DXTC, 4 VXDT) |
| `--gui` (3 cars above, `jobs=1`) | 743.8 s | 2.29 GB | 1.11 GB | 633 MB | `hud.lua`/`global.fchunk` identical; pictures 3-13 px at max diff 1/255 |

#### 4. Initial prototype baseline (2026-11-14, no `--damage`, before #718 lazy `mmap` and #723 `intp` fixes)

`VW_Beetle_04`, spool ID 1, `--mdxn-limit 0x2C0000`, no `--damage`, Ryzen 5800X3D:

| Run | Worker time | Peak commit | wasm heap at the end | Bytes read |
| --- | ---: | ---: | ---: | ---: |
| native, master venv (numpy 2.5.4, Pillow 13.0.0), inside `port_batch build` | 9.0 s | not measured | | |
| native, numpy 2.4.6 + Pillow 12.2.0, standalone `_worker` | 7.4 s | 830 MB | | |
| Pyodide, cold (empty cache but WAVs: extraction, fleet, host, sound-bank surveys) | 21.9 s | 3.08 GB | 1.84 GB | 3.75 GB |
| Pyodide, warm cache, sound-bank index rebuilt (new pck path) | 21.1 s | 3.08 GB | 1.84 GB | 3.22 GB |
| Pyodide, warm cache, steady | 14.3 s (+1.7 s start) | 1.38 GB | 655 MB | 564 MB |

### Byte identity

| Comparison | Result |
| --- | --- |
| Pyodide with `dsff_accel.so` vs Pyodide without `dsff_accel.so` | **100% byte-identical** (`VW_Beetle_04.chnk`, `VIP_Viper_13.chnk`) |
| Pyodide with live `xma_wasm.wasm` vs Pyodide with native `vgmstream-cli.exe` WAVs | **100% byte-identical** (`VW_Beetle_04.chnk` SHA-256 `b16ff1b8...`) |
| Pyodide cold cache vs Pyodide warm cache | **100% byte-identical** |
| Pyodide vs native x64 (`VW_Beetle_04`, `--damage`) | same size and CHNK tree; 3,531 of 3,533 leaves identical (1 DXTC atlas, 1 VXDT vertex buffer); `VIP_Viper_13` 3,607/3,611; `BMW_M3GTR_05` 4,061/4,066 |
| garage pictures (`dsfforza_*.png`), `hud.lua`, `global.fchunk` vs native | `hud.lua`/`global.fchunk` identical; pictures differ by 3-13 single-LSB pixels out of 131,072 (`max diff 1/255`) |

A native run with Pyodide's numpy (2.4.6) and Pillow (12.2.0) gives the master build's
chunk and gui files byte for byte. The small leaf differences between wasm32 and native
x64 therefore come from wasm (musl libm versus the MSVC runtime, or numpy's non-SIMD
float paths), not from package versions, `dsff_accel.so`, or `xma_wasm.wasm`.

## 6. Estimate

**Time per car and per roster (with `dsff_accel.so` + `xma_wasm.wasm`).**
With the WASM C++17 accelerator (#725), warm per-car `--damage` conversion takes **12.4 s**
on `VW_Beetle_04` and **26.5 s** on `VIP_Viper_13` (a heavy digital-dash car; 4.09x speedup
over pure-Python Pyodide). Live XMA2 audio decoding adds ~40 ms per car. A typical car
takes ~15 to 30 s per worker; a 20-car pack converts in **2 to 4 minutes** across 2 to 4
Web Workers (plus ~6 minutes one-time for the cold `backdrop-v3` vanilla survey, cached
in OPFS thereafter, or ~4 s per car once warm). Full-roster conversion (721 cars) is
roughly 4 to 6 worker-hours (~1.5 to 3 hours wall time on 2 to 4 workers).

**Remaining work for `#621`:**

1. Finish and merge the static browser UI + Web Worker pool under `web/` (single-directory
   game-folder UX, runtime checklist, OPFS caching, progress reporting, Chromium direct
   write + Firefox/Safari zip export).
2. Verify File System Access API writes under `C:\Program Files (x86)`, Safe Browsing
   behavior on `.asi`/`.dll` writes, and GitHub Release CORS behavior in real browsers
   (Chrome/Edge/Firefox).
3. Decide whether web-built cars are accepted as their own platform (checked visually with
   `render_compare`, distinguished via `source.builder`) or whether the small wasm float
   differences vs native x64 warrant further isolation.

**Must stay native:** building `dsfcars.asi` (MSVC; CI ships the binary in `assets/`),
detecting a running `Driver.exe` process, checking the VC++ 2015-2022 x86 runtime in the
Windows registry, and in Firefox/Safari, unpacking the downloaded zip into the game folder.

## Completed converter & WASM changes

- **No whole-file mmap on the build path (done, #718).** `chnk._mapped` and
  `port_batch.MultiStream.mapped_part` return `None` when `sys.platform == "emscripten"`;
  `chnk._read_chunk_lazy_root` parses root + depth-1 entries into `_LazyEntry` nodes via
  seek/read (`os.pread` with a 4 KiB window); `engine_sound.pck_ids` reads AKPK headers,
  LUTs, and `BKHD`/`DIDX`/`HIRC` headers by seek/read; `vanilla-banks.json` is keyed by
  pck size and mtime only (not path).
- **Package builder version tracking (done, #722).** `.dsfcar` manifests record
  `source.builder` and `car_manager` reports which builder version produced installed
  packages.
- **Integer width & cached-WAV-first audio (done, #723).** Count and index arrays passed
  to `np.repeat` and `ufunc.reduceat` across `convert/` and `game/car_render.py` use
  `np.intp`, guarded by `tests/test_wasm32_intp.py`. `engine_sound._decoded` checks
  cached WAV folders before `vgmstream_path`.
- **WASM XMA1/XMA2 decoder & Pyodide bridge (done, #724).** `tools/xma-wasm/` builds a
  306.2 KiB single-threaded FFmpeg `n5.1.6` WASM decoder with 12,170/12,170 exact SHA-256
  parity; `web_worker.install_xma_decoder()` and `run-car.mjs` wire it into
  `forza_audio.set_bank_decoder`.
- **WASM C++17 accelerator (done, #725).** `tools/accel/build-wasm.{ps1,sh}` builds a
  140.6 KiB Emscripten 5.0.3 `SIDE_MODULE=1` (`dsff_accel.so` + `dsff_accel.wasm.build.json`)
  loaded transparently by `src/dsfforza/_accel.py` on `sys.platform == "emscripten"`.
- **Static bundler & GitHub Pages CI (done).** `tools/web-builder/bundle.py` builds the
  static site (`manifest.json`, `assets/dsfforza.zip`, rewritten `assets/decode.mjs`,
  runtime binaries/scripts, and `web/`), and `.github/workflows/web-builder.yml` builds
  and deploys it.
- **ABI v15 WASM kernels & Web Worker pipeline optimizations (2026-12-21).**
  - All new ABI v15 C++17 kernels (`dsff_emblem_cluster_3d`, `dsff_emblem_rasterize`,
    `dsff_car_render_shade_studio`, `dsff_car_render_opaque[_alpha]` scanline/early-z,
    `dsff_paint_solve`, `dsff_gr2_deltas`, `dsff_dash_edram_to_srgb_u8`,
    `dsff_dash_downsample_2x2`, 8-slot `TurnBvh` + SSE2 `TurnQNode`/`TurnLeaf`, `LeafQuad`
    `any_hit_ray`, `trim_art` `DIV_TBL`, `visibility` SSE2) use portable C++17 + SSE2
    intrinsics compiled to WASM SIMD128 (`-msimd128 -msse2 -fno-fast-math -ffp-contract=off`)
    by `tools/accel/build-wasm.{sh,ps1}` (MSVC x64 AVX2 TUs are guarded out on Emscripten).
  - `web/worker_py.py`: `_build_and_compress_car_sp()` inspects plain `car.sp` before
    `compress_car_sp()` and derives compressed `CarSpSummary` via
    `dsfcar.compressed_summary_from_plain()` (0 zlib inflates per web car); `gc.collect()`
    throttled to every 4 cars while `_clear_car_caches()` still runs after every car.
  - `web/worker.js` & `web/app.js`: `damageHostGen` generation counter skips redundant
    OPFS `damage-host` directory walks when no sibling wrote a new entry; `AsyncWritePipeline`
    raised to `concurrency: 4` / `maxPending: max(4, poolSize * 2)`; multi-car queue stably
    grouped by game (`FH1`/`FM4`) for per-worker cache locality.
  - Native CPython `worker_py.build_car` end-to-end warm timings (convert + compress `car.sp`
    + garage picture/emblem/badge + `.dsfcar` zip): `VW_Beetle_04` **3.82 s** (`1,161 KiB`),
    `POR_Panamera_10` **9.68 s** (`3,509 KiB`), `VIP_Viper_13` **11.34 s** (`3,764 KiB`);
    single-thread GUI rendering across 8 cars dropped **19.87 s -> 4.71 s (4.22x)**.
    (`emcc` / Pyodide are not installed locally on this machine; CI builds `dsff_accel.so`
    via `tools/accel/build-wasm.sh`.)
- **ABI v16 WASM SIMD128 kernels & Web Builder pipeline optimizations (2026-12-22).**
  - All 22 C++17 `.cpp` files (20 portable SSE2/WASM-SIMD128 TUs plus 2 MSVC x64-guarded
    `*_avx2.cpp` TUs; 119 exported ABI v16 `_SIGNATURES`, including new SSE2/WASM-SIMD128
    kernels for `body_sky` packet traversal, Wave 1 `damage`/`exposed`, `geom`,
    `carbin_oodle`, `materials`, `dds`, `sound`, `glass`, `car_render`
    `dsff_car_render_to_rgba`/`dsff_fit_vanilla_silhouette`, and `gui` `dsff_image_resize`;
    low-ROI kernels pruned per `research/batch.md`, "Accelerator ROI and complexity")
    syntax-check cleanly with 0 warnings under
    `g++ -std=c++17 -fsyntax-only -Wall -fno-exceptions -fno-rtti -msse2 -fno-fast-math -ffp-contract=off`.
  - `web/worker.js`, `web/app.js`, `web/runtime-check.js`, `web/worker_py.py`, and
    `tools/web-builder/bundle.py`:
    - Removed `cache/damage-host` from `PACKED_CACHE_DIRS` (individual lazy per-host OPFS
      files with LRU pruning instead of rewriting a monolithic ~128 MB bundle), parallelized
      OPFS writes (`OPFS_WRITE_CONCURRENCY = 8`), and skipped duplicate `syncFromOpfs`
      immediately after `initPyodide`.
    - Pre-booted workers `1..N-1` after `discover`, lazy-loaded `xma_wasm` on first
      `buildCar`, switched `assets/dsfforza.zip` to `ZIP_STORED` with a direct JS
      `unpackStoredZipToFs` extractor (Python `zipfile` fallback if compressed), and split
      `/game` static base mounts from `/game/dsfcars/cars` mounts.
    - Eliminated double DDS decode in parallel `backdrop-v3` via bit-packed
      `obs_car_bits`/`obs_valid_bits` + dynamic `4 -> 2 -> 1` work-stealing chunks; added
      eager download `Blob` preservation before `Transferable` `applyManager` transfers,
      transactional staging for writable car upgrades, and digest-bound `CarSpSummary`
      validation; offloaded full-file SHA-256 verification to an inline Blob JS Worker
      (with in-memory `WeakMap` snapshot memoization) in `runtime-check.js`; fixed
      explicit `lua=`/`cache=` paths in `prewarm`/`prewarm_task`; used `compress_level=1`
      for UI-only `preview_png`.
  - Interleaved A/B native CPython `web/worker_py.py` benchmarks (ABI v15 `3e97354f` vs ABI v16,
    2 rounds, isolated warm caches + fresh-subprocess cold `prewarm`, means with bests in parens):
    - Warm `build_car` 3-car sum (`VW_Beetle_04`, `VIP_Viper_13`, `POR_Panamera_10`):
      **20.88 s (20.83) -> 15.67 s (15.52) CPU (1.33x)** / **21.38 s (21.28) -> 15.69 s (15.24) wall (1.36x)**
      (`VIP_Viper_13` **1.40x CPU / 1.46x wall**, `POR_Panamera_10` **1.37x / 1.36x**, `VW_Beetle_04` **1.14x / 1.19x**).
    - Warm `discover` (721 cars): **0.359 s (0.344) -> 0.156 s (0.109) CPU (2.30x)** / **0.524 s (0.509) -> 0.171 s (0.123) wall (3.06x)**.
    - Cold `prewarm(include_backdrop=False)`: **9.49 s (9.20) -> 3.04 s (2.91) CPU (3.12x)** / **9.76 s (9.55) -> 3.24 s (3.20) wall (3.01x)**
      (`glass_donors` `8.40 s -> 0.82 s`, **10.19x**).
    - `backdrop_chunk` (8 cars): **0.938 s (0.938) -> 0.578 s (0.562) CPU (1.62x)** / **0.951 s (0.931) -> 0.588 s (0.584) wall (1.62x)** (exact recalls, max diff `0.0`).

## Interactive model viewer

**Data path.** The browser requests a model only on demand. For an
installed car it opens `dsfcars/cars/<key>/car.sp` at click time. Direct
builds wait for the staging commit before exposing the preview. ZIP builds
reuse the downloadable Blob, which survives the transfer of the original
package bytes to the manager worker. The file picker also accepts a local
car or package. The stored ZIP reader extracts `car.sp` and, when present, `car.json`.
The viewer uses the garage card's make, model and year, preserving the
race number and team. A package opened from disk uses those fields from
its manifest. Missing metadata falls back to the display label or filename.

The discovery worker mounts two files read-only under `/preview` through
WORKERFS. The existing game and Forza mounts stay in place. The browser
does not read the full vanilla archive into memory. The worker unmounts
the pair on success or error. The model packet is transferred to the
page and used for one WebGL 2 vertex buffer and one texture per unique
payload offset. Only a camera change, a resize or a mode change triggers
a redraw. Closing the dialog removes input handlers and releases the GPU
objects.

**Geometry and appearance.** `game.model_preview.pack` reuses
`game.car_render.load_scene` with the player's vanilla resources and the
package's three VEHC entries. It selects the clean exterior and instances
the wheels at the UPVH hubs. The packet header holds the bounds, draw
ranges and materials. The vertex buffer contains position, normal, UV0
and the baked sky term. A second range in that buffer carries the three
float32 tangent components per carbon vertex, in draw order. Textures
are decoded RGBA8, with the first row at v=0 as in `car_render._sample_raw`.
The strand selector and weave share the same texture cache. Both use
`trim.tint.w` as mip bias on the already scaled UVs. See
[Carbon fibre](forza-materials.md#carbon-fibre).

**Paint.** Read the full entry's NONR / SPSR / SPSS via
`paint.palette_set`, preserving SPSP order as in
[Paint colour](gui-assets.md#paint-colour). Each entry carries
`Paint.entry`'s two pigment tints, Fresnel terms and metallic flag. The
swatch shows the face tint (`c2`) converted to sRGB. Selecting another
entry changes uniforms for paint and paint-linked decals, including the
studio paint/metallic response unless the decal specifies its own. No
geometry or texture upload is needed. For paint decals only, an optional
linear RGB `paint.stripe` replaces the ink before coat attenuation and
keeps the atlas alpha. Cars without a palette retain the garage fallback.

Opening the viewer or resetting it uses the same front-right camera as
`gui_assets.render_car` (`car_render.VANILLA_CAMERA`). The viewer's yaw
increases towards +X, so it negates the garage yaw. The eye stays 1.3
car lengths from the bounds centre. Fit the eight corners to the canvas
by adjusting focal length, preserving the eye direction and perspective
on narrow displays. The front, side, rear and top inspection presets use
a 30 degree vertical field of view and fit by distance. Nothing is
written to the package or game camera. The WebGL
shader uses the garage rig and material responses from
`car_render.GARAGE_STUDIO`, `_environment`, `Paint.at` and `_shade_studio`.
See [the studio validation](gui-assets.md#studio-search).

**Material paths.** Follow `_shade_material_slice` for the exterior
loaded with `physical=False`. Studio surfaces use raw AO. Native trims,
independently shaded decals and lamp optics use `_sky_occlusion`.
Trim mode selects constant, textured, ambient-only or carbon shading.
Paint-linked decals use `_decal_base` and the palette's studio response.
Decals with their own `Shading` use the Phong, cube tint and reflection
terms of `_shade_physical`. Lamp backings and lamp glass share
`_eval_backing_rgb`. Covers have their own opacity and highlight.
The garage leaves the lamps off, so the emission maps, live slot levels
and brake tints do not enter this packet. Source-only lenses and the
comparison renderer's DSF physical paint program also do not occur in
this loader.

Apply the MODL extra=7 order from `_peel_modl_ordered` to transparent
submodels. Blend premultiplied linear light before applying the studio
grade and sRGB transfer once. Glass multiplies the background by RGB
transmission and then adds reflection. The two passes group overlapping
fragments within a glass draw. Untagged layers fall back to material
rank, without per-pixel depth peeling. The viewer also uses filtered
mipmaps and hardware depth and antialiasing. Without floating-point
colour attachments the linear RGBA8 fallback clips highlights and loses
some dark precision.

**Verification.** Set `DSFFORZA_WEBGL_BROWSER` to a Chromium executable
and run `uv run python -m tests web_model_pixels` to compare synthetic
WebGL 2 pixels with `car_render.shade` and `to_rgba`. The centre samples
use constant maps to isolate material and blending maths from filtering.
The 24 cases include the carbon selector boundary, packed channels,
coats, glass transmission and FH1 and FM4 lamp paths.

There is no live
lighting state, vehicle damage, driver, separate cockpit model or world
reflection capture. Use [the Windows replay](headless.md) for a
same-frame comparison with the game.

**Unlit inspection.** Show the shader's decoded linear base through the
sRGB transfer function alone. For paint use the swatch pigment `c2` at
all angles. Keep the packed texture masks, decal blending, alpha tests
and trim opacity. Exclude the sky term, lighting, highlights, studio
grade and lens reflection pass. Glass keeps the same transmission as
face-on studio glass (`Shading.f0` and the green channel of `GLASS_TINT`).
Lens multiplication keeps the sRGB power approximation without studio
gamma. This is a viewer diagnostic. Shading baked into texture pixels
remains visible.
