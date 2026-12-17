# Web builder: the converter in the player's browser (Pyodide)

Updated: 2026-12-17

Can the converter run in a static web page, in Pyodide, on the player's own files (the
Forza discs and the DSF game folder), so players don't have to install uv and Python
and their files stay on their PC? This note covers the inputs, the dependencies, the
execution model, the outputs, a one-car prototype with measurements, and an estimate.
The prototype scripts are in `tools/web-builder/` ("Prototype" below).

## Answer

**Mostly.** Full conversion (including `--damage`, digital dashes, and `--gui` garage
pictures) now runs in Pyodide with **zero numpy shims** and no `out/tools-dl` mount; one
major blocker remains:

- **Runs:** the full per-car conversion with `--damage`, end to end: extraction from the
  disc image, host choice, meshes, atlases, lights, cockpit, digital dash, damage,
  handling, and Forza engine sound from complete cached WAVs without `vgmstream-cli.exe`
  on disk. The `--gui` garage-picture step runs too. All of it is pure Python, numpy and
  Pillow, and every module of the build path imports in Pyodide 314.0.8 (Python 3.14.2,
  numpy 2.4.6, Pillow 12.2.0).
- **Disc reads are no problem.** The ISO, STFS and Forza zip readers already read by
  seek and read. Emscripten mounts the user's files lazily (WORKERFS in a browser, NODEFS
  in Node), so the 8.3 GB discs work unchanged. A car reads 47 to 105 MiB of them.
- **Blocker 1, wasm32 numpy (`--damage`, zero shims): resolved.** `np.intp` is int32 on
  wasm32. Count and index arrays meeting `np.repeat` and `ufunc.reduceat` across
  `convert/` and `game/car_render.py` now use `np.intp` (preserving `int64` for chunk
  prefix sums and bit-packed keys to avoid 32-bit overflow). `VW_Beetle_04@fh1`,
  `VIP_Viper_13@fh1` (digital dash), `BMW_M3GTR_05@fm4` (all with `--damage`) and `--gui`
  all run cleanly with zero numpy shims, while native x64 outputs stay 100% byte-identical.
- **Blocker 2, engine sound from the discs: vgmstream.** Forza's XMA loops are decoded by
  `vgmstream-cli.exe` (a subprocess, which Emscripten doesn't support). `engine_sound`
  now uses complete cached WAVs without checking for `vgmstream-cli.exe`, so cached audio
  works without `out/tools-dl`. Decoding directly from the discs in a browser still needs
  a WASM XMA2 decoder (e.g. vgmstream with FFmpeg under Emscripten, unverified); until
  then a car without cached WAVs falls back to the host's sound (`--no-forza-sound`).
- **Output is close but not byte-identical.** Same size and CHNK tree: 3,531/3,533 leaves
  identical on `VW_Beetle_04`, 3,607/3,611 on `VIP_Viper_13`, and 4,061/4,066 on
  `BMW_M3GTR_05` (only DXT textures and vertex buffers differ slightly from wasm libm /
  non-SIMD float paths; garage pictures differ by 3 to 13 single-LSB pixels out of
  131,072). Native builds with Pyodide's numpy and Pillow versions match native master
  byte for byte.
- **Speed and memory.** With whole-file `mmap` removed under Emscripten, wasm heap fits
  easily in wasm32 even on large cars: 338 MB on `VW_Beetle_04` (34.3 s warm / 69.4 s
  cold with `--damage`), 584 MB on both `VIP_Viper_13` (174.9 s) and `BMW_M3GTR_05`
  (146.9 s), and 1.11 GB on `--gui` for 3 cars (743.8 s single-threaded without
  `dsff_accel` WASM).
- **Install steps that need native code.** Writing into the game folder works only in
  Chromium (File System Access API). A few install checks need native code (is
  Driver.exe running, the VC++ x86 runtime), and so do the third-party DLL downloads.

## 1. Inputs

What one `port_batch` worker read, from the prototype's byte counts (every read of a
mounted file, counted in `run-car.mjs`):

