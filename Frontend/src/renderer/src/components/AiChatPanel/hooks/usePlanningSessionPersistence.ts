import { useCallback, useEffect, useRef } from 'react'
import type { WorkflowRunPayload } from '../../../typings'
import type { AgentChatMessage } from '../types'
import { compactPlanningMessageHistory } from '../components/MessageList/uiDesignPreviewHistory'
import { bindRevisionSessionChangeId } from './revisionSession'
import type { SessionIdentity } from './sessionRuntime'
import type { PersistSessionInput } from './useChatSessions'

/** 规划确认沿用防抖保存；停止完成后直接等待原会话写盘，避免关闭窗口丢失已显示内容。 */
export function usePlanningSessionPersistence(input: {
  identity: SessionIdentity | undefined
  workflow: WorkflowRunPayload | undefined
  getMessages: (key: string) => AgentChatMessage[]
  setMessages: (key: string, messages: AgentChatMessage[]) => void
  persist: (input: PersistSessionInput) => Promise<void>
}): {
  persistPlanningSession: (key: string) => void
  flushPlanningSession: (identity: SessionIdentity | undefined) => Promise<void>
} {
  const current = useRef(input)
  current.current = input
  const timer = useRef<number | undefined>(undefined)

  /** 保存指定会话的最新可见消息，停止期间切换会话也不能把内容写到其它 Thread。 */
  const flushPlanningSession = useCallback(async (identity: SessionIdentity | undefined): Promise<void> => {
    if (timer.current !== undefined) {
      window.clearTimeout(timer.current)
      timer.current = undefined
    }
    if (!identity) return
    const snapshot = current.current
    const original = snapshot.getMessages(identity.key)
    const messages = compactPlanningMessageHistory(original, snapshot.workflow)
    if (!messages.length) return
    if (messages !== original) snapshot.setMessages(identity.key, messages)
    await snapshot.persist({ editorMode: identity.editorMode, messages,
      sessionId: identity.sessionId, threadId: identity.threadId,
      revisionContext: bindRevisionSessionChangeId(identity.revisionContext, snapshot.workflow),
      titleFrom: '产品 Agent' })
  }, [])

  /** 普通稳定帧保留既有 800ms 防抖，不改变确认卡与输入框的展示时机。 */
  const persistPlanningSession = useCallback((key: string): void => {
    if (timer.current !== undefined) window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => {
      timer.current = undefined
      const identity = current.current.identity
      if (identity?.key !== key) return
      void flushPlanningSession(identity).catch((error) => console.warn('持久化规划会话失败。', error))
    }, 800)
  }, [flushPlanningSession])

  // 普通防抖保持原卸载行为；显式停止已在返回前等待 flush 完成。
  useEffect(() => () => {
    if (timer.current !== undefined) window.clearTimeout(timer.current)
  }, [])

  return { persistPlanningSession, flushPlanningSession }
}
