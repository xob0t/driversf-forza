#!/usr/bin/env sh
# Builds out/accel/dsff_accel.so (wasm32 Emscripten SIDE_MODULE for Pyodide)
# and writes out/accel/dsff_accel.wasm.build.json.
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)
SRC_DIR="$SCRIPT_DIR/src"
OUT_DIR="$REPO_DIR/out/accel"
SO_PATH="$OUT_DIR/dsff_accel.so"

DEBUG_BUILD=0
EMSDK_DIR="${EMSDK:-}"
while [ $# -gt 0 ]; do
    case "$1" in
        --debug) DEBUG_BUILD=1; shift ;;
        --emsdk) EMSDK_DIR="$2"; shift 2 ;;
        *) echo "usage: $0 [--emsdk <dir>] [--debug]" >&2; exit 2 ;;
    esac
done

if [ -z "$EMSDK_DIR" ] && [ -d "$REPO_DIR/out/emsdk" ]; then
    EMSDK_DIR="$REPO_DIR/out/emsdk"
fi
if [ -n "$EMSDK_DIR" ] && [ -d "$EMSDK_DIR" ]; then
    EMSDK_DIR=$(CDPATH= cd -- "$EMSDK_DIR" && pwd)
    if [ -f "$EMSDK_DIR/emsdk_env.sh" ]; then
        # emsdk_env.sh relies on BASH_SOURCE/ZSH_VERSION/KSH_VERSION and falls back to "."
        # under POSIX dash (/bin/sh on Ubuntu), so source it from inside $EMSDK_DIR.
        OLD_PWD=$(pwd)
        cd "$EMSDK_DIR"
        # shellcheck disable=SC1091
        . ./emsdk_env.sh >/dev/null 2>&1 || true
        cd "$OLD_PWD"
    fi
    if ! command -v em++ >/dev/null 2>&1 && [ -d "$EMSDK_DIR/upstream/emscripten" ]; then
        export EMSDK="$EMSDK_DIR"
        export EM_CONFIG="$EMSDK_DIR/.emscripten"
        PATH="$EMSDK_DIR/upstream/emscripten:$EMSDK_DIR/upstream/bin:$EMSDK_DIR:$PATH"
        export PATH
    fi
fi
if ! command -v em++ >/dev/null 2>&1; then
    echo "Emscripten not found. Install emsdk 5.0.3 into out/emsdk or pass --emsdk <dir>." >&2
    exit 1
fi

mkdir -p "$OUT_DIR"

VER_OUT=$(em++ --version)
if [ "$DEBUG_BUILD" -eq 1 ]; then
    OPT_FLAGS="-O0 -g -msimd128 -msse2"
else
    OPT_FLAGS="-O3 -flto -fvisibility=hidden -msimd128 -msse2 -mnontrapping-fptoint -mbulk-memory -msign-ext -fno-fast-math -ffp-contract=off -DNDEBUG"
fi

# Collect sorted .cpp sources.
set --
for f in "$SRC_DIR"/*.cpp; do
    set -- "$@" "$f"
done

# shellcheck disable=SC2086
em++ -std=c++17 -fno-exceptions -fno-rtti -fPIC -sSIDE_MODULE=1 -Wall $OPT_FLAGS "$@" -o "$SO_PATH"

PYTHON_BIN=""
for p in python3 python; do
    if command -v "$p" >/dev/null 2>&1; then
        PYTHON_BIN="$p"
        break
    fi
done
if [ -z "$PYTHON_BIN" ]; then
    echo "python3 is required to write dsff_accel.wasm.build.json" >&2
    exit 1
fi

"$PYTHON_BIN" - "$SCRIPT_DIR" "$SO_PATH" "$VER_OUT" <<'PY'
import hashlib, json, re, sys
from pathlib import Path

root = Path(sys.argv[1])
so_path = Path(sys.argv[2])
ver_out = sys.argv[3]

src_dir = root / "src"
src_files = sorted(
    (
        p
        for p in src_dir.rglob("*")
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)
    ),
    key=lambda p: p.relative_to(root).as_posix(),
)
digest = hashlib.sha256()
for path in [*src_files, root / "build-wasm.ps1", root / "build-wasm.sh"]:
    if not path.is_file():
        continue
    digest.update(path.relative_to(root).as_posix().encode() + b"\0")
    digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")

h = hashlib.sha256()
with so_path.open("rb") as fh:
    for chunk in iter(lambda: fh.read(1 << 20), b""):
        h.update(chunk)
sha256 = h.hexdigest().upper()

abi = None
header = src_dir / "accel.h"
if header.is_file():
    m = re.search(r"DSFF_ACCEL_ABI_VERSION\s*=\s*(\d+)", header.read_text(encoding="utf-8"))
    if m:
        abi = int(m.group(1))

platform = "emscripten"
vm = re.search(r"\bemcc\b[^\r\n]*?\b(\d+)\.(\d+)\.(\d+)\b", ver_out)
if vm:
    platform = f"emscripten_{vm.group(1)}_{vm.group(2)}_{vm.group(3)}"

stamp = {
    "sources": digest.hexdigest(),
    "sha256": sha256,
    "abi": abi,
    "platform": platform,
}
stamp_file = so_path.with_name("dsff_accel.wasm.build.json")
stamp_file.write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")
print(f"built {so_path} ({so_path.stat().st_size} bytes, {platform}, SHA-256 {sha256})")
PY
