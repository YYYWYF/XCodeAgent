import { normalizeWorkspaceRoot, sameApplicationWorkspace } from './applicationWorkspace'
import type {
  ApplicationConfig,
  ApplicationLifecycle,
  PlanningRefreshState,
  WorkflowRunPayload
} from '../typings'
import { planningWorkflowPhase, planningWorkflowScope, planningWorkflowStage, retainApplicationPlanningInterrupt } from './applicationPlanningWorkflowState'
import { applicationPlanningRecoveryProjection, readApplicationPlanningAuthoritativeSnapshot } from './applicationPlanningRecovery'
import { resolveApplicationPlanningThread } from './planningThreadLocator'
import { loadStoredApplications } from './applicationStorage'
import { getApplicationLifecycleSummary } from './applicationLifecycle'
import type { ApplicationPlanningRecoveryProjection } from './applicationPlanningRecovery'
import { mergeWorkbenchProgress } from './workbenchProgressMerge'
import {
  beginConnectionRequest,
  completeConnectionRequest,
  failConnectionRequest,
  initialConnectionState,
  type ConnectionState
} from './connectionState'

export type ActivePlanningStatus = 'error' | 'ready' | 'running'
export type PlanningTransportState = 'idle' | 'running' | 'reconciling'

export type ApplicationPlanningCurrentState = {
  application: ApplicationConfig
  lifecycle: ApplicationLifecycle
  threadId: string
  transportState: PlanningTransportState
  /** Renderer 到 Backend 的通信状态；不包含任何 Workflow Recovery 事实。 */
  connection: ConnectionState
  /** 当前 renderer 是否由持久化状态恢复该规划，用于只执行一次本地产物冷恢复。 */
  restoreArtifactsFromDisk?: boolean
  /** 后端明确没有执行存档时，不展示旧确认、恢复动作或历史执行错误。 */
  checkpointMissing?: boolean
  /** 当前规划会话最近一次模型/Workflow 错误，仅用于前端实时展示。 */
  error?: string
  /** 当前规划状态只读同步失败时的界面提示。 */
  syncError?: string
  /** 当前一次显式恢复动作的失败原因，不覆盖后端签发的 Recovery ActionPlan。 */
  recoveryActionError?: string
  /** 用户正在停止生成；等待后台真实退出期间保留停止中的交互。 */
  endRequested?: boolean
  /** 本机停止代次使独立模板请求的迟到回执失效，不写入工程元数据。 */
  stopGeneration?: number
  /** 新迭代明确等待第一条需求输入；来自本次用户操作，不由生命周期推断。 */
  awaitingInitialRequest?: boolean
  workflow?: WorkflowRunPayload
  /** Backend 根据 Durable Execution、checkpoint 与 Native Interrupt 生成的唯一恢复解释。 */
  recovery?: ApplicationPlanningRecoveryProjection
}

export type ApplicationPlanningCurrentEvent = { workspaceRoot?: string } & (
  | { type: 'revision_thread_started'; applicationId: string; threadId: string; targetThreadId: string }
  | { type: 'stage_thread_handed_off'; applicationId: string; threadId: string; workflow: WorkflowRunPayload }
  | { type: 'run_started'; applicationId: string; threadId: string }
  | { type: 'run_settled'; applicationId: string; threadId: string }
  | { type: 'planning_end_started'; applicationId: string; threadId: string }
  | { type: 'template_generation_failed'; applicationId: string; threadId: string; error: string; connectionError?: string; syncError?: string }
  | { type: 'recovery_action_started'; applicationId: string; threadId: string }
  | { type: 'recovery_action_failed'; applicationId: string; threadId: string; error: string }
  | {
      type: 'workflow_received'
      applicationId: string
      threadId: string
      workflow: WorkflowRunPayload
    }
  | {
      type: 'lifecycle_received'
      applicationId: string
      threadId: string
      lifecycle: ApplicationLifecycle
    }
  | {
      type: 'run_failed'
      applicationId: string
      threadId: string
      error: string
      workflow?: WorkflowRunPayload
    }
  | {
      type: 'reconcile_started'
      applicationId: string
      threadId: string
      requestGeneration: number
    }
  | {
      type: 'reconcile_received'
      applicationId: string
      threadId: string
      workflow: WorkflowRunPayload
      recovery: ApplicationPlanningRecoveryProjection
      requestGeneration: number
    }
  | {
      type: 'reconcile_failed'
      applicationId: string
      threadId: string
      error: string
      requestGeneration: number
    }
  | { type: 'reconcile_state_failed'; applicationId: string; threadId: string;
      error: string; requestGeneration: number }
  | {
      type: 'reconcile_checkpoint_missing'
      applicationId: string
      threadId: string
      requestGeneration: number
    }
  | { type: 'clear_error'; applicationId: string; threadId: string }
  | {
      type: 'application_received'
      applicationId: string
      threadId: string
      application: ApplicationConfig
    }
)

/** 从 Pending interaction 读取可比较的服务端草稿身份。 */
function pendingDraftIdentity(value: unknown): string | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const identity = value as Record<string, unknown>
  const planningRunId = String(identity.planningRunId || '').trim()
  const draftDigest = String(identity.draftDigest || '').trim()
  return planningRunId && /^[0-9a-f]{64}$/.test(draftDigest)
    ? `${planningRunId}:${draftDigest}`
    : undefined
}

/** 判断 execution 是否为与恢复投影一致、尚未提交的 Build DAG 待确认交互。 */
function isPendingDagExecution(
  lifecycle: ApplicationLifecycle,
  refresh?: PlanningRefreshState,
  requireDraftIdentity = false
): boolean {
  const refreshIdentity = refresh
    ? pendingDraftIdentity({
        planningRunId: refresh.planningRunId,
        draftDigest: refresh.draftDigest
      })
    : undefined
  if (requireDraftIdentity && !refreshIdentity) return false
  return Object.values(lifecycle.activeExecutions || {}).some(
    (execution) =>
      (!refresh?.workflowRunId || execution.runId === refresh.workflowRunId) &&
      (!refreshIdentity ||
        pendingDraftIdentity(execution.pendingInteraction?.payload?.draftIdentity) ===
          refreshIdentity) &&
      execution.status === 'awaiting_user' &&
      !execution.pendingInteraction?.submittedAt &&
      (execution.pendingInteraction?.type === 'task_plan_confirmation' ||
        execution.pendingInteraction?.payload?.mode === 'build_task_plan_confirmation')
  )
}

/** 在持久 revision 之外合并 GET-time refresh，并保留缺失投影的既有状态。 */
function mergePlanningRefresh(
  base: ApplicationLifecycle,
  current: ApplicationLifecycle,
  incoming: ApplicationLifecycle
): ApplicationLifecycle {
  const incomingRefresh = incoming.extensions?.planningRefresh
  const currentRefresh = current.extensions?.planningRefresh
  let planningRefresh = incomingRefresh

  if (incoming.revision < current.revision) {
    // 低 revision 的恢复读取只在能被当前 Pending execution 直接印证时采用。
    planningRefresh =
      incomingRefresh?.source === 'pending_plan' &&
      incomingRefresh.status === 'awaiting_confirmation' &&
      isPendingDagExecution(base, incomingRefresh, true)
        ? incomingRefresh
        : currentRefresh
  } else if (!incomingRefresh) {
    // 缺少 projection 只表示本次 lifecycle 帧没有提供它，不能把已有权威 GET 结果清掉；
    // 只有 Backend 明确返回 none/idle 时才会替换现有 projection。
    planningRefresh = currentRefresh
  }

  if (planningRefresh === base.extensions?.planningRefresh) return base
  const extensions = { ...base.extensions }
  if (planningRefresh) extensions.planningRefresh = planningRefresh
  else delete extensions.planningRefresh
  return { ...base, extensions }
}

/** 按持久 lifecycle revision 合并 GET-time recovery projection，避免旧帧覆盖新状态。 */
function mergeExecutionRecovery(
  base: ApplicationLifecycle,
  current: ApplicationLifecycle,
  incoming: ApplicationLifecycle
): ApplicationLifecycle {
  const currentProjection = current.extensions?.executionRecovery
  const incomingProjection = incoming.extensions?.executionRecovery
  let projection: typeof currentProjection

  if (incoming.revision < current.revision) {
    // 旧持久 revision 的 GET 不能覆盖更新状态。
    projection = currentProjection
  } else if (incomingProjection) {
    // 同 revision / 新 revision 的 GET projection 都是最新 runtime authority。
    projection = incomingProjection.error
      ? { ...incomingProjection, candidates: currentProjection?.candidates || [] }
      : incomingProjection
  } else {
    // 普通 Workflow lifecycle 帧没有 GET-time projection，不能因此清掉已有 projection。
    projection = currentProjection
  }

  if (projection) {
    const activeWorkbenchRunIds = new Set(Object.keys(base.activeExecutions || {}))
    const candidates = projection.candidates.filter(
      (candidate) =>
        candidate.executionKind !== 'workbench' || activeWorkbenchRunIds.has(candidate.sourceRunId)
    )
    if (candidates.length !== projection.candidates.length) {
      // 生命周期已移除计划时，旧的 GET-time Recovery 不能越过 End 回执继续显示。
      projection = { ...projection, candidates }
    }
  }

  if (projection === base.extensions?.executionRecovery) return base

  const extensions = { ...base.extensions }
  if (projection) extensions.executionRecovery = projection
  else delete extensions.executionRecovery
  return {
    ...base,
    extensions
  }
}

/**
 * 按应用标识和单调 revision 合并持久化 lifecycle。
 * GET 时读取的会话 checkpoint 投影独立更新，不以持久化 revision 判断节点进度；
 * planningRefresh、执行恢复及任务进度仍保留各自已有的合并语义。
 */
export function latestApplicationLifecycle(
  current: ApplicationLifecycle | undefined,
  incoming: ApplicationLifecycle
): ApplicationLifecycle {
  if (!current || current.application.id !== incoming.application.id) return incoming
  const base = incoming.revision > current.revision ? incoming : current
  let merged = mergeExecutionRecovery(
    mergePlanningRefresh(base, current, incoming),
    current,
    incoming
  )
  // 只读查询返回哪个会话结果就展示哪个结果；缺字段的普通帧不冒充一次会话查询。
  for (const key of ['sessionWorkflow', 'workbenchResult'] as const) {
    if (key in incoming.extensions && merged.extensions[key] !== incoming.extensions[key]) {
      merged = { ...merged, extensions: { ...merged.extensions, [key]: incoming.extensions[key] } }
    }
  }
  return mergeWorkbenchProgress(merged, current, incoming)
}

// 直接根据权威 lifecycle 状态计算首页展示状态。
export function activePlanningStatus(workflow?: WorkflowRunPayload): ActivePlanningStatus {
  const status = workflow?.summary.status
  if (status === 'failed') return 'error'
  return status === 'running' || status === 'in_progress' ? 'running' : 'ready'
}

/** 从唯一当前状态派生首页与错误卡片所需的展示状态。 */
export function applicationPlanningDisplayStatus(
  state: ApplicationPlanningCurrentState
): ActivePlanningStatus {
  if (planningTransportBusy(state)) return 'running'
  if (state.error) return 'error'
  return activePlanningStatus(state.workflow)
}

/** 判断当前 transport 是否正在执行 Graph 写入或权威状态同步。 */
export function planningTransportBusy(
  state?: ApplicationPlanningCurrentState
): boolean {
  return state?.transportState === 'running' || state?.transportState === 'reconciling'
}

/** 从恢复投影、Workflow、lifecycle 与当前运行态中恢复真实失败原因，绝不使用恢复说明覆盖错误。 */
function recoverablePlanningFailureMessage(
  current: ApplicationPlanningCurrentState,
  workflow: WorkflowRunPayload,
  recovery: ApplicationPlanningRecoveryProjection
): string {
  const diagnosticMessage = recovery.failureDiagnostic?.message?.trim()
  if (diagnosticMessage) return diagnosticMessage

  const workflowFailure =
    workflow.summary.status === 'failed' ? workflow.summary.message?.trim() : ''
  if (workflowFailure) return workflowFailure

  const currentError = current.error?.trim()
  if (currentError && currentError !== recovery.message.trim()) return currentError

  if (recovery.failureDiagnostic?.httpStatus) {
    return `HTTP ${recovery.failureDiagnostic.httpStatus}`
  }

  if (recovery.failureDiagnostic?.code) return recovery.failureDiagnostic.code

  return '上一次计划执行失败。'
}

/** 合并当前节点现场及其恢复状态；旧继续入口不由 Run 身份决定是否保留。 */
function reducePlanningWorkflow(
  current: ApplicationPlanningCurrentState,
  workflow: WorkflowRunPayload
): ApplicationPlanningCurrentState {
  if (workflow.threadId !== current.threadId) return current
  // 新请求的进度首帧可能不带界面作用域；沿用本线程已知事实，避免重挂工作台丢失待跳转状态。
  // 仅补充展示身份，不保留旧节点、不比较 Run，也不影响新请求继续执行。
  const planningScopeId = current.workflow?.state?.planningScopeId
  if (planningScopeId && !workflow.state?.planningScopeId) {
    workflow = { ...workflow, state: { ...workflow.state, planningScopeId } }
  }
  // 运行开始不是节点切换；缺少节点的进度帧沿用本 Thread 已知位置，不保留旧确认卡。
  const previousPhase = planningWorkflowPhase(current.workflow)
  if (!planningWorkflowPhase(workflow) && previousPhase) {
    workflow = { ...workflow, summary: { ...workflow.summary, phase: previousPhase },
      state: { ...workflow.state, phase: previousPhase } }
  }
  // 进入开发及正式修订来源是导航事实；稀疏帧省略它们不代表撤销，显式新值仍直接接管。
  for (const key of ['planning_development_entered', 'formal_revision']) {
    if (workflow.state?.[key] === undefined && current.workflow?.state?.[key] !== undefined) {
      workflow = { ...workflow, state: { ...workflow.state, [key]: current.workflow.state[key] } }
    }
  }
  const mergedWorkflow = retainApplicationPlanningInterrupt(current.workflow, workflow)
  if (mergedWorkflow === current.workflow) return current
  const completed = planningWorkflowStage(mergedWorkflow) === 'ready_for_workbench'
  return {
    ...current,
    connection: completeConnectionRequest(
      current.connection,
      current.connection.requestGeneration
    ),
    workflow: mergedWorkflow,
    awaitingInitialRequest: false,
    // 当前帧携带的恢复事实随节点一起接管；没有恢复动作就撤下旧入口。
    recovery: applicationPlanningRecoveryProjection(mergedWorkflow),
    ...(completed ? { error: undefined, recoveryActionError: undefined } : {}),
    checkpointMissing: false
  }
}

/** 通过单一事件入口更新某个 application planning thread 的当前业务状态。 */
export function reduceApplicationPlanningCurrentState(
  current: ApplicationPlanningCurrentState,
  event: ApplicationPlanningCurrentEvent
): ApplicationPlanningCurrentState {
  if (event.applicationId !== current.application.id || event.threadId !== current.threadId) {
    return current
  }
  // 同业务 ID 和线程也可能来自另一个本机克隆目录；旧目录帧不能覆盖新目录。
  if (event.workspaceRoot !== undefined && normalizeWorkspaceRoot(event.workspaceRoot) !== normalizeWorkspaceRoot(current.application.workspaceRoot)) return current

  if (event.type === 'revision_thread_started') {
    // 新修改只保留界面作用域；旧节点、确认卡、输出和恢复入口留在原 Thread。
    return { ...current, threadId: event.targetThreadId,
      application: { ...current.application, planningThreadId: event.targetThreadId },
      workflow: { runId: '', threadId: event.targetThreadId, events: [], summary: { status: 'running' },
        state: { planningScopeId: planningWorkflowScope(current.workflow, current.threadId) } },
      transportState: 'idle', recovery: undefined, error: undefined, syncError: undefined,
      recoveryActionError: undefined, checkpointMissing: false, endRequested: false,
      restoreArtifactsFromDisk: false, awaitingInitialRequest: false }
  }

  if (event.type === 'stage_thread_handed_off') {
    return { ...current, threadId: event.workflow.threadId, workflow: event.workflow,
      restoreArtifactsFromDisk: true, transportState: 'idle', recovery: undefined, error: undefined,
      syncError: undefined, recoveryActionError: undefined, checkpointMissing: false,
      endRequested: false }
  }

  if (event.type === 'run_started') {
    return {
      ...current,
      error: undefined,
      transportState: 'running',
      checkpointMissing: false
    }
  }
  if (event.type === 'run_settled') {
    return { ...current, transportState: 'idle' }
  }
  if (event.type === 'planning_end_started') {
    return { ...current, endRequested: true, stopGeneration: (current.stopGeneration || 0) + 1,
      transportState: 'running', error: undefined, recoveryActionError: undefined }
  }
  if (event.type === 'template_generation_failed') {
    // 模板任务与 Planning Graph 独立；仅失败的后端校准改变连接，不制造 Graph 恢复事实。
    return {
      ...current,
      error: event.error,
      syncError: event.syncError,
      transportState: 'idle',
      connection: event.connectionError
        ? failConnectionRequest(current.connection, current.connection.requestGeneration + 1, event.connectionError)
        : event.syncError ? completeConnectionRequest(current.connection, current.connection.requestGeneration + 1) : current.connection
    }
  }
  if (event.type === 'recovery_action_started') {
    return { ...current, recoveryActionError: undefined }
  }
  if (event.type === 'recovery_action_failed') {
    return { ...current, recoveryActionError: event.error }
  }
  if (event.type === 'clear_error') {
    return current.error ? { ...current, error: undefined } : current
  }
  if (event.type === 'reconcile_started') {
    return {
      ...current,
      connection: beginConnectionRequest(current.connection, event.requestGeneration),
      transportState: 'reconciling'
    }
  }
  if (event.type === 'reconcile_failed' || event.type === 'reconcile_state_failed') {
    if (event.requestGeneration < current.connection.requestGeneration) return current
    return {
      ...current,
      connection: event.type === 'reconcile_state_failed'
        ? completeConnectionRequest(current.connection, event.requestGeneration)
        : failConnectionRequest(
          current.connection,
          event.requestGeneration,
          event.error
        ),
      syncError: event.type === 'reconcile_state_failed' ? event.error : undefined,
      transportState: 'idle'
    }
  }
  if (event.type === 'reconcile_checkpoint_missing') {
    if (event.requestGeneration < current.connection.requestGeneration) return current
    return {
      ...current,
      connection: completeConnectionRequest(current.connection, event.requestGeneration),
      transportState: 'idle',
      checkpointMissing: true,
      workflow: undefined, recovery: undefined, error: undefined, syncError: undefined,
      recoveryActionError: undefined
    }
  }
  if (event.type === 'reconcile_received') {
    if (event.requestGeneration < current.connection.requestGeneration) return current
    if (event.workflow.threadId !== current.threadId) {
      return current
    }
    // reconcile 是完整权威快照，必须覆盖本地为流式增量保留的旧 interrupt。
    let error = current.error
    if (event.recovery.reasonCode === 'PLANNING_CHECKPOINT' || event.recovery.reasonCode === 'PLANNING_DOCUMENTS') {
      error = event.workflow.summary.status === 'failed' ? event.workflow.summary.message : undefined
    } else if (event.recovery.classification === 'ready_to_continue') {
      error = recoverablePlanningFailureMessage(
        current,
        event.workflow,
        event.recovery
      )
    } else if (
      ['failed', 'blocked', 'conflict', 'legacy_unverified'].includes(
        event.recovery.classification
      )
    ) {
      error = event.recovery.message
    } else if (event.workflow.summary.status === 'failed') {
      error = event.workflow.summary.message || current.error || '规划运行失败。'
    } else {
      error = undefined
    }
    return {
      ...current,
      // 停止读取只恢复节点事实；已展示的过程正文仍来自本次内存，随原会话保存。
      workflow: current.endRequested && current.workflow?.technicalPlanningOutput
        ? { ...event.workflow, technicalPlanningOutput: current.workflow.technicalPlanningOutput }
        : event.workflow,
      checkpointMissing: false,
      recovery: event.recovery,
      endRequested: false,
      error,
      recoveryActionError: undefined,
      syncError: undefined,
      connection: completeConnectionRequest(current.connection, event.requestGeneration),
      transportState: 'idle'
    }
  }
  if (event.type === 'application_received') {
    return sameApplicationWorkspace(event.application, current.application)
      ? { ...current, application: event.application }
      : current
  }
  if (event.type === 'lifecycle_received') {
    if (event.lifecycle.application.id !== current.application.id) return current
    const lifecycle = latestApplicationLifecycle(current.lifecycle, event.lifecycle)
    return {
      ...current,
      connection: completeConnectionRequest(
        current.connection,
        current.connection.requestGeneration
      ),
      lifecycle
    }
  }
  if (event.type === 'workflow_received') {
    return reducePlanningWorkflow(current, event.workflow)
  }

  const next = event.workflow ? reducePlanningWorkflow(current, event.workflow) : current
  const error = event.error.trim() || '规划运行失败。'
  return {
    ...next,
    connection: completeConnectionRequest(
      next.connection,
      next.connection.requestGeneration
    ),
    error,
    transportState: 'idle'
  }
}

