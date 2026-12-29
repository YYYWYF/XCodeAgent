import { mkdtemp, readdir, rename, rmdir, rm } from 'node:fs/promises'
import path from 'node:path'
import { prepareCdn } from '../Frontend/scripts/app-update-cdn.mjs'

// Linux/UOS 更新产物归档：以清单版本号建目录（如 1.0.0-dev.32），
// 目录内只保留 deb 与 latest-linux.yml，清理 linux-unpacked 等中间产物，
// 使 Frontend/dist 内仅剩版本目录，便于 CDN 按版本管理。
try {
  const dist = path.resolve(process.argv[2] ?? path.join(import.meta.dirname, '../Frontend/dist'))
  const { version, files } = await prepareCdn(dist, ['latest-linux.yml'])
  const installers = [...files.keys()].filter((name) => name !== 'latest-linux.yml')
  if (installers.length !== 1 || !/\.deb$/i.test(installers[0]))
    throw new Error('Linux 更新清单必须引用一个 deb 安装包')
  const installer = installers[0]

  // 先读取全部产物，避免把随后创建的临时目录也纳入归档。
  const artifacts = await readdir(dist)
  if (artifacts.includes(version)) throw new Error(`版本目录已存在：${version}`)
  const release = path.join(dist, version)
  const temporary = await mkdtemp(path.join(dist, '.linux-update-'))
  const moved = []
  try {
    // 仅 deb 与清单进入版本目录；其余（linux-unpacked、builder-effective-config.yaml 等）删除。
    const keep = new Set([installer, 'latest-linux.yml'])
    for (const name of artifacts) {
      if (name === version) continue
      if (keep.has(name)) {
        await rename(path.join(dist, name), path.join(temporary, name))
        moved.push(name)
      } else {
        await rm(path.join(dist, name), { recursive: true, force: true })
      }
    }
    await rename(temporary, release)
  } catch (error) {
    // 归档失败时恢复已移动产物的原路径，保留重试所需文件。
    for (const name of moved.reverse()) {
      await rename(path.join(temporary, name), path.join(dist, name))
    }
    await rmdir(temporary)
    throw error
  }
  console.log(`Linux 版本 ${version} 的产物目录：${release}`)
} catch (error) {
  console.error(`Linux 更新产物准备失败：${error.message}`)
  process.exitCode = 1
}