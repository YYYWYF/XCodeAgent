import { execFileSync } from 'node:child_process'
import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

const SHELL_PROBE_TIMEOUT_MS = 3000
const DEFAULT_POSIX_SHELLS = ['/bin/bash', '/usr/bin/bash', '/bin/zsh', '/bin/sh']

/** 允许从用户登录交互 Shell 补齐到内置后端的工具链与网络变量白名单。 */
const MERGED_SHELL_ENV_KEYS = [
  'JAVA_HOME',
  'JRE_HOME',
  'MAVEN_HOME',
  'M2_HOME',
  'MVN_HOME',
  'MAVEN_OPTS',
  'NVM_DIR',
  'NVM_BIN',
  'FNM_DIR',
  'FNM_MULTISHELL_PATH',
  'PNPM_HOME',
  'VOLTA_HOME',
  'NODE_HOME',
  'NODE_OPTIONS',
  'HTTP_PROXY',
  'HTTPS_PROXY',
  'NO_PROXY',
  'ALL_PROXY',
  'http_proxy',
  'https_proxy',
  'no_proxy',
  'all_proxy',
  'LANG',
  'LC_ALL'
] as const

export type ShellEnvCommandRunner = (
  shellPath: string,
  args: string[],
  env: NodeJS.ProcessEnv,
  timeoutMs: number
) => string

export type ResolveShellEnvOptions = {
  platform?: NodeJS.Platform
  runner?: ShellEnvCommandRunner
  shellPath?: string
  timeoutMs?: number
  bypassCache?: boolean
}

let cachedShellEnv: Record<string, string> | null | undefined

/** 重置 Shell 环境变量探测缓存，仅供测试隔离使用。 */
export function resetShellEnvironmentCache(): void {
  cachedShellEnv = undefined
}

/** 从带随机边界标记的 `env -0` 输出中提取键值对，过滤 `.bashrc` 打印的无关文本。 */
export function parseMarkedShellEnv(output: string, marker: string): Record<string, string> | null {
  const start = output.indexOf(marker)
  if (start === -1) return null
  const end = output.lastIndexOf(marker)
  if (end <= start) return null
  const body = output.slice(start + marker.length, end)
  const parsed: Record<string, string> = {}
  for (const entry of body.split('\0')) {
    if (!entry) continue
    const separator = entry.indexOf('=')
    if (separator <= 0) continue
    const key = entry.slice(0, separator)
    parsed[key] = entry.slice(separator + 1)
  }
  return Object.keys(parsed).length > 0 ? parsed : null
}

/** 有序去重合并 PATH，让用户 Shell 中的自定义工具链目录优先于桌面默认目录。 */
export function mergePathLists(
  preferredPath: string | undefined,
  fallbackPath: string | undefined,
  delimiter = path.delimiter
): string {
  const seen = new Set<string>()
  const merged: string[] = []
  for (const raw of [preferredPath, fallbackPath]) {
    if (!raw) continue
    for (const item of raw.split(delimiter)) {
      const entry = item.trim()
      if (!entry || seen.has(entry)) continue
      seen.add(entry)
      merged.push(entry)
    }
  }
  return merged.join(delimiter)
}

/** 将采集到的用户 Shell 工具链变量安全合并到当前环境，不覆盖桌面会话与 Studio 控制变量。 */
export function mergeShellEnvironment(
  baseEnv: NodeJS.ProcessEnv,
  shellEnv: Record<string, string>
): NodeJS.ProcessEnv {
  const merged: NodeJS.ProcessEnv = { ...baseEnv }
  for (const key of MERGED_SHELL_ENV_KEYS) {
    const value = shellEnv[key]
    if (typeof value === 'string' && value.length > 0) {
      merged[key] = value
    }
  }
  const homeBinPaths = [merged.JAVA_HOME, merged.MAVEN_HOME, merged.M2_HOME, merged.MVN_HOME]
    .filter((value): value is string => Boolean(value))
    .map((home) => path.join(home, 'bin'))
    .join(path.delimiter)
  const combinedPath = mergePathLists(mergePathLists(homeBinPaths, shellEnv.PATH), baseEnv.PATH)
  if (combinedPath) merged.PATH = combinedPath
  return merged
}

/** 选择当前 POSIX 用户的可执行 Shell，缺省优先使用 bash 以兼容 UOS `.bashrc`。 */
function resolvePosixShellPath(baseEnv: NodeJS.ProcessEnv, explicitShell?: string): string {
  const candidates = [explicitShell, baseEnv.SHELL, ...DEFAULT_POSIX_SHELLS]
  for (const candidate of candidates) {
    if (!candidate || !path.isAbsolute(candidate)) continue
    try {
      fs.accessSync(candidate, fs.constants.X_OK)
      return candidate
    } catch {
      continue
    }
  }
  return '/bin/sh'
}

/** 在受控超时与无终端输入条件下执行一次 Shell 环境变量采集。 */
function defaultShellRunner(
  shellPath: string,
  args: string[],
  env: NodeJS.ProcessEnv,
  timeoutMs: number
): string {
  return execFileSync(shellPath, args, {
    encoding: 'utf8',
    timeout: timeoutMs,
    maxBuffer: 4 * 1024 * 1024,
    stdio: ['ignore', 'pipe', 'ignore'],
    env: {
      ...env,
      TERM: env.TERM || 'dumb'
    }
  })
}

/** 依次尝试交互登录 Shell（加载 `~/.bashrc`）与登录 Shell（加载 `/etc/profile`），失败时静默降级。 */
function probeUserShellEnvironment(
  baseEnv: NodeJS.ProcessEnv,
  options: ResolveShellEnvOptions
): Record<string, string> | null {
  const shellPath = resolvePosixShellPath(baseEnv, options.shellPath)
  const runner = options.runner ?? defaultShellRunner
  const timeoutMs = options.timeoutMs ?? SHELL_PROBE_TIMEOUT_MS
  const marker = `__DEVAGENTSTUDIO_SHELL_ENV_${crypto.randomBytes(8).toString('hex')}__`
  const command = `printf '%s' '${marker}'; env -0; printf '%s' '${marker}'`

  // Debian/UOS 默认 ~/.bashrc 首行会对非交互 Shell 直接 return，先用 -ilc，失败再回退 -lc。
  for (const flag of ['-ilc', '-lc']) {
    try {
      const output = runner(shellPath, [flag, command], baseEnv, timeoutMs)
      const parsed = parseMarkedShellEnv(output, marker)
      if (parsed) return parsed
    } catch {
      continue
    }
  }
  return null
}

/** 为 Linux/macOS 打包桌面应用补齐用户 Shell 环境变量，解决桌面图标启动丢失工具链 PATH 的问题。 */
export function resolvePackagedShellEnvironment(
  baseEnv: NodeJS.ProcessEnv = process.env,
  options: ResolveShellEnvOptions = {}
): NodeJS.ProcessEnv {
  const platform = options.platform ?? process.platform
  if (platform !== 'linux' && platform !== 'darwin') {
    return { ...baseEnv }
  }
  if (!options.bypassCache && cachedShellEnv !== undefined) {
    return cachedShellEnv ? mergeShellEnvironment(baseEnv, cachedShellEnv) : { ...baseEnv }
  }
  const probed = probeUserShellEnvironment(baseEnv, options)
  if (!options.bypassCache) {
    cachedShellEnv = probed
  }
  return probed ? mergeShellEnvironment(baseEnv, probed) : { ...baseEnv }
}
