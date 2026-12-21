import fs from 'node:fs/promises'
import path from 'node:path'
import { writeSessionAtomically } from './sessionPersistence'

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

export type DevelopmentSessionIdentity = {
  workspaceRoot: string
  id: string
  threadId: string
  standalone?: true
}

/** 产物概览直接发起的执行没有聊天文件，只登记退出清理用的线程身份。 */
export async function trackDevelopmentThread(file: string, identity: DevelopmentSessionIdentity): Promise<void> {
  await mutateSession(file, async () => {
    await fs.mkdir(path.dirname(file), { recursive: true })
    await writeSessionAtomically(file + '.cleanup', { workbenchPhase: 'development', ...identity, standalone: true })
  })
}

/** 仅从开发会话头部取清理所需的身份，禁止将消息、标题或草稿写入重试文件。 */
function developmentIdentity(value: unknown): DevelopmentSessionIdentity | undefined {
  if (!value || typeof value !== 'object') return
  const { workbenchPhase, workspaceRoot, id, threadId } = value as Record<string, unknown>
  if (workbenchPhase !== 'development' || typeof workspaceRoot !== 'string' ||
      !path.isAbsolute(workspaceRoot) || typeof id !== 'string' || !id ||
      typeof threadId !== 'string' || !threadId) return
  return { workspaceRoot, id, threadId, ...('standalone' in value && value.standalone === true
    ? { standalone: true as const } : {}) }
}

/** 清理本次 Electron 生命周期内的开发会话，规划及其它阶段的记录保持原样。 */
export async function clearApplicationSessions(
  root: string,
  readSummary: (file: string) => Promise<Record<string, unknown>>,
  clearExecution: (identity: DevelopmentSessionIdentity, file: string) => Promise<void>
): Promise<void> {
  const failures: unknown[] = []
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
        if (!entry.isFile()) continue
        const retry = entry.name.endsWith('.json.cleanup')
        if (!retry && !entry.name.endsWith('.json')) continue
        const source = path.join(directory, entry.name)
        const file = retry ? source.slice(0, -'.cleanup'.length) : source
        try {
          const summary: unknown = retry
            ? JSON.parse(await fs.readFile(source, 'utf8'))
            : await readSummary(file)
          const identity = developmentIdentity(summary)
          if (!identity || entry.name !== identity.id + (retry ? '.json.cleanup' : '.json')) continue
          const pending = file + '.cleanup'
          try {
            await clearExecution(identity, file)
            if (retry) await fs.unlink(pending)
          } catch (error) {
            // 后端不可用时只保留待清理身份，下一次启动重试，不让旧对话重新进入工作台。
            if (!retry) await writeSessionAtomically(pending, { workbenchPhase: 'development', ...identity })
            failures.push(error)
          }
          if (!retry) {
            await fs.rm(file, { force: true })
            await fs.rm(file + '.index', { force: true })
          }
        } catch (error) {
          // 单条损坏或文件被占用时，仍继续清理其它工作区。
          failures.push(error)
        }
      }
    }
  }
  if (failures.length) throw new AggregateError(failures, '部分开发会话清理未完成。')
}
