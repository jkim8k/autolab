#!/usr/bin/env bash
# AutoLab unified one-line installer (MITNC-1.0): autolab + autolab-p + autolab-chimera + auto pool init + Codex/Gemini CLI skills & dual MCP (43 + 12 tools) + 50/50 tutorials.
set -euo pipefail

REPO_URL="${AUTOLAB_P_REPO_URL:-https://github.com/jkim8k/autolab.git}"
REF="${AUTOLAB_P_REF:-main}"
PKG_SPEC="${AUTOLAB_P_SPEC:-${AUTOLAB_SPEC:-git+${REPO_URL}@${REF}}}"
RAW_BASE="https://raw.githubusercontent.com/jkim8k/autolab/${REF}"
CORE_SKILL_URL="${AUTOLAB_SKILL_URL:-${RAW_BASE}/skills/autolab/SKILL.md}"
PHYS_SKILL_URL="${AUTOLAB_P_SKILL_URL:-${RAW_BASE}/skills/autolab-p/SKILL.md}"
ARCHIVE_URL="${AUTOLAB_P_ARCHIVE_URL:-${AUTOLAB_ARCHIVE_URL:-https://github.com/jkim8k/autolab/archive/${REF}.tar.gz}}"
CORE_SKILL_SRC="${AUTOLAB_SKILL_SRC:-}"
PHYS_SKILL_SRC="${AUTOLAB_P_SKILL_SRC:-}"
TUTORIALS_SRC="${AUTOLAB_P_TUTORIALS_SRC:-${AUTOLAB_TUTORIALS_SRC:-}}"
TUTORIALS_SEL="${AUTOLAB_TUTORIALS:-${AUTOLAB_P_TUTORIALS:-default}}"
TUTORIALS_EXPLICIT=0
if [ -n "${AUTOLAB_TUTORIALS:-${AUTOLAB_P_TUTORIALS:-}}" ] && [ "$TUTORIALS_SEL" != "default" ]; then
  TUTORIALS_EXPLICIT=1
fi
DEFAULT_TUTORIALS=("starters/03-reach-safety-sim" "benchmarks/01-swe-agent-harness" "benchmarks/05-astra-robodojo-isaac-bench")

CALLER="${AUTOLAB_CALLER:-owner}"
HOME_DIR="${AUTOLAB_HOME:-${HOME}/.local/share/autolab}"
BIN_DIR="${HOME}/.local/bin"
CODEX_CORE_SKILL="${HOME}/.codex/skills/autolab/SKILL.md"
CODEX_PHYS_SKILL="${HOME}/.codex/skills/autolab-p/SKILL.md"
GEMINI_CORE_SKILL="${HOME}/.gemini/skills/autolab/SKILL.md"
GEMINI_PHYS_SKILL="${HOME}/.gemini/skills/autolab-p/SKILL.md"
TUTORIALS_DEST="${HOME_DIR}/tutorials"

_TMP_PATHS=()
cleanup_tmp() {
  local p
  for p in "${_TMP_PATHS[@]+"${_TMP_PATHS[@]}"}"; do
    [ -n "$p" ] && rm -rf "$p"
  done
}

validate_selection() {
  local spec="$1"
  [ -n "$spec" ] || { echo "Error: empty --tutorials value" >&2; exit 2; }
  case "$spec" in
    default|all|starters|benchmarks|none) return 0 ;;
  esac
  local IFS=','
  read -r -a parts <<< "$spec"
  for item in "${parts[@]}"; do
    if [[ ! "$item" =~ ^(starters|benchmarks)/[a-z0-9][a-z0-9-]*$ ]]; then
      echo "Error: invalid tutorial template ID: '${item}' (expected starters/<name> or benchmarks/<name>)" >&2
      exit 2
    fi
  done
}

find_python() {
  for py in python3 python3.13 python3.12 python3.11 python3.10; do
    command -v "$py" >/dev/null 2>&1 || continue
    "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1 && { command -v "$py"; return 0; }
  done
  return 1
}