/** 冷读取只合并同目录的当前线程；目录切换由显式 startPlanning 完整重建，不能混入另一目录的 revision。 */
export function mergeRecoveredApplicationPlanning(existing: ApplicationPlanningCurrentState, incoming: ApplicationPlanningCurrentState): ApplicationPlanningCurrentState {
  if (!sameApplicationWorkspace(existing.application, incoming.application)) return existing
  if (existing.threadId !== incoming.threadId) return existing
  const next = reduceApplicationPlanningCurrentState(existing, { type: 'lifecycle_received',
    applicationId: incoming.application.id, threadId: incoming.threadId, lifecycle: incoming.lifecycle })
  return reduceApplicationPlanningCurrentState(next, { type: 'application_received',
    applicationId: incoming.application.id, threadId: incoming.threadId, application: incoming.application })
}

// 从应用目录逐一读取 Thread 或文档事实，返回全部未完成规划。
export async function loadActiveApplicationPlannings(): Promise<ApplicationPlanningCurrentState[]> {
  const recoveredActive: ApplicationPlanningCurrentState[] = []
  const applications = (await loadStoredApplications())
    // 重启后首页索引会把已创建应用重新组装为 existing-workspace，不能据此丢掉未完成规划。
    .filter((application) => application.workspaceRoot)
    .sort((left, right) => right.lastOpenedAt - left.lastOpenedAt)

  for (const application of applications) {
    try {
      const threadId = await resolveApplicationPlanningThread(application)
      const snapshot = await readApplicationPlanningAuthoritativeSnapshot(application, threadId)
      if (!snapshot || snapshot.recovery.classification === 'completed') continue
      // 身份/开发元数据不参与筛选、节点选择和卡片恢复。
      const lifecycle = await getApplicationLifecycleSummary(application)
      recoveredActive.push({
        application,
        lifecycle,
        restoreArtifactsFromDisk: true,
        threadId,
        workflow: snapshot.workflow,
        recovery: snapshot.recovery,
        connection: initialConnectionState(true),
        transportState: 'idle'
      })
    } catch (error) {
      // 历史/已删除工作区的 application-lifecycle.json 不存在属正常情况，
      // 静默跳过即可，避免每次刷新都刷屏。
      const message = error instanceof Error ? error.message : String(error)
      if (!message.includes('application-lifecycle.json 不存在')) {
        console.warn('读取应用生命周期失败', error)
      }
    }
  }
  return recoveredActive
}
