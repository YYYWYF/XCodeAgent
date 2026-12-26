import type { MutableRefObject, SetStateAction } from 'react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { SessionHistoryPage } from '../../../../../shared/sessionHistory'
import { useSessionHistory } from './useSessionHistory'
import { MISSING_RESTORE_SESSION_MESSAGE } from '../../../pages/workbenchEntryMessages'
import { enqueueSessionSave } from './sessionSaveQueue'
import { isModificationSession, modificationArtifact, modificationTitle, MODIFICATION_SESSION_PREFIX, type ModificationArtifact } from '../../../../../shared/modificationSession'
import { useWorkbenchPhase } from '../../../context'
import { reachedPhaseFromSessions } from '../../../workbenchPhaseNavigation'
import { AgUiChatSession } from '../../../service/agUiAgent'
import { emitConversationCreated } from '../../../service/telemetry'
import {
  createChatSession,
  createChatSessionTitle,
  deleteChatSession,
  getPersistedActiveSessionId,
  listChatSessions,
  readChatSession,
  saveChatSession,
  setPersistedActiveSessionId,
  type ChatSessionMessage,
  type ChatSessionDevelopmentTarget,
  type ChatSessionRecord,
  type ChatSessionRevisionContext,
  type ChatSessionRevisionHandoff,
  type ChatSessionSummary
} from '../../../service/chatSessions'
import type {
  ApplicationConfig,
  ApplicationLifecycle,
  ChatMessageSkill,
  EditorMode,
  WorkflowRevisionContinuation
} from '../../../typings'
import { prepareSessionDeletion } from '../../../service/applicationLifecycle'
import type { WorkbenchPhase } from '../../../workbenchPhase'
import type { AgentChatMessage } from '../types'
import {
  createSessionIdentity,
  pendingDraftKey,
  sameDevelopmentTarget,
  sessionIdentityFromSummary,
  sessionRuntimeKey,
  type SessionIdentity
} from './sessionRuntime'
import { clearEntityDesignDraftStore } from '../components/WorkflowRunCard/EntityDesignPanels'
import { useSessionRuntimeStore } from './useSessionRuntimeStore'
import { revisionContinuationOutputSession } from './revisionSession'
import {
  sessionToRestoreForPhase,
  sessionsForWorkbenchPhase,
  selectedSessionIdForPhase,
  withSelectedSessionForPhase,
  withoutDeletedSessionSelection,
  withoutEditorModeSessionSelection,
  type PhaseSessionSelection
} from './phaseSessionSelection'

export type PersistSessionInput = {
  editorMode: EditorMode
  messages: ChatSessionMessage[]
  sessionId: string
  threadId: string
  revisionContext?: ChatSessionRevisionContext
  titleFrom?: string
}

export type TestPhaseSessionTarget = {
  targetLabel: string
  pageId?: string
  apiContractId?: string
  endpointId?: string
  endpointLabel?: string
  entityId?: string
  entityLabel?: string
}

/** 创建只归属于审查阶段的新会话和 AG-UI thread。 */
export type ReviewPhaseSessionTarget = TestPhaseSessionTarget

/** 创建只归属于验收阶段的新会话和 AG-UI thread。 */
export type AcceptancePhaseSessionTarget = TestPhaseSessionTarget

/** 合并会话 revision 身份时保留已经由后端签发的 changeId。 */
function mergeRevisionSessionContext(
  current?: ChatSessionRevisionContext,
  incoming?: ChatSessionRevisionContext
): ChatSessionRevisionContext | undefined {
  if (!current) return incoming
  if (!incoming) return current
  return {
    ...current,
    ...incoming,
    changeId: incoming.changeId || current.changeId
  }
}

type UseChatSessionsParams = {
  application: ApplicationConfig
  editorMode: EditorMode
  workbenchPhase: WorkbenchPhase
  onApplicationLifecycleChange: (lifecycle: ApplicationLifecycle) => void
}