install_pkg() {
  if command -v uv >/dev/null 2>&1 && [ "${AUTOLAB_FORCE_VENV:-0}" != "1" ]; then
    echo "Installing AutoLab (core + Physical AI) using uv..."
    uv tool install --force "$PKG_SPEC"
    local uv_bin; uv_bin="$(uv tool dir --bin 2>/dev/null || true)"
    for cand in "${uv_bin}/autolab-p-mcp" "${BIN_DIR}/autolab-p-mcp" "$(command -v autolab-p-mcp 2>/dev/null || true)"; do
      [ -n "$cand" ] && [ -x "$cand" ] && { MCP_BIN="$cand"; AUTOLAB_P_BIN="${cand%-mcp}"; CHIMERA_MCP_BIN="${cand%/*}/autolab-chimera-mcp"; return 0; }
    done
  fi
  local py venv="${HOME_DIR}/venv"
  py="$(find_python)" || { echo "Error: Python 3.10+ (or uv) is required." >&2; exit 1; }
  echo "Installing AutoLab (core + Physical AI) into ${venv} using ${py}..."
  mkdir -p "$HOME_DIR" "$BIN_DIR"
  if [ ! -x "${venv}/bin/python" ] || [ ! -x "${venv}/bin/pip" ]; then
    rm -rf "$venv"
    if ! "$py" -m venv "$venv"; then
      rm -rf "$venv"
      echo "Error: failed to create Python virtualenv at ${venv}" >&2
      exit 1
    fi
  fi
  # shellcheck disable=SC2086
  "${venv}/bin/python" -m pip install --upgrade ${AUTOLAB_PIP_ARGS:-} "$PKG_SPEC"
  for name in autolab autolab-mcp autolab-p autolab-p-mcp autolab-chimera autolab-chimera-mcp; do
    [ -x "${venv}/bin/${name}" ] && ln -sf "${venv}/bin/${name}" "${BIN_DIR}/${name}"
  done
  MCP_BIN="${BIN_DIR}/autolab-p-mcp"
  AUTOLAB_P_BIN="${BIN_DIR}/autolab-p"
  CHIMERA_MCP_BIN="${BIN_DIR}/autolab-chimera-mcp"
}

install_one_skill() {
  local src="$1" url="$2" dest="$3" tmp="${3}.tmp.$$"
  mkdir -p "$(dirname "$dest")"
  _TMP_PATHS+=("$tmp")
  if [ -n "$src" ]; then cp "$src" "$tmp"; else curl -fsSL "$url" -o "$tmp"; fi
  mv "$tmp" "$dest"
}

auto_init_pool() {
  [ "${AUTOLAB_SKIP_POOL_INIT:-0}" = "1" ] && return 0
  if [ -f "${HOME_DIR}/pool.yaml" ]; then
    POOL_STATUS="preserved (${HOME_DIR}/pool.yaml)"
    return 0
  fi
  if [ -z "$AUTOLAB_P_BIN" ] || [ ! -x "$AUTOLAB_P_BIN" ]; then
    echo "Error: autolab-p binary not found for pool init: '${AUTOLAB_P_BIN}'" >&2
    exit 1
  fi
  "$AUTOLAB_P_BIN" --home "$HOME_DIR" pool init >/dev/null
  POOL_STATUS="initialized (${HOME_DIR}/pool.yaml)"
}

install_tutorials() {
  if [ "${AUTOLAB_P_SKIP_TUTORIALS:-0}" = "1" ] || [ "${AUTOLAB_SKIP_TUTORIALS:-0}" = "1" ] || [ "$TUTORIALS_SEL" = "none" ]; then
    return 0
  fi
  mkdir -p "$HOME_DIR"
  local tmp_dir="${HOME_DIR}/.tutorials.tmp.$$" extract_dir="${HOME_DIR}/.extract.tmp.$$" tar_file="${HOME_DIR}/.repo.tmp.$$.tar.gz"
  local old_dir="${HOME_DIR}/.tutorials.old.$$"
  _TMP_PATHS+=("$tmp_dir" "$extract_dir" "$tar_file" "$old_dir")
  rm -rf "$tmp_dir" "$extract_dir" "$tar_file" "$old_dir"
  mkdir -p "$tmp_dir/starters" "$tmp_dir/benchmarks"
  local src_tut=""
  if [ -n "$TUTORIALS_SRC" ]; then
    [ -d "$TUTORIALS_SRC" ] || { echo "Error: TUTORIALS_SRC directory not found: $TUTORIALS_SRC" >&2; exit 1; }
    src_tut="$TUTORIALS_SRC"
  else
    mkdir -p "$extract_dir"
    curl -fsSL "$ARCHIVE_URL" -o "$tar_file"
    tar -xzf "$tar_file" -C "$extract_dir"
    for c in "$extract_dir"/*/tutorials; do [ -d "$c" ] && { src_tut="$c"; break; }; done
    [ -n "$src_tut" ] || { echo "Error: tutorials/ not found in $ARCHIVE_URL" >&2; exit 1; }
  fi

  for idx in README.md starters/README.md benchmarks/README.md; do
    [ -f "${src_tut}/${idx}" ] && cp "${src_tut}/${idx}" "${tmp_dir}/${idx}"
  done

  local -a wanted=()
  case "$TUTORIALS_SEL" in
    default)
      wanted=("${DEFAULT_TUTORIALS[@]}") ;;
    all)
      for cat in starters benchmarks; do
        for mf in "${src_tut}/${cat}"/*/template.yaml; do
          [ -f "$mf" ] || continue
          wanted+=("${cat}/$(basename "$(dirname "$mf")")")
        done
      done ;;
    starters|benchmarks)
      for mf in "${src_tut}/${TUTORIALS_SEL}"/*/template.yaml; do
        [ -f "$mf" ] || continue
        wanted+=("${TUTORIALS_SEL}/$(basename "$(dirname "$mf")")")
      done ;;
    *)
      local IFS=','
      read -r -a wanted <<< "$TUTORIALS_SEL" ;;
  esac

  local -a installed=()
  for id in "${wanted[@]}"; do
    local seen=0
    for prev in "${installed[@]+"${installed[@]}"}"; do [ "$prev" = "$id" ] && { seen=1; break; }; done
    [ "$seen" = "1" ] && continue
    if [ ! -d "${src_tut}/${id}" ] || [ ! -f "${src_tut}/${id}/template.yaml" ]; then
      echo "Error: unknown tutorial template: ${id}" >&2
      exit 1
    fi
    cp -R "${src_tut}/${id}" "${tmp_dir}/${id}"
    installed+=("$id")
  done

  if [ "$TUTORIALS_EXPLICIT" = "0" ] && [ "$TUTORIALS_SEL" = "default" ] && [ -d "$TUTORIALS_DEST" ]; then
    for cat in starters benchmarks; do
      for ex_mf in "${TUTORIALS_DEST}/${cat}"/*/template.yaml; do
        [ -f "$ex_mf" ] || continue
        local ex_dir ex_name
        ex_dir="$(dirname "$ex_mf")"
        ex_name="$(basename "$ex_dir")"
        if [ ! -d "${tmp_dir}/${cat}/${ex_name}" ]; then
          cp -R "$ex_dir" "${tmp_dir}/${cat}/${ex_name}"
        fi
      done
    done
  fi

  rm -rf "$extract_dir" "$tar_file" "${tmp_dir}"/*/pools "${tmp_dir}"/*/*/pools
  if [ -d "$TUTORIALS_DEST" ]; then
    mv "$TUTORIALS_DEST" "$old_dir"
  fi
  mv "$tmp_dir" "$TUTORIALS_DEST"
  rm -rf "$old_dir"
  TUTORIALS_INSTALLED=1
  TUTORIALS_COUNT="${#installed[@]}"
  TUTORIALS_LIST="$(IFS=','; echo "${installed[*]}")"
}

