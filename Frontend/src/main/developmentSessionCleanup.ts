import type { DevelopmentSessionIdentity } from './applicationSessions'

/** 退出或异常重启时仅清理开发会话和执行现场，保留待确认计划及业务进度。 */
export async function clearDevelopmentExecution(
  baseUrl: string,
  session: DevelopmentSessionIdentity
): Promise<void> {
  const { HttpAgent, randomUUID } = await import('@ag-ui/client')
  const agent = new HttpAgent({
    url: `${baseUrl.replace(/\/$/, '')}/application-lifecycle/run`,
    threadId: randomUUID()
  })
  // 后端等待同步工作线程退出的上限为 30 秒，额外预留回执时间。
  const timer = setTimeout(() => agent.abortRun(), 35_000)
  try {
    const action = 'clear_development_session'
    const result = await agent.runAgent({
      forwardedProps: {
        applicationLifecycle: {
          action,
          workspaceRoot: session.workspaceRoot,
          sessionId: session.standalone ? undefined : session.id,
          sessionThreadId: session.threadId
        }
      }
    })
    const payload = (result.result as {
      applicationLifecycle?: { status?: string; action?: string; error?: { message?: string } }
    } | undefined)?.applicationLifecycle
    if (payload?.status !== 'completed' || payload.action !== action) {
      throw new Error(payload?.error?.message || '开发会话清理未完成。')
    }
  } finally {
    clearTimeout(timer)
  }
}