type UseChatSessionsResult = {
  activeSession?: SessionIdentity
  activeSessionId?: string
  agUiSessionsRef: MutableRefObject<Record<string, AgUiChatSession>>
  deletingSessionId?: string
  draft: string
  draftKey: string
  createDevelopmentConversation: (title: string, entryKey?: string) => Promise<SessionIdentity>
  createTestSession: (target: TestPhaseSessionTarget) => Promise<SessionIdentity>
  createReviewSession: (target: ReviewPhaseSessionTarget) => Promise<SessionIdentity>
  createAcceptanceSession: (target: AcceptancePhaseSessionTarget) => Promise<SessionIdentity>
  discardPreparedSession: (identity: SessionIdentity) => Promise<void>
  ensureActiveSession: () => Promise<SessionIdentity>
  ensureDevelopmentSession: (target: ChatSessionDevelopmentTarget) => Promise<SessionIdentity>
  ensureModificationSession: (target: ChatSessionDevelopmentTarget, artifact?: ModificationArtifact) => Promise<SessionIdentity>
  prepareElementModificationSession: (iteration: string, view: string) => Promise<string>
  ensurePlanningSession: (
    threadId: string,
    phase?: WorkbenchPhase,
    revisionContext?: ChatSessionRevisionContext,
    sourceIdentity?: SessionIdentity
  ) => Promise<SessionIdentity>
  ensureRevisionDevelopmentSession: (
    source: SessionIdentity | undefined,
    continuation: WorkflowRevisionContinuation
  ) => Promise<SessionIdentity>
  activateRevisionDevelopmentSession: (identity: SessionIdentity) => Promise<void>
  clearActiveSession: () => void
  getSessionMessages: (sessionKey: string) => AgentChatMessage[]
  loadSessionIdentity: (sessionId: string) => Promise<SessionIdentity>
  handleCreateSessionFromList: () => void
  handleDeleteSession: (sessionId: string) => Promise<void>
  handleOpenSession: (sessionId: string) => Promise<void>
  handleOpenSessionById: (sessionId: string) => Promise<void>
  openSessionForPhase: (handoff: ChatSessionRevisionHandoff, phase: WorkbenchPhase) => Promise<void>
  history?: SessionHistoryPage
  loadingHistory: boolean
  historyError?: string
  loadOlderMessages: () => Promise<void>
  loadingSessions: boolean
  messages: AgentChatMessage[]
  selectedSkills: ChatMessageSkill[]
  persistSession: (input: PersistSessionInput) => Promise<void>
  runningSessionsRef: MutableRefObject<Map<string, SessionIdentity>>
  sessionError?: string
  sessions: ChatSessionSummary[]
  /** 当前编辑模式下的完整会话列表，仅供跨阶段恢复和身份匹配使用。 */
  allSessions: ChatSessionSummary[]
  setDraftByKey: (sessionKey: string, value: string) => void
  setSelectedSkillsByKey: (sessionKey: string, value: ChatMessageSkill[]) => void
  setSessionMessages: (sessionKey: string, value: SetStateAction<AgentChatMessage[]>) => void
}