register_agent_mcps() {
  [ "${AUTOLAB_P_SKIP_MCP:-0}" = "1" ] || [ "${AUTOLAB_SKIP_MCP:-0}" = "1" ] && return 0
  local -a home_args=()
  [ -n "${AUTOLAB_HOME:-}" ] && home_args=(--home "$HOME_DIR")
  local CHIMERA_MCP_BIN="${CHIMERA_MCP_BIN:-${MCP_BIN%/*}/autolab-chimera-mcp}"
  if command -v codex >/dev/null 2>&1; then
    codex mcp remove autolab-p >/dev/null 2>&1 || true
    if codex mcp add autolab-p -- "$MCP_BIN" --caller "$CALLER" ${home_args[@]+"${home_args[@]}"}; then
      CODEX_STATUS="registered"
    else
      CODEX_STATUS="failed"
      echo "Warning: failed to register autolab-p MCP in Codex CLI; continuing." >&2
    fi
    codex mcp remove autolab-chimera >/dev/null 2>&1 || true
    if codex mcp add autolab-chimera -- "$CHIMERA_MCP_BIN" --caller "$CALLER" ${home_args[@]+"${home_args[@]}"}; then
      CODEX_CHIMERA_STATUS="registered"
    else
      CODEX_CHIMERA_STATUS="failed"
      echo "Warning: failed to register autolab-chimera MCP in Codex CLI; continuing." >&2
    fi
  fi
  if command -v gemini >/dev/null 2>&1; then
    gemini mcp remove autolab-p >/dev/null 2>&1 || true
    if gemini mcp add autolab-p -- "$MCP_BIN" --caller "$CALLER" ${home_args[@]+"${home_args[@]}"}; then
      GEMINI_STATUS="registered"
    else
      GEMINI_STATUS="failed"
      echo "Warning: failed to register autolab-p MCP in Gemini CLI; continuing." >&2
    fi
    gemini mcp remove autolab-chimera >/dev/null 2>&1 || true
    if gemini mcp add autolab-chimera -- "$CHIMERA_MCP_BIN" --caller "$CALLER" ${home_args[@]+"${home_args[@]}"}; then
      GEMINI_CHIMERA_STATUS="registered"
    else
      GEMINI_CHIMERA_STATUS="failed"
      echo "Warning: failed to register autolab-chimera MCP in Gemini CLI; continuing." >&2
    fi
  fi
}

