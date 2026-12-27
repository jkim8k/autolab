#!/usr/bin/env bash
# AutoLab unified one-line installer: autolab + autolab-p + both skills + selective tutorials (default: 1 starter) + 20-tool MCP.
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
DEFAULT_TUTORIAL="physical/01-reach-safety-sim"

CALLER="${AUTOLAB_CALLER:-owner}"
HOME_DIR="${AUTOLAB_HOME:-${HOME}/.local/share/autolab}"
BIN_DIR="${HOME}/.local/bin"
CORE_SKILL_DEST="${HOME}/.claude/skills/autolab/SKILL.md"
PHYS_SKILL_DEST="${HOME}/.claude/skills/autolab-p/SKILL.md"
TUTORIALS_DEST="${HOME_DIR}/tutorials"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --tutorials)
      [ "$#" -ge 2 ] || { echo "Error: --tutorials requires a value (default|all|non_physical|physical|none|<id,...>)" >&2; exit 2; }
      TUTORIALS_SEL="$2"; shift 2 ;;
    --tutorials=*)
      TUTORIALS_SEL="${1#*=}"; shift ;;
    -h|--help)
      echo "Usage: install.sh [--tutorials default|all|non_physical|physical|none|<id1,id2,...>]"
      echo "  Default installs 1 starter template (${DEFAULT_TUTORIAL}) + index guides."
      echo "  Install more anytime: autolab-p template list / autolab-p template install <id|non_physical|physical|all>"
      exit 0 ;;
    *)
      echo "Error: unknown argument: $1" >&2; exit 2 ;;
  esac
done

validate_selection() {
  local spec="$1"
  [ -n "$spec" ] || { echo "Error: empty --tutorials value" >&2; exit 2; }
  case "$spec" in
    default|all|non_physical|physical|none) return 0 ;;
  esac
  local IFS=','
  read -r -a parts <<< "$spec"
  for item in "${parts[@]}"; do
    if [[ ! "$item" =~ ^(non_physical|physical)/[a-z0-9][a-z0-9-]*$ ]]; then
      echo "Error: invalid tutorial template ID: '${item}' (expected non_physical/<name> or physical/<name>)" >&2
      exit 2
    fi
  done
}

validate_selection "$TUTORIALS_SEL"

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
      [ -n "$cand" ] && [ -x "$cand" ] && { MCP_BIN="$cand"; return 0; }
    done
  fi
  local py venv="${HOME_DIR}/venv"
  py="$(find_python)" || { echo "Error: Python 3.10+ (or uv) is required." >&2; exit 1; }
  echo "Installing AutoLab (core + Physical AI) into ${venv} using ${py}..."
  mkdir -p "$HOME_DIR" "$BIN_DIR"
  [ -x "${venv}/bin/python" ] || "$py" -m venv "$venv"
  # shellcheck disable=SC2086
  "${venv}/bin/pip" install --upgrade ${AUTOLAB_PIP_ARGS:-} "$PKG_SPEC"
  for name in autolab autolab-mcp autolab-p autolab-p-mcp; do
    [ -x "${venv}/bin/${name}" ] && ln -sf "${venv}/bin/${name}" "${BIN_DIR}/${name}"
  done
  MCP_BIN="${BIN_DIR}/autolab-p-mcp"
}

install_one_skill() {
  local src="$1" url="$2" dest="$3" tmp="${3}.tmp.$$"
  mkdir -p "$(dirname "$dest")"
  if [ -n "$src" ]; then cp "$src" "$tmp"; else curl -fsSL "$url" -o "$tmp"; fi
  mv "$tmp" "$dest"
}

