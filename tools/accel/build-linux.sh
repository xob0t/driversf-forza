#!/usr/bin/env sh
# Builds out/accel/libdsff_accel.so (native Linux x86_64 shared library)
# and writes out/accel/libdsff_accel.build.json.
# Mirrors tools/accel/build.ps1 strict IEEE-754 floating-point semantics
# (-fno-fast-math -ffp-contract=off) and per-file ISA flags (-msse2 vs -mavx2 -mfma).
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)
SRC_DIR="$SCRIPT_DIR/src"
OUT_DIR="$REPO_DIR/out/accel"
SO_PATH="$OUT_DIR/libdsff_accel.so"

DEBUG_BUILD=0
CXX_BIN="${CXX:-}"
while [ $# -gt 0 ]; do
    case "$1" in
        --debug) DEBUG_BUILD=1; shift ;;
        --cxx)
            if [ $# -lt 2 ]; then
                echo "usage: $0 [--cxx <compiler>] [--debug]" >&2
                exit 2
            fi
            CXX_BIN="$2"
            shift 2
            ;;
        *) echo "usage: $0 [--cxx <compiler>] [--debug]" >&2; exit 2 ;;
    esac
done

if [ -z "$CXX_BIN" ]; then
    for candidate in g++ clang++ c++; do
        if command -v "$candidate" >/dev/null 2>&1; then
            CXX_BIN="$candidate"
            break
        fi
    done
fi
if [ -z "$CXX_BIN" ] || ! command -v "$CXX_BIN" >/dev/null 2>&1; then
    echo "C++ compiler not found. Install g++ or clang++, or set CXX / pass --cxx <compiler>." >&2
    exit 1
fi

mkdir -p "$OUT_DIR"
OBJ_DIR=$(mktemp -d "$OUT_DIR/.obj-linux.XXXXXX")
trap 'rm -rf "$OBJ_DIR"' EXIT INT TERM

COMMON_FLAGS="-std=c++17 -fPIC -fvisibility=hidden -fno-exceptions -fno-rtti -fno-fast-math -ffp-contract=off -pthread -Wall"
if [ "$DEBUG_BUILD" -eq 1 ]; then
    OPT_FLAGS="-O0 -g"
else
    OPT_FLAGS="-O2 -DNDEBUG"
fi

# Compile every .cpp in sorted order; *_avx2.cpp gets -mavx2 -mfma, all others get -msse2.
set --
for f in "$SRC_DIR"/*.cpp; do
    [ -f "$f" ] || continue
    base=$(basename "$f" .cpp)
    obj="$OBJ_DIR/$base.o"
    case "$base" in
        *_avx2) ISA_FLAGS="-mavx2 -mfma" ;;
        *) ISA_FLAGS="-msse2" ;;
    esac
    # shellcheck disable=SC2086
    "$CXX_BIN" $COMMON_FLAGS $OPT_FLAGS $ISA_FLAGS -c "$f" -o "$obj"
    set -- "$@" "$obj"
done

if [ $# -eq 0 ]; then
    echo "No .cpp files found in $SRC_DIR" >&2
    exit 1
fi

"$CXX_BIN" -shared -fPIC -pthread "$@" -o "$SO_PATH" -lm

PYTHON_BIN=""
for p in python3 python; do
    if command -v "$p" >/dev/null 2>&1 && "$p" -c "import sys" >/dev/null 2>&1; then
        PYTHON_BIN="$p"
        break
    fi
done
if [ -z "$PYTHON_BIN" ]; then
    echo "python3 is required to write libdsff_accel.build.json" >&2
    exit 1
fi

"$PYTHON_BIN" - "$SCRIPT_DIR" "$SO_PATH" <<'PY'
import hashlib, json, re, sys
from pathlib import Path

root = Path(sys.argv[1])
so_path = Path(sys.argv[2])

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
for path in [*src_files, root / "build-linux.sh"]:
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

stamp = {
    "sources": digest.hexdigest(),
    "sha256": sha256,
    "abi": abi,
    "platform": "linux_x86_64",
}
stamp_file = so_path.with_name("libdsff_accel.build.json")
stamp_file.write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")
print(f"built {so_path} ({so_path.stat().st_size} bytes, linux_x86_64, SHA-256 {sha256})")
PY