main() {
  trap cleanup_tmp EXIT
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --tutorials)
        [ "$#" -ge 2 ] || { echo "Error: --tutorials requires a value (default|all|starters|benchmarks|none|<id,...>)" >&2; exit 2; }
        TUTORIALS_SEL="$2"; TUTORIALS_EXPLICIT=1; shift 2 ;;
      --tutorials=*)
        TUTORIALS_SEL="${1#*=}"; TUTORIALS_EXPLICIT=1; shift ;;
      -h|--help)
        echo "Usage: install.sh [--tutorials default|all|starters|benchmarks|none|<id1,id2,...>]"
        echo "  Default installs 3 templates (starters/03-reach-safety-sim + benchmarks/01-swe-agent-harness + benchmarks/05-astra-robodojo-isaac-bench) + auto pool init."
        echo "  Install more anytime: autolab-p template list / autolab-p template install <id|starters|benchmarks|all>"
        exit 0 ;;
      *)
        echo "Error: unknown argument: $1" >&2; exit 2 ;;
    esac
  done

  validate_selection "$TUTORIALS_SEL"

  MCP_BIN="" AUTOLAB_P_BIN="" CHIMERA_MCP_BIN="" POOL_STATUS="skipped"
  CODEX_STATUS="not_found" GEMINI_STATUS="not_found" CODEX_CHIMERA_STATUS="not_found" GEMINI_CHIMERA_STATUS="not_found"
  TUTORIALS_INSTALLED=0 TUTORIALS_COUNT=0 TUTORIALS_LIST=""
  install_pkg
  auto_init_pool
  install_one_skill "$CORE_SKILL_SRC" "$CORE_SKILL_URL" "$CODEX_CORE_SKILL"
  install_one_skill "$PHYS_SKILL_SRC" "$PHYS_SKILL_URL" "$CODEX_PHYS_SKILL"
  install_one_skill "$CORE_SKILL_SRC" "$CORE_SKILL_URL" "$GEMINI_CORE_SKILL"
  install_one_skill "$PHYS_SKILL_SRC" "$PHYS_SKILL_URL" "$GEMINI_PHYS_SKILL"
  install_tutorials
  register_agent_mcps

  echo ""
  echo "AutoLab setup complete (MIT + NO CLAUDE License / MITNC-1.0):"
  echo "  - Binaries : ${MCP_BIN%/*}/{autolab,autolab-mcp,autolab-p,autolab-p-mcp,autolab-chimera,autolab-chimera-mcp}"
  echo "  - Pool     : ${POOL_STATUS}"
  echo "  - Skills   : ~/.codex/skills/{autolab,autolab-p}/SKILL.md & ~/.gemini/skills/{autolab,autolab-p}/SKILL.md"
  if [ "$TUTORIALS_INSTALLED" = "1" ]; then
    echo "  - Tutorials: ${TUTORIALS_DEST} (${TUTORIALS_COUNT} installed: ${TUTORIALS_LIST})"
  else
    echo "  - Tutorials: none installed"
  fi
  echo "               Install more anytime: autolab-p template list / autolab-p template install <id|starters|benchmarks|all>"
  local MCP_HOME_HINT=""
  [ -n "${AUTOLAB_HOME:-}" ] && MCP_HOME_HINT=" --home \"${HOME_DIR}\""
  if [ "$CODEX_STATUS" = "registered" ] && [ "$CODEX_CHIMERA_STATUS" = "registered" ]; then
    echo "  - Codex CLI: MCP 'autolab-p' (43 tools) & 'autolab-chimera' (12 tools) registered"
  elif [ "$CODEX_STATUS" = "not_found" ]; then
    echo "  - Codex CLI: 'codex' not found; configure ~/.codex/config.toml or run:"
    echo "               codex mcp add autolab-p -- \"${MCP_BIN}\" --caller \"${CALLER}\"${MCP_HOME_HINT}"
    echo "               codex mcp add autolab-chimera -- \"${CHIMERA_MCP_BIN}\" --caller \"${CALLER}\"${MCP_HOME_HINT}"
  else
    echo "  - Codex CLI: MCP registration FAILED (autolab-p=${CODEX_STATUS}, 43 tools; autolab-chimera=${CODEX_CHIMERA_STATUS}, 12 tools); retry manually:"
    echo "               codex mcp add autolab-p -- \"${MCP_BIN}\" --caller \"${CALLER}\"${MCP_HOME_HINT}"
    echo "               codex mcp add autolab-chimera -- \"${CHIMERA_MCP_BIN}\" --caller \"${CALLER}\"${MCP_HOME_HINT}"
  fi
  if [ "$GEMINI_STATUS" = "registered" ] && [ "$GEMINI_CHIMERA_STATUS" = "registered" ]; then
    echo "  - GeminiCLI: MCP 'autolab-p' (43 tools) & 'autolab-chimera' (12 tools) registered"
  elif [ "$GEMINI_STATUS" = "not_found" ]; then
    echo "  - GeminiCLI: 'gemini' not found; configure ~/.gemini/settings.json or run:"
    echo "               gemini mcp add autolab-p -- \"${MCP_BIN}\" --caller \"${CALLER}\"${MCP_HOME_HINT}"
    echo "               gemini mcp add autolab-chimera -- \"${CHIMERA_MCP_BIN}\" --caller \"${CALLER}\"${MCP_HOME_HINT}"
  else
    echo "  - GeminiCLI: MCP registration FAILED (autolab-p=${GEMINI_STATUS}, 43 tools; autolab-chimera=${GEMINI_CHIMERA_STATUS}, 12 tools); retry manually:"
    echo "               gemini mcp add autolab-p -- \"${MCP_BIN}\" --caller \"${CALLER}\"${MCP_HOME_HINT}"
    echo "               gemini mcp add autolab-chimera -- \"${CHIMERA_MCP_BIN}\" --caller \"${CALLER}\"${MCP_HOME_HINT}"
  fi
  case ":${PATH}:" in *":${MCP_BIN%/*}:"*) ;; *) echo "  - PATH tip : add 'export PATH=\"${MCP_BIN%/*}:\$PATH\"' to your shell profile for 'autolab-p ui'" ;; esac
  echo ""
  echo "Next (AI / Codex or Gemini CLI): \"Run AutoLab setup_problem for benchmarks/01-swe-agent-harness with run_baseline=true and open Studio UI\""
  echo "Next (1-line terminal)         : autolab-p setup benchmarks/01-swe-agent-harness --run-baseline && autolab-p ui --agent --agent-mode codex"
  echo "Next (Chimera offline demo)    : autolab-chimera demo && autolab-p ui   # inspect /chimera; MCP: autolab-chimera-mcp (12 tools)"
}

main "$@"
