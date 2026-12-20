#!/usr/bin/env bash
# Reproducible build of the Emscripten WASM XMA1/XMA2 decoder (FFmpeg libavcodec).
#
# Fetches and verifies pinned FFmpeg n5.1.6 source into out/xma-wasm/src/, builds a
# stripped single-threaded libavcodec + libavutil (xma1/xma2 decoders only), and links
# tools/xma-wasm/xma_wasm.c into out/xma-wasm/xma_wasm.{mjs,wasm}.
#
# Requirements:
#   - Emscripten 5.0.3 (auto-detected from out/emsdk or $EMSDK / PATH)
#   - bash, tar, make (or mingw32-make on Windows Git Bash), curl, sha256sum (or python3)
set -euo pipefail

FFMPEG_TAG="n5.1.6"
FFMPEG_URL="https://github.com/FFmpeg/FFmpeg/archive/refs/tags/${FFMPEG_TAG}.tar.gz"
FFMPEG_SHA256="f428a08942b609cd9dfc3faab610db809705eed908c0c9b5d0fcbe70eb3134aa"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
OUT_DIR="${REPO_ROOT}/out/xma-wasm"
SRC_DIR="${OUT_DIR}/src"
TARBALL="${SRC_DIR}/ffmpeg-${FFMPEG_TAG}.tar.gz"
FFMPEG_SRC="${SRC_DIR}/ffmpeg-${FFMPEG_TAG}"
FFMPEG_BUILD="${OUT_DIR}/build-ffmpeg"
SHIM_BIN="${OUT_DIR}/bin"
JOBS="${JOBS:-4}"

EMSDK_DIR="${EMSDK:-${REPO_ROOT}/out/emsdk}"

# Activate local out/emsdk if emcc is not already on PATH.
if ! command -v emcc >/dev/null 2>&1; then
  EM_DIR="${EMSDK_DIR}/upstream/emscripten"
  EM_LLVM_BIN="${EMSDK_DIR}/upstream/bin"
  if [[ -d "${EM_DIR}" ]]; then
    EM_PY="$(find "${EMSDK_DIR}/python" -maxdepth 2 -type f \( -name python.exe -o -name python3 \) 2>/dev/null | head -n 1 || true)"
    EM_NODE="$(find "${EMSDK_DIR}/node" -maxdepth 3 -type f \( -name node.exe -o -name node \) 2>/dev/null | head -n 1 || true)"
    if [[ -n "${EM_PY}" ]]; then
      export EMSDK_PYTHON="${EM_PY}"
    fi
    if [[ -n "${EM_NODE}" ]]; then
      export EMSDK_NODE="${EM_NODE}"
    fi
    export EMSDK="${EMSDK_DIR}"
    export EM_CONFIG="${EMSDK_DIR}/.emscripten"

    if [[ -x "${EM_DIR}/emcc" ]]; then
      export PATH="${EM_DIR}:${EM_LLVM_BIN}:${EMSDK_DIR}:${PATH}"
    elif [[ -f "${EM_DIR}/emcc.py" ]]; then
      mkdir -p "${SHIM_BIN}"
      PY_EXEC="${EMSDK_PYTHON:-python3}"
      for tool in emcc em++ emar emranlib; do
        cat > "${SHIM_BIN}/${tool}" <<EOF
#!/usr/bin/env bash
exec "${PY_EXEC}" "${EM_DIR}/${tool}.py" "\$@"
EOF
        chmod +x "${SHIM_BIN}/${tool}"
      done
      export PATH="${SHIM_BIN}:${EM_LLVM_BIN}:${EM_DIR}:${EMSDK_DIR}:${PATH}"
    fi
  elif [[ -f "${EMSDK_DIR}/emsdk_env.sh" ]]; then
    # shellcheck disable=SC1091
    source "${EMSDK_DIR}/emsdk_env.sh" >/dev/null
  fi
fi

if ! command -v emcc >/dev/null 2>&1; then
  echo "error: emcc not found (install emsdk 5.0.3 into out/emsdk or activate EMSDK)" >&2
  exit 1
fi

echo "Using $(emcc --version | head -n 1)"

NM_BIN="llvm-nm"
if ! command -v "${NM_BIN}" >/dev/null 2>&1; then
  NM_BIN="nm"
fi

MAKE_BIN="${MAKE_BIN:-}"
if [[ -z "${MAKE_BIN}" ]]; then
  if command -v make >/dev/null 2>&1; then
    MAKE_BIN="make"
  elif command -v mingw32-make >/dev/null 2>&1; then
    MAKE_BIN="mingw32-make"
  else
    echo "error: neither make nor mingw32-make found on PATH" >&2
    exit 1
  fi
fi

mkdir -p "${SRC_DIR}" "${FFMPEG_BUILD}"

