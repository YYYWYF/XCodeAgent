import { useEffect, useRef } from 'react'
import { isModificationSession, modificationArtifact, modificationTitle } from '../../../../../shared/modificationSession'
import type { ChatSessionSummary } from '../../../service/chatSessions'
import type { AssistantTab } from './useAssistantTabs'

/** 根据不可变产物目标恢复右侧修改标签，刷新只恢复显示，不发送请求。 */
export function useModificationConversations(
  scope: string,
  sessions: ChatSessionSummary[],
  loading: boolean,
  openTab: (tab: AssistantTab, view?: string) => void,
  closeSessionTabs: (sessionId: string) => void
): void {
  const restoredRef = useRef(new Map<string, string>())
  const scopeRef = useRef(scope)
  useEffect(() => {
    if (scopeRef.current !== scope) {
      scopeRef.current = scope
      restoredRef.current.clear()
    }
    if (loading) return
    const available = new Set(sessions.map((session) => session.id))
    for (const id of restoredRef.current.keys()) {
      if (available.has(id)) continue
      restoredRef.current.delete(id)
      closeSessionTabs(id)
    }
    for (const session of sessions) {
      const target = session.developmentTarget
      if (!isModificationSession(session) || !target || restoredRef.current.has(session.id)) continue
      const view = target.type === 'page' ? `page:${target.pageId}` : `api:${target.apiContractId}:${target.endpointId}`
      restoredRef.current.set(session.id, view)
      const artifact = modificationArtifact(session)
      openTab({ type: 'conversation', key: `conversation:${session.id}`,
        sessionId: session.id, label: artifact ? modificationTitle(target.label, artifact) : session.title }, view)
    }
  }, [scope, sessions, loading, openTab, closeSessionTabs])
}
