import fs from 'node:fs/promises'
import path from 'node:path'
import { isModificationSession } from '../shared/modificationSession'

const mutations = new Map<string, Promise<unknown>>()
let closing = false

/** Windows 下同一文件的大小写及分隔符别名必须共用保存／删除队列。 */
export function sessionMutationKey(file: string, platform = process.platform): string {
  return platform === 'win32' ? path.win32.resolve(file).toLowerCase() : path.resolve(file)
}

/** 同一会话的保存和删除串行执行，删除之后的迟到保存不能重建文件。 */
export async function mutateSession<T>(file: string, action: () => Promise<T>): Promise<T> {
  if (closing) throw new Error('应用正在退出，不能保存会话。')
  const key = sessionMutationKey(file)
  const previous = mutations.get(key) || Promise.resolve()
  const next = previous.catch(() => undefined).then(action)
  mutations.set(key, next)
  try {
    return await next
  } finally {
    if (mutations.get(key) === next) mutations.delete(key)
  }
}

/** 退出时先拒绝新写入并排空已接纳的保存，避免清理后文件被异步写回。 */
export async function closeSessionStorage(): Promise<void> {
  closing = true
  await Promise.allSettled([...mutations.values()])
}

/** 更新安装未接管应用时，重新开放本次主进程的会话写入。 */
export function reopenSessionStorage(): void {
  closing = false
}

/** 仅清理修改对话及其索引；不跟随符号链接，也不删除工程正式成果。 */
export async function clearApplicationSessions(
  root: string,
  readSummary: (file: string) => Promise<{ entryKey?: unknown }>
): Promise<void> {
  let workspaces: import('node:fs').Dirent[]
  try {
    workspaces = await fs.readdir(root, { withFileTypes: true })
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return
    throw error
  }
  for (const workspace of workspaces) {
    if (!workspace.isDirectory()) continue
    for (const mode of ['frontend', 'backend']) {
      const directory = path.join(root, workspace.name, mode)
      let entries: import('node:fs').Dirent[]
      try {
        if (!(await fs.lstat(directory)).isDirectory()) continue
        entries = await fs.readdir(directory, { withFileTypes: true })
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') continue
        throw error
      }
      for (const entry of entries) {
        if (!entry.isFile() || !entry.name.endsWith('.json')) continue
        const file = path.join(directory, entry.name)
        let summary: { entryKey?: unknown }
        try {
          summary = await readSummary(file)
        } catch {
          // 与会话列表一致，损坏的无关历史不阻止其余修改对话清理。
          continue
        }
        if (!isModificationSession({ entryKey: typeof summary.entryKey === 'string' ? summary.entryKey : undefined })) continue
        // 所有 Worker 读写都已结束，Windows 下也不会持有待删除文件的句柄。
        await fs.rm(file, { force: true })
        await fs.rm(`${file}.index`, { force: true })
      }
    }
  }
}
