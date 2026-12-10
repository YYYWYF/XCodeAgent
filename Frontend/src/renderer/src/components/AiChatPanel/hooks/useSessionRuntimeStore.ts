import type { MutableRefObject, ReactNode, SetStateAction } from 'react'
import { createContext, createElement, useContext, useEffect, useRef, useState } from 'react'
import { SessionMessageCache, type SessionSaveToken } from './sessionMessageCache'
import type { SessionHistoryPage } from '../../../../../shared/sessionHistory'
import { AgUiChatSession } from '../../../service/agUiAgent'
import { readSessionDraft, writeSessionDraft } from '../../../service/sessionDrafts'
import { isModificationSession } from '../../../../../shared/modificationSession'
import { clearEntityDesignDraftStore } from '../components/WorkflowRunCard/EntityDesignPanels'
import type { ChatMessageSkill } from '../../../typings'
import type { AgentChatMessage } from '../types'
import {
  isDagPlanningPhase,
  isSameDagPlanningScope,
  sessionRuntimeKeyBelongsToWorkspace,
  type SessionExecutionEntry,
  type SessionIdentity
} from './sessionRuntime'

export type SessionRuntimeStore = {
  agUiSessionsRef: MutableRefObject<Record<string, AgUiChatSession>>
  acquireSessionExecution: (
    identity: SessionIdentity,
    conversation: boolean,
    phase?: string,
    executionThreadId?: string
  ) => SessionExecutionEntry | undefined
  runningSessionsRef: MutableRefObject<Map<string, SessionIdentity>>
  clearWorkspace: (workspaceRoot: string) => Promise<void>
  draftForKey: (sessionKey: string) => string
  ensureAgent: (identity: SessionIdentity) => AgUiChatSession
  getIdentity: (sessionKey: string) => SessionIdentity | undefined
  getSessionMessages: (sessionKey: string) => AgentChatMessage[]
  hasSessionMessages: (sessionKey: string) => boolean
  sessionHistory: (sessionKey: string) => SessionHistoryPage | undefined
  prependSessionHistory: (
    sessionKey: string,
    messages: AgentChatMessage[],
    page: SessionHistoryPage
  ) => void
  retainSession: (sessionKey: string) => () => void
  beginSessionSave: (sessionKey: string, messages: AgentChatMessage[]) => SessionSaveToken
  finishSessionSave: (token: SessionSaveToken, success: boolean) => void
  messagesForKey: (sessionKey: string) => AgentChatMessage[]
  selectedSkillsForKey: (sessionKey: string) => ChatMessageSkill[]
  registerSession: (
    identity: SessionIdentity,
    messages: AgentChatMessage[],
    agent?: AgUiChatSession,
    history?: SessionHistoryPage
  ) => void
  removeSession: (sessionKey: string) => void
  releaseSessionExecution: (sessionKey: string) => void
  releasePreviewMaintenanceExecutions: (workspaceRoot: string) => void
  sessionExecutions: SessionExecutionEntry[]
  setDraftByKey: (sessionKey: string, value: string) => void
  setSelectedSkillsByKey: (sessionKey: string, value: ChatMessageSkill[]) => void
  setSessionMessages: (sessionKey: string, value: SetStateAction<AgentChatMessage[]>) => void
  updateSessionExecutionStatus: (
    sessionKey: string,
    status: SessionExecutionEntry['status']
  ) => void
  updateSessionExecutionPhase: (sessionKey: string, phase?: string) => void
}

const SessionRuntimeContext = createContext<SessionRuntimeStore | undefined>(undefined)

/** 在应用入口层创建会话运行态，使隐藏工作台时 AG-UI 会话与草稿继续存活。 */
export function SessionRuntimeProvider({ children }: { children: ReactNode }): JSX.Element {
  const store = useSessionRuntimeStoreState()
  return createElement(SessionRuntimeContext.Provider, { value: store }, children)
}

/** 读取应用级会话运行态，避免在可卸载的聊天面板内重复创建 store。 */
export function useSessionRuntimeStore(): SessionRuntimeStore {
  const store = useContext(SessionRuntimeContext)
  if (!store) {
    throw new Error('useSessionRuntimeStore 必须在 SessionRuntimeProvider 内使用')
  }
  return store
}

