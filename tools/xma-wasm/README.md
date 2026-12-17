# `tools/xma-wasm` — Emscripten WASM XMA1/XMA2 (FSB4) Audio Decoder

Browser/Pyodide audio decoder for Xbox 360 Forza Horizon 1 / Forza Motorsport 4 engine
soundbanks (`*.fsb`, FSB4 containers holding XMA2 loops). Eliminates the native
`vgmstream-cli.exe` subprocess dependency so Pyodide (`wasm32`) workers can extract
and decode engine banks directly from the player's Forza discs (`Part of #621`).

## Architecture

**Stripped FFmpeg `libavcodec` (`xma1`/`xma2` decoders only) + minimal C wrapper:**

- `xma_wasm.c`: links only `libavcodec.a` + `libavutil.a` configured with
  `--disable-everything --enable-decoder=xma1,xma2` (no `libavformat`, no `libswresample`,
  no `vgmstream`, no pthreads/`SharedArrayBuffer`).
- Feeds 2048-byte XMA packets with the exact 34-byte `XMA2WAVEFORMATEX` extradata
  (`ffmpeg_make_riff_xma2` layout) to FFmpeg's `xma2` decoder (`wmaprodec.c`), converts
  planar floats to 16-bit PCM using vgmstream's exact `CONV_FLT_S16` formula
  (`clamp16((int)(x * 32767.0f))`), and emits a standard 44-byte RIFF WAVE PCM16 buffer
  of exact FSB4 `num_samples` length.
- `decode.mjs`: ES6 JS wrapper usable in Node and browser Web Workers. Parses FSB4
  headers (`parseFsb4`) and exposes `createFsbDecoder()`, `decodeFsbSubsong(fsbBytes, index)`,
  and `decodeFsbBank(fsbBytes)`.
- Compiled single-threaded with Emscripten 5.0.3 (`-sMODULARIZE=1 -sEXPORT_ES6=1`),
  requiring no COOP/COEP headers or `SharedArrayBuffer` (works on plain GitHub Pages).

## Provenance & Licensing

- **Upstream source:** FFmpeg [`n5.1.6`](https://github.com/FFmpeg/FFmpeg/releases/tag/n5.1.6)
  (matching the `libavcodec 59` major series bundled with `vgmstream-cli` r2117).
  - Tarball URL: `https://github.com/FFmpeg/FFmpeg/archive/refs/tags/n5.1.6.tar.gz`
  - Pinned SHA-256: `f428a08942b609cd9dfc3faab610db809705eed908c0c9b5d0fcbe70eb3134aa`
- **License:** Built **without** `--enable-gpl` or `--enable-nonfree`. The resulting
  FFmpeg `libavcodec` + `libavutil` objects are licensed under **LGPL v2.1 or later**
  (see FFmpeg's `COPYING.LGPLv2.1`). Because `xma_wasm.{mjs,wasm}` is built strictly under
  `out/xma-wasm/` and never committed to git, any distribution that ships the compiled
  `.wasm` binary must provide corresponding source/build instructions and LGPL v2.1 notice.
- **vgmstream reference:** `XMA2WAVEFORMATEX` extradata and `CONV_FLT_S16` sample
  conversion match [vgmstream](https://github.com/vgmstream/vgmstream) (ISC/MIT).

## Building

Install Emscripten `5.0.3` (matching Pyodide `314.0.8`'s `emscripten_5_0_3`) locally into
`out/emsdk` (never into the main checkout or global environment):

```powershell
# PowerShell (Windows, inside your worktree)
curl.exe -sSL https://github.com/emscripten-core/emsdk/archive/refs/tags/5.0.3.tar.gz -o out\emsdk-5.0.3.tar.gz
mkdir -Force out\emsdk | Out-Null
tar -xzf out\emsdk-5.0.3.tar.gz --strip-components=1 -C out\emsdk
Push-Location out\emsdk
.\emsdk.bat install 5.0.3
.\emsdk.bat activate 5.0.3
Pop-Location
```

Then build `out/xma-wasm/xma_wasm.{mjs,wasm}`:

```powershell
.\tools\xma-wasm\build.ps1
```

Or on Linux/macOS / POSIX shells:

```bash
./tools/xma-wasm/build.sh
```

All downloaded sources, build intermediates, and compiled `.wasm`/`.mjs` outputs live
strictly under `out/xma-wasm/` (git-ignored).

## Usage

### Standalone JS (Node / Browser Web Worker)

```js
import { createFsbDecoder } from "./tools/xma-wasm/decode.mjs";

const decoder = await createFsbDecoder();
const wavBytes = decoder.decodeFsbSubsong(fsbUint8Array, 0);
const bank = decoder.decodeFsbBank(fsbUint8Array); // [{ index, name, wavBytes }, ...]
```

### Pyodide Bridge (`tools/web-builder/web_worker.py`)

Expose a decoder object to Pyodide either via `pyodide.registerJsModule("dsff_xma", decoder)`
or on `globalThis.dsffXmaDecoder`. `web_worker.main()` automatically calls
`install_xma_decoder()`, which registers a callback via `forza_audio.set_bank_decoder(...)`.
`engine_sound._decoded()` then skips `vgmstream_path()` and decodes missing banks in-process.

### End-to-End Zero-WAV-Cache Pyodide Test

```powershell
node tools/xma-wasm/test-pyodide.mjs `
  --job out/native-beetle/work/VW_Beetle_04.job.json `
  --cache out/xma-wasm/cache-cold `
  --out out/xma-wasm/run-cold
```

### Parity Verification

Compare WASM-decoded WAVs against native `vgmstream-cli.exe` cached WAVs:

```powershell
node tools/xma-wasm/verify-parity.mjs        # 7-bank suite (FH1, FM4, FM4 DLC, 36/48 kHz, mono/stereo)
node tools/xma-wasm/verify-parity.mjs --all  # all cached FSB4 banks under out/cache/sound/
```

Measured with Emscripten 5.0.3 + FFmpeg `n5.1.6`:
- Binary size: `xma_wasm.wasm` 306.2 KiB (313,585 B), `xma_wasm.mjs` 56.4 KiB (57,804 B).
- Roster parity (all 881 cached FSB4 banks, 12,170 subsongs across FH1, FM4, and FM4 DLC):
  12,170 / 12,170 exact SHA-256 matches, 0 / 731,529,472 differing PCM samples (`max_abs_diff = 0`),
  16.5 s total (1.36 ms/subsong).
- End-to-end Pyodide 314.0.8 (`VW_Beetle_04@fh1 --damage`): cold zero-WAV-cache run
  (40.7 ms live WASM decode of `4T2_Esprit_Exh.fsb`) produces the exact same `.chnk` SHA-256
  as a cached-WAV Pyodide run.
