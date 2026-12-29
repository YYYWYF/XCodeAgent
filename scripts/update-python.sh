#!/usr/bin/env bash
set -euo pipefail

# 在 Linux（UOS/流水线）环境安装 3.12 版 Python，功能与 scripts/update-python.bat 对应。
# 用法：bash scripts/update-python.sh
# 说明：
#   - 幂等：工具目录下已有 python3.12 时跳过下载解压；
#   - 优先使用内网预编译包，避免在 UOS 上源码编译（依赖 gcc/openssl 等大量构建工具）；
#   - PATH 与 PIP_INDEX_URL 通过 export 导出，只在当前 shell 会话生效（与 .bat 的 set 行为一致）。

PARENT_DIR="${PARENT_DIR:-$(cd .. && pwd)}"
echo "PARENT_DIR: $PARENT_DIR"

PYTHON_VERSION="3.12.13"
UV_VERSION="0.6.3"   # 与 Windows 脚本对齐，目前未使用
WORK_DIR="$(pwd)"
PYTHON_DIR="${PYTHON_DIR:-${PARENT_DIR}/python}"
NODE_DIR="${PARENT_DIR}/node"
UV_DIR="${PARENT_DIR}/uv"
PIP_INDEX_URL="${PIP_INDEX_URL:-http://central.jaf.cmbchina.cn/artifactory/api/pypi/group-pypi/simple}"

# 与 Windows 包命名约定对齐：cpython-<版本>-<平台>-<架构>.tar.gz。
# 注意：内网 COS 目前只上传了 windows 包（已核实），使用前请先把同约定的 linux 包
# 上传到该地址；也可以用环境变量 PYTHON_URL 覆盖为你们实际存放的地址。
PYTHON_URL="${PYTHON_URL:-http://cos.shenzhen.t1ppd.cmbchina.cn/lt5430-static-st-1255000071/xcode-agent/cpython-3.12.13_20260303-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz}"
# python-build-standalone 原包（install_only）示例：
#   PYTHON_URL="http://cos.shenzhen.t1ppd.cmbchina.cn/lt5430-static-st-1255000071/xcode-agent/cpython-3.12.13-x86_64-unknown-linux-gnu-install_only.tar.gz"

echo "PYTHON_DIR \"$PYTHON_DIR\""
echo "NODE_DIR \"$NODE_DIR\""
echo "UV_DIR \"$UV_DIR\""

if [ ! -x "$PYTHON_DIR/bin/python3.12" ]; then
    echo "Python ${PYTHON_VERSION} not found, downloading..."
    curl -fL -o /tmp/python_temp.tar.gz "$PYTHON_URL"
    mkdir -p "$PYTHON_DIR"
    tar -xzf /tmp/python_temp.tar.gz -C "$PYTHON_DIR" --strip-components=1
    rm -f /tmp/python_temp.tar.gz
    "$PYTHON_DIR/bin/python3.12" --version
else
    echo "$PYTHON_DIR/bin/python3.12"
fi

export PATH="$PYTHON_DIR/bin:$PATH"
export PIP_INDEX_URL="$PIP_INDEX_URL"
# pip 24+ 对 HTTP 源的默认策略是"不信任并忽略"，必须配 trusted-host 才会使用；
# 与 Windows 流水线 pip 配置文件里的 global.trusted-host 对齐。
export PIP_TRUSTED_HOST="central.jaf.cmbchina.cn"

echo "python: $(command -v python3.12)"
"$PYTHON_DIR/bin/python3.12" --version