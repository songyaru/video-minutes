#!/usr/bin/env bash
# video-minutes 一键安装:系统依赖 → venv → Python 包 → 配置 → 冒烟测试
# 用法: bash install.sh        (交互确认)
#       bash install.sh -y     (全部自动,不再询问)
set -euo pipefail
cd "$(dirname "$0")"

YES=0
for a in "$@"; do
  [[ "$a" == "-y" || "$a" == "--yes" ]] && YES=1
done

confirm() {
  [[ "$YES" == 1 ]] && return 0
  [[ -t 0 ]] || return 1
  read -r -p "$1 [y/N] " ans 2>/dev/null || ans=n
  [[ "$ans" == [yY]* ]]
}

step() { printf '\n== %s ==\n' "$1"; }

# ---------- 1. 系统依赖 ----------
step "检查系统依赖"
# 用 uv/pip --user 装的工具落在 ~/.local/bin,很多终端默认没带这个目录
export PATH="$HOME/.local/bin:$PATH"
need_install=()
command -v ffmpeg >/dev/null || need_install+=(ffmpeg)
command -v yt-dlp >/dev/null || need_install+=(yt-dlp)
command -v whisper-cli >/dev/null || need_install+=(whisper-cli)

for dep in "${need_install[@]:-}"; do
  [[ -z "$dep" ]] && continue
  echo "缺少 $dep,尝试自动安装…"
  if [[ "$dep" == ffmpeg ]]; then
    if command -v brew >/dev/null && confirm "  运行 brew install ffmpeg?"; then
      brew install ffmpeg
    elif command -v apt-get >/dev/null && confirm "  运行 sudo apt-get install -y ffmpeg?"; then
      sudo apt-get install -y ffmpeg
    else
      echo "  请手动安装 ffmpeg 后重跑: https://ffmpeg.org/download.html" >&2
      exit 1
    fi
  elif [[ "$dep" == yt-dlp ]]; then
    if command -v uv >/dev/null && confirm "  运行 uv tool install yt-dlp?"; then
      uv tool install yt-dlp
      # uv 把可执行文件放 ~/.local/bin,不在 PATH 里时下一步的检查会误判"仍不可用"
      export PATH="$HOME/.local/bin:$PATH"
    elif command -v pip3 >/dev/null && confirm "  运行 pip3 install --user yt-dlp?"; then
      pip3 install --user yt-dlp
      export PATH="$HOME/.local/bin:$PATH"
    else
      echo "  请手动安装 yt-dlp 后重跑: https://github.com/yt-dlp/yt-dlp#installation" >&2
      exit 1
    fi
  elif [[ "$dep" == whisper-cli ]]; then
    if command -v brew >/dev/null && confirm "  运行 brew install whisper-cpp?"; then
      brew install whisper-cpp
    elif command -v apt-get >/dev/null && confirm "  运行 sudo apt-get install -y whisper.cpp?"; then
      sudo apt-get install -y whisper.cpp
    else
      echo "  请手动安装 whisper-cli 后重跑:" >&2
      echo "    macOS:  brew install whisper-cpp" >&2
      echo "    Linux:  从源码编译 https://github.com/ggml-org/whisper.cpp" >&2
      echo "    Windows: choco install whisper-cpp" >&2
      exit 1
    fi
  fi
  command -v "$dep" >/dev/null || {
    echo "  $dep 仍不可用:装完可能需要重开终端,或把脚本目录加入 PATH" >&2
    exit 1
  }
done
echo "系统依赖就绪: ffmpeg、yt-dlp $(yt-dlp --version 2>/dev/null | head -1)、whisper-cli $(whisper-cli --version 2>&1 | head -1 || echo ok)"

# ---------- 2. Python 版本(3.10-3.12,更新版部分包没有轮子) ----------
step "选择 Python"
PYBIN=""
for cand in python3.12 python3.11 python3.10; do
  command -v "$cand" >/dev/null && { PYBIN="$cand"; break; }
