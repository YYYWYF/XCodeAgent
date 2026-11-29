import { useEffect, useRef } from 'react'
import type { ApplicationLifecycle } from '../../../typings'

export type WorkbenchRunRefreshConnection = {
  scopeKey?: string
  start: () => number
  isCurrentRequest: (generation: number) => boolean
  settle: (generation: number, error?: unknown) => void
}

/** 单轮只读刷新只报告通信结果，不根据断流改写执行状态或恢复候选。 */
export async function refreshWorkbenchRun(
  read: () => Promise<ApplicationLifecycle>,
  onLifecycle: (lifecycle: ApplicationLifecycle) => void,
  connection: WorkbenchRunRefreshConnection,
  isCurrent: () => boolean
): Promise<void> {
  const generation = connection.start()
  try {
    const lifecycle = await read()
    if (!isCurrent() || !connection.isCurrentRequest(generation)) return
    connection.settle(generation)
    onLifecycle(lifecycle)
  } catch (reason) {
    if (!isCurrent() || !connection.isCurrentRequest(generation)) return
    connection.settle(generation, reason)
  }
}

/** 原实时连接不存在时只读刷新当前 Run；离开会话或到达终态即停止刷新。 */
export function useWorkbenchRunRefresh(
  runId: string | undefined,
  sessionKey: string | undefined,
  refreshSession: () => Promise<boolean>
): void {
  const refreshSessionRef = useRef(refreshSession)
  refreshSessionRef.current = refreshSession
  useEffect(() => {
    if (!runId || !sessionKey) return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout>
    /** 复用会话读取的作用域和请求代次，串行更新当前 checkpoint 与连接状态。 */
    const refresh = async (): Promise<void> => {
      try {
        await refreshSessionRef.current()
      } finally {
        if (!cancelled) timer = setTimeout(() => void refresh(), 3000)
      }
    }
    void refresh()
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [runId, sessionKey])
}