/** 创建会话运行态的具体状态容器，仅允许由应用级 Provider 持有。 */
function useSessionRuntimeStoreState(): SessionRuntimeStore {
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [messagesRevision, notifyMessages] = useState(0)
  const cacheRef = useRef(new SessionMessageCache())
  const [selectedSkillsBySession, setSelectedSkillsBySession] = useState<
    Record<string, ChatMessageSkill[]>
  >({})
  const agUiSessionsRef = useRef<Record<string, AgUiChatSession>>({})
  const runningSessionsRef = useRef<Map<string, SessionIdentity>>(new Map())
  const sessionExecutionsRef = useRef<Record<string, SessionExecutionEntry>>({})
  const [sessionExecutions, setSessionExecutions] = useState<Record<string, SessionExecutionEntry>>(
    {}
  )
  const identitiesRef = useRef<Record<string, SessionIdentity>>({})
  const cache = cacheRef.current

  // React 提交后再回收，让新选中会话的 layout effect 先登记保护；不新增空闲定时器。
  useEffect(() => {
    const evicted = cache.evict(
      (key) =>
        runningSessionsRef.current.has(key) ||
        Boolean(sessionExecutionsRef.current[key]) ||
        Boolean(agUiSessionsRef.current[key]?.hasActiveRun())
    )
    if (!evicted.length) return
    evicted.forEach((key) => {
      delete agUiSessionsRef.current[key]
    })
    notifyMessages((revision) => revision + 1)
  }, [cache, messagesRevision, sessionExecutions])

  /** 暂时保留当前视图或异步加载中的会话，释放后再按预算回收。 */
  const retainSession = (key: string): (() => void) => {
    const release = cache.retain(key)
    return () => {
      release()
      notifyMessages((revision) => revision + 1)
    }
  }

  /** 完成落盘后按精确版本更新可回收资格，失败仍保留内存内容。 */
  const finishSessionSave = (token: SessionSaveToken, success: boolean): void => {
    cache.finishSave(token, success)
    notifyMessages((revision) => revision + 1)
  }

  /** 更新指定会话的未发送输入草稿。 */
  const setDraftByKey = (sessionKey: string, value: string): void => {
    if (isModificationSession(identitiesRef.current[sessionKey])) writeSessionDraft(sessionKey, value)
    setDrafts((current) => ({ ...current, [sessionKey]: value }))
  }

  /** 更新指定会话草稿内的技能标签，避免跨会话串用。 */
  const setSelectedSkillsByKey = (sessionKey: string, value: ChatMessageSkill[]): void => {
    setSelectedSkillsBySession((current) => ({ ...current, [sessionKey]: value }))
  }

  /** 同步更新指定会话的消息引用和渲染状态。 */
  const setSessionMessages = (
    sessionKey: string,
    value: SetStateAction<AgentChatMessage[]>
  ): void => {
    const currentMessages = cache.read(sessionKey)
    const nextMessages =
      typeof value === 'function'
        ? (value as (current: AgentChatMessage[]) => AgentChatMessage[])(currentMessages)
        : value
    cache.update(sessionKey, nextMessages)
    notifyMessages((revision) => revision + 1)
  }

  /** 返回指定会话的 AG-UI 客户端，不存在时按 threadId 创建。 */
  const ensureAgent = (identity: SessionIdentity): AgUiChatSession => {
    identitiesRef.current[identity.key] = identity
    return (
      agUiSessionsRef.current[identity.key] ||
      (agUiSessionsRef.current[identity.key] = new AgUiChatSession(identity.threadId))
    )
  }

  /** 注册已恢复或新建的会话身份、消息及可选 AG-UI 客户端。 */
  const registerSession = (
    identity: SessionIdentity,
    messages: AgentChatMessage[],
    agent?: AgUiChatSession,
    history?: SessionHistoryPage
  ): void => {
    identitiesRef.current[identity.key] = identity
    if (agent) agUiSessionsRef.current[identity.key] = agent
    else ensureAgent(identity)
    cache.restore(identity.key, messages, history)
    notifyMessages((revision) => revision + 1)
  }

  /** 原子登记本地 execution；只有 DAG Planning 才阻止其它会话跨阶段发送。 */
  const acquireSessionExecution = (
    identity: SessionIdentity,
    conversation: boolean,
    phase?: string,
    executionThreadId?: string
  ): SessionExecutionEntry | undefined => {
    const blockingExecution = Object.values(sessionExecutionsRef.current).find(
      (entry) =>
        entry.identity.key === identity.key ||
        ((isDagPlanningPhase(entry.phase) || (!entry.conversation && Boolean(entry.identity.developmentTarget)
          && Boolean(identity.developmentTarget))) && isSameDagPlanningScope(entry.identity, identity))
    )
    if (blockingExecution) return blockingExecution
    // SessionIdentity.threadId 是可见会话线程；DAG ownership 必须记录真实 Graph 执行线程。
    // 预览等没有独立 Graph 线程的调用仍可沿用会话线程作为本地 execution 标识。
    const workflowExecutionThreadId = executionThreadId?.trim() || identity.threadId
    const entry: SessionExecutionEntry = {
      identity,
      executionThreadId: workflowExecutionThreadId,
      status: 'starting',
      conversation,
      phase: phase?.trim() || undefined
    }
    sessionExecutionsRef.current = { ...sessionExecutionsRef.current, [identity.key]: entry }
    runningSessionsRef.current.set(identity.key, identity)
    setSessionExecutions(sessionExecutionsRef.current)
    return undefined
  }

  /** 更新已占用执行权的会话状态，未知会话不得凭空创建运行记录。 */
  const updateSessionExecutionStatus = (
    sessionKey: string,
    status: SessionExecutionEntry['status']
  ): void => {
    const current = sessionExecutionsRef.current[sessionKey]
    if (!current || current.status === status) return
    sessionExecutionsRef.current = {
      ...sessionExecutionsRef.current,
      [sessionKey]: { ...current, status }
    }
    setSessionExecutions(sessionExecutionsRef.current)
  }

  /** 同步本地 execution 当前节点，使进入 prepare_build_tasks 后才形成 DAG 跨会话锁。 */
  const updateSessionExecutionPhase = (sessionKey: string, phase?: string): void => {
    const current = sessionExecutionsRef.current[sessionKey]
    const normalizedPhase = phase?.trim() || undefined
    if (!current || current.phase === normalizedPhase) return
    sessionExecutionsRef.current = {
      ...sessionExecutionsRef.current,
      [sessionKey]: { ...current, phase: normalizedPhase }
    }
    setSessionExecutions(sessionExecutionsRef.current)
  }

  /** 在 AG-UI Run 到达终态后释放本地 execution，使 DAG 锁和会话运行态一起收口。 */
  const releaseSessionExecution = (sessionKey: string): void => {
    runningSessionsRef.current.delete(sessionKey)
    if (!sessionExecutionsRef.current[sessionKey]) return
    sessionExecutionsRef.current = omitKey(sessionExecutionsRef.current, sessionKey)
    setSessionExecutions(sessionExecutionsRef.current)
  }

  /** 退出工作台时只释放预览修复会话占用，保留普通会话和后台工作流运行态。 */
  const releasePreviewMaintenanceExecutions = (workspaceRoot: string): void => {
    const removableKeys = Object.entries(sessionExecutionsRef.current)
      .filter(
        ([, entry]) =>
          entry.identity.workspaceRoot === workspaceRoot &&
          entry.identity.entryKey?.startsWith('preview-repair:')
      )
      .map(([sessionKey]) => sessionKey)
    if (!removableKeys.length) return
    removableKeys.forEach((sessionKey) => runningSessionsRef.current.delete(sessionKey))
    sessionExecutionsRef.current = Object.fromEntries(
      Object.entries(sessionExecutionsRef.current).filter(
        ([sessionKey]) => !removableKeys.includes(sessionKey)
      )
    )
    setSessionExecutions(sessionExecutionsRef.current)
  }

  /** 从内存运行态中清理已删除会话的全部关联状态。 */
  const removeSession = (sessionKey: string): void => {
    writeSessionDraft(sessionKey, '')
    // 后端删除准备已确认真实退出，同时撤下本地 DAG 占用和运行登记。
    releaseSessionExecution(sessionKey)
    delete agUiSessionsRef.current[sessionKey]
    delete identitiesRef.current[sessionKey]
    cache.remove(sessionKey)
    notifyMessages((revision) => revision + 1)
    setDrafts((current) => omitKey(current, sessionKey))
    setSelectedSkillsBySession((current) => omitKey(current, sessionKey))
  }

  /** 停止并清理指定工作区的全部会话运行态，确保删除项目后不残留消息或草稿。 */
  const clearWorkspace = async (workspaceRoot: string): Promise<void> => {
    const sessionKeys = new Set([
      ...Object.keys(agUiSessionsRef.current),
      ...Object.keys(identitiesRef.current),
      ...cache.keys(),
      ...runningSessionsRef.current.keys()
    ])
    const workspaceKeys = [...sessionKeys].filter((sessionKey) =>
      sessionRuntimeKeyBelongsToWorkspace(sessionKey, workspaceRoot)
    )
    const activeAgents = workspaceKeys
      .map((sessionKey) => agUiSessionsRef.current[sessionKey])
      .filter((agent): agent is AgUiChatSession => Boolean(agent))

    await Promise.allSettled(activeAgents.map((agent) => agent.stop()))
    workspaceKeys.forEach((sessionKey) => {
      writeSessionDraft(sessionKey, '')
      delete agUiSessionsRef.current[sessionKey]
      delete identitiesRef.current[sessionKey]
      cache.remove(sessionKey)
      runningSessionsRef.current.delete(sessionKey)
    })
    sessionExecutionsRef.current = omitWorkspaceExecutionEntries(
      sessionExecutionsRef.current,
      workspaceRoot
    )
    setSessionExecutions(sessionExecutionsRef.current)
    notifyMessages((revision) => revision + 1)
    setDrafts((current) => omitWorkspaceKeys(current, workspaceRoot))
    setSelectedSkillsBySession((current) => omitWorkspaceKeys(current, workspaceRoot))
    // 项目删除后同时清理实体设计草稿缓存，避免残留跨会话状态。
    clearEntityDesignDraftStore(workspaceRoot)
  }

  return {
    acquireSessionExecution,
    agUiSessionsRef,
    clearWorkspace,
    draftForKey: (sessionKey) => drafts[sessionKey] ??
      (isModificationSession(identitiesRef.current[sessionKey]) ? readSessionDraft(sessionKey) : ''),
    ensureAgent,
    getIdentity: (sessionKey) => identitiesRef.current[sessionKey],
    getSessionMessages: (sessionKey) => cache.read(sessionKey),
    hasSessionMessages: (sessionKey) => cache.has(sessionKey),
    sessionHistory: (sessionKey) => cache.history(sessionKey),
    prependSessionHistory: (sessionKey, messages, page) => {
      cache.prepend(sessionKey, messages, page)
      notifyMessages((revision) => revision + 1)
    },
    retainSession,
    beginSessionSave: (sessionKey, messages) => cache.beginSave(sessionKey, messages),
    finishSessionSave,
    messagesForKey: (sessionKey) => cache.read(sessionKey),
    runningSessionsRef,
    selectedSkillsForKey: (sessionKey) => selectedSkillsBySession[sessionKey] || [],
    registerSession,
    removeSession,
    releaseSessionExecution,
    releasePreviewMaintenanceExecutions,
    sessionExecutions: Object.values(sessionExecutions),
    setDraftByKey,
    setSelectedSkillsByKey,
    setSessionMessages,
    updateSessionExecutionPhase,
    updateSessionExecutionStatus
  }
}

/** 删除指定工作区的执行登记，避免应用删除后留下阶段锁。 */
function omitWorkspaceExecutionEntries(
  record: Record<string, SessionExecutionEntry>,
  workspaceRoot: string
): Record<string, SessionExecutionEntry> {
  return Object.fromEntries(
    Object.entries(record).filter(([, entry]) => entry.identity.workspaceRoot !== workspaceRoot)
  )
}

/** 返回移除指定工作区全部会话键后的新对象，覆盖已注册会话和未发送草稿。 */
function omitWorkspaceKeys<T>(record: Record<string, T>, workspaceRoot: string): Record<string, T> {
  return Object.fromEntries(
    Object.entries(record).filter(
      ([sessionKey]) => !sessionRuntimeKeyBelongsToWorkspace(sessionKey, workspaceRoot)
    )
  )
}

/** 返回移除指定键后的新对象，避免直接修改 React 状态。 */
function omitKey<T>(record: Record<string, T>, key: string): Record<string, T> {
  const next = { ...record }
  delete next[key]
  return next
}
