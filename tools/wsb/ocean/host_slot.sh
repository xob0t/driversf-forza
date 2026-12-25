#!/usr/bin/env bash
set -euo pipefail

# Pool-locked host wrapper for headless Wine + DXVK + lavapipe test runs.
# Usage: host_slot.sh <run_dir> [remote_root]
# Env:
#   DSF_OCEAN_SLOTS      number of concurrent container slots (default: 4)
#   DSF_OCEAN_LP_THREADS Mesa lavapipe thread count per container (default: 10)
#   DSF_OCEAN_IMAGE      Docker image name (default: dsfforza-wine:latest)
#   DSF_OCEAN_SHM_SIZE   Docker /dev/shm size (default: 2g)

if [ "$#" -lt 1 ]; then
  echo "usage: $0 <run_dir> [remote_root]" >&2
  exit 2
fi

RUN_DIR="$1"
REMOTE_ROOT="${2:-${DSF_OCEAN_ROOT:-/srv/dsfforza}}"
SLOTS="${DSF_OCEAN_SLOTS:-4}"
LP_THREADS="${DSF_OCEAN_LP_THREADS:-10}"
IMAGE="${DSF_OCEAN_IMAGE:-dsfforza-wine:latest}"
SHM_SIZE="${DSF_OCEAN_SHM_SIZE:-2g}"

case "$SLOTS" in
  ''|*[!0-9]*)
    echo "DSF_OCEAN_SLOTS must be a positive integer (got '$SLOTS')" >&2
    exit 2
    ;;
esac
if [ "$SLOTS" -lt 1 ]; then
  echo "DSF_OCEAN_SLOTS must be >= 1 (got '$SLOTS')" >&2
  exit 2
fi

case "$LP_THREADS" in
  ''|*[!0-9]*)
    echo "DSF_OCEAN_LP_THREADS must be a positive integer (got '$LP_THREADS')" >&2
    exit 2
    ;;
esac
if [ "$LP_THREADS" -lt 1 ]; then
  echo "DSF_OCEAN_LP_THREADS must be >= 1 (got '$LP_THREADS')" >&2
  exit 2
fi

if [ ! -d "$RUN_DIR" ]; then
  echo "run_dir not found: $RUN_DIR" >&2
  exit 2
fi
if [ ! -d "$REMOTE_ROOT" ]; then
  echo "remote_root not found: $REMOTE_ROOT" >&2
  exit 2
fi

RUN_DIR="$(cd "$RUN_DIR" && pwd)"
REMOTE_ROOT="$(cd "$REMOTE_ROOT" && pwd)"

if [ ! -f "$RUN_DIR/job.json" ]; then
  echo "job.json not found in $RUN_DIR" >&2
  exit 2
fi
if [ ! -f "$RUN_DIR/run_test.py" ]; then
  echo "run_test.py not found in $RUN_DIR" >&2
  exit 2
fi
if [ ! -d "$REMOTE_ROOT/game" ] || [ ! -d "$REMOTE_ROOT/wineprefix-base" ] || [ ! -d "$REMOTE_ROOT/profile" ]; then
  echo "remote root $REMOTE_ROOT missing game, wineprefix-base, or profile" >&2
  exit 2
fi

mkdir -p "$REMOTE_ROOT/slots" "$RUN_DIR/out"

SLOT=""
WAITED=0
while [ -z "$SLOT" ]; do
  for k in $(seq 1 "$SLOTS"); do
    LOCKFILE="$REMOTE_ROOT/slots/slot-${k}.lock"
    exec 9>>"$LOCKFILE"
    if flock -n 9; then
      SLOT="$k"
      : > "$LOCKFILE"
      printf 'pid=%s run=%s\n' "$$" "$RUN_DIR" >&9
      break
    fi
    exec 9>&-
  done
  if [ -z "$SLOT" ]; then
    if [ "$WAITED" -eq 0 ]; then
      echo "waiting for a free slot (1..${SLOTS}) under ${REMOTE_ROOT}/slots..."
    fi
    WAITED=$((WAITED + 2))
    sleep 2
  fi
done

echo "acquired slot ${SLOT}/${SLOTS} (LP_NUM_THREADS=${LP_THREADS}, image=${IMAGE})"

CONTAINER_NAME="dsfforza-slot-${SLOT}-$$"
DOCKER_PID=""
cleanup() {
  docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
  if [ -n "$DOCKER_PID" ]; then
    wait "$DOCKER_PID" >/dev/null 2>&1 || true
  fi
  rm -rf "$RUN_DIR/game" "$RUN_DIR/prefix" || true
  exec 9>&- 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

rm -rf "$RUN_DIR/game" "$RUN_DIR/prefix"
mkdir -p "$RUN_DIR/game"
cp -al "$REMOTE_ROOT/game/." "$RUN_DIR/game/"
cp -a "$REMOTE_ROOT/wineprefix-base" "$RUN_DIR/prefix"

DOCDIR="$RUN_DIR/prefix/drive_c/users/root/Documents/Ubisoft/Driver San Francisco"
mkdir -p "$DOCDIR"
cp -a "$REMOTE_ROOT/profile/." "$DOCDIR/"

EXTRA_MOUNTS=()
if [ -d "$REMOTE_ROOT/repo" ]; then
  EXTRA_MOUNTS+=(-v "$REMOTE_ROOT/repo:/remote_repo:ro")
fi
if [ -d "$REMOTE_ROOT/game" ]; then
  EXTRA_MOUNTS+=(-v "$REMOTE_ROOT/game:/remote_game:ro")
fi

docker run --rm \
  --name "$CONTAINER_NAME" \
  --shm-size="$SHM_SIZE" \
  -e "LP_NUM_THREADS=${LP_THREADS}" \
  -e "WINEPREFIX=/run_work/prefix" \
  -v "$RUN_DIR:/run_work" \
  "${EXTRA_MOUNTS[@]}" \
  "$IMAGE" \
  python3 /run_work/run_test.py /run_work/job.json &
DOCKER_PID=$!
wait "$DOCKER_PID"
