#!/usr/bin/env bash
set -euo pipefail

# UOS/Linux x64 后端打包：PyInstaller 冻结 Python 后端并 staging 到 Frontend/resources/backend/linux。
# 用法：bash scripts/build-backend-linux.sh [x64] --env dev|st|uat|prd
# 说明：
#   - 必须在 UOS/Linux x86_64 主机上执行（PyInstaller 不支持交叉编译）；
#   - 需要 Python 3.12 或 3.14（UOS 系统自带 Python 3.7 不可用，请另行安装）；
#   - 打包后的产物会被拷贝到 Frontend/resources/backend/linux，供 pnpm build:linux:<env> 使用。

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_ROOT="${BACKEND_ROOT:-"$ROOT_DIR/Backend"}"
FRONTEND_ROOT="${FRONTEND_ROOT:-"$ROOT_DIR/Frontend"}"
REQUESTED_ARCH=""
if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then
  REQUESTED_ARCH="$1"
  shift
fi
source "$ROOT_DIR/scripts/backend-environment.sh"
parse_backend_environment_arguments true false "$@"
configure_backend_environment "$BACKEND_ROOT" false
MACHINE_ARCH="$(uname -m)"
case "$MACHINE_ARCH" in
  x86_64) BUILD_ARCH="x64" ;;
  *)
    echo "Unsupported Linux architecture: $MACHINE_ARCH (UOS x64 is required)" >&2
    exit 1
    ;;
esac
if [ -n "$REQUESTED_ARCH" ] && [ "$REQUESTED_ARCH" != "$BUILD_ARCH" ]; then
  echo "Requested Linux architecture $REQUESTED_ARCH does not match build host $BUILD_ARCH." >&2
  exit 1
fi
# 只接受显式版本命令，绝不回退到系统 python3（UOS 自带 3.7，过旧且会被版本检查拒绝）。
if [ -n "${PYTHON:-}" ]; then
  PYTHON_BIN="$PYTHON"
elif [ -x "$BACKEND_ROOT/.venv/bin/python" ]; then
  PYTHON_BIN="$BACKEND_ROOT/.venv/bin/python"
elif command -v python3.12 >/dev/null 2>&1; then
  PYTHON_BIN="python3.12"
elif command -v python3.14 >/dev/null 2>&1; then
  PYTHON_BIN="python3.14"
else
  echo "Python 3.12 or 3.14 is required; install one before building the Linux backend." >&2
  exit 1
fi

PYTHON_VERSION="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
case "$PYTHON_VERSION" in
  3.12|3.14) ;;
  *)
    echo "Python 3.12 or 3.14 is required to build the Linux backend. Current Python version: $PYTHON_VERSION" >&2
    exit 1
    ;;
esac

SPEC_FILE="$BACKEND_ROOT/packaging/devagentstudio-backend.spec"
DIST_DIR="$BACKEND_ROOT/dist/devagentstudio-backend"
TARGET_DIR="$FRONTEND_ROOT/resources/backend/linux"
TARGET_EXECUTABLE="$TARGET_DIR/devagentstudio-backend"

cd "$BACKEND_ROOT"
"$PYTHON_BIN" -m pip install -r requirements-build.txt
# ZA33_CMBSM 的依赖声明要求 pathlib，pip 会把已废弃的回移包装进 site-packages；
# Python 3.12 已内置 pathlib，而 PyInstaller 检测到该发行包会直接拒绝构建，所以安装后立即移除。
"$PYTHON_BIN" -m pip uninstall -y pathlib
if "$PYTHON_BIN" -c 'import importlib.metadata as metadata, sys; sys.exit(0 if any((item.metadata["Name"] or "").lower() == "pathlib" for item in metadata.distributions()) else 1)'; then
  echo "The obsolete pathlib backport package is still installed; PyInstaller cannot run with it." >&2
  exit 1
fi
# deepagents 传递依赖会拉入 langchain-anthropic 与 anthropic；打包前强制移除，保证产物不含该依赖。
"$PYTHON_BIN" -m pip uninstall -y anthropic langchain-anthropic
if "$PYTHON_BIN" -c 'import importlib.metadata as metadata, sys; forbidden = {"anthropic", "langchain-anthropic"}; sys.exit(0 if any((item.metadata["Name"] or "").lower() in forbidden for item in metadata.distributions()) else 1)'; then
  echo "Forbidden anthropic packages are still installed in the build Python environment." >&2
  exit 1
fi
"$PYTHON_BIN" -m PyInstaller --noconfirm --clean "$SPEC_FILE"

if [ ! -d "$DIST_DIR" ]; then
  echo "PyInstaller output not found: $DIST_DIR" >&2
  exit 1
fi


"$PYTHON_BIN" "$BACKEND_ROOT/packaging/verify_bundled_skills.py" "$DIST_DIR"

rm -rf "$TARGET_DIR"
mkdir -p "$TARGET_DIR"
cp -R "$DIST_DIR"/. "$TARGET_DIR"/
cp "$ENV_FILE" "$TARGET_DIR/$ENV_FILENAME"

if [ ! -f "$TARGET_EXECUTABLE" ]; then
  echo "Staged backend executable not found: $TARGET_EXECUTABLE" >&2
  exit 1
fi

chmod +x "$TARGET_EXECUTABLE"
echo "Backend staged for Linux Electron at $TARGET_DIR"