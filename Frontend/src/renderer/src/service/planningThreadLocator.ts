import type { ApplicationConfig } from '../typings'
import { listChatSessions } from './chatSessions'
import { randomUUID, type AgentSubscriber } from '@ag-ui/client'
import { createAgUiHttpAgent } from './authentication'
import { getApplicationPlanningUrl } from './applicationPagePlanning'

/** 历史只定位实际规划 Thread；节点、状态和卡片随后从对应 checkpoint 读取。 */
export async function resolveApplicationPlanningThread(application: ApplicationConfig): Promise<string> {
  const sessions = (await listChatSessions(application.workspaceRoot, 'frontend'))
    .sort((left, right) => right.createdAt - left.createdAt)
  const candidates = new Set<string>()
  if (application.planningThreadId) candidates.add(application.planningThreadId)
  for (const summary of sessions) {
    // 空会话也已建立阶段身份；二次修改的执行 Thread 由其修订上下文提供。
    if (summary.revisionContext?.planningThreadId) candidates.add(summary.revisionContext.planningThreadId)
    if (summary.workbenchPhase === 'product' || summary.workbenchPhase === 'planning') {
      candidates.add(summary.threadId)
      if (summary.entryKey) candidates.add(summary.entryKey)
    }
  }
  const preferred = [...candidates][0] || `planning:${application.id}`
  const agent = createAgUiHttpAgent({ url: getApplicationPlanningUrl(), threadId: preferred })
  agent.addMessage({ id: randomUUID(), role: 'user', content: '定位当前应用规划的本机执行现场。' })
  let result: { status?: string; threadId?: string; error?: { message?: string } } | undefined
  const subscriber: AgentSubscriber = {
    onCustomEvent: ({ event }) => {
      if (event.name === 'planning-thread-resolved') result = event.value
    }
  }
  await agent.runAgent({ forwardedProps: { applicationPlanningRecovery: {
    action: 'resolve_thread', workspaceRoot: application.workspaceRoot, applicationId: application.id,
    candidateThreadIds: [...candidates]
  } } }, subscriber)
  if (result?.status === 'failed') throw new Error(result.error?.message || '读取本机规划会话失败。')
  return result?.threadId || preferred
}
