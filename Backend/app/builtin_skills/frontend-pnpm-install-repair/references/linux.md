# Linux / 统信 UOS 平台修复命令参考

本文件只在 Agent 确认当前工作区宿主是 **Linux（含统信 UOS Desktop 20 Pro，Debian 底座）**（`uname -s` 输出 `Linux`）时使用。`execute` 工具在 Linux 下默认通过 `/bin/bash` 执行，所有命令按 POSIX/Bash 语法编写，不要使用 macOS 专属命令（`brew`、`xattr`、`launchctl`）或 Windows 命令。

## 环境诊断（共用）

```bash
# 一次性收集系统、Node、pnpm 与版本管理器信息（单项失败不阻塞下一项）
uname -sm
ldd --version 2>&1 | head -n 1
node --version 2>&1 || echo "node: NOT_FOUND"
which node 2>&1 || true
pnpm --version 2>&1 || echo "pnpm: NOT_FOUND"
which -a pnpm 2>&1 || true
corepack --version 2>&1 || echo "corepack: NOT_FOUND"
command -v nvm >/dev/null && echo "nvm: available" || ([ -s "$HOME/.nvm/nvm.sh" ] && echo "nvm: installed_not_loaded" || echo "nvm: NOT_FOUND")
command -v fnm >/dev/null && echo "fnm: available" || echo "fnm: NOT_FOUND"
echo "HOME=$HOME"
```

## A. Node 版本不符或找不到 Node

### A.1 检查已有 Node 安装（nvm / fnm / ~/opt / /usr/local）

```bash
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && source "$NVM_DIR/nvm.sh"

nvm ls 2>/dev/null || fnm ls 2>/dev/null || ls "$HOME/.nvm/versions/node/" "$HOME/opt" /usr/local /opt 2>/dev/null
```

如已安装符合 `engines.node`（模板通常要求 `>=20.19 <23`，如 `v20.19.0`）的版本：

```bash
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && source "$NVM_DIR/nvm.sh" && nvm use 20.19.0 && node --version
```

### A.2 没装符合版本时

根据注入的 `failureEvidence.deployment.npm_registry` 判断运行环境：
- **公司内部**（含 `central.jaf.cmbchina.cn`）：**禁止**从 GitHub 下载安装脚本。在修复报告中指引用户通过公司软件分发渠道/运维提供的 Linux x64 安装包安装 Node `20.19.0`（UOS 20 的 `glibc 2.28` 原生支持 Node 20.19.x），并配置 `/etc/profile.d/` 或 `~/.bashrc` 的 `PATH` 后重试。
- **公司外部**：如已装 `nvm`，执行 `nvm install 20.19.0 && nvm use 20.19.0`。

## B. pnpm 命令缺失或被 Corepack 内网阻塞

优先检查是否已安装真实 `pnpm`（避免 Corepack shim 在内网连接 `registry.npmjs.org` 超时）：

```bash
which -a pnpm
npm config set registry "<DEVAGENTSTUDIO_NPM_REGISTRY 注入值>" --location=user
npm install -g pnpm@11.9.0 --registry="<DEVAGENTSTUDIO_NPM_REGISTRY 注入值>"
pnpm --version
```

如必须使用 Corepack，先设置内网镜像再激活：

```bash
export COREPACK_NPM_REGISTRY="<DEVAGENTSTUDIO_NPM_REGISTRY 注入值>"
corepack enable
corepack prepare pnpm@11.9.0 --activate
pnpm --version
```

## C/D. 镜像源与网络超时修复

写入工作区 `frontend/.npmrc`（禁止写入任何 `_authToken`、密码或凭据）：

```ini
registry=<DEVAGENTSTUDIO_NPM_REGISTRY 注入值>
```

使用注入的镜像源重试安装：

```bash
cd frontend && pnpm install --registry="<DEVAGENTSTUDIO_NPM_REGISTRY 注入值>"
```

## F/G/H. 依赖损坏、锁文件或构建脚本被忽略（Rsbuild/Rspack/esbuild）

- 清理损坏依赖并重装：
  ```bash
  rm -rf frontend/node_modules
  cd frontend && pnpm install
  ```
- 若日志出现 `Ignored build scripts` 或缺少 `@rspack/binding-linux-x64-gnu` / `@tailwindcss/oxide-linux-x64-gnu` / `esbuild` 二进制：
  - 先核对 `node -p "process.platform + '-' + process.arch"` 为 `linux-x64`（UOS 20 桌面版）；
  - 核对是否报错 `GLIBC_2.xx not found`（若是系统 glibc 2.28 版本不满足某第三方原生依赖，属于系统运行库限制，必须在报告中明确说明并停止盲目重装，不要尝试升级系统 glibc）；
  - 若仅为 optionalDependencies 或缓存异常，执行 `pnpm store prune` 后重新 `cd frontend && pnpm install --force`。

## K/L. 权限与磁盘空间

```bash
df -h .
ls -ld frontend frontend/node_modules 2>/dev/null || true
```

如遇只读权限或磁盘空间不足（`ENOSPC` / `EACCES`），将具体目录和可用空间写入报告交由用户处理，不要使用 `sudo`。
