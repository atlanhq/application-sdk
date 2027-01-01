#!/bin/sh
# Entrypoint script for Application SDK containers.
#
# Starts daprd (DAPR runtime) directly alongside the Python application,
# giving full control over graceful shutdown behaviour.
#
# Why daprd directly instead of `dapr run`:
#   `dapr run` is a CLI convenience wrapper that starts daprd internally but
#   does NOT expose --dapr-graceful-shutdown-seconds. We need this flag so
#   daprd waits long enough for in-flight Python (Temporal) activities to
#   complete when KEDA scales the pod to zero. Calling daprd directly exposes
#   all daprd flags.
#
# Environment variables (all optional, with sensible defaults):
#   The base image's Dockerfile ENV owns the defaults for every DAPR_* variable
#   it sets, so inside the image the fallbacks below never fire. They repeat the
#   Dockerfile values only so the script behaves the same when run outside the
#   image; tests/unit/test_entrypoint_sh.py fails if the two drift apart.
#   DAPR_APP_ID          - DAPR application ID (default: app)
#   DAPR_APP_PORT        - Application port DAPR connects to (default: 8000)
#   DAPR_HTTP_PORT       - DAPR HTTP API port (default: 3500)
#   DAPR_GRPC_PORT       - DAPR gRPC API port (default: 50001)
#   DAPR_INTERNAL_GRPC_PORT - DAPR internal gRPC API port (default: DAPR_GRPC_PORT + 1,
#                             i.e. 50002). Must differ from the other daprd ports.
#   DAPR_COMPONENTS_PATH - Path to DAPR component YAML files (default: /app/components)
#   DAPR_LOG_LEVEL                  - DAPR log level (default: info)
#   DAPR_METRICS_PORT               - Port for daprd Prometheus metrics (default: 3100)
#   DAPR_MAX_BODY_SIZE              - Max request body size passed to daprd as
#                                     --max-request-body-size (default: 1024Mi)
#   DAPR_SCHEDULER_HOST_ADDRESS     - DAPR scheduler address (default: empty = disabled)
#   DAPR_GRACEFUL_SHUTDOWN_SECONDS  - How long daprd waits for in-flight requests after
#                                     receiving SIGTERM (default: 3600). daprd is only
#                                     signalled once the Python app has exited, so in
#                                     practice DAPR_STOP_TIMEOUT_SECONDS bounds it.
#   DAPR_STOP_TIMEOUT_SECONDS       - How long to wait for daprd to exit once the Python
#                                     app has exited, before killing it (default: 30).
#                                     The app's shutdown budget (ATLAN_SHUTDOWN_GRACE_SECONDS)
#                                     keeps up to 30s of the pod grace for this step.
#   DAPR_RESTART_BACKOFF_SECONDS    - Backoff step before restarting daprd when it dies
#                                     while the app is running: the nth restart in a row
#                                     waits n times this many seconds, capped at 60s
#                                     (default: 5). daprd is restarted for as long as the
#                                     app runs, shutdown drain included; the container is
#                                     never restarted for it.
#
# Listen addresses (fixed, not configurable):
#   daprd's HTTP API, gRPC API and internal gRPC API bind to 127.0.0.1 only.
#   The app is the only client and reaches them over loopback; on the pod IP
#   they would hand any workload in the cluster the pod's secret stores and
#   storage identity, with no auth in front. Metrics keep daprd's default
#   (0.0.0.0) so Prometheus can still scrape them.
#   [::1] is deliberately not listed: with IPv6 disabled in the pod, daprd
#   1.18 fails that bind and its HTTP API never serves. The SDK connects to
#   http://localhost:<port>, which falls back from ::1 to 127.0.0.1.

set -eu

# ---------------------------------------------------------------------------
# Configuration with defaults — exported so Python child process can read them
# ---------------------------------------------------------------------------
export DAPR_APP_ID="${DAPR_APP_ID:-app}"
export DAPR_APP_PORT="${DAPR_APP_PORT:-8000}"
export DAPR_HTTP_PORT="${DAPR_HTTP_PORT:-3500}"
export DAPR_GRPC_PORT="${DAPR_GRPC_PORT:-50001}"
# Pinned so daprd never picks it: unset, daprd derives it from the pod's
# hostname and can land on DAPR_GRPC_PORT, which makes daprd exit with
# "bind: address already in use" (dapr v1.18.4, checked 2026-10-07).
# Defaults to the port after DAPR_GRPC_PORT (50001/50002, Dapr's Kubernetes
# sidecar pair), so overriding only DAPR_GRPC_PORT cannot make them collide.
export DAPR_INTERNAL_GRPC_PORT="${DAPR_INTERNAL_GRPC_PORT:-$((DAPR_GRPC_PORT + 1))}"
export DAPR_COMPONENTS_PATH="${DAPR_COMPONENTS_PATH:-/app/components}"
export DAPR_LOG_LEVEL="${DAPR_LOG_LEVEL:-info}"
export DAPR_METRICS_PORT="${DAPR_METRICS_PORT:-3100}"
export DAPR_MAX_BODY_SIZE="${DAPR_MAX_BODY_SIZE:-1024Mi}"
export DAPR_SCHEDULER_HOST_ADDRESS="${DAPR_SCHEDULER_HOST_ADDRESS:-}"
# How long daprd waits for in-flight requests to complete after receiving SIGTERM.
# daprd is signalled only after the Python app exits (see forward_signal), and
# DAPR_STOP_TIMEOUT_SECONDS then caps the wait, so this never extends shutdown.
export DAPR_GRACEFUL_SHUTDOWN_SECONDS="${DAPR_GRACEFUL_SHUTDOWN_SECONDS:-3600}"
DAPR_STOP_TIMEOUT_SECONDS="${DAPR_STOP_TIMEOUT_SECONDS:-30}"
# Backoff step before restarting daprd when it dies while the app runs: the nth
# restart in a row waits n * step seconds, capped at DAPRD_MAX_BACKOFF_SECONDS.
# See supervise_daprd.
DAPR_RESTART_BACKOFF_SECONDS="${DAPR_RESTART_BACKOFF_SECONDS:-5}"
require_non_negative_int() {
    case "$2" in
        # A leading zero would make $((...)) read the value as octal.
        '' | *[!0-9]* | 0?*)
            echo "[entrypoint] ERROR: $1=$2 is not a non-negative integer without leading zeros" >&2
            exit 1
            ;;
    esac
}
require_non_negative_int DAPR_RESTART_BACKOFF_SECONDS "${DAPR_RESTART_BACKOFF_SECONDS}"

# daprd binds the internal port first, so a clash kills its API server ~10s
# later while the app keeps running. Fail here instead, with the cause.
for _port in "${DAPR_GRPC_PORT}" "${DAPR_HTTP_PORT}" "${DAPR_METRICS_PORT}"; do
    if [ "${DAPR_INTERNAL_GRPC_PORT}" = "${_port}" ]; then
        echo "[entrypoint] ERROR: DAPR_INTERNAL_GRPC_PORT=${DAPR_INTERNAL_GRPC_PORT} clashes with another daprd port (grpc=${DAPR_GRPC_PORT}, http=${DAPR_HTTP_PORT}, metrics=${DAPR_METRICS_PORT}). Set DAPR_INTERNAL_GRPC_PORT to a free port." >&2
        exit 1
    fi
done

# PIDs managed by this script. DAPRD_PID is only set inside the daprd supervisor.
SUPERVISOR_PID=""
DAPRD_PID=""
APP_PID=""

# ---------------------------------------------------------------------------
# Signal handling — forward SIGTERM to Python first, stop daprd after it exits
# ---------------------------------------------------------------------------
# Once the app has exited, daprd has nothing left to do: inbound pub/sub and
# bindings have no app to deliver to, and the app has no outbound call in
# flight. Its graceful window must not keep the pod up.
#
# Runs in the supervisor, which owns daprd; PID 1 calls stop_supervisor.
stop_daprd() {
    kill -TERM "${DAPRD_PID}" 2>/dev/null || true
    waited=0
    while kill -0 "${DAPRD_PID}" 2>/dev/null && [ "${waited}" -lt "${DAPR_STOP_TIMEOUT_SECONDS}" ]; do
        sleep 1
        waited=$((waited + 1))
    done
    if kill -0 "${DAPRD_PID}" 2>/dev/null; then
        echo "[entrypoint] daprd still running after ${DAPR_STOP_TIMEOUT_SECONDS}s, killing it"
        kill -KILL "${DAPRD_PID}" 2>/dev/null || true
    fi
    wait "${DAPRD_PID}" 2>/dev/null || true
}