/** 管理当前阶段的会话加载、选择与持久化；切换对话时保留共用右侧工作区。 */
export function useChatSessions({
  application,
  editorMode,
  workbenchPhase,
  onApplicationLifecycleChange
}: UseChatSessionsParams): UseChatSessionsResult {
  const { recordReachedPhase } = useWorkbenchPhase()
  const [sessionSummaries, setSessionSummaries] = useState<
    Record<EditorMode, ChatSessionSummary[]>
  >({ frontend: [], backend: [] })
  const [activeSessionIds, setActiveSessionIds] = useState<PhaseSessionSelection>({})
  // 初始即标记为加载中：loadSessionsForMode 在 effect 中异步执行，
  // 首次渲染时 loadingSessions 需为 true，否则 ensurePlanningSession effect
  // 会在 sessionSummaries 为空时抢先创建重复 session，导致历史对话丢失。
  const [sessionLoadingModes, setSessionLoadingModes] = useState<
    Partial<Record<EditorMode, boolean>>
  >({ frontend: true, backend: true })
  const [sessionErrors, setSessionErrors] = useState<Partial<Record<EditorMode, string>>>({})
  const [deletingSessionIds, setDeletingSessionIds] = useState<Partial<Record<EditorMode, string>>>(
    {}
  )
  const sessionSummariesRef = useRef(sessionSummaries)
  // 显式阶段交接目标优先于 localStorage 恢复值，直到目标阶段完成一次权威加载。
  const explicitPhaseSessionTargetsRef = useRef<
    Partial<Record<EditorMode, Partial<Record<WorkbenchPhase, string>>>>
  >({})
  // 同一编辑模式只允许最后一次阶段加载写回，避免旧阶段的迟到请求覆盖新会话。
  const sessionLoadGenerationRef = useRef<Partial<Record<EditorMode, number>>>({})
  const {
    agUiSessionsRef,
    draftForKey,
    ensureAgent,
    getIdentity,
    getSessionMessages,
    hasSessionMessages,
    retainSession,
    beginSessionSave,
    finishSessionSave,
    messagesForKey,
    registerSession,
    removeSession,
    runningSessionsRef,
    selectedSkillsForKey,
    setDraftByKey,
    setSelectedSkillsByKey,
    setSessionMessages
  } = useSessionRuntimeStore()

  useEffect(() => {
    sessionSummariesRef.current = sessionSummaries
  }, [sessionSummaries])

  useEffect(() => {
    void loadSessionsForMode(editorMode, workbenchPhase)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [application.workspaceRoot, editorMode, workbenchPhase])

  const workspaceRoot = application.workspaceRoot || ''
  // 左侧会话列表仍按当前阶段展示；allSessions 只供跨阶段恢复和身份校验使用。
  const sessions = sessionsForWorkbenchPhase(sessionSummaries[editorMode], workbenchPhase)
  const allSessions = sessionSummaries[editorMode]
  const activeSessionId = selectedSessionIdForPhase(activeSessionIds, editorMode, workbenchPhase)
  const activeKey = activeSessionId
    ? sessionRuntimeKey(workspaceRoot, editorMode, activeSessionId)
    : undefined
  const retainSessionRef = useRef(retainSession)
  retainSessionRef.current = retainSession
  const pendingLoadRetentionRef = useRef<{ key: string; release: () => void }>()
  // 保留当前选中会话；layout effect 先于 Provider 的回收 effect，避免大记录刚加载就被清走。
  useLayoutEffect(() => {
    const release = activeKey ? retainSessionRef.current(activeKey) : undefined
    const pending = pendingLoadRetentionRef.current
    if (pending && pending.key === activeKey) {
      pendingLoadRetentionRef.current = undefined
      pending.release()
    }
    return release
  }, [activeKey])
  useEffect(() => () => pendingLoadRetentionRef.current?.release(), [])

  /** 异步读盘到选中提交之间也保护正文；交接预加载最多保留一个目标，下一目标接替时释放。 */
  const retainLoadedSession = (key: string): void => {
    if (key === activeKey || pendingLoadRetentionRef.current?.key === key) return
    const previous = pendingLoadRetentionRef.current
    pendingLoadRetentionRef.current = { key, release: retainSessionRef.current(key) }
    previous?.release()
  }
  const activeSession = activeKey
    ? getIdentity(activeKey) ||
      sessionIdentityFromSummary(
        sessions.find((session) => session.id === activeSessionId),
        editorMode,
        workspaceRoot
      )
    : undefined
  const draftKey = activeSession?.key || pendingDraftKey(workspaceRoot, editorMode)
  const draft = draftForKey(draftKey)
  const messages = activeSession ? messagesForKey(activeSession.key) : []
  const selectedSkills = selectedSkillsForKey(draftKey)
  const loadingSessions = Boolean(sessionLoadingModes[editorMode])
  const deletingSessionId = deletingSessionIds[editorMode]
  const sessionError = sessionErrors[editorMode]

  const { history, loadingHistory, historyError, loadOlderMessages } = useSessionHistory(activeSession)

  /** 更新指定编辑模式下的会话摘要，同时保持更新时间倒序。 */
  const replaceSessionSummary = (mode: EditorMode, summary: ChatSessionSummary): void => {
    const nextModeSummaries = [
      summary,
      ...sessionSummariesRef.current[mode].filter((item) => item.id !== summary.id)
    ].sort((a, b) => b.updatedAt - a.updatedAt)
    sessionSummariesRef.current = {
      ...sessionSummariesRef.current,
      [mode]: nextModeSummaries
    }
    setSessionSummaries((currentSummaries) => ({
      ...currentSummaries,
      [mode]: nextModeSummaries
    }))
  }

  /** 加载会话并只为当前工作台阶段恢复最近的目标会话。 */
  const loadSessionsForMode = async (mode: EditorMode, phase: WorkbenchPhase): Promise<void> => {
    const generation = (sessionLoadGenerationRef.current[mode] || 0) + 1
    sessionLoadGenerationRef.current[mode] = generation
    if (!application.workspaceRoot) {
      setSessionSummaries((current) => ({ ...current, [mode]: [] }))
      setActiveSessionIds((current) => withoutEditorModeSessionSelection(current, mode))
      setSessionLoadingModes((current) => ({ ...current, [mode]: false }))
      return
    }

    setSessionLoadingModes((current) => ({ ...current, [mode]: true }))
    setSessionErrors((current) => ({ ...current, [mode]: undefined }))
    try {
      const nextSessions = await listChatSessions(application.workspaceRoot, mode)
      // 阶段或工作区已经触发了更新加载时，旧请求不得再写 session/activeSessionId。
      if (sessionLoadGenerationRef.current[mode] !== generation) return
      // 会话目录含全部阶段，恢复已走过的阶段无需切换会话或重跑工作流；空会话不计入。
      recordReachedPhase(reachedPhaseFromSessions(nextSessions))
      sessionSummariesRef.current = {
        ...sessionSummariesRef.current,
        [mode]: nextSessions
      }
      setSessionSummaries((current) => ({ ...current, [mode]: nextSessions }))
      if (nextSessions.length === 0) {
        setActiveSessionIds((current) => withoutEditorModeSessionSelection(current, mode))
        return
      }
      // 所有阶段使用同一展示规则：进入时打开最近一次会话，不依赖规划或修订身份。
      const explicitSessionId = explicitPhaseSessionTargetsRef.current[mode]?.[phase]
      const sessionToOpen = sessionToRestoreForPhase(
        nextSessions,
        phase,
        explicitSessionId
      )
      if (sessionToOpen) {
        await openChatSession(mode, sessionToOpen.id, phase)
        if (explicitPhaseSessionTargetsRef.current[mode]?.[phase] === sessionToOpen.id) {
          delete explicitPhaseSessionTargetsRef.current[mode]?.[phase]
        }
      } else {
        setActiveSessionIds((current) =>
          withSelectedSessionForPhase(current, mode, phase, undefined)
        )
        if (explicitSessionId) {
          setSessionErrors((current) => ({
            ...current,
            [mode]: MISSING_RESTORE_SESSION_MESSAGE
          }))
        }
      }
    } catch (caughtError) {
      setSessionErrors((current) => ({
        ...current,
        [mode]: caughtError instanceof Error ? caughtError.message : '读取本地会话失败。'
      }))
    } finally {
      if (sessionLoadGenerationRef.current[mode] === generation) {
        setSessionLoadingModes((current) => ({ ...current, [mode]: false }))
      }
    }
  }

  /** 将指定会话加载到运行时，并登记到其明确所属的工作台阶段。 */
  const openChatSession = async (
    mode: EditorMode,
    sessionId: string,
    phase: WorkbenchPhase = workbenchPhase
  ): Promise<void> => {
    if (!application.workspaceRoot) return

    await loadChatSessionIdentity(mode, sessionId)

    setActiveSessionIds((current) => withSelectedSessionForPhase(current, mode, phase, sessionId))
    setPersistedActiveSessionId(application.id, mode, phase, sessionId)
  }

  /** 只把持久化会话装入运行时，不改变当前阶段和当前选中会话。 */
  const loadChatSessionIdentity = async (
    mode: EditorMode,
    sessionId: string
  ): Promise<SessionIdentity> => {
    if (!application.workspaceRoot) throw new Error('加载会话前需要选择工作目录。')
    const key = sessionRuntimeKey(application.workspaceRoot, mode, sessionId)
    retainLoadedSession(key)
    const existingIdentity = getIdentity(key)
    if (existingIdentity && hasSessionMessages(key)) {
      ensureAgent(existingIdentity)
      return existingIdentity
    }
    const release = retainSession(key)
    try {
      const session = await readChatSession(application.workspaceRoot, mode, sessionId)
      const identity = createSessionIdentity({
        workspaceRoot: application.workspaceRoot,
        editorMode: mode,
        sessionId: session.id,
        threadId: session.threadId,
        workflowId: session.workflowId,
        workbenchPhase: session.workbenchPhase,
        stage: session.stage,
        sequence: session.sequence,
        entryKey: session.entryKey,
        developmentTarget: session.developmentTarget,
        revisionContext: session.revisionContext
      })
      registerSession(identity, session.messages, undefined, session.history)
      return identity
    } finally {
      release()
    }
  }

  /** 打开当前阶段侧栏中的会话，禁止通过旧列表跨阶段切换。 */
  const handleOpenSession = async (sessionId: string): Promise<void> => {
    if (sessionId === activeSessionId || loadingSessions) return
    setSessionLoadingModes((current) => ({ ...current, [editorMode]: true }))
    setSessionErrors((current) => ({ ...current, [editorMode]: undefined }))
    try {
      const summary = sessions.find((session) => session.id === sessionId)
      if (!summary) throw new Error('当前阶段不存在该会话。')
      await openChatSession(editorMode, sessionId, summary.workbenchPhase)
    } catch (caughtError) {
      setSessionErrors((current) => ({
        ...current,
        [editorMode]: caughtError instanceof Error ? caughtError.message : '打开本地会话失败。'
      }))
    } finally {
      setSessionLoadingModes((current) => ({ ...current, [editorMode]: false }))
    }
  }

  /** 打开当前编辑模式下任意工作台阶段的会话，用于 owner dock 的跨阶段跳转。 */
  const handleOpenSessionById = async (sessionId: string): Promise<void> => {
    if (sessionId === activeSessionId || loadingSessions) return
    setSessionLoadingModes((current) => ({ ...current, [editorMode]: true }))
    setSessionErrors((current) => ({ ...current, [editorMode]: undefined }))
    try {
      const summary = sessionSummariesRef.current[editorMode].find(
        (session) => session.id === sessionId
      )
      if (!summary) throw new Error('目标 owner 会话不存在或已被删除。')
      await openChatSession(editorMode, sessionId, summary.workbenchPhase)
    } catch (caughtError) {
      setSessionErrors((current) => ({
        ...current,
        [editorMode]: caughtError instanceof Error ? caughtError.message : '打开 owner 会话失败。'
      }))
    } finally {
      setSessionLoadingModes((current) => ({ ...current, [editorMode]: false }))
    }
  }

  /** 显式打开另一个阶段中的会话，用于正式二次修改的阶段交接。 */
  const openSessionForPhase = async (
    handoff: ChatSessionRevisionHandoff,
    phase: WorkbenchPhase
  ): Promise<void> => {
    const summary = sessionSummariesRef.current[editorMode].find((session) => {
      const identityMatches =
        session.id === handoff.targetSessionId &&
        session.threadId === handoff.targetConversationThreadId &&
        session.workbenchPhase === phase
      if (!identityMatches) return false
      if (handoff.kind === 'revision_development') return session.stage === 'DEVELOPMENT'
      return (
        session.revisionContext?.impactInteractionId === handoff.impactInteractionId &&
        (handoff.kind === 'formal_revision' ||
          (handoff.kind === 'revision_planning' &&
            session.stage === 'PLAN' &&
            session.revisionContext.sessionRole === 'design' &&
            session.revisionContext.changeId === handoff.changeId))
      )
    })
    if (!summary) throw new Error('目标二次修改会话不存在、身份不匹配或已被删除。')
    explicitPhaseSessionTargetsRef.current[editorMode] = {
      ...explicitPhaseSessionTargetsRef.current[editorMode],
      [phase]: summary.id
    }
    try {
      await openChatSession(editorMode, summary.id, phase)
    } catch (error) {
      if (explicitPhaseSessionTargetsRef.current[editorMode]?.[phase] === summary.id) {
        delete explicitPhaseSessionTargetsRef.current[editorMode]?.[phase]
      }
      throw error
    }
  }

  /** 清空当前会话选择，用于实体设计确认后回到实体信息展示界面。 */
  const clearActiveSession = (): void => {
    setActiveSessionIds((current) =>
      withSelectedSessionForPhase(current, editorMode, workbenchPhase, undefined)
    )
    setPersistedActiveSessionId(application.id, editorMode, workbenchPhase, undefined)
  }

  /** 创建只归属于工作台阶段的独立会话。 */
  const createNewSession = async (options?: {
    activate?: boolean
    entryKey?: string
    title?: string
    workbenchPhase?: WorkbenchPhase
    revisionContext?: ChatSessionRevisionContext
    developmentTarget?: ChatSessionDevelopmentTarget
  }): Promise<SessionIdentity> => {
    if (!application.workspaceRoot) {
      throw new Error('创建会话前需要选择工作目录。')
    }

    const sessionWorkbenchPhase = options?.workbenchPhase || workbenchPhase
    const session = await createChatSession({
      workspaceRoot: application.workspaceRoot,
      workflowId: application.id,
      editorMode,
      workbenchPhase: sessionWorkbenchPhase,
      entryKey: options?.entryKey,
      title: options?.title || '新对话',
      revisionContext: options?.revisionContext,
      developmentTarget: options?.developmentTarget
    })
    if (session.editorMode !== editorMode) {
      throw new Error('同一阶段入口已由另一个编辑模式创建，不能重复接管。')
    }
    const identity = createSessionIdentity({
      workspaceRoot: application.workspaceRoot,
      editorMode,
      sessionId: session.id,
      threadId: session.threadId,
      workflowId: session.workflowId,
      workbenchPhase: session.workbenchPhase,
      stage: session.stage,
      sequence: session.sequence,
      entryKey: session.entryKey,
      developmentTarget: session.developmentTarget,
      revisionContext: session.revisionContext
    })
    const agUiSession = new AgUiChatSession(session.threadId)

    registerSession(identity, session.messages, agUiSession, session.history)
    setDraftByKey(identity.key, '')
    if (options?.activate !== false) {
      setActiveSessionIds((current) =>
        withSelectedSessionForPhase(current, editorMode, sessionWorkbenchPhase, session.id)
      )
      setPersistedActiveSessionId(application.id, editorMode, sessionWorkbenchPhase, session.id)
    }

    try {
      replaceSessionSummary(editorMode, {
        ...session,
        messageCount: session.history ? session.history.total : session.messages.length
      })
      return identity
    } catch (error) {
      removeSession(identity.key)
      throw error
    }
  }

  /** 复用当前对话，或创建并统计用户首次发起的常规对话。 */
  const ensureActiveSession = async (): Promise<SessionIdentity> => {
    if (activeSession) {
      ensureAgent(activeSession)
      return activeSession
    }
    const identity = await createNewSession()
    // 业务功能埋点：新建常规对话（直接描述需求，未绑定页面/API 目标）
    emitConversationCreated({
      workspaceRoot: identity.workspaceRoot,
      projectId: identity.workflowId,
      conversationId: identity.sessionId,
      threadId: identity.threadId,
      conversationType: 'regular',
      businessStage: identity.workbenchPhase
    })
    return identity
  }

  /** 确保页面/API 开发使用绑定目标的独立会话，目标变化时不改写旧会话。 */
  const ensureDevelopmentSession = async (
    target: ChatSessionDevelopmentTarget
  ): Promise<SessionIdentity> => {
    if (workbenchPhase !== 'development') {
      throw new Error('页面/API 开发目标只能创建在 DEVELOPMENT 会话中。')
    }
    if (activeSession && !modificationArtifact(activeSession) && sameDevelopmentTarget(activeSession.developmentTarget, target)) {
      ensureAgent(activeSession)
      return activeSession
    }
    const title = target.type === 'page' ? `开发页面：${target.label}` : `开发接口：${target.label}`
    const identity = await createNewSession({ developmentTarget: target, title })
    // 业务功能埋点：新建常规对话（绑定页面/API 开发目标）
    emitConversationCreated({
      workspaceRoot: identity.workspaceRoot,
      projectId: identity.workflowId,
      conversationId: identity.sessionId,
      threadId: identity.threadId,
      conversationType: 'regular',
      businessStage: identity.workbenchPhase,
      target: identity.developmentTarget
    })
    return identity
  }

  /** 修改入口只复用本产物的修改对话，不接管已有开发历史。 */
  const ensureModificationSession = async (target: ChatSessionDevelopmentTarget, artifact?: ModificationArtifact): Promise<SessionIdentity> => {
    if (artifact === 'ui-design' && target.type !== 'page') throw new Error('修改设计稿需要指定页面。')
    if (artifact === 'api-contract' && (workbenchPhase !== 'development' || target.type !== 'endpoint')) {
      throw new Error('请从开发阶段的接口契约打开修改对话。')
    }
    const existing = sessionSummariesRef.current[editorMode].find((session) =>
      isModificationSession(session) && modificationArtifact(session) === artifact &&
      sameDevelopmentTarget(session.developmentTarget, target))
    if (existing) {
      await openChatSession(editorMode, existing.id, 'development')
      return loadChatSessionIdentity(editorMode, existing.id)
    }
    return createNewSession({ workbenchPhase: 'development', developmentTarget: target,
      entryKey: `${MODIFICATION_SESSION_PREFIX}${artifact ? artifact + ':' : ''}${crypto.randomUUID()}`,
      title: modificationTitle(target.label, artifact) })
  }

  /** 元素修改独立于页面和接口的修改会话，交给右侧标签激活，避免异步创建时抢走焦点。 */
  const prepareElementModificationSession = async (iteration: string, view: string): Promise<string> => {
    const entryKey = `${MODIFICATION_SESSION_PREFIX}element:${JSON.stringify([editorMode, iteration, view])}`
    const existing = sessionSummariesRef.current[editorMode].find((session) =>
      session.workflowId === application.id && session.workbenchPhase === 'development' &&
      session.entryKey === entryKey)
    if (existing) return existing.id
    const identity = await createNewSession({
      workbenchPhase: 'development', entryKey, title: '元素修改', activate: false
    })
    return identity.sessionId
  }

  /** 创建或恢复同一阶段入口的可见会话，保留原 Thread 身份。 */
  const ensurePlanningSession = async (
    entryKey: string,
    phase: WorkbenchPhase = 'product',
    revisionContext?: ChatSessionRevisionContext,
    _sourceIdentity?: SessionIdentity
  ): Promise<SessionIdentity> => {
    void _sourceIdentity
    const normalizedEntryKey = entryKey.trim()
    if (!normalizedEntryKey) throw new Error('阶段入口标识不能为空。')
    const sameThreadSessions = sessionSummaries[editorMode].filter(
      (session) =>
        session.workflowId === application.id &&
        session.workbenchPhase === phase &&
        (session.entryKey === normalizedEntryKey || session.threadId === normalizedEntryKey)
    )
    if (sameThreadSessions.length > 0) {
      // 选消息最多或内存中有消息的 session，避免选中空壳重复 session 丢失历史对话。
      const best = sameThreadSessions.reduce((picked, candidate) => {
        const candidateKey = sessionRuntimeKey(
          application.workspaceRoot || '',
          editorMode,
          candidate.id
        )
        const candidateMemCount = getSessionMessages(candidateKey).length
        const pickedKey = sessionRuntimeKey(application.workspaceRoot || '', editorMode, picked.id)
        const pickedMemCount = getSessionMessages(pickedKey).length
        // 优先比内存消息数（未落盘的规划对话），再比磁盘 messageCount。
        const candidateScore = candidateMemCount * 1000 + (candidate.messageCount ?? 0)
        const pickedScore = pickedMemCount * 1000 + (picked.messageCount ?? 0)
        return candidateScore > pickedScore ? candidate : picked
      })
      const identity = sessionIdentityFromSummary(best, editorMode, application.workspaceRoot || '')
      if (identity) {
        ensureAgent(identity)
        // 内存中没有历史消息但磁盘有（应用重启后重新进入）：从磁盘加载消息，
        // 避免规划对话历史丢失。内存已有消息（同一进程内切换工作区）则直接复用。
        const memMessages = getSessionMessages(identity.key)
        if (memMessages.length === 0 && best.messageCount !== 0) {
          try {
            const session = await readChatSession(
              application.workspaceRoot || '',
              editorMode,
              best.id
            )
            registerSession(identity, session.messages, undefined, session.history)
          } catch {
            // 读取失败不阻塞，后续流式 chunk 仍可注入。
          }
        }
        setActiveSessionIds((current) =>
          withSelectedSessionForPhase(current, editorMode, phase, best.id)
        )
        setPersistedActiveSessionId(application.id, editorMode, phase, best.id)
        return identity
      }
    }
    const identity = await createNewSession({
      entryKey: normalizedEntryKey,
      title: phase === 'planning' ? '规划 Agent' : '产品 Agent',
      workbenchPhase: phase,
      revisionContext
    })
    return identity
  }

  /** 复用本机开发会话承接后端续接；无历史时新建输出会话，不阻断正式流程。 */
  const ensureRevisionDevelopmentSession = async (
    source: SessionIdentity | undefined,
    continuation: WorkflowRevisionContinuation
  ): Promise<SessionIdentity> => {
    const summaries = sessionSummariesRef.current[editorMode]
    const existing = revisionContinuationOutputSession(summaries, application.id, source, continuation)
    if (existing) {
      try { return await loadChatSessionIdentity(editorMode, existing.id) }
      catch { /* 本地历史损坏只影响回看，后端 continuation 仍可由新会话承接。 */ }
    }
    return createNewSession({
      title: '正式修改 · 继续开发',
      entryKey: `revision-continuation:${continuation.changeId}`,
      workbenchPhase: 'development',
      activate: false
    })
  }

  /** 激活发起二次修改的原始开发会话，并将其锁定为本次阶段交接目标。 */
  const activateRevisionDevelopmentSession = async (identity: SessionIdentity): Promise<void> => {
    const summary = sessionSummariesRef.current[editorMode].find(
      (session) =>
        session.id === identity.sessionId &&
        session.threadId === identity.threadId &&
        session.workbenchPhase === 'development' &&
        session.stage === 'DEVELOPMENT'
    )
    if (!summary) throw new Error('发起二次修改的原始开发会话不存在或身份不匹配。')
    // 自动 continuation 与回执按钮共用同一显式目标，切阶段后的恢复不得降级到旧开发会话。
    explicitPhaseSessionTargetsRef.current[editorMode] = {
      ...explicitPhaseSessionTargetsRef.current[editorMode],
      development: summary.id
    }
    try {
      await openChatSession(editorMode, summary.id, 'development')
    } catch (error) {
      if (explicitPhaseSessionTargetsRef.current[editorMode]?.development === summary.id) {
        delete explicitPhaseSessionTargetsRef.current[editorMode]?.development
      }
      throw error
    }
  }

  /** 只读入指定会话的身份和消息，不改变当前阶段或当前选中会话。 */
  const loadSessionIdentity = (sessionId: string): Promise<SessionIdentity> =>
    loadChatSessionIdentity(editorMode, sessionId)

  /** 为测试阶段创建独立的空白会话和 AG-UI thread，只保留测试阶段归属。 */
  /** 创建独立开发对话并保留预览面板，供服务修复及正式修订入口使用。 */
  const createDevelopmentConversation = async (
    title: string,
    entryKey?: string
  ): Promise<SessionIdentity> => {
    const identity = await createNewSession({
      title,
      entryKey,
      workbenchPhase: 'development',
      activate: false
    })
    setActiveSessionIds((current) =>
      withSelectedSessionForPhase(current, editorMode, 'development', identity.sessionId)
    )
    setPersistedActiveSessionId(application.id, editorMode, 'development', identity.sessionId)
    return identity
  }

  const createTestSession = async (target: TestPhaseSessionTarget): Promise<SessionIdentity> => {
    const targetLabel = target.targetLabel.trim() || '当前应用'
    try {
      return await createNewSession({ title: `测试：${targetLabel}`, workbenchPhase: 'test' })
    } catch (caughtError) {
      reportSessionError(caughtError)
      throw caughtError
    }
  }

  /** 为审查阶段创建独立空白会话和 AG-UI thread，只保留审查阶段归属。 */
  const createReviewSession = async (
    target: ReviewPhaseSessionTarget
  ): Promise<SessionIdentity> => {
    const targetLabel = target.targetLabel.trim() || '当前应用'
    try {
      return await createNewSession({ title: `审查：${targetLabel}`, workbenchPhase: 'review' })
    } catch (caughtError) {
      reportSessionError(caughtError)
      throw caughtError
    }
  }

  /** 为验收阶段创建独立空白会话和 AG-UI thread，只保留验收阶段归属。 */
  const createAcceptanceSession = async (
    target: AcceptancePhaseSessionTarget
  ): Promise<SessionIdentity> => {
    const targetLabel = target.targetLabel.trim() || '当前应用'
    try {
      return await createNewSession({ title: `验收：${targetLabel}`, workbenchPhase: 'acceptance' })
    } catch (caughtError) {
      reportSessionError(caughtError)
      throw caughtError
    }
  }

  /** 新建对话只进入空白草稿态，首轮真实发送时才创建并持久化历史会话。 */
  const handleCreateSessionFromList = (): void => {
    if (!application.workspaceRoot) return
    const pendingKey = pendingDraftKey(application.workspaceRoot, editorMode)
    setDraftByKey(pendingKey, '')
    setSelectedSkillsByKey(pendingKey, [])
    setActiveSessionIds((current) =>
      withSelectedSessionForPhase(current, editorMode, workbenchPhase, undefined)
    )
    setPersistedActiveSessionId(application.id, editorMode, workbenchPhase, undefined)
    setSessionErrors((current) => ({ ...current, [editorMode]: undefined }))
  }

  const reportSessionError = (caughtError: unknown): void => {
    setSessionErrors((current) => ({
      ...current,
      [editorMode]: caughtError instanceof Error ? caughtError.message : '创建本地会话失败。'
    }))
  }

  /** 普通当前会话保留保护；修改对话允许停止并删除自身。 */
  const handleDeleteSession = async (sessionId: string): Promise<void> => {
    if (!application.workspaceRoot || deletingSessionId) return
    const key = sessionRuntimeKey(application.workspaceRoot, editorMode, sessionId)
    const target = allSessions.find((session) => session.id === sessionId)
    if (!target) return
    if (sessionId === activeSessionId && !isModificationSession(target)) return

    setDeletingSessionIds((current) => ({ ...current, [editorMode]: sessionId }))
    setSessionErrors((current) => ({ ...current, [editorMode]: undefined }))

    try {
      const lifecycle = await prepareSessionDeletion(
        application.workspaceRoot,
        sessionId,
        target.threadId
      )
      onApplicationLifecycleChange(lifecycle)
      await agUiSessionsRef.current[key]?.stop()
      // 在原保存队列末尾删除，旧流的最终保存不能在删除后把消息写回来。
      await enqueueSessionSave(key, () => deleteChatSession(application.workspaceRoot!, editorMode, sessionId))
      sessionSummariesRef.current = { ...sessionSummariesRef.current,
        [editorMode]: sessionSummariesRef.current[editorMode].filter((session) => session.id !== sessionId) }
      setSessionSummaries((current) => ({
        ...current,
        [editorMode]: current[editorMode].filter((session) => session.id !== sessionId)
      }))
      removeSession(key)
      setActiveSessionIds((current) =>
        withoutDeletedSessionSelection(current, editorMode, sessionId)
      )
      if (getPersistedActiveSessionId(application.id, editorMode, workbenchPhase) === sessionId) {
        setPersistedActiveSessionId(application.id, editorMode, workbenchPhase, undefined)
      }
      // 删除会话后清空该工作区的实体设计草稿缓存，避免新会话继承旧状态。
      clearEntityDesignDraftStore(application.workspaceRoot)
    } catch (caughtError) {
      setSessionErrors((current) => ({
        ...current,
        [editorMode]: caughtError instanceof Error ? caughtError.message : '删除本地会话失败。'
      }))
      throw caughtError
    } finally {
      setDeletingSessionIds((current) => ({ ...current, [editorMode]: undefined }))
    }
  }

  /** 删除尚未成功进入的预创建 StageSession，并清理其运行时与阶段选择。 */
  const discardPreparedSession = async (identity: SessionIdentity): Promise<void> => {
    if (!application.workspaceRoot || identity.workspaceRoot !== application.workspaceRoot) return
    if (runningSessionsRef.current.has(identity.key)) {
      throw new Error('会话仍在运行，不能回滚阶段入口。')
    }
    const summary = sessionSummariesRef.current[identity.editorMode].find(
      (session) =>
        session.id === identity.sessionId &&
        session.threadId === identity.threadId &&
        session.entryKey === identity.entryKey
    )
    if (!summary) return
    await deleteChatSession(application.workspaceRoot, identity.editorMode, identity.sessionId)
    const nextModeSummaries = sessionSummariesRef.current[identity.editorMode].filter(
      (session) => session.id !== identity.sessionId
    )
    sessionSummariesRef.current = {
      ...sessionSummariesRef.current,
      [identity.editorMode]: nextModeSummaries
    }
    setSessionSummaries((current) => ({
      ...current,
      [identity.editorMode]: current[identity.editorMode].filter(
        (session) => session.id !== identity.sessionId
      )
    }))
    setActiveSessionIds((current) =>
      withoutDeletedSessionSelection(current, identity.editorMode, identity.sessionId)
    )
    if (
      getPersistedActiveSessionId(application.id, identity.editorMode, summary.workbenchPhase) ===
      identity.sessionId
    ) {
      setPersistedActiveSessionId(
        application.id,
        identity.editorMode,
        summary.workbenchPhase,
        undefined
      )
    }
    removeSession(identity.key)
  }

  /** 持久化消息时保留会话原有阶段归属，避免异步完成后被当前顶部阶段改写。 */
  const persistSession = async (input: PersistSessionInput): Promise<void> => {
    if (!application.workspaceRoot) return
    const existingSummary = sessionSummariesRef.current[input.editorMode].find(
      (summary) => summary.id === input.sessionId
    )
    if (!existingSummary) throw new Error('会话尚未通过统一入口创建，不能直接保存。')
    const now = Date.now()
    const session: ChatSessionRecord = {
      id: input.sessionId,
      title:
        input.titleFrom && existingSummary.title === '新对话'
          ? createChatSessionTitle(input.titleFrom)
          : existingSummary?.title || '新对话',
      editorMode: input.editorMode,
      workbenchPhase: existingSummary.workbenchPhase,
      workflowId: existingSummary.workflowId,
      stage: existingSummary.stage,
      sequence: existingSummary.sequence,
      entryKey: existingSummary.entryKey,
      developmentTarget: existingSummary.developmentTarget,
      threadId: input.threadId,
      revisionContext: mergeRevisionSessionContext(
        existingSummary?.revisionContext,
        input.revisionContext
      ),
      workspaceRoot: application.workspaceRoot,
      messages: input.messages,
      createdAt: existingSummary.createdAt,
      updatedAt: now
    }
    const key = sessionRuntimeKey(application.workspaceRoot, input.editorMode, input.sessionId)
    const token = beginSessionSave(key, input.messages)
    let saved = false
    try {
      const summary = await enqueueSessionSave(key, () => saveChatSession(session, token.loadedMessageIds))
      saved = true
      // 正式修订创建时先绑定来源 checkpoint，保存后已换成目标 Thread；运行态也必须
      // 使用同一份已落盘身份，否则同进程断线重试仍会拿旧 Thread，被恢复归属检查拒绝。
      const identity = sessionIdentityFromSummary(summary, input.editorMode, application.workspaceRoot)
      if (identity) ensureAgent(identity)
      replaceSessionSummary(input.editorMode, summary)
    } finally {
      finishSessionSave(token, saved)
    }
  }

  return {
    history, loadingHistory, historyError, loadOlderMessages,
    activeSession,
    activeSessionId,
    agUiSessionsRef,
    createDevelopmentConversation,
    createTestSession,
    createReviewSession,
    createAcceptanceSession,
    discardPreparedSession,
    deletingSessionId,
    draft,
    draftKey,
    ensureActiveSession,
    ensureDevelopmentSession,
    ensureModificationSession,
    prepareElementModificationSession,
    ensurePlanningSession,
    ensureRevisionDevelopmentSession,
    activateRevisionDevelopmentSession,
    getSessionMessages,
    loadSessionIdentity,
    handleCreateSessionFromList,
    handleDeleteSession,
    handleOpenSession,
    handleOpenSessionById,
    openSessionForPhase,
    clearActiveSession,
    loadingSessions,
    messages,
    selectedSkills,
    persistSession,
    runningSessionsRef,
    sessionError,
    sessions,
    allSessions,
    setDraftByKey,
    setSelectedSkillsByKey,
    setSessionMessages
  }
}
