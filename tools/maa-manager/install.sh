#!/usr/bin/env bash
# maa-manager 安装脚本
#
#   ./install.sh                 安装到 tools/maa-manager/.venv，并创建配置文件
#   ./install.sh --codex         另外注册到 Codex：MCP 服务 + arknights-strategist skill
#   ./install.sh --claude        另外注册到 Claude Code：MCP 服务 + skill
#
# 可用环境变量：PYTHON（指定解释器）、CODEX_HOME（默认 ~/.codex）、CLAUDE_HOME（默认 ~/.claude）、
# MAA_MANAGER_DIR（状态与配置目录，默认 ~/.maa-box-manager）。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="${VENV:-$HERE/.venv}"
STATE="${MAA_MANAGER_DIR:-$HOME/.maa-box-manager}"
CODEX=0
CLAUDE=0
for arg in "$@"; do
  case "$arg" in
    --codex) CODEX=1 ;;
    --claude) CLAUDE=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "未知参数：$arg" >&2; exit 2 ;;
  esac
done

ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; }

find_python() {
  local candidates=()
  [[ -n "${PYTHON:-}" ]] && candidates+=("$PYTHON")
  candidates+=(python3.13 python3.12 python3.11)
  # uv-managed interpreters, newest first
  while IFS= read -r dir; do
    [[ -x "$dir/python3" ]] && candidates+=("$dir/python3")
  done < <(ls -d "$HOME"/.local/share/uv/python/cpython-3.1[1-9]*/bin 2>/dev/null | sort -rV)
  candidates+=(/opt/homebrew/bin/python3 /usr/local/bin/python3 python3)
  for candidate in "${candidates[@]}"; do
    if command -v "$candidate" >/dev/null 2>&1 && ok "$candidate"; then
      command -v "$candidate"
      return 0
    fi
  done
  if command -v uv >/dev/null 2>&1; then
    uv python install 3.12 >&2 && uv python find 3.12 && return 0
  fi
  return 1
}

echo "==> 查找 Python 3.11+"
if ! PY="$(find_python)"; then
  echo "没有找到 Python 3.11 及以上版本。可以用以下任一方式安装后重试：" >&2
  echo "  brew install python@3.12" >&2
  echo "  curl -LsSf https://astral.sh/uv/install.sh | sh && uv python install 3.12" >&2
  exit 1
fi
echo "    使用 $PY"

echo "==> 创建虚拟环境 $VENV"
[[ -x "$VENV/bin/python" ]] || "$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install -q --upgrade pip >/dev/null 2>&1 || true
LOG="$(mktemp -t maa-manager-install)"
if ! "$VENV/bin/python" -m pip install -e "$HERE" >"$LOG" 2>&1; then
  cat "$LOG" >&2
  echo "安装失败，日志见上方" >&2
  exit 1
fi
rm -f "$LOG"
BIN="$VENV/bin/maa-manager"
echo "    命令：$BIN"

echo "==> 配置文件 $STATE/config.env"
mkdir -p "$STATE"
if [[ ! -f "$STATE/config.env" ]]; then
  cat > "$STATE/config.env" <<'EOF'
# maa-manager 配置。真实环境变量优先于本文件。修改后重新运行命令即可生效。
# 模拟器 adb 地址：BlueStacks 默认 127.0.0.1:5555，MuMu 一般为 127.0.0.1:16384
MAA_ADB_ADDRESS=127.0.0.1:5555
# 触控方式：maatouch / minitouch / adb。点击没有反应时改成 adb
MAA_TOUCH_MODE=maatouch
# adb 路径，留空则自动探测（BlueStacks、MuMu、PATH）
# MAA_ADB_PATH=
# MAA 安装位置，默认 /Applications/MAA.app
# MAA_CORE_DIR=/Applications/MAA.app/Contents/Frameworks
# MAA_RESOURCE_DIR=/Applications/MAA.app/Contents/Resources/resource
# DeepSeek 密钥：agent、联网搜索、模型选作业需要；推图、抄作业、养成不需要
# DEEPSEEK_API_KEY=
EOF
  chmod 600 "$STATE/config.env"
  echo "    已创建，请按需修改"
else
  echo "    已存在，保持不变"
fi

install_skill() {
  local target="$1/arknights-strategist"
  mkdir -p "$target/references"
  sed "s#{{MAA_MANAGER}}#$BIN#g" "$HERE/skill/arknights-strategist/SKILL.md" > "$target/SKILL.md"
  cp "$HERE"/maa_manager/knowledge/*.md "$target/references/"
  cp "$HERE/docs/使用说明.md" "$target/references/"
  echo "    skill 已安装到 $target"
}

if [[ $CODEX -eq 1 ]]; then
  CODEX_HOME="${CODEX_HOME:-$HOME/.codex}"
  echo "==> 注册到 Codex（$CODEX_HOME）"
  install_skill "$CODEX_HOME/skills"
  CONFIG="$CODEX_HOME/config.toml"
  if [[ -f "$CONFIG" ]] && grep -q '^\[mcp_servers\.arknights\]' "$CONFIG"; then
    echo "    config.toml 中已有 [mcp_servers.arknights]，未修改"
  else
    if [[ -f "$CONFIG" ]]; then
      cp "$CONFIG" "$CONFIG.bak-maa-$(date +%Y%m%d%H%M%S)"
      echo "    已备份 config.toml"
    fi
    cat >> "$CONFIG" <<EOF

[mcp_servers.arknights]
command = "$BIN"
args = ["serve"]
startup_timeout_sec = 60
tool_timeout_sec = 7200
EOF
    echo "    已在 config.toml 中添加 [mcp_servers.arknights]（重启 Codex 生效）"
  fi
fi

if [[ $CLAUDE -eq 1 ]]; then
  CLAUDE_HOME="${CLAUDE_HOME:-$HOME/.claude}"
  echo "==> 注册到 Claude Code（$CLAUDE_HOME）"
  install_skill "$CLAUDE_HOME/skills"
  if command -v claude >/dev/null 2>&1; then
    if claude mcp get arknights >/dev/null 2>&1; then
      echo "    MCP 服务 arknights 已存在，未修改"
    else
      claude mcp add --scope user arknights -- "$BIN" serve
    fi
  else
    echo "    没有找到 claude 命令，请手动执行：claude mcp add --scope user arknights -- $BIN serve"
  fi
  echo "    推图等长任务需要更长的工具超时，启动 Claude Code 前执行：export MCP_TOOL_TIMEOUT=7200000"
fi

echo "==> 环境自检"
"$BIN" doctor || true
echo
echo "完成。使用说明：$HERE/docs/使用说明.md"
