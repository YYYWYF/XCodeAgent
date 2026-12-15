import type {
  NotificationArtifact,
  NotificationDestination,
  TaskNotification
} from '../../../shared/desktopNotification'
import type { ApplicationConfig, WorkflowRunPayload } from '../typings'
import { WORKBENCH_PHASE_AGENTS } from '../workbenchPhase'
import {
  planningWorkflowClarification,
  planningWorkflowPhase
} from './applicationPlanningWorkflowState'
import { sameApplicationWorkspace } from './applicationWorkspace'

type Phase = NotificationDestination['phase']
type Target = Pick<NotificationDestination, 'sessionId' | 'threadId' | 'artifact'>
type TaskContext = Target & {
  application: ApplicationConfig
  phase: Phase
  runId: string
}
type WorkflowContext = Target & {
  application: ApplicationConfig
  phase: Phase
  unitTestDecision?: 'run' | 'skip'
  developmentStage?: string
  label?: string
  failed?: boolean
}

type VisibleStage = Pick<NotificationDestination, 'id' | 'workspaceRoot' | 'phase'>
let visibleStage: VisibleStage | undefined

/** 只登记当前窗口正在展示的工作区和阶段，隐藏或卸载时清除对应记录。 */
export function registerNotificationView(view: VisibleStage): () => void {
  visibleStage = view
  return () => {
    if (visibleStage === view) visibleStage = undefined
  }
}

/** 发送时再判断可见阶段，避免长任务沿用启动时的视图或在主进程缓存过期状态。 */
function showTask(notification: TaskNotification): void {
  const { destination } = notification
  const viewingDestination =
    visibleStage?.phase === destination.phase && sameApplicationWorkspace(visibleStage, destination)
  window.devAgentStudio?.desktopNotification?.show(notification, viewingDestination)
}

/** 只带回定位需要的身份，不向主进程传递工作流、代码、凭据或错误正文。 */
function task(
  context: TaskContext,
  event: string,
  title: string,
  detail: string
): TaskNotification {
  const { application, runId, phase, sessionId, threadId, artifact } = context
  const name = application.appName || application.name
  return {
    runId,
    event,
    title,
    body: name ? '【' + name + '】' + detail : detail,
    destination: {
      id: application.id,
      workspaceRoot: application.workspaceRoot || '',
      phase,
      sessionId,
      threadId,
      artifact
    }
  }
}

/** 通知是终态的旁路展示，系统禁用或窗口退出时不能改变业务结果。 */
export function notifyTask(
  context: TaskContext,
  event: string,
  title: string,
  detail: string
): void {
  try {
    showTask(task(context, event, title, detail))
  } catch (error) {
    console.warn('发送本机任务通知失败。', error)
  }
}

/** 明确选择的目标优先，确认门或补跑请求可由后端的实际 Build 范围补全。 */
function developmentTarget(workflow: WorkflowRunPayload): NotificationArtifact | undefined {
  const scope = workflow.summary.buildExecutionScope
  if (scope?.type === 'page' && scope.targetId) return { type: 'page', pageId: scope.targetId }
  if (scope?.type === 'endpoint' && scope.targetId && scope.apiContractId) {
    return { type: 'endpoint', apiContractId: scope.apiContractId, endpointId: scope.targetId }
  }
  return undefined
}

/** 失败收尾节点会覆盖 summary.phase，按本轮最后执行的业务节点定位。 */
function developmentStep(node?: string): 'task-plan' | 'build' | 'unit-test' | undefined {
  switch (node) {
    case 'planning':
    case 'inspect_workspace':
    case 'prepare_build_tasks':
      return 'task-plan'
    case 'authorization_bootstrap':
    case 'builtin_authorization_bootstrap':
    case 'build':
      return 'build'
    case 'unit_test':
    case 'unit_test_repair':
      return 'unit-test'
    default:
      return undefined
  }
}