done
if ! command -v uv >/dev/null && [[ -z "$PYBIN" ]]; then
  echo "  需要 Python 3.10-3.12。macOS: brew install python@3.12;Ubuntu: sudo apt install python3.12" >&2
  echo "  或安装 uv(可自动管理 Python 版本): https://docs.astral.sh/uv/" >&2
  exit 1
fi
echo "  ${PYBIN:-由 uv 解析 3.12} 可用$(command -v uv >/dev/null && echo ',uv 就绪')"

# ---------- 3. venv + Python 包(幂等) ----------
step "创建虚拟环境并安装依赖"
if [[ -x .venv/bin/python ]] && .venv/bin/python -c "import av, requests" 2>/dev/null; then
  echo "  .venv 已装好依赖,跳过(要重装: rm -rf .venv 后重跑)"
elif command -v uv >/dev/null; then
  # 上次装一半失败会留下空 .venv:存在就复用,别重建
  [[ -x .venv/bin/python ]] || uv venv --python 3.12 .venv
  uv pip install --python .venv/bin/python -r requirements.txt
else
  [[ -x .venv/bin/python ]] || "$PYBIN" -m venv .venv
  .venv/bin/pip install -U pip
  .venv/bin/pip install -r requirements.txt
fi

# ---------- 4. 配置 ----------
step "生成配置"
if [[ -f pipeline.env ]]; then
  echo "  pipeline.env 已存在,保留不动"
else
  cp pipeline.env.example pipeline.env
  echo "  已从模板创建 pipeline.env"
  if [[ -t 0 ]]; then
    read -r -p "  多模态端点地址(如 http://localhost:1234/v1,回车保留默认): " ep 2>/dev/null || ep=""
    if [[ -n "$ep" ]]; then
      .venv/bin/python - "$ep" <<'PY'
import re, sys
p = "pipeline.env"
t = open(p, encoding="utf-8").read()
t = re.sub(r"^VM_ENDPOINT=.*$", "VM_ENDPOINT=" + sys.argv[1], t, count=1, flags=re.M)
open(p, "w", encoding="utf-8").write(t)
PY
      echo "  VM_ENDPOINT 已写入: $ep"
    fi
  fi
fi

# ---------- 5. 冒烟测试 ----------
step "冒烟测试"
.venv/bin/python -c "import av, requests; print('  Python 包导入 OK')"
command -v whisper-cli >/dev/null && echo "  whisper-cli 就绪" || echo "  警告: whisper-cli 未找到,ASR 阶段会失败"
ep=$(grep -E '^VM_ENDPOINT=' pipeline.env | cut -d= -f2-)
if [[ -n "$ep" ]] && command -v curl >/dev/null; then
  if curl -s -m 5 -o /dev/null "${ep%/}/models"; then
    echo "  端点可达: $ep"
  else
    echo "  提示: 端点 $ep 现在不通(不算失败,之后可在 pipeline.env 里改)"
  fi
fi

cat <<'EOF'

安装完成。下一步:
  .venv/bin/python run.py "<视频地址>"          # 单条
  .venv/bin/python batch.py "<url1>" "<url2>"  # 批量
  python3 server.py                            # 可选:起本地服务给 Chrome 插件用
首次运行需要下载 whisper GGML 模型(约几百 MB):
  mkdir -p ~/models/whisper.cpp
  curl -L -o ~/models/whisper.cpp/ggml-small.bin "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-small.bin"
Chrome 插件: chrome://extensions → 开发者模式 → 加载已解压的扩展程序 → 选 extension/
EOF
# yt-dlp 若经 uv 装到 ~/.local/bin,交互 shell 默认找不到它
if command -v uv >/dev/null && [[ -x "$HOME/.local/bin/yt-dlp" ]] && ! command -v yt-dlp >/dev/null; then
  echo
  echo "提示: yt-dlp 在 ~/.local/bin,当前终端还找不到;跑一次 uv tool update-shell 或重开终端即可。"
fi