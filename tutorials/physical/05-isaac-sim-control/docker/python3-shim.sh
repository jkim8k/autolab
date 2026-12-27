#!/usr/bin/env bash
# AutoLab sandbox shim for Isaac Sim containers:
# AutoLab runs container stages with:
#   docker run --network none --cap-drop ALL --security-opt no-new-privileges \
#     --user uid:gid --entrypoint timeout <image> -k 10 <sec> python3 -I -B <entry>
# Passing -I (isolated mode) strips PYTHONPATH set by /isaac-sim/setup_python_env.sh,
# and arbitrary non-root uids need writable /tmp directories for Kit caches/logs.
set -euo pipefail

RUN_TMP="/tmp/autolab-isaac-$$"
export HOME="${RUN_TMP}/home"
export XDG_CACHE_HOME="${RUN_TMP}/cache"
export XDG_DATA_HOME="${RUN_TMP}/data"
export XDG_CONFIG_HOME="${RUN_TMP}/config"
export CARB_LOG_DIR="${RUN_TMP}/logs"
export OMNI_USER_DATA_DIR="${RUN_TMP}/omni-data"
export OMNI_CACHE_DIR="${RUN_TMP}/omni-cache"
export OMNI_KIT_ACCEPT_EULA="${OMNI_KIT_ACCEPT_EULA:-YES}"
export ACCEPT_EULA="${ACCEPT_EULA:-Y}"
export PRIVACY_CONSENT="${PRIVACY_CONSENT:-Y}"
mkdir -p "$HOME" "$XDG_CACHE_HOME" "$XDG_DATA_HOME" "$XDG_CONFIG_HOME" \
         "$CARB_LOG_DIR" "$OMNI_USER_DATA_DIR" "$OMNI_CACHE_DIR"

filtered=()
for arg in "$@"; do
  if [ "$arg" = "-I" ]; then
    continue
  fi
  filtered+=("$arg")
done

exec /isaac-sim/python.sh "${filtered[@]}"
