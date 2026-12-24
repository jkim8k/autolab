#!/usr/bin/env bash
# AutoLab one-line installer: installs autolab + autolab-mcp, Claude Code skill,
# and registers the AutoLab MCP server in Claude Code (user scope).
set -euo pipefail

REPO_URL="${AUTOLAB_REPO_URL:-https://github.com/jkim8k/autolab.git}"
REF="${AUTOLAB_REF:-main}"
PKG_SPEC="${AUTOLAB_SPEC:-git+${REPO_URL}@${REF}}"
SKILL_URL="${AUTOLAB_SKILL_URL:-https://raw.githubusercontent.com/jkim8k/autolab/${REF}/skills/autolab/SKILL.md}"
SKILL_SRC="${AUTOLAB_SKILL_SRC:-}"
CALLER="${AUTOLAB_CALLER:-owner}"
HOME_DIR="${AUTOLAB_HOME:-${HOME}/.local/share/autolab}"
BIN_DIR="${HOME}/.local/bin"
SKILL_DEST="${HOME}/.claude/skills/autolab/SKILL.md"

find_python() {
  for py in python3 python3.13 python3.12 python3.11 python3.10; do
    if command -v "$py" >/dev/null 2>&1; then
      if "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        command -v "$py"
        return 0
      fi
    fi
  done
  return 1
}

install_pkg() {
  if command -v uv >/dev/null 2>&1 && [ "${AUTOLAB_FORCE_VENV:-0}" != "1" ]; then
    echo "Installing AutoLab with uv..."
    uv tool install --force "$PKG_SPEC"
    local uv_bin=""
    uv_bin="$(uv tool dir --bin 2>/dev/null || true)"
    if [ -n "$uv_bin" ] && [ -x "$uv_bin/autolab-mcp" ]; then
      MCP_BIN="$uv_bin/autolab-mcp"
      return 0
    fi
    if [ -x "$BIN_DIR/autolab-mcp" ]; then
      MCP_BIN="$BIN_DIR/autolab-mcp"
      return 0
    fi
    if command -v autolab-mcp >/dev/null 2>&1; then
      MCP_BIN="$(command -v autolab-mcp)"
      return 0
    fi
  fi

  local py=""
  py="$(find_python)" || {
    echo "Error: Python 3.10+ (or uv) is required." >&2
    exit 1
  }
  local venv="${HOME_DIR}/venv"
  echo "Installing AutoLab into ${venv} using ${py}..."
  mkdir -p "$HOME_DIR" "$BIN_DIR"
  if [ ! -x "${venv}/bin/python" ]; then
    "$py" -m venv "$venv"
  fi
  if [ -n "${AUTOLAB_PIP_ARGS:-}" ]; then
    # shellcheck disable=SC2086
    "${venv}/bin/pip" install --upgrade ${AUTOLAB_PIP_ARGS} "$PKG_SPEC"
  else
    "${venv}/bin/pip" install --upgrade "$PKG_SPEC"
  fi
  ln -sf "${venv}/bin/autolab" "${BIN_DIR}/autolab"
  ln -sf "${venv}/bin/autolab-mcp" "${BIN_DIR}/autolab-mcp"
  MCP_BIN="${BIN_DIR}/autolab-mcp"
}

install_skill() {
  mkdir -p "$(dirname "$SKILL_DEST")"
  local tmp="${SKILL_DEST}.tmp.$$"
  if [ -n "$SKILL_SRC" ]; then
    cp "$SKILL_SRC" "$tmp"
  else
    curl -fsSL "$SKILL_URL" -o "$tmp"
  fi
  mv "$tmp" "$SKILL_DEST"
}

register_claude_mcp() {
  if [ "${AUTOLAB_SKIP_CLAUDE:-0}" = "1" ]; then
    return 0
  fi
  if command -v claude >/dev/null 2>&1; then
    claude mcp remove -s user autolab >/dev/null 2>&1 || true
    claude mcp add -s user autolab -- "$MCP_BIN" --caller "$CALLER"
    CLAUDE_REGISTERED=1
  else
    CLAUDE_REGISTERED=0
  fi
}

MCP_BIN=""
CLAUDE_REGISTERED=0
install_pkg
install_skill
register_claude_mcp

echo ""
echo "AutoLab setup complete:"
echo "  - Binaries : ${MCP_BIN%/*}/autolab, ${MCP_BIN}"
echo "  - Skill    : ${SKILL_DEST}"
if [ "$CLAUDE_REGISTERED" = "1" ]; then
  echo "  - Claude   : MCP server 'autolab' registered (user scope)"
else
  echo "  - Claude   : 'claude' CLI not found; after installing Claude Code, run:"
  echo "               claude mcp add -s user autolab -- ${MCP_BIN} --caller ${CALLER}"
fi
case ":${PATH}:" in
  *":${MCP_BIN%/*}:"*) ;;
  *) echo "  - PATH tip : add 'export PATH=\"${MCP_BIN%/*}:\$PATH\"' to your shell profile for 'autolab ui'" ;;
esac
echo ""
echo "Next: open Claude Code and say:"
echo "  \"Set up AutoLab on this machine\""
echo "Claude will detect your CPUs/GPUs and create ${HOME_DIR}/pool.yaml automatically."