stop_supervisor() {
    kill -TERM "${SUPERVISOR_PID}" 2>/dev/null || true
    wait "${SUPERVISOR_PID}" 2>/dev/null || true
}

# A graceful stop exits 0. Exit code 3 is the app's post-drain deadline cutting
# a hung shutdown short; pass it through so it shows as the container's exit code.
POST_DRAIN_EXIT_CODE=3

forward_signal() {
    signal_exit=0
    if [ -n "${APP_PID}" ]; then
        echo "[entrypoint] Forwarding SIGTERM to Python app PID ${APP_PID}"
        kill -TERM "${APP_PID}" 2>/dev/null || true
        app_status=0
        wait "${APP_PID}" 2>/dev/null || app_status=$?
        if [ "${app_status}" -eq "${POST_DRAIN_EXIT_CODE}" ]; then
            signal_exit=${POST_DRAIN_EXIT_CODE}
        fi
    fi
    if [ -n "${SUPERVISOR_PID}" ]; then
        echo "[entrypoint] Python exited, stopping daprd"
        stop_supervisor
    fi
    exit ${signal_exit}
}

# POSIX signal names: dash rejects the SIG prefix ("bad trap").
trap forward_signal TERM INT

# ---------------------------------------------------------------------------
# Start daprd directly (not via `dapr run`)
# ---------------------------------------------------------------------------
echo "[entrypoint] Starting daprd"
echo "[entrypoint]   app-id:          ${DAPR_APP_ID}"
echo "[entrypoint]   app-port:        ${DAPR_APP_PORT}"
echo "[entrypoint]   dapr-http-port:  ${DAPR_HTTP_PORT}"
echo "[entrypoint]   dapr-grpc-port:  ${DAPR_GRPC_PORT}"
echo "[entrypoint]   dapr-internal-grpc-port: ${DAPR_INTERNAL_GRPC_PORT}"
echo "[entrypoint]   listen-address:  127.0.0.1 (HTTP, gRPC and internal gRPC APIs)"
echo "[entrypoint]   components-path: ${DAPR_COMPONENTS_PATH}"
echo "[entrypoint]   log-level:       ${DAPR_LOG_LEVEL}"
echo "[entrypoint]   metrics-port:    ${DAPR_METRICS_PORT}"
echo "[entrypoint]   max-body-size:   ${DAPR_MAX_BODY_SIZE}"
echo "[entrypoint]   graceful-shutdown-seconds: ${DAPR_GRACEFUL_SHUTDOWN_SECONDS}"

# In SDR mode (ENABLE_ATLAN_UPLOAD=true) the app runs on customer infra with no
# node-level log collector, so daprd's logs would otherwise be invisible to
# Atlan. Forward them into the SDK observability pipeline (the same path that
# reaches the central lakehouse): daprd runs under the forwarder module, which
# streams its JSON log lines to a dapr.runtime logger and forwards SIGTERM for
# graceful shutdown. On atlan-infra (ENABLE_ATLAN_UPLOAD!=true) the node-level
# filelog collector already captures daprd's stdout, so both variables expand to
# nothing and daprd is launched exactly as before.
DAPR_LOG_FORWARDER=""
DAPR_LOG_FORMAT_FLAG=""
if [ "$(echo "${ENABLE_ATLAN_UPLOAD:-false}" | tr '[:upper:]' '[:lower:]')" = "true" ]; then
    # Fail-soft on a version skew. The forwarder is daprd's PARENT process
    # (`forwarder -- daprd ...`), so if `python -m ...dapr_log_forwarder` can't
    # start, daprd never starts either — the sidecar is lost and the app can't
    # reach Dapr at all. This happens when the entrypoint (shipped in the base
    # image) is newer than the app's pinned SDK, which may not have the
    # forwarder module. Probe the import first; if it's missing, run daprd
    # directly so we lose daprd log forwarding, not the sidecar.
    if uv run --no-sync python -c 'import application_sdk.observability.dapr_log_forwarder' >/dev/null 2>&1; then
        echo "[entrypoint] SDR mode (ENABLE_ATLAN_UPLOAD=true) — forwarding daprd logs through the SDK observability pipeline"
        DAPR_LOG_FORWARDER="uv run --no-sync python -m application_sdk.observability.dapr_log_forwarder --"
        DAPR_LOG_FORMAT_FLAG="--log-as-json"
    else
        echo "[entrypoint] WARN: application_sdk.observability.dapr_log_forwarder is not importable in the installed SDK — running daprd directly without log forwarding. The base image entrypoint is likely newer than the app's pinned application-sdk; align them to restore daprd log forwarding."
    fi
