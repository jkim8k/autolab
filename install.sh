#!/usr/bin/env bash
# AutoLab unified one-line installer: autolab + autolab-p + both skills + 11 tutorials + 20-tool MCP.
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

CALLER="${AUTOLAB_CALLER:-owner}"
HOME_DIR="${AUTOLAB_HOME:-${HOME}/.local/share/autolab}"
BIN_DIR="${HOME}/.local/bin"
CORE_SKILL_DEST="${HOME}/.claude/skills/autolab/SKILL.md"
PHYS_SKILL_DEST="${HOME}/.claude/skills/autolab-p/SKILL.md"
TUTORIALS_DEST="${HOME_DIR}/tutorials"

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
  [ "${AUTOLAB_P_SKIP_TUTORIALS:-0}" = "1" ] || [ "${AUTOLAB_SKIP_TUTORIALS:-0}" = "1" ] && return 0
  mkdir -p "$HOME_DIR"
  local tmp_dir="${HOME_DIR}/.tutorials.tmp.$$" extract_dir="${HOME_DIR}/.extract.tmp.$$" tar_file="${HOME_DIR}/.repo.tmp.$$.tar.gz"
  rm -rf "$tmp_dir" "$extract_dir" "$tar_file"
  mkdir -p "$tmp_dir"
  if [ -n "$TUTORIALS_SRC" ]; then
    [ -d "$TUTORIALS_SRC" ] || { rm -rf "$tmp_dir"; echo "Error: TUTORIALS_SRC directory not found: $TUTORIALS_SRC" >&2; exit 1; }
    cp -R "${TUTORIALS_SRC}/." "$tmp_dir/"
  else
    mkdir -p "$extract_dir"
    curl -fsSL "$ARCHIVE_URL" -o "$tar_file"
    tar -xzf "$tar_file" -C "$extract_dir"
    local src_tut=""
    for c in "$extract_dir"/*/tutorials; do [ -d "$c" ] && { src_tut="$c"; break; }; done
    [ -n "$src_tut" ] || { rm -rf "$tmp_dir" "$extract_dir" "$tar_file"; echo "Error: tutorials/ not found in $ARCHIVE_URL" >&2; exit 1; }
    cp -R "${src_tut}/." "$tmp_dir/"
    rm -rf "$extract_dir" "$tar_file"
  fi
  rm -rf "${tmp_dir}"/*/pools "${tmp_dir}"/*/*/pools "$TUTORIALS_DEST"
  mv "$tmp_dir" "$TUTORIALS_DEST"
  TUTORIALS_INSTALLED=1
}

register_claude_mcp() {
  [ "${AUTOLAB_P_SKIP_CLAUDE:-0}" = "1" ] || [ "${AUTOLAB_SKIP_CLAUDE:-0}" = "1" ] && return 0
  if command -v claude >/dev/null 2>&1; then
    claude mcp remove -s user autolab-p >/dev/null 2>&1 || true
    claude mcp add -s user autolab-p -- "$MCP_BIN" --caller "$CALLER"
    CLAUDE_REGISTERED=1
  fi
}

MCP_BIN="" CLAUDE_REGISTERED=0 TUTORIALS_INSTALLED=0
install_pkg
install_one_skill "$CORE_SKILL_SRC" "$CORE_SKILL_URL" "$CORE_SKILL_DEST"
install_one_skill "$PHYS_SKILL_SRC" "$PHYS_SKILL_URL" "$PHYS_SKILL_DEST"
install_tutorials
register_claude_mcp

echo ""
echo "AutoLab setup complete:"
echo "  - Binaries : ${MCP_BIN%/*}/{autolab,autolab-mcp,autolab-p,autolab-p-mcp}"
echo "  - Skills   : ${CORE_SKILL_DEST}, ${PHYS_SKILL_DEST}"
[ "$TUTORIALS_INSTALLED" = "1" ] && echo "  - Tutorials: ${TUTORIALS_DEST}/{non_physical,physical} (11 modular templates)"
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