if [[ ! -f "${TARBALL}" ]]; then
  echo "Fetching FFmpeg ${FFMPEG_TAG} from ${FFMPEG_URL}..."
  curl -fsSL "${FFMPEG_URL}" -o "${TARBALL}.tmp"
  mv "${TARBALL}.tmp" "${TARBALL}"
fi

verify_sha256() {
  local file="$1" expected="$2" actual=""
  if command -v sha256sum >/dev/null 2>&1; then
    actual="$(sha256sum "${file}" | awk '{print tolower($1)}')"
  elif command -v shasum >/dev/null 2>&1; then
    actual="$(shasum -a 256 "${file}" | awk '{print tolower($1)}')"
  else
    local py_cmd="${EMSDK_PYTHON:-python3}"
    actual="$("${py_cmd}" -c "import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" "${file}")"
  fi
  if [[ "${actual}" != "${expected}" ]]; then
    echo "error: SHA-256 mismatch for ${file}" >&2
    echo "  expected: ${expected}" >&2
    echo "  actual:   ${actual}" >&2
    exit 1
  fi
}

verify_sha256 "${TARBALL}" "${FFMPEG_SHA256}"
echo "Verified ${TARBALL} (SHA-256 ${FFMPEG_SHA256})"

if [[ ! -f "${FFMPEG_SRC}/configure" ]]; then
  echo "Extracting FFmpeg ${FFMPEG_TAG}..."
  rm -rf "${FFMPEG_SRC}"
  mkdir -p "${FFMPEG_SRC}"
  tar -xzf "${TARBALL}" --strip-components=1 -C "${FFMPEG_SRC}"
fi

if [[ ! -f "${FFMPEG_BUILD}/libavcodec/libavcodec.a" || ! -f "${FFMPEG_BUILD}/libavutil/libavutil.a" ]]; then
  pushd "${FFMPEG_BUILD}" >/dev/null
  if [[ ! -f "ffbuild/config.mak" ]]; then
    echo "Configuring stripped FFmpeg ${FFMPEG_TAG} (xma1/xma2 only)..."
    "${FFMPEG_SRC}/configure" \
      --target-os=none \
      --arch=c \
      --enable-cross-compile \
      --disable-x86asm \
      --disable-inline-asm \
      --disable-asm \
      --disable-stripping \
      --disable-programs \
      --disable-doc \
      --disable-debug \
      --disable-runtime-cpudetect \
      --disable-autodetect \
      --disable-iconv \
      --disable-network \
      --disable-pthreads \
      --disable-w32threads \
      --disable-os2threads \
      --disable-avdevice \
      --disable-avformat \
      --disable-swresample \
      --disable-swscale \
      --disable-postproc \
      --disable-avfilter \
      --disable-everything \
      --enable-avcodec \
      --enable-avutil \
      --enable-decoder=xma1,xma2 \
      --nm="${NM_BIN}" \
      --ar="emar" \
      --ranlib="emranlib" \
      --cc="emcc" \
      --cxx="em++" \
      --objcc="emcc" \
      --dep-cc="emcc" \
      --extra-cflags="-O3 -msimd128 -flto -mnontrapping-fptoint" \
      --extra-ldflags="-flto"
  fi

  # FFmpeg configure canonicalises SRC_PATH with POSIX `pwd` (e.g. /c/Users/... under Git Bash),
  # which native Win32 mingw32-make cannot open. Rewrite to the relative source path.
  if [[ "${MAKE_BIN}" == "mingw32-make" ]]; then
    sed -i "s|${FFMPEG_SRC}|../src/ffmpeg-${FFMPEG_TAG}|g" Makefile ffbuild/config.mak
  fi

  echo "Building libavcodec.a and libavutil.a (-j${JOBS})..."
  "${MAKE_BIN}" -j"${JOBS}" libavcodec/libavcodec.a libavutil/libavutil.a
  popd >/dev/null
fi

echo "Linking xma_wasm.mjs + xma_wasm.wasm..."
emcc -O3 -msimd128 -flto -mnontrapping-fptoint \
  -I"${FFMPEG_BUILD}" \
  -I"${FFMPEG_SRC}" \
  "${SCRIPT_DIR}/xma_wasm.c" \
  "${FFMPEG_BUILD}/libavcodec/libavcodec.a" \
  "${FFMPEG_BUILD}/libavutil/libavutil.a" \
  -sMODULARIZE=1 \
  -sEXPORT_ES6=1 \
  -sENVIRONMENT=web,worker,node \
  -sALLOW_MEMORY_GROWTH=1 \
  -sINITIAL_MEMORY=16777216 \
  -sSTACK_SIZE=1048576 \
  -sEXPORTED_FUNCTIONS='["_xma_alloc","_xma_free","_xma_decode_subsong_wav"]' \
  -sEXPORTED_RUNTIME_METHODS='["HEAPU8","HEAPU32"]' \
  -o "${OUT_DIR}/xma_wasm.mjs"

ls -lh "${OUT_DIR}/xma_wasm.mjs" "${OUT_DIR}/xma_wasm.wasm"