fi

# A function so supervise_daprd can start daprd again with the same command line
# (forwarder included in SDR mode) after it dies.
start_daprd() {
# Intentional unquoted expansion: the forwarder prefix is empty (no-op) when the
# flag is off, and a multi-word command when on.
# shellcheck disable=SC2086
${DAPR_LOG_FORWARDER} daprd \
    --app-id "${DAPR_APP_ID}" \
    --app-port "${DAPR_APP_PORT}" \
    --dapr-http-port "${DAPR_HTTP_PORT}" \
    --dapr-grpc-port "${DAPR_GRPC_PORT}" \
    --dapr-internal-grpc-port "${DAPR_INTERNAL_GRPC_PORT}" \
    --dapr-listen-addresses 127.0.0.1 \
    --dapr-internal-grpc-listen-address 127.0.0.1 \
    --resources-path "${DAPR_COMPONENTS_PATH}" \
    --log-level "${DAPR_LOG_LEVEL}" \
    --metrics-port "${DAPR_METRICS_PORT}" \
    --max-body-size "${DAPR_MAX_BODY_SIZE}" \
    --placement-host-address "" \
    --scheduler-host-address "${DAPR_SCHEDULER_HOST_ADDRESS}" \
    --dapr-graceful-shutdown-seconds "${DAPR_GRACEFUL_SHUTDOWN_SECONDS}" \
    ${DAPR_LOG_FORMAT_FLAG} &
DAPRD_PID=$!
echo "[entrypoint] daprd started with PID ${DAPRD_PID}"
}

# Own daprd for the life of the container: start it, and start it again in place
# whenever it dies. daprd can die long after startup: a component that times out
# during init (an object-store binding behind a bad network path, say) is fatal
# to it a few seconds in. Left alone, the app keeps taking Temporal tasks with
# nothing on the Dapr port, and every credential lookup fails with
# "ConnectError: All connection attempts failed" until the pod goes away.
#
# Runs as a background subshell, so PID 1 only ever waits on the app: an app exit
# is seen at once even while daprd is in backoff, daprd is still restarted while
# the app drains after a SIGTERM, and once the app is up nothing that goes wrong
# here can end the container. PID 1 stops it with SIGTERM after the app exits.
#
# The nth restart in a row waits n * DAPR_RESTART_BACKOFF_SECONDS, capped at
# DAPRD_MAX_BACKOFF_SECONDS, so a daprd that keeps dying is retried about once a
# minute, not in a tight loop. The log line is an ERROR from restart
# DAPRD_ERROR_AFTER_RESTARTS in a row. The count resets once daprd has stayed up
# for DAPRD_STABLE_SECONDS. Dapr calls made while daprd is down can still fail;
# those rely on the SDK's and Temporal's retries.
#
# In SDR mode DAPRD_PID is the log forwarder, which exits with daprd's exit code.
DAPRD_MAX_BACKOFF_SECONDS=60
DAPRD_ERROR_AFTER_RESTARTS=4
DAPRD_STABLE_SECONDS=600
supervise_daprd() {
    trap 'if [ -n "${DAPRD_PID}" ]; then stop_daprd; fi; exit 0' TERM
    start_daprd
    sleep 0.5
    if ! kill -0 "${DAPRD_PID}" 2>/dev/null; then
        echo "[entrypoint] ERROR: daprd exited unexpectedly during startup"
        exit 1
    fi
    echo "[entrypoint] daprd started (component init may still be in progress)"
    # $$ is PID 1 here, not this subshell: tell it to launch the app.
    kill -USR1 "$$"

    daprd_restarts=0
    while :; do
        daprd_started_at=$(date +%s)
        daprd_status=0
        wait "${DAPRD_PID}" 2>/dev/null || daprd_status=$?
        if [ $(($(date +%s) - daprd_started_at)) -ge "${DAPRD_STABLE_SECONDS}" ]; then
            daprd_restarts=0
        fi
        daprd_restarts=$((daprd_restarts + 1))
        restart_delay=$((daprd_restarts * DAPR_RESTART_BACKOFF_SECONDS))
        if [ "${restart_delay}" -gt "${DAPRD_MAX_BACKOFF_SECONDS}" ]; then
            restart_delay=${DAPRD_MAX_BACKOFF_SECONDS}
        fi
        level=WARN
        if [ "${daprd_restarts}" -ge "${DAPRD_ERROR_AFTER_RESTARTS}" ]; then
            level=ERROR
        fi
        echo "[entrypoint] ${level}: daprd exited with code ${daprd_status} while the app was running; restarting it in ${restart_delay}s (restart ${daprd_restarts} in a row)" >&2
        # `sleep & wait`, not a foreground sleep, so the TERM trap fires on
        # delivery instead of after the sleep.
        sleep "${restart_delay}" &
        wait "$!" || true
        start_daprd
    done
}