install_tutorials() {
  if [ "${AUTOLAB_P_SKIP_TUTORIALS:-0}" = "1" ] || [ "${AUTOLAB_SKIP_TUTORIALS:-0}" = "1" ] || [ "$TUTORIALS_SEL" = "none" ]; then
    return 0
  fi
  mkdir -p "$HOME_DIR"
  local tmp_dir="${HOME_DIR}/.tutorials.tmp.$$" extract_dir="${HOME_DIR}/.extract.tmp.$$" tar_file="${HOME_DIR}/.repo.tmp.$$.tar.gz"
  rm -rf "$tmp_dir" "$extract_dir" "$tar_file"
  mkdir -p "$tmp_dir/non_physical" "$tmp_dir/physical"
  local src_tut=""
  if [ -n "$TUTORIALS_SRC" ]; then
    [ -d "$TUTORIALS_SRC" ] || { rm -rf "$tmp_dir"; echo "Error: TUTORIALS_SRC directory not found: $TUTORIALS_SRC" >&2; exit 1; }
    src_tut="$TUTORIALS_SRC"
  else
    mkdir -p "$extract_dir"
    curl -fsSL "$ARCHIVE_URL" -o "$tar_file"
    tar -xzf "$tar_file" -C "$extract_dir"
    for c in "$extract_dir"/*/tutorials; do [ -d "$c" ] && { src_tut="$c"; break; }; done
    [ -n "$src_tut" ] || { rm -rf "$tmp_dir" "$extract_dir" "$tar_file"; echo "Error: tutorials/ not found in $ARCHIVE_URL" >&2; exit 1; }
  fi

  for idx in README.md non_physical/README.md physical/README.md; do
    [ -f "${src_tut}/${idx}" ] && cp "${src_tut}/${idx}" "${tmp_dir}/${idx}"
  done

  local -a wanted=()
  case "$TUTORIALS_SEL" in
    default)
      wanted=("$DEFAULT_TUTORIAL") ;;
    all)
      for cat in non_physical physical; do
        for mf in "${src_tut}/${cat}"/*/template.yaml; do
          [ -f "$mf" ] || continue
          wanted+=("${cat}/$(basename "$(dirname "$mf")")")
        done
      done ;;
    non_physical|physical)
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
      rm -rf "$tmp_dir" "$extract_dir" "$tar_file"
      echo "Error: unknown tutorial template: ${id}" >&2
      exit 1
    fi
    cp -R "${src_tut}/${id}" "${tmp_dir}/${id}"
    installed+=("$id")
  done

  rm -rf "$extract_dir" "$tar_file" "${tmp_dir}"/*/pools "${tmp_dir}"/*/*/pools "$TUTORIALS_DEST"
  mv "$tmp_dir" "$TUTORIALS_DEST"
  TUTORIALS_INSTALLED=1
  TUTORIALS_COUNT="${#installed[@]}"
  TUTORIALS_LIST="$(IFS=','; echo "${installed[*]}")"
}

register_claude_mcp() {
  [ "${AUTOLAB_P_SKIP_CLAUDE:-0}" = "1" ] || [ "${AUTOLAB_SKIP_CLAUDE:-0}" = "1" ] && return 0
  if command -v claude >/dev/null 2>&1; then
    claude mcp remove -s user autolab-p >/dev/null 2>&1 || true
    claude mcp add -s user autolab-p -- "$MCP_BIN" --caller "$CALLER"
    CLAUDE_REGISTERED=1
  fi
}

MCP_BIN="" CLAUDE_REGISTERED=0 TUTORIALS_INSTALLED=0 TUTORIALS_COUNT=0 TUTORIALS_LIST=""
install_pkg
install_one_skill "$CORE_SKILL_SRC" "$CORE_SKILL_URL" "$CORE_SKILL_DEST"
install_one_skill "$PHYS_SKILL_SRC" "$PHYS_SKILL_URL" "$PHYS_SKILL_DEST"
install_tutorials
register_claude_mcp

echo ""
echo "AutoLab setup complete:"
echo "  - Binaries : ${MCP_BIN%/*}/{autolab,autolab-mcp,autolab-p,autolab-p-mcp}"
echo "  - Skills   : ${CORE_SKILL_DEST}, ${PHYS_SKILL_DEST}"
if [ "$TUTORIALS_INSTALLED" = "1" ]; then
  echo "  - Tutorials: ${TUTORIALS_DEST} (${TUTORIALS_COUNT} installed: ${TUTORIALS_LIST})"
else
  echo "  - Tutorials: none installed"
fi
echo "               Install more anytime: autolab-p template list / autolab-p template install <id|non_physical|physical|all>"
if [ "$CLAUDE_REGISTERED" = "1" ]; then
  echo "  - Claude   : MCP server 'autolab-p' registered (20 tools, user scope)"
  echo "               (if upgrading from an older 'autolab' MCP entry, optionally run: claude mcp remove -s user autolab)"
else
  echo "  - Claude   : 'claude' CLI not found; after installing Claude Code, run:"
  echo "               claude mcp add -s user autolab-p -- ${MCP_BIN} --caller ${CALLER}"
fi
case ":${PATH}:" in *":${MCP_BIN%/*}:"*) ;; *) echo "  - PATH tip : add 'export PATH=\"${MCP_BIN%/*}:\$PATH\"' to your shell profile for 'autolab-p ui'" ;; esac
echo ""
echo "Next (terminal): run 'autolab-p pool init' and 'autolab-p template list' (or README Quick Start)."
echo "Next (Claude)  : \"Set up AutoLab on this machine and copy physical/01-reach-safety-sim into ./my-sim\""