/** 只看本次请求的节点结果。确认计划、跳过单测和展示开发完成卡都不代表执行了新任务。 */
function developmentResults(
  context: TaskContext,
  workflow: WorkflowRunPayload,
  input: WorkflowContext
): TaskNotification[] {
  const { summary, events, runId } = workflow
  const { phase, status, clarification } = summary
  const failed = input.failed || status === 'failed'
  if (!failed && status !== 'completed' && status !== 'requires_user_input') return []
  const artifact = input.artifact || developmentTarget(workflow)
  const target = summary.testTarget
  const label =
    input.label ||
    target?.label ||
    (artifact?.type === 'page'
      ? artifact.pageId
      : artifact && artifact.apiContractId + ' / ' + artifact.endpointId)
  const prefix = label ? label + '，' : ''
  const results: TaskNotification[] = []
  /** 每个任务每轮只结算一次，自动修复期间的失败由最终结果覆盖。 */
  function append(event: string, title: string, failure: boolean, detail: string): void {
    results.push(
      task(
        { ...context, artifact },
        event,
        title + (failure ? '失败' : '已完成'),
        prefix + (failure ? '点击查看失败原因。' : detail)
      )
    )
  }

  let lastNode: string | undefined
  let buildStatus: string | undefined
  let unitStatus: string | undefined
  for (const event of events) {
    if (event.runId && event.runId !== runId) continue
    if (event.type !== 'workflow.node.started' && event.type !== 'workflow.node.completed') continue
    const node = event.nodeName || event.node?.id
    if (!node || node === 'handle_failure') continue
    lastNode = node
    if (node === 'build') buildStatus = event.status
    if (node === 'unit_test' || node === 'unit_test_repair') {
      unitStatus = node === 'unit_test' ? event.status : 'repairing'
    }
  }
  const fallback =
    !phase || phase === 'failed' || phase === 'handle_failure' ? input.developmentStage : phase
  const failedStep = failed ? developmentStep(lastNode || fallback) : undefined
  const planning = phase === 'prepare_build_tasks' && status === 'requires_user_input'
  const planError =
    planning &&
    (['confirmed_baseline_error', 'build_context_error', 'api_contract_consistency_error'].includes(
      clarification?.mode || ''
    ) ||
      (clarification?.mode === 'build_task_plan_confirmation' &&
        clarification.actionValues &&
        !clarification.actionValues.includes('confirm')))
  if (failedStep === 'task-plan' || planError) {
    append('task-plan', '生成任务', true, '')
  } else if (
    !failed &&
    planning &&
    clarification?.mode === 'build_task_plan_confirmation' &&
    !clarification.errors?.length
  ) {
    append('task-plan', '生成任务', false, '请查看并确认任务计划。')
  }
  if (
    failedStep === 'build' ||
    buildStatus === 'completed' ||
    (!buildStatus && phase === 'build' && summary.buildSummary?.status === 'completed')
  ) {
    append('build', '代码开发', failedStep === 'build', '点击查看开发结果。')
  }
  const checks = summary.unitTestResults
  const skipped =
    (input.unitTestDecision || summary.unitTestDecision) === 'skip' ||
    (checks?.length && checks.every((check) => check.skipped === true))
  if (
    !skipped &&
    (failedStep === 'unit-test' ||
      unitStatus === 'completed' ||
      (!unitStatus &&
        phase === 'unit_test' &&
        status === 'completed' &&
        summary.unitTestGatePassed))
  ) {
    append('unit-test', '单元测试', failedStep === 'unit-test', '点击查看测试结果。')
  }
  return results
}

/** 仅由实时请求收口调用。确认卡必须和当前节点匹配，普通提问、暂停、重放及中间重试不触发。 */
export function workflowNotifications(
  input: WorkflowContext,
  workflow: WorkflowRunPayload
): TaskNotification[] {
  const { summary, state, runId } = workflow
  const { status, phase } = summary
  if (
    !runId ||
    status === 'stopped' ||
    status === 'cancelled' ||
    summary.buildSummary?.status === 'paused' ||
    phase === 'conversation' ||
    state?.workflow_scope === 'conversation' ||
    phase === 'design_chat_response'
  )
    return []
  const planning = input.phase === 'product' || input.phase === 'planning'
  const node = planning ? planningWorkflowPhase(workflow) : phase
  const clarification = planning ? planningWorkflowClarification(workflow) : summary.clarification
  const mode = clarification?.mode
  const context: TaskContext = {
    application: input.application,
    runId,
    phase: input.phase,
    sessionId: input.sessionId,
    threadId: input.threadId || workflow.threadId
  }
  if (input.phase === 'development') return developmentResults(context, workflow, input)
  if (
    input.failed ||
    status === 'failed' ||
    mode === 'technical_plan_generation_error' ||
    summary.templatePreparation?.status === 'FAILED'
  ) {
    const label = WORKBENCH_PHASE_AGENTS[input.phase].label
    return [task(context, 'failed', label + '阶段失败', '点击查看失败原因。')]
  }
  if (status !== 'completed' && status !== 'requires_user_input') return []
  if (status === 'completed') {
    if (input.phase === 'acceptance' && node === 'completed') {
      return [task(context, 'accepted', '验收阶段已完成', '项目已通过验收，交付产物已生成。')]
    }
    return []
  }
  if (planning && node === 'product_planning' && mode === 'requirement_document_confirmation') {
    return [
      task(
        { ...context, phase: 'product' },
        'requirements',
        '需求与产品方案已生成',
        '请查看并确认需求文档。'
      )
    ]
  }
  if (planning && node === 'technical_planning' && mode === 'technical_plan_confirmation') {
    return [
      task(
        { ...context, phase: 'planning' },
        'plan-ready',
        '技术规划已生成',
        '请查看并确认技术规划。'
      )
    ]
  }
  if (
    input.phase === 'test' &&
    node === 'integration_test' &&
    mode === 'frontend_performance_confirmation'
  ) {
    return [task(context, 'performance-choice', '构建检查已完成', '请选择执行或跳过性能测试。')]
  }
  if (input.phase === 'review' && node === 'acceptance_phase_confirmation' && mode === node) {
    return [task(context, 'review', '审查阶段已完成', '代码审查已完成，可以进入验收阶段。')]
  }
  if (
    input.phase === 'acceptance' &&
    (node === 'acceptance' || node === 'launch_project') &&
    mode === 'page_acceptance'
  ) {
    return [task(context, 'preview', '应用预览已就绪', '请查看应用并完成验收。')]
  }
  return []
}

/** 隔离通知生成与 IPC 异常，避免把已完成的任务改成失败。 */
export function notifyWorkflow(input: WorkflowContext, workflow?: WorkflowRunPayload): void {
  if (!workflow || typeof window === 'undefined') return
  try {
    if (!window.devAgentStudio?.desktopNotification) return
    for (const result of workflowNotifications(input, workflow)) showTask(result)
  } catch (error) {
    console.warn('无法显示工作流通知。', error)
  }
}
