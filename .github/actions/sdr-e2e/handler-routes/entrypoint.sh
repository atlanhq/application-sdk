#!/bin/sh
# The image's own entrypoint, with only its Python launch line swapped for
# launch.py, so daprd start-up and shutdown stay what the image ships.
set -eu

IMAGE_ENTRYPOINT="${SDR_E2E_IMAGE_ENTRYPOINT:-/usr/local/bin/entrypoint.sh}"
LAUNCH="python -m application_sdk.main"
DIR=$(dirname "$0")
PATCHED="${TMPDIR:-/tmp}/entrypoint-handler-routes.sh"

if ! grep -q "$LAUNCH" "$IMAGE_ENTRYPOINT"; then
    echo "[sdr-e2e] ERROR: '$LAUNCH' not found in $IMAGE_ENTRYPOINT; serve-handler-routes needs the app-runtime-base entrypoint" >&2
    exit 1
fi
sed "s#$LAUNCH#python $DIR/launch.py#" "$IMAGE_ENTRYPOINT" > "$PATCHED"
exec sh "$PATCHED" "$@"