| Input | Size on this PC | Read per car | Browser access |
| --- | --- | --- | --- |
| Forza discs `assets/*.iso` (FH1, FM4 x2, FH2) | 8.14 GiB each | 47 MiB (warm cache) to 64 MiB (cold: the car's zip extracted), over 4 images, 300 to 550 reads | File/Blob by slice (WORKERFS); fine |
| FM4 DLC packages (16 STFS files) | 2.2 GB | headers only (identification) | same |
| `out/vanilla/Install/dngvehicles.sp` (or the game's own) | 483 MB | 485 MB to 2.36 GB (whole-file `mmap` copies, below) | same; read whole each parse |
| `<game>/Media/WWiseDefault.pck` | 1.19 GB | 1.19 GB once, only when the sound-bank index (`out/cache/sound/vanilla-banks.json`) is built | same; the whole file is copied into the heap (mmap) |
| `<game>/media/SfxMisc.fchunk` | 5 MB | 5 MB | same |
| `out/db/<game>_gamedb.slt` | 2 to 3 MB | sqlite pages | made by `dsff game_data prepare` from the disc (pure Python) |
| `out/lua-src/.../vehiclestats.lua` | small | whole | made by `dsff game_data prepare` from the game's Lua chunk (pure Python, no Java) |
| `out/cache/<game>/<media>/` | about 7 MB per car | whole | written by the worker itself (extraction from the disc) |
| `out/cache` shared files: `host-survey.json`, `dsf-fleet.json`, `damage-host/`, `sound/vanilla-banks.json` | under 1 MB each, `damage-host` 4 MB per host | whole | made from the vanilla archive and game folder on first use (Pyodide made all of them in the cold run) |
| `out/cache/sound/<game>/<bank>/*.wav` | 0.1 to 0.2 MB per loop | the car's banks | **vgmstream output**; the one cache a browser can't make |
| `research/*.tsv`, `tools/batches/*.txt`, `src/dsfforza/data/paint_grade.json` | small | some | repo files: ship with the page |
| `out/tools-dl/` (vgmstream, DriverNGHook, ASI loader) | 18 MB | vgmstream: the exe's existence is checked (`engine_sound.py:660`) before the WAV cache is looked at | not runnable in a browser |
| `_ref/` | 37 MB | nothing on the build path (a fallback place for the DriverNGHook archive) | n/a |

The whole `out/cache` on this PC is 14 GB, but nearly all of it is per-car extraction
(fh1 2.3 GB, fm4 7.6 GB), decoded sound (1.6 GB) and damage hosts (2.5 GB). A browser
build would keep these in OPFS (the origin's private file system) or rebuild them.

**ISO reads by slice: already the case.** `formats/xiso.py` reads through `read_at`
(seek and read) and `XIso.open` gives zipfile a seekable view of one file. `formats/stfs.py`
reads blocks, and `formats/forzazip.py` and `lzx.py` are pure Python. Under Emscripten,
`Path(iso).open("rb")` on a WORKERFS mount reads `File.slice()` ranges, so no ISO
refactor is needed. Note that WORKERFS only works in a Web Worker (it uses FileReaderSync).

**What does need slicing: `mmap`.** Emscripten's `mmap` allocates heap and copies the
whole file into it (it reads through `stream_ops.read`). The converter maps two big files:

- `formats/chnk.py` `_mapped`: the 483 MB vanilla archive, every `read_chunk` of a file.
  The steady run copies it once (485 MB). The cold run copied it about five times
  (2.36 GB read), because the first-use surveys parse it again.
- `convert/engine_sound.py` `pck_ids`: the 1.19 GB `WWiseDefault.pck`, each time
  `vanilla-banks.json` is rebuilt. Its key holds the pck's path, so a new mount point
  rebuilds it.

These two copies are why the heap went to 1.84 GB on the runs that build the index and
stays at 655 MB otherwise ("Measurements"). The proposed refactor is in "Proposed
converter changes".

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

Native programs and process calls on the build path:

| What | Where | In a browser |
| --- | --- | --- |
| `vgmstream-cli.exe` (XMA to WAV) | `formats/forza_audio.decode_bank`, from `engine_sound._decoded` | **blocker 2.** vgmstream builds with Emscripten (its BUILD.md, "Web"), but XMA needs FFmpeg; a WASM build with it is unverified. |
| worker processes (`python -m dsfforza.build.port_batch _worker`) | `port_batch.run_workers` | a Web Worker per car, each with its own Pyodide ("Execution model") |
| `upvh lint-many` processes | `port_batch` after the merge | can run in-process (`dsfforza.formats.upvh` is pure Python) |
| garage-picture render processes | `gui_assets` `Renders` with `jobs > 1` | `jobs=1` runs in-process; ran in the prototype |
| job pool, job objects, priority (`ctypes`, `msvcrt`) | `build/jobpool.py`, `gentle.py`, `port_batch.lower_priority` | not needed; `lower_priority` is shimmed (no `os.nice` in Emscripten) |
| `git` (`carstore`, `builder_version`, `package`) | the car store and the builder version | not needed by a player's build (the store is off outside a checkout; a release's version is its `VERSION` file) |
| renderers | `game/car_render.py` is numpy only | runs |
| the C++ plugin `dsfcars.asi` | built by MSVC (`tools/asi/build.ps1`) | not built in the browser; the page ships the release's binary |
| DriverNGHook 0.7.2 (.7z), Ultimate ASI Loader | downloaded from GitHub releases (`build/thirdparty.py`), the .7z unpacked by `formats/sevenzip.py` (pure Python) | download and unpack can run in Pyodide; whether GitHub release downloads allow cross-origin fetches is unverified |

## 3. Execution model

`port_batch` runs a process per car (`run_workers`), each holding a slot of the job pool,
and the job pool itself uses file locks and Windows job objects. In a browser:

- **A Web Worker per car slot, each with its own Pyodide.** One bare instance with numpy,
  Pillow and threadpoolctl loaded: 1.5 s to start, 0.4 s for the packages (from the cache),
  a 51 MiB wasm heap and 185 MiB Node RSS. A converting worker's heap is 655 MB for this
  car (steady), or 1.84 GB while the sound-bank index is built. The pool size is the
  browser's job: about `navigator.hardwareConcurrency`, capped by memory, since a worker
  needs 0.7 to 2 GB, and more for large cars.
- **Reuse a worker across cars.** `chnk.read_root` keeps the parsed vanilla archive per
  process, so a worker that takes car after car saves the 485 MB copy and the parse. That
  saving is most of a steady car's reads. Native workers run one car per process
  (`max_tasks_per_child=1`) and lose it.
- **The orchestration** (`port_batch` plan, merge, packages) would run in one more worker,
  or in the page with the per-car work posted to the pool. The prototype runs the worker
  function directly (`port_batch.worker(job.json)`), the same entry point the native
  process uses.
- **No shared file system between workers.** WORKERFS mounts are per worker and read-only.
  Shared caches (`host-survey.json`, `vanilla-banks.json`, `damage-host/`) would go to OPFS,
  which every worker can open. They should be built once, before the workers start, or
  each worker builds its own.

## 4. Outputs

What a build makes and what installs it (`tools/install.ps1`, `build/car_manager.py`):

| Output | Size | Browser |
| --- | --- | --- |
| per-car work chunk `work/<media>.chnk` | 2.2 MB (Beetle) | worker output |
| per-car package `packages/<key>.dsfcar` (zip: car.sp, picture.dds, emblem.dds, badge.png, plate.png) | 2.5 MB (Beetle, PT Cruiser); the 721 cars' work files are 4.4 GiB | `build/dsfcar.py` / `car_package.py` are pure Python |
| merged `dngvehicles.sp` | 466 MB for 2 cars; 4.39 GB for 721 cars, past the 4 GiB format limit | not needed: packages replace it (`research/car-packages.md`) |
| `gui/` (gui.sp, Fonts.fchunk, hud.lua, pictures) | 80 MB (gui.sp is the vanilla 79 MB plus pictures) | ran in Pyodide (`--gui` mode) |
| `dsfcars\cars\`, `dsfcars\generated\` (copies of gui.sp, Fonts.fchunk, global.fchunk), `packages.lua` | about the packages plus 85 MB | `car_manager.py` is pure Python (json, re, shutil) |
| hook, loader, plugin: `plugins\DriverNGHook.asi`, `dinput8.dll`, `plugins\dsfcars.asi` + `.ini` | 1 to 2 MB | plain file copies |
| Lua: `Common\UserLuaScripts\bootstrap.lua`, `dsfcars\register.lua` | small | plain file copies |
| `dsfcars-backup\` (originals, `install.json` with SHA-256 of each file) | | hashing and copying: doable in JS or Python |

**Writing into the game folder:** only Chromium browsers (Chrome, Edge) have
`showDirectoryPicker({mode: "readwrite"})`, and the user has to grant it. Firefox and
Safari can read a folder (`<input webkitdirectory>`) but not write one. There the page
would save a zip of the `dsfcars` tree for the user to unpack. Two points are unverified:
whether Chromium's blocklist of system folders refuses a game under
`C:\Program Files (x86)`, and whether Safe Browsing blocks writing `.asi` and `.dll` files.

**What `install.ps1` does that a page can't:**

- refuse while Driver.exe runs from that folder (`Get-Process`, install.ps1:193);
- check the VC++ 2015-2022 x86 runtime in the registry (install.ps1:278); a page can only
  tell the user;
- the DriverNGHook and ASI loader downloads (CORS, above), unless the user supplies them.

Everything else is file copies, hashes and JSON, which the page can do with the
directory handle.

## 5. Prototype

Scripts (`tools/web-builder/`):

- `run-car.mjs`: loads Pyodide in Node and mounts the repo's `src`, `tools`, `research`,
  `out/db`, `out/lua-src`, a cache folder, `out/vanilla`, `assets/` and `DSF_GAME_DIR`
  with NODEFS (no `out/tools-dl` mount). These are lazy reads, as WORKERFS gives a browser. It
  rewrites a native job (`work/<media>.job.json`) onto those paths and runs
  `web_worker.main` (or with `--gui <build>`, `web_worker.gui`). It counts the bytes read
  per file and writes `web-stats-js.json`: times, the wasm heap, Node's peak RSS and the
  reads.
- `web_worker.py`: runs inside Pyodide. It disables only `port_batch.lower_priority` (no
  numpy shims), calls `port_batch.worker(job)` and puts the worker's log where the native
  parent puts it.
- `pool_run.py`: runs any command in a job-pool slot and reports its peak commit
  (`PeakProcessMemoryUsed` of jobpool's job object, the measure `port_batch.WORKER_RAM` uses).
- `seed_cache.py`: copies the `out/cache` files a native car read (its fingerprint, which
  builds no longer write since #634: it needs a `work/<media>.fp.json` of an older build) into a
  new folder (warm run), or only the decoded WAVs (`--only-wav`, cold run).
- `chnk_diff.py`: the CHNK leaves of two files that differ.

Steps (from the worktree, in PowerShell or bash; Pyodide is installed under `out/`, not in
the repo). `run-car.mjs` mounts the vanilla archive from `out/vanilla`, which
`tools/worktree-setup.ps1` links; a native build that took the game's archive instead
doesn't need it, but the runner does. A cold run needs an empty cache folder:
`seed_cache.py` keeps the files already in its destination, and a run fills the cache, so
reusing the folder makes the next run warm. Use a new `--to` folder for each cold run.

```
npm install --prefix out/web-builder pyodide@314.0.8
uv run dsff port_batch build --out out/native-nodmg --car VW_Beetle_04@fh1 --no-store --jobs 1 --port "--mdxn-limit 0x2C0000"
uv run python tools/web-builder/seed_cache.py out/native-nodmg/work/VW_Beetle_04.fp.json --cache out/cache --to out/web-builder/cache-cold-1 --only-wav
uv run python tools/web-builder/pool_run.py --label web-cold -- node tools/web-builder/run-car.mjs --job out/native-nodmg/work/VW_Beetle_04.job.json --cache out/web-builder/cache-cold-1 --out out/web-builder/run-cold
uv run python tools/web-builder/chnk_diff.py out/native-nodmg/work/VW_Beetle_04.chnk out/web-builder/run-cold/work/VW_Beetle_04.chnk
```

The car: **VW_Beetle_04 (FH1)**, among the fastest of the roster to convert
(`out/cache/car-seconds.json`). Its host is 258 and its engine sound comes from the
Forza disc (4T2_Esprit_Exh, 9 loops). It was built without `--damage` because of
blocker 1. With `--damage` (the default port options), the native worker takes 16 s; in
Pyodide it stopped in `damage.uv.lookup_many` after 15.9 s.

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

- `out/lua-src` (vehiclestats.lua) has to be there, or `host_select.survey` knows no
  vanilla car's model or engine and picks another host (275 instead of 258, score 36
  instead of 84). A player's install makes it (`dsff game_data prepare`); a web builder
  must too.
- `_decoded` takes a bank's folder only with one WAV per subsong. A car may use fewer
  (8 of 9 here), so `seed_cache.py` copies whole folders. Since `engine_sound` now checks
  the WAV cache before `vgmstream_path`, `out/tools-dl` is no longer mounted.

### Measurements

**2026-12-17, Pyodide 314.0.8, default options (`--damage`), zero numpy shims, no
`out/tools-dl` mount** (each run in a job-pool slot; cached WAVs seeded per car):

| Run | Convert time | Peak commit | wasm heap | Bytes read | CHNK leaves vs native |
| --- | ---: | ---: | ---: | ---: | --- |
| `VW_Beetle_04@fh1` (cold cache) | 69.4 s | 802 MB | 338 MB | 1.03 GB | 3,531 / 3,533 identical (1 DXTC, 1 VXDT) |
| `VW_Beetle_04@fh1` (warm cache) | 34.3 s | 794 MB | 338 MB | 123 MB | 3,531 / 3,533 identical (byte-identical to cold) |
| `VIP_Viper_13@fh1` (digital dash) | 174.9 s | 1.24 GB | 584 MB | 164 MB | 3,607 / 3,611 identical (2 DXTC, 2 VXDT) |
| `BMW_M3GTR_05@fm4` (FM4) | 146.9 s | 1.24 GB | 584 MB | 216 MB | 4,061 / 4,066 identical (1 DXTC, 4 VXDT) |
| `--gui` (3 cars above, `jobs=1`) | 743.8 s | 2.29 GB | 1.11 GB | 633 MB | `hud.lua`/`global.fchunk` identical; pictures 3-13 px at max diff 1/255 |

Earlier 2026-11-14 baseline (no `--damage`, before lazy `mmap` and `intp` fixes), same
job (`VW_Beetle_04`, spool ID 1, `--mdxn-limit 0x2C0000`, no `--damage`), Ryzen 5800X3D:

| Run | Worker time | Peak commit | wasm heap at the end | Bytes read |
| --- | ---: | ---: | ---: | ---: |
| native, master venv (numpy 2.5.4, Pillow 13.0.0), inside `port_batch build` | 9.0 s | not measured | | |
| native, numpy 2.4.6 + Pillow 12.2.0, standalone `_worker` | 7.4 s | 830 MB | | |
| Pyodide, cold (empty cache but the WAVs: extraction, fleet, host and sound-bank surveys) | 21.9 s | 3.08 GB | 1.84 GB | 3.75 GB |
| Pyodide, warm cache, sound-bank index rebuilt (new pck path) | 21.1 s | 3.08 GB | 1.84 GB | 3.22 GB |
| Pyodide, warm cache, steady | 14.3 s (+1.7 s start) | 1.38 GB | 655 MB | 564 MB |

The garage-picture step for the two cars of `out/native` (`gui_assets.build`, jobs=1,
in-process):

| Run | Time | Peak commit | wasm heap |
| --- | ---: | ---: | ---: |
| native, numpy 2.4.6 + Pillow 12.2.0 | 6.5 s | 861 MB | |
| Pyodide | 18.7 s | 988 MB | 612 MB |

So the conversion runs at about 1.9x native in steady state (14.3 / 7.4 s) and 3x on the
runs that rebuild the caches, and the pictures at 2.9x. "Peak commit" for Pyodide is
Node's whole process, wasm heap included.

### Byte identity

| Output | Native vs Pyodide |
| --- | --- |
| worker log | identical (but one timing) |
| `work/VW_Beetle_04.chnk` | same size (2,252,800 bytes) and tree; 2,658 of 2,661 leaves identical. Different: the car's DXT5 atlas (8,471 of 21,760 blocks), a DXT1 texture (46 of 21,845 blocks), one vertex buffer (1,731 of 47,782 words, all in one packed attribute at stride 0x1c) |
| garage pictures (`dsfforza_*.png`), `hud.lua`, `global.fchunk` | identical |
| `vehicles_font.png` and so `Fonts.fchunk`, `gui.sp` | 822 alpha pixels in the badge glyph row (y 502 to 532) |
| `gui-assets.json` | line endings only (CRLF natively) |
| cold run vs warm run in Pyodide | identical |

A native run with Pyodide's numpy (2.4.6) and Pillow (12.2.0) gives the master build's
chunk (sha256 `287950d3...`) and gui files byte for byte. The differences therefore come
from wasm, not from the package versions: libm (musl versus the MSVC runtime), numpy's
missing SIMD dispatch, or 32-bit integers. The source isn't isolated, and neither is how
large the texture and vertex differences are. To start: the atlas before DXT compression,
and the packed attribute's encoder. Until they match, a web build is a different platform
for the car store (its builder version would have to say so; fingerprints recorded `platform`
and the numpy version until #634).

## 6. Estimate

**Time per car and per roster.** The roster's recorded worker times (`out/cache/car-seconds.json`,
721 cars, with damage, under full-roster parallel load) total 16.3 worker-hours (mean
81 s, median 79 s). At 1.9x that is about 31 worker-hours in Pyodide, and up to 3x on the
first cars while the shared caches are built. A browser can run as many workers as its
memory allows: at 1.4 to 3 GB of commit per worker, that is 4 to 6 on a 16 GB PC, so 5 to 8
hours for the whole roster. A 20-car subset takes 10 to 20 minutes. The pictures add about
9 s per car (3.25 s native, jobs=1, times 2.9). These are extrapolations from one small
car. The large cars (VIP_Viper_13: 3.26 GB natively) need measuring against the 4 GB
wasm32 heap, after blocker 1 is fixed.

**Work to a usable web builder (a subset of cars):**

1. Make the numpy code 32-bit clean (blocker 1): cast count and index arrays to `intp`,
   find the `nearest_many` divergence, and add a CI job that runs two or three cars in
   Pyodide under Node (this prototype) so it stays clean. This is the largest piece,
   and it is in the converter.
2. Remove the whole-file `mmap` copies (see below), to keep the heap well under 4 GB.
3. The page: file pickers for the discs and the game folder (or the two files it reads),
   a Web Worker pool with one Pyodide each, the job list (port_batch's plan), packages
   and pictures from the pool, a zip download, and OPFS for the caches. Engine sound:
   the host's until blocker 2 is solved (`--no-forza-sound` is already a fallback).
4. Install: write into the game folder in Chromium, a zip elsewhere. The one-time native
   part (DriverNGHook, ASI loader, `dsfcars.asi`, the VC++ check) stays with
   `install.cmd`, which can take a finished build (`-Build`).

**For the full roster:** add vgmstream with FFmpeg (XMA) as WASM, or another XMA decoder,
for blocker 2; check the largest cars against the 4 GB heap; and decide whether
web-built cars must match native byte for byte (find the wasm float differences) or are
accepted as their own platform, checked with `render_compare`.

**Must stay native:** building `dsfcars.asi` (MSVC; the page ships the release's binary),
the Driver.exe-running and VC++ runtime checks, and in Firefox and Safari, the writes
into the game folder.

## Proposed converter changes

- **No whole-file mmap on the build path (done).** `chnk._mapped` and
  `port_batch.MultiStream.mapped_part` return `None` when `sys.platform == "emscripten"`;
  `chnk._read_chunk_lazy_root` parses root + depth-1 entries into `_LazyEntry` nodes via
  seek/read (`os.pread` with a single `st_blksize` = 4 KiB window to avoid Python 3.14's
  128 KiB `BufferedReader` read-ahead on random header seeks); and `engine_sound.pck_ids`
  reads the AKPK header, LUTs, and `BKHD`/`DIDX`/`HIRC` headers by seek/read (skipping
  `DATA` payloads), while `engine_sound.vanilla_index` shares `chnk.read_root`. On
  Pyodide 314.0.8 (`VW_Beetle_04` with `--damage`): `WWiseDefault.pck` dropped from
  1.19 GB to 2.25 MB (18 reads), `dngvehicles.sp` dropped from 71.7+ GB (lazy-entry mmap
  regression on `b0cea089`, timed out) to 938 MB cold / 47.2 MB warm (4,815 reads), and
  wasm heap dropped from 1.84 GB cold / 655 MB warm to 338 MB (peak commit ~790 MB).
- **Integer width (done).** Count and index arrays passed to `np.repeat` and
  `ufunc.reduceat` across `convert/` (`_geom`, `dash_scene`, `dsf_materials`, `glass`,
  `plates`, `damage/{core,exposed,plan,uv}`) and `game/car_render.py` use `np.intp`,
  keeping `int64` for large prefix sums and bit-packed keys. Verified on Pyodide 314.0.8
  with zero numpy shims and guarded in offline CI by `tests/test_wasm32_intp.py`.
- **Engine sound cache first (done).** `engine_sound._decoded` checks the cached WAV
  folder before resolving `fa.vgmstream_path(vgmstream)`, so complete cached WAVs work
  without `vgmstream-cli.exe` on disk (and `run-car.mjs` no longer mounts `out/tools-dl`).
- **`vanilla-banks.json` key (done).** Keyed by pck size and mtime only (not its path),
  matching the archive key, so a new mount point reuses the index.