# Daprd 1.14+ delays /v1.0/healthz until ALL components finish initializing.
# Slow components (S3 binding, Kubernetes secretstore) can take > 30s, which
# exceeds the pod liveness probe window — Python never starts — deadlock.
#
# Solution: start Python immediately after a tiny sleep (daprd's HTTP server
# binds in < 1s). This matches the original `dapr run` behaviour where both
# processes started simultaneously. The Python app handles transient DAPR
# errors gracefully via retries.
#
# We still abort early if daprd crashes at startup: the supervisor then exits
# without sending the USR1 that releases the app launch.
DAPRD_STARTED=0
trap 'DAPRD_STARTED=1' USR1
supervise_daprd &
SUPERVISOR_PID=$!
while [ "${DAPRD_STARTED}" -eq 0 ]; do
    if ! kill -0 "${SUPERVISOR_PID}" 2>/dev/null; then
        exit 1
    fi
    sleep 0.1
done

# ---------------------------------------------------------------------------
# Launch the Python application
# ---------------------------------------------------------------------------
echo "[entrypoint] Starting Python app"
uv run --no-sync python -m application_sdk.main "$@" &
APP_PID=$!
echo "[entrypoint] App started with PID ${APP_PID}"

# Collect the app's exit status. `|| EXIT_CODE=$?` keeps errexit from ending
# the script on a non-zero exit, so the lines below run for a failing app too.
EXIT_CODE=0
wait "${APP_PID}" || EXIT_CODE=$?

echo "[entrypoint] App exited with code ${EXIT_CODE}"
if [ "${EXIT_CODE}" -eq 137 ]; then
    echo "[entrypoint] CRITICAL: exit code 137 = SIGKILL — almost certainly an OOM kill. Check: kubectl describe pod ${K8S_POD_NAME:-<pod-name>}; kubectl get events -n ${K8S_POD_NAMESPACE:-<namespace>} --field-selector=reason=OOMKilling" >&2
fi

# Stop daprd after a clean exit (normal path — signal handler covers SIGTERM
# path). A crashed app has nothing in flight for daprd to finish, and waiting
# up to DAPR_STOP_TIMEOUT_SECONDS would only delay a crash-looping pod's
# restart; the container's exit tears daprd down instead, as it always has.
if [ "${EXIT_CODE}" -eq 0 ]; then
    echo "[entrypoint] Stopping daprd"
    stop_supervisor
else
    # Told to stop but not waited for, so it cannot restart daprd after this.
    kill -TERM "${SUPERVISOR_PID}" 2>/dev/null || true
fi

exit ${EXIT_CODE}
