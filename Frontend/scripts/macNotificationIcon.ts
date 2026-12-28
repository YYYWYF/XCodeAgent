import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  constants,
  copyFileSync,
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  renameSync,
  rmSync
} from 'node:fs'
import { join } from 'node:path'

/** macOS 从应用包读取通知发送者图标。仅复制开发运行程序，不修改原始 Electron。 */
export function macNotificationExecutable(
  command: string,
  platform: NodeJS.Platform,
  root: string,
  run: (file: string, args: string[]) => void = execFileSync
): string | undefined {
  if (platform !== 'darwin' || command !== 'serve') return

  try {
    const source = join(root, 'node_modules/electron/dist/Electron.app')
    const icon = join(root, 'build/icon.icns')
    const cache = join(root, 'node_modules/.cache/studio-notification')
    // Electron 版本、架构或图标发生变化时才重新复制，避免修改运行中的应用。
    const key = createHash('sha256')
      .update(process.arch)
      .update(readFileSync(join(source, 'Contents/Info.plist')))
      .update(readFileSync(icon))
      .digest('hex')
    const destination = join(cache, key)
    const executable = join(destination, 'Electron.app/Contents/MacOS/Electron')
    if (existsSync(executable)) return executable

    mkdirSync(cache, { recursive: true })
    const staging = mkdtempSync(join(cache, 'prepare-'))
    try {
      const app = join(staging, 'Electron.app')
      cpSync(source, app, {
        recursive: true,
        verbatimSymlinks: true,
        mode: constants.COPYFILE_FICLONE
      })
      copyFileSync(icon, join(app, 'Contents/Resources/electron.icns'))
      // 隔离系统的图标缓存，保留 Electron 的显示名、可执行文件名和开发模式。
      run('/usr/bin/plutil', [
        '-replace',
        'CFBundleIdentifier',
        '-string',
        'com.devagentstudio.app.dev',
        join(app, 'Contents/Info.plist')
      ])
      run('/usr/bin/codesign', ['--force', '--sign', '-', app])
      run('/usr/bin/codesign', ['--verify', app])
      renameSync(staging, destination)
    } finally {
      rmSync(staging, { recursive: true, force: true })
    }
    return executable
  } catch (error) {
    console.warn('Mac 通知图标准备失败，继续使用原始 Electron 图标。', error)
    return undefined
  }
}
