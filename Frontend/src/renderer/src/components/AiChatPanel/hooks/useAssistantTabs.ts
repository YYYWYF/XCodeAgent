import { useCallback, useEffect, useRef, useState } from 'react'
import type { AgentChatMessage } from '../types'
import type { DebugSelectionRequest } from '../types'
import type { WorkflowRunPayload } from '../../../typings'
import type { ApiDesignConfigTarget } from '../components/WorkflowRunCard/ApiDesignConfigModal'

export type ConversationTab = {
  type: 'conversation'
  key: string
  label: string
  sessionId?: string
}
export type AssistantTab =
  | ConversationTab
  | {
      type: 'page-task-plan'
      key: string
      label: string
      pageId: string
      apiContractId?: string
      pageLabel: string
    }
  | {
      type: 'temporary'
      key: string
      label: string
      sessionId: string
    }
  | {
      type: 'workflow-plan'
      key: string
      label: string
      sessionKey: string
    }
  | {
      type: 'internal-api-debug'
      key: string
      label: string
      selectionRequest?: DebugSelectionRequest
    }
  | {
      type: 'field-mapping'
      key: string
      label: string
      target?: ApiDesignConfigTarget
      gateWorkflow?: WorkflowRunPayload
    }
type TabView = { tabs: AssistantTab[]; activeKey?: string }
type TabState = { scope: string; views: Record<string, TabView> }

/** 使用首条用户消息命名会话；没有消息时使用当前任务或新会话名称。 */
export function assistantConversationLabel(messages: AgentChatMessage[], fallback: string): string {
  return (
    messages
      .find((message) => message.role === 'user' && message.content.trim())
      ?.content.trim()
      .replace(/\s+/g, ' ') || fallback
  )
}

/** 右侧标签仅存在于内存，关闭视图不操作业务文件或停止工作流。 */
export function useAssistantTabs(
  scope: string,
  conversation?: ConversationTab,
  view = 'application'
): {
  tabs: AssistantTab[]
  allTabs: AssistantTab[]
  activeTab?: AssistantTab
  openTab: (tab: AssistantTab, targetView?: string) => void
  selectTab: (key: string) => AssistantTab | undefined
  closeTab: (key: string, targetView?: string) => AssistantTab | undefined
  closeSessionTabs: (sessionId: string) => void
} {
  const [state, setState] = useState<TabState>(() => ({
    scope,
    views: {
      [view]: {
        tabs: view === 'application' && conversation ? [conversation] : [],
        activeKey: view === 'application' ? conversation?.key : undefined
      }
    }
  }))
  const stateRef = useRef(state)
  const conversationRef = useRef(conversation)
  conversationRef.current = conversation

  /** 只更新点击时所属产物的内存视图，其他产物的标签和选中项原样保留。 */
  const commit = useCallback(
    (update: (current: TabView) => TabView, targetView = view): TabView => {
      const base = stateRef.current.scope === scope ? stateRef.current : { scope, views: {} }
      const next = update(base.views[targetView] || { tabs: [] })
      const updated = { scope, views: { ...base.views, [targetView]: next } }
      stateRef.current = updated
      setState(updated)
      return next
    },
    [scope, view]
  )

  /** 用户主动打开标签时复用已有页签，保持其他标签的阅读位置。 */
  const openTab = useCallback(
    (tab: AssistantTab, targetView = view): void => {
      commit((current) => {
        const tabs = current.tabs.filter(
          (item) =>
            !(
              item.type === 'conversation' &&
              !item.sessionId &&
              tab.type === 'conversation' &&
              tab.sessionId
            )
        )
        return {
          ...current,
          tabs: tabs.some((item) => item.key === tab.key)
            ? tabs.map((item) => (item.key === tab.key ? tab : item))
            : [...tabs, tab],
          activeKey: tab.key
        }
      }, targetView)
    },
    [commit, view]
  )

  /** 切换当前可见标签；会话的加载仍交给已有会话管理器。 */
  const selectTab = useCallback(
    (key: string): AssistantTab | undefined => {
      const next = commit((current) =>
        current.tabs.some((tab) => tab.key === key) ? { ...current, activeKey: key } : current
      )
      return next.tabs.find((tab) => tab.key === next.activeKey)
    },
    [commit]
  )

  /** 关闭当前标签后选择相邻标签，最后一个关闭后保留空态。 */
  const closeTab = useCallback(
    (key: string, targetView = view): AssistantTab | undefined => {
      const next = commit((current) => {
        const index = current.tabs.findIndex((tab) => tab.key === key)
        const tabs = current.tabs.filter((tab) => tab.key !== key)
        return {
          ...current,
          tabs,
          activeKey:
            current.activeKey === key
              ? tabs[Math.min(Math.max(index - 1, 0), tabs.length - 1)]?.key
              : current.activeKey
        }
      }, targetView)
      return next.tabs.find((tab) => tab.key === next.activeKey)
    },
    [commit, view]
  )

  /** 删除会话时移除它在各产物和对话管理中打开的所有标签。 */
  const closeSessionTabs = useCallback((sessionId: string): void => {
    for (const [targetView, current] of Object.entries(stateRef.current.views)) {
      for (const tab of current.tabs) {
        if (tab.type === 'conversation' && tab.sessionId === sessionId) closeTab(tab.key, targetView)
      }
    }
  }, [closeTab])

  /** 通用会话区沿用自动打开；产物区只由原有入口打开，浏览切换不会带入别处会话。 */
  useEffect(() => {
    const currentConversation = conversationRef.current
    if (view !== 'application' || !currentConversation) {
      commit((current) => current)
      return
    }
    openTab(currentConversation)
  }, [scope, view, conversation?.key, commit, openTab])

  const views = state.scope === scope ? state.views : {}
  const visible = views[view] || { tabs: [] }
  const tabs = visible.tabs.map((tab) =>
    conversation && tab.key === conversation.key ? conversation : tab
  )
  return {
    tabs,
    // 隐藏的临时问答仍挂载在原位置，避免切换产物时丢掉未发送的输入。
    allTabs: Array.from(
      new Map(
        Object.values(views)
          .flatMap((item) => item.tabs)
          .map((tab) => [tab.key, tab])
      ).values()
    ),
    activeTab: tabs.find((tab) => tab.key === visible.activeKey),
    openTab,
    selectTab,
    closeTab,
    closeSessionTabs
  }
}
