import type { WorkflowRunPayload } from '../../typings'
import { modificationArtifact } from '../../../../shared/modificationSession'
import type { DevelopmentExecution, PageDevelopmentRequest, PageDevelopmentRuntime } from '../../service/pageArtifacts'
import type { SessionExecutionEntry, SessionIdentity } from './hooks/sessionRuntime'
import type { AgentChatMessage } from './types'
import type { ChatSessionSummary, ChatSessionDevelopmentTarget } from '../../service/chatSessions'
import { sessionToRestoreForPhase } from './hooks/phaseSessionSelection'
import { workflowClarification } from './components/WorkflowRunCard/workflowClarification'

/** 仅定位当前产物会话里的重复单测消息，供宿主隐藏；不决定概览卡片的显示或提交。 */
export function pageUnitTestConfirmationWorkflow(
  workflow: WorkflowRunPayload | undefined,
  target: ChatSessionDevelopmentTarget | undefined,
  pageId: string,
  apiTarget?: { apiContractId: string; endpointId: string }
): WorkflowRunPayload | undefined {
  return matchesTarget(target, pageId, apiTarget) &&
    workflow?.summary.status === 'requires_user_input' &&
    workflowClarification(workflow)?.mode === 'unit_test_confirmation'
    ? workflow : undefined
}

/** 从已有页面开发会话打开原卡片，沿用阶段会话的最近更新选择规则。 */
export function pageDevelopmentSession(
  sessions: ChatSessionSummary[],
  pageId: string,
  apiTarget?: { apiContractId: string; endpointId: string }
): ChatSessionSummary | undefined {
  return sessionToRestoreForPhase(sessions.filter((session) =>
    !modificationArtifact(session) && matchesTarget(session.developmentTarget, pageId, apiTarget)
  ), 'development')
}

/** 页面动作沿当前步骤显示；源码扫描属于生成任务，不把已完成前置检查退回起点。 */
export function pageDevelopmentEntryPhase(
  request?: PageDevelopmentRequest,
  stage?: PageDevelopmentRuntime['stage']
): string | undefined {
  if (!request) return undefined
  if (request.action === 'restart') return 'api_design_readiness_gate'
  if (['confirm', 'continue_build', 'retry_failed_tasks'].includes(request.action)) return 'build'
  if (request.action === 'verify') return 'feature_verification'
  if (request.action === 'unit_test') return 'unit_test'
  if (request.action === 'generate' && stage === 'prerequisites') return 'api_design_readiness_gate'
  if (['generate', 'continue_generation', 'regenerate', 'revise', 'redevelop'].includes(request.action))
    return 'inspect_workspace'
  return 'api_design_readiness_gate'
}

/** 只读取当前真实内存 execution 对应的流，不把冷加载的聊天记录当作运行状态。 */
export function pageDevelopmentPresentation(
  executions: SessionExecutionEntry[],
  workspace: string,
  pageId: string,
  messagesForKey: (key: string) => AgentChatMessage[],
  apiTarget?: { apiContractId: string; endpointId: string }
): { runtime?: PageDevelopmentRuntime; outlineExecution?: DevelopmentExecution; executionIdentity?: SessionIdentity; disabledReason?: string } {
  const live = executions.filter(
    (entry) =>
      entry.identity.workspaceRoot === workspace &&
      !entry.conversation &&
      entry.identity.workbenchPhase === 'development'
  )
  const entry = live[0]
  if (!entry) return {}
  const workflow = [...messagesForKey(entry.identity.key)]
    .reverse()
    .find((message) => message.workflow?.threadId === entry.executionThreadId)?.workflow
  const scope = workflow?.state?.buildExecutionScope as
    | { type?: string; targetId?: string; apiContractId?: string }
    | undefined
  const selected = scope?.type === 'endpoint' && scope.targetId && scope.apiContractId
    ? { type: 'endpoint' as const, endpointId: scope.targetId, apiContractId: scope.apiContractId, label: '' }
    : scope?.type === 'page' && scope.targetId
      ? { type: 'page' as const, pageId: scope.targetId, label: '' }
      : entry.identity.developmentTarget
  const phase = entry.phase || workflow?.summary.phase || ''
  const stage =
    phase === 'build' || phase.includes('authorization_bootstrap')
      ? 'build'
      : phase === 'feature_verification' ? 'feature_verification'
      : phase.startsWith('unit_test') || phase === 'test_phase_confirmation'
        ? 'unit_test'
        : phase === 'prepare_build_tasks' || phase === 'inspect_workspace'
          ? 'planning'
          : 'prerequisites'
  const runtime: PageDevelopmentRuntime = { stage, runId: workflow?.runId, tasks: liveBuildTasks(workflow) }
  // 目录始终标记实际目标，详情和停止按钮只接收当前选中产物的执行。
  const target = selected?.type === 'page' ? { pageId: selected.pageId }
    : selected?.type === 'endpoint' ? { apiContractId: selected.apiContractId, endpointId: selected.endpointId } : undefined
  const outlineExecution = target && { target, runtime }
  if (!matchesTarget(selected, pageId, apiTarget))
    return { outlineExecution, disabledReason: '当前应用有页面或 API 正在开发，请等待停止或完成。' }
  return { runtime, outlineExecution,
    executionIdentity: entry.identity, disabledReason: undefined }
}

/** 从官方 Workflow 投影提取本轮任务状态，不使用任务数量猜测页面完成。 */
export function liveBuildTasks(workflow?: WorkflowRunPayload): Array<{ id: string; status: string }> {
  const slice: unknown = workflow?.state?.buildExecutionSlice
  if (!slice || typeof slice !== 'object' || !('tasks' in slice) || !Array.isArray(slice.tasks))
    return []
  return slice.tasks.flatMap((task: unknown) =>
    task &&
    typeof task === 'object' &&
    'id' in task &&
    typeof task.id === 'string' &&
    'status' in task &&
    typeof task.status === 'string'
      ? [{ id: task.id, status: task.status }]
      : []
  )
}

/** 运行、确认及会话都使用相同的完整目标身份，不能串到别的分组或页面。 */
function matchesTarget(
  target: ChatSessionDevelopmentTarget | undefined, pageId: string,
  apiTarget?: { apiContractId: string; endpointId: string }
): boolean {
  return apiTarget
    ? target?.type === 'endpoint' && target.apiContractId === apiTarget.apiContractId && target.endpointId === apiTarget.endpointId
    : target?.type === 'page' && target.pageId === pageId
}
