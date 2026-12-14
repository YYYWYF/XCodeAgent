import { readAuthorizationBootstrap, authorizationBootstrapTitle } from './authorizationBootstrap'
import type { WorkflowRunPayload } from '../typings'
import { isConversationWorkflow } from '../components/AiChatPanel/conversationMode'
import { planningAdmissionFailureMessage } from '../components/AiChatPanel/planningTaskAdmission'
import {
  newerDagGenerationSnapshot,
  readDagGenerationSnapshot,
  readIntegrationTestChecks,
  readProjectPlanUpdate,
  readWorkspaceInspectionSnapshot
} from './agUiAgent'
import type { DagGenerationSnapshot, ProcessStepRecord } from './agUiAgent'
import { restoreBuildExecutionStep } from './buildExecutionHistory'

const WORKFLOW_NODE_LABELS: Record<string, string> = {
  api_design_readiness_gate: 'API 设计前置检查',
  development_readiness_gate: '开发前置检查',
  entity_source_binding: '实体数据源绑定',
  inspect_workspace: '扫描工作区代码',
  scan_workspace_code: '扫描工作区代码',
  inspect_database_context: '数据库上下文检查',
  prepare_build_tasks: '生成开发任务计划',
  authorization_bootstrap: '权限数据库初始化',
  builtin_authorization_bootstrap: 'Builtin 权限表与数据初始化',
  build: '代码生成与构建协调',
  unit_test: '开发阶段单元测试',
  unit_test_repair: '单元测试局部修复',
  test_phase_confirmation: '开发完成与测试阶段确认',
  integration_test: '集成测试与质量门禁',
  review_phase_confirmation: '测试完成与审查阶段确认',
  code_review: '前后端代码审查',
  acceptance_phase_confirmation: '验收阶段确认',
  launch_project: '启动本地预览',
  acceptance_review: '用户验收',
  acceptance: '用户验收',
  finalize_project: '完成项目',
  handle_failure: '失败处理'
}

// 审查失败需保留诊断，其余审查与验收步骤仅展示标题。
const COMPACT_PROCESS_STEP_NODES = new Set([
  'review_phase_confirmation',
  'code_review',
  'acceptance_phase_confirmation',
  'launch_project',
  'acceptance_review',
  'acceptance',
  'finalize_project'
])

const HIDDEN_RUNNING_ACCEPTANCE_NODES = new Set(['acceptance_review', 'acceptance'])

/** 判断步骤是否只应展示标题，避免审查与验收阶段泄露内部动作摘要。 */
export function isCompactProcessStepNode(
  nodeName: ProcessStepRecord['nodeName'],
  status: ProcessStepRecord['status']
): boolean {
  if (nodeName === 'code_review' && status === 'failed') return false
  return COMPACT_PROCESS_STEP_NODES.has(String(nodeName || ''))
}

type CompletedIntegrationTestCheckSnapshot = {
  checks: NonNullable<ReturnType<typeof readIntegrationTestChecks>>
  attempt?: number
}

/** 组合实时步骤与 Workflow 历史事件，确保重进会话后仍可展示执行进度。 */
export function processStepsForDisplay(
  steps: ProcessStepRecord[] | undefined,
  workflow: WorkflowRunPayload | undefined
): ProcessStepRecord[] | undefined {
  const recoveredSteps = completedWorkflowProcessSteps(workflow)
  let displaySteps = sortProcessStepsForDisplay(mergeRecoveredWorkflowSteps(steps, recoveredSteps))
  displaySteps = restoreBuildExecutionStep(displaySteps, workflow)
  if (!displaySteps?.length) return displaySteps
  const finalChecks = completedIntegrationTestChecks(workflow)
  if (finalChecks?.checks.length) {
    const latestTestStep = [...displaySteps]
      .reverse()
      .find(
        (step) =>
          step.nodeName === 'integration_test' || step.id.startsWith('workflow:integration_test')
      )
    const sameAttempt =
      finalChecks.attempt === undefined ||
      latestTestStep?.attempt === undefined ||
      finalChecks.attempt === latestTestStep.attempt
    // 重测节点刚启动时，Workflow 状态仍可能携带上一轮报告；不能把旧失败快照覆盖到新轮次。
    if (latestTestStep && latestTestStep.status !== 'running' && sameAttempt) {
      displaySteps = displaySteps.map((step) =>
        step.id === latestTestStep.id
          ? { ...step, checks: mergeIntegrationTestChecks(step.checks, finalChecks.checks) }
          : step
      )
    }
  }

  const workspaceInspection = completedWorkspaceInspection(workflow)
  if (workspaceInspection) {
    const workspaceStepId = [...displaySteps]
      .reverse()
      .find(
        (step) =>
          step.nodeName === 'inspect_workspace' ||
          step.nodeName === 'scan_workspace_code' ||
          step.id.startsWith('workflow:inspect_workspace') ||
          step.id.startsWith('direct:scan_workspace_code')
      )?.id
    displaySteps = displaySteps.map((step) =>
      step.id === workspaceStepId ? { ...step, workspaceInspection } : step
    )
  }

  const planUpdate = completedProjectPlanUpdate(workflow)
  if (!planUpdate) return displaySteps
  const targetStepId = planUpdate.attempt
    ? processStepId('entity_source_binding', planUpdate.attempt)
    : [...displaySteps]
        .reverse()
        .find(
          (step) =>
            step.nodeName === 'entity_source_binding' ||
            step.id.startsWith('workflow:entity_source_binding')
        )?.id
  return displaySteps.map((step) =>
    step.id === targetStepId ? { ...step, projectPlanUpdate: planUpdate.snapshot } : step
  )
}

/** 将已完成 Workflow 的结构化结果回填到持久化步骤，避免旧进度帧遮蔽最终产物。 */
function mergeRecoveredWorkflowSteps(
  steps: ProcessStepRecord[] | undefined,
  recoveredSteps: ProcessStepRecord[] | undefined
): ProcessStepRecord[] | undefined {
  if (!steps?.length) return recoveredSteps
  if (!recoveredSteps?.length) return steps

  const mergedSteps = [...steps]
  for (const recoveredStep of recoveredSteps) {
    const existingIndex = findMatchingWorkflowStepIndex(mergedSteps, recoveredStep)
    if (existingIndex < 0) {
      mergedSteps.push(recoveredStep)
      continue
    }

    const existingStep = mergedSteps[existingIndex]
    const dagGeneration = newerDagGenerationSnapshot(
      existingStep.dagGeneration,
      recoveredStep.dagGeneration
    )
    if (dagGeneration === existingStep.dagGeneration && !recoveredStep.authorizationBootstrap)
      continue
    mergedSteps[existingIndex] = {
      ...existingStep,
      nodeName: recoveredStep.nodeName,
      attempt: recoveredStep.attempt,
      dagGeneration,
      ...(recoveredStep.authorizationBootstrap
        ? { authorizationBootstrap: recoveredStep.authorizationBootstrap }
        : {})
    }
  }
  return mergedSteps
}

/** 按稳定 ID 或节点轮次匹配实时步骤与历史完成步骤。 */
function findMatchingWorkflowStepIndex(
  steps: ProcessStepRecord[],
  recoveredStep: ProcessStepRecord
): number {
  const exactIndex = steps.findIndex((step) => step.id === recoveredStep.id)
  if (exactIndex >= 0) return exactIndex

  const recoveredNodeName = workflowStepNodeName(recoveredStep)
  if (!recoveredNodeName) return -1
  const recoveredAttempt = recoveredStep.attempt || 1
  return steps.findIndex(
    (step) =>
      workflowStepNodeName(step) === recoveredNodeName && (step.attempt || 1) === recoveredAttempt
  )
}

/** 从完成事件或旧状态快照恢复工作区检查详情，并补齐缓存命中标记。 */
function completedWorkspaceInspection(
  workflow: WorkflowRunPayload | undefined
): ProcessStepRecord['workspaceInspection'] {
  if (!workflow) return undefined
  const event = [...workflow.events]
    .reverse()
    .find(
      (item) =>
        (item.nodeName === 'inspect_workspace' || item.nodeName === 'scan_workspace_code') &&
        item.type === 'workflow.node.completed'
    )
  const detail = event ? workflowEventDetail(event) : {}
  const stateDelta =
    event?.data?.stateDelta && typeof event.data.stateDelta === 'object'
      ? (event.data.stateDelta as Record<string, unknown>)
      : {}
  const snapshot = readWorkspaceInspectionSnapshot(
    detail.workspaceInspection ??
      stateDelta.workspaceInspection ??
      stateDelta.workspace_snapshot_summary ??
      workflow.state?.workspaceInspection ??
      workflow.state?.workspace_snapshot_summary ??
      workflow.state?.workspaceInspection ??
      workflow.state?.workspace_snapshot_summary
  )
  if (!snapshot) return undefined
  const eventTimeline = Array.isArray(stateDelta.timeline)
    ? stateDelta.timeline.filter((item): item is string => typeof item === 'string')
    : []
  return {
    ...snapshot,
    cacheHit:
      snapshot.cacheHit ||
      eventTimeline.includes('inspect_workspace:cache_hit') ||
      workflowTimeline(workflow).some((item) =>
        ['inspect_workspace:cache_hit', 'scan_workspace_code:cache_hit'].includes(item)
      )
  }
}

/** 为正式 Workflow 保留可读步骤，并在自由对话中隐藏快速修改内部执行轨迹。 */
export function processStepsForMessageDisplay(
  steps: ProcessStepRecord[] | undefined,
  workflow: WorkflowRunPayload | undefined
): ProcessStepRecord[] | undefined {
  const displaySteps = processStepsForDisplay(steps, workflow)
  if (!displaySteps?.length) return displaySteps

  // 局部修复保留工具活动，由修复节点统一承载；其他正式节点仍隐藏底层工具。
  if (isConversationWorkflow(workflow)) return displaySteps

  const stableSteps = displaySteps.filter(
    (step) =>
      ((step.kind !== 'tool' && step.kind !== 'command') ||
        step.nodeName === 'small_task_repair' ||
        step.nodeName === 'unit_test_repair') &&
      !(
        step.status === 'running' &&
        HIDDEN_RUNNING_ACCEPTANCE_NODES.has(String(step.nodeName || ''))
      )
  )
  return stableSteps.map((step) =>
    isCompactProcessStepNode(step.nodeName, step.status)
      ? { ...step, detail: '', result: '' }
      : step
  )
}

/** 判断 Workflow 是否属于由结构化卡片承载的规划产物生成流程。 */
export function isStructuredPlanningWorkflow(workflow: WorkflowRunPayload | undefined): boolean {
  if (!workflow || isConversationWorkflow(workflow)) return false
  // requirements 也在结构化承载集合内：需求阶段的流式输出是中间态 JSON，
  // 不能以纯文本气泡裸露，统一由「正在分析需求」活动卡承接加载态。
  const planningNodes = new Set([
    'requirements',
    'product_planning',
    'project_planning',
    'technical_planning',
    // 二次修改的 Template Reconcile 是正式的模板更新节点，其流式输出同样
    // 必须由结构化活动卡承接，不能回退为普通技术规划文本。
    'template_reconcile'
  ])
  if (planningNodes.has(String(workflow.summary.phase || ''))) return true
  const clarificationCandidates = [
    workflow.summary.clarification,
    workflow.state?.clarification,
    workflow.state?.clarification
  ]
  if (
    clarificationCandidates.some((value) => {
      const mode = String((value as { mode?: string } | undefined)?.mode || '')
      return (
        mode.includes('requirement_spec') ||
        mode.includes('product_plan') ||
        mode.includes('project_plan') ||
        mode.includes('technical_plan')
      )
    })
  ) {
    return true
  }
  return workflow.events.some((event) => planningNodes.has(String(event.nodeName || '')))
}

/** 识别后端按节点数量拼接的 Workflow 完成摘要；它不是模型回复。 */
export function isWorkflowCompletionStatusMessage(content: string | undefined): boolean {
  return /^Workflow completed：完成 \d+ 个节点。$/.test(content?.trim() || '')
}

/** 隐藏结构化规划流程的原始 JSON 与重复 Workflow 摘要，同时保留真实回复内容。 */
export function workflowMessageContentForDisplay(
  content: string,
  workflow: WorkflowRunPayload | undefined,
  hasProcessSteps: boolean
): string {
  const normalizedContent = content.trim()
  if (!normalizedContent) return content

  const planningBlockMessage = planningAdmissionFailureMessage(workflow)
  if (planningBlockMessage) return planningBlockMessage

  // 自由对话的摘要就是助手正文，必须始终保留，避免过程步骤在结束时吞掉回复。
  if (isConversationWorkflow(workflow)) return content
  // Product Conversation 即使恢复了原规划中断，也是一条普通 Agent 回复；
  // 不能因同一快照仍含正式文档 clarification 而被结构化规划过滤器吞掉。
  if (
    workflow?.summary.productConversationResult?.mutating === false &&
    workflow.summary.productConversationResult.presentation?.artifactPresentation === 'preserve'
  ) {
    return content
  }
  // 规划正文由确认卡、进度卡或错误卡展示，历史 session 中已保存的模型 JSON 也必须隐藏。
  if (isStructuredPlanningWorkflow(workflow)) return ''
  if (!hasProcessSteps) return content

  const normalizedSummary = workflow?.summary.message?.trim()
  if (normalizedSummary && normalizedContent === normalizedSummary) return ''

  const legacyStatusPattern =
    /^Workflow 等待用户确认\/补充：完成 \d+ 个节点，待确认问题 \d+ 个。(?:\s*预览地址：\S+。?)?$/
  return legacyStatusPattern.test(normalizedContent) ? '' : content
}

/** 从已持久化的节点完成事件重建基础步骤，兼容旧 session 未保存 processSteps 的情况。 */
function completedWorkflowProcessSteps(
  workflow: WorkflowRunPayload | undefined
): ProcessStepRecord[] | undefined {
  if (!workflow) return undefined
  const stepsById = new Map<string, ProcessStepRecord>()
  const attemptsByNode = new Map<string, number>()
  for (const [index, event] of workflow.events.entries()) {
    if (event.type !== 'workflow.node.completed' || !event.nodeName) continue
    const inferredAttempt = (attemptsByNode.get(event.nodeName) || 0) + 1
    const attempt = typeof event.attempt === 'number' ? event.attempt : inferredAttempt
    attemptsByNode.set(event.nodeName, Math.max(inferredAttempt, attempt))
    const status = processStepStatus(event.status)
    const label = event.node?.label || event.nodeName
    const detail = workflowEventDetail(event)
    const stepId =
      attempt === 1 ? `workflow:${event.nodeName}` : `workflow:${event.nodeName}:${attempt}`
    const checks =
      event.nodeName === 'integration_test'
        ? readIntegrationTestChecks(detail.testReport)
        : event.nodeName === 'unit_test'
          ? readIntegrationTestChecks(detail.unitTestResults ?? detail.unitTestReport)
          : undefined
    const buildExecutionSlice =
      event.nodeName === 'build' &&
      detail.buildExecutionSlice &&
      typeof detail.buildExecutionSlice === 'object'
        ? (detail.buildExecutionSlice as ProcessStepRecord['buildExecutionSlice'])
        : undefined
    const stateDelta =
      event.data?.stateDelta && typeof event.data.stateDelta === 'object'
        ? (event.data.stateDelta as Record<string, unknown>)
        : {}
    const dagGeneration =
      event.nodeName === 'prepare_build_tasks'
        ? completedDagGenerationSnapshot(detail, stateDelta, workflow)
        : undefined
    const projectPlanUpdate =
      event.nodeName === 'entity_source_binding'
        ? readProjectPlanUpdate(detail.projectPlanUpdate)
        : undefined
    const authorizationBootstrap = [
      'authorization_bootstrap',
      'builtin_authorization_bootstrap'
    ].includes(event.nodeName || '')
      ? readAuthorizationBootstrap(detail.authorizationBootstrap)
      : undefined
    const step: ProcessStepRecord = {
      id: stepId,
      kind: 'workflow',
      status,
      title:
        authorizationBootstrap && authorizationBootstrap.failureCategory !== 'build_plan_invalid'
          ? authorizationBootstrapTitle(authorizationBootstrap.status, authorizationBootstrap)
          : `${processStepTitlePrefix(status)} ${label}`,
      detail: event.message || '',
      sequence: index + 1,
      nodeName: event.nodeName,
      attempt,
      iterationKind: event.iterationKind,
      authorizationBootstrap,
      ...(checks ? { checks } : {}),
      ...(buildExecutionSlice ? { buildExecutionSlice } : {}),
      ...(dagGeneration ? { dagGeneration } : {}),
      ...(projectPlanUpdate ? { projectPlanUpdate } : {})
    }
    stepsById.set(step.id, step)
  }
  // 新 Run 的开始事件已经明确执行边界；checkpoint timeline 可能包含来源 Run
  // 的开发步骤，不能在尚无完成事件时将它们投影为本次恢复已完成的节点。
  const hasCurrentRunStart = workflow.events.some(
    (event) => event.type === 'workflow.run.started' || event.type === 'workflow.node.started'
  )
  if (stepsById.size === 0 && !hasCurrentRunStart) {
    const timeline = workflowTimeline(workflow)
    for (const [index, nodeName] of timeline.entries()) {
      const label = workflowNodeLabel(nodeName)
      if (!label) continue
      const stepId = `workflow:${nodeName}`
      // 旧 timeline 可能重复记录同一节点；保留首次出现位置，避免历史步骤发生跳序。
      if (stepsById.has(stepId)) continue
      stepsById.set(stepId, {
        id: stepId,
        kind: 'workflow',
        status: 'completed',
        title: `已完成 ${label}`,
        detail: '',
        sequence: index + 1,
        nodeName,
        attempt: 1
      })
    }
  }
  const steps = [...stepsById.values()]
  return steps.length > 0 ? steps : undefined
}

/** 从完成事件、状态和结果三个兼容来源中恢复最完整的 DAG 产物快照。 */
function completedDagGenerationSnapshot(
  detail: Record<string, unknown>,
  stateDelta: Record<string, unknown>,
  workflow: WorkflowRunPayload
): DagGenerationSnapshot | undefined {
  const candidates = [
    detail.dagGeneration,
    detail.dag_generation_progress,
    stateDelta.dagGeneration,
    stateDelta.dag_generation_progress,
    workflow.state?.dagGeneration,
    workflow.state?.dag_generation_progress,
    workflow.state?.dagGeneration,
    workflow.state?.dag_generation_progress
  ]
    .map((candidate) => readDagGenerationSnapshot(candidate))
    .filter((candidate): candidate is DagGenerationSnapshot => Boolean(candidate))

  return candidates.reduce<DagGenerationSnapshot | undefined>(
    (current, candidate) => newerDagGenerationSnapshot(current, candidate),
    undefined
  )
}

/** 返回节点轮次对应的稳定步骤 ID。 */
function processStepId(nodeName: string, attempt: number): string {
  return attempt === 1 ? `workflow:${nodeName}` : `workflow:${nodeName}:${attempt}`
}

/** 按 Workflow 阶段语义排序展示步骤，避免异步事件到达顺序把数据库检查放到 DAG 后面。 */
function sortProcessStepsForDisplay(
  steps: ProcessStepRecord[] | undefined
): ProcessStepRecord[] | undefined {
  if (!steps?.length) return steps
  return [...steps].sort((left, right) => {
    const semanticOrder = databaseContextBeforeDagOrder(left, right)
    if (semanticOrder !== 0) return semanticOrder
    return left.sequence - right.sequence
  })
}

/** 只修正数据库上下文检查与 DAG 生成的相对顺序，其它轮次保持后端 sequence。 */
function databaseContextBeforeDagOrder(left: ProcessStepRecord, right: ProcessStepRecord): number {
  const leftNodeName = workflowStepNodeName(left)
  const rightNodeName = workflowStepNodeName(right)
  if (leftNodeName === 'inspect_database_context' && rightNodeName === 'prepare_build_tasks') {
    return -1
  }
  if (leftNodeName === 'prepare_build_tasks' && rightNodeName === 'inspect_database_context') {
    return 1
  }
  return 0
}

/** 从实时或历史步骤中提取稳定 Workflow 节点名。 */
function workflowStepNodeName(step: ProcessStepRecord): string {
  if (step.kind !== 'workflow') return ''
  const nodeName = step.nodeName || step.id.replace(/^workflow:/, '').split(':')[0]
  return nodeName
}

/** 返回当前 Workflow 节点的展示名称。 */
function workflowNodeLabel(nodeName: string): string | undefined {
  if (nodeName === 'entity_source_binding') {
    return '实体数据源绑定'
  }
  return WORKFLOW_NODE_LABELS[nodeName]
}

/** 将历史 Workflow 事件状态规整为前端步骤状态。 */
function processStepStatus(status: string | undefined): ProcessStepRecord['status'] {
  if (status === 'failed') return 'failed'
  if (status === 'requires_user_input') return 'requires_user_input'
  return 'completed'
}

/** 返回历史步骤终态对应的标题前缀。 */
function processStepTitlePrefix(status: ProcessStepRecord['status']): string {
  if (status === 'failed') return '执行失败'
  if (status === 'requires_user_input') return '等待确认'
  return '已完成'
}

/** 安全读取 Workflow 节点事件中的结构化 detail。 */
function workflowEventDetail(event: WorkflowRunPayload['events'][number]): Record<string, unknown> {
  const detail = event.data?.detail
  return detail && typeof detail === 'object' ? (detail as Record<string, unknown>) : {}
}

/** 从新旧 Workflow 快照字段读取节点时间线。 */
function workflowTimeline(workflow: WorkflowRunPayload): string[] {
  const stateTimeline = workflow.state?.timeline
  const resultTimeline = workflow.state?.timeline
  const value = Array.isArray(stateTimeline)
    ? stateTimeline
    : Array.isArray(resultTimeline)
      ? resultTimeline
      : []
  return value.filter((item): item is string => typeof item === 'string')
}

/** 从 integration_test 完成事件或状态快照读取最终检查清单。 */
function completedIntegrationTestChecks(
  workflow: WorkflowRunPayload | undefined
): CompletedIntegrationTestCheckSnapshot | undefined {
  if (!workflow) return undefined
  const event = [...workflow.events]
    .reverse()
    .find((item) => item.nodeName === 'integration_test' && item.type === 'workflow.node.completed')
  const eventDetail =
    event?.data?.detail && typeof event.data.detail === 'object'
      ? (event.data.detail as Record<string, unknown>)
      : undefined
  const eventChecks = readIntegrationTestChecks(eventDetail?.testReport ?? event?.data?.testReport)
  if (eventChecks?.length) {
    return {
      checks: eventChecks,
      attempt: typeof event?.attempt === 'number' ? event.attempt : undefined
    }
  }
  const fallbackChecks = readIntegrationTestChecks(
    workflow.state?.testReport ??
      workflow.state?.test_report ??
      workflow.state?.testReport ??
      workflow.state?.test_report
  )
  return fallbackChecks?.length
    ? {
        checks: fallbackChecks,
        attempt: typeof event?.attempt === 'number' ? event.attempt : undefined
      }
    : undefined
}

/** 从最新页面细节确认完成事件中读取只读项目计划更新快照。 */
function completedProjectPlanUpdate(workflow: WorkflowRunPayload | undefined):
  | {
      attempt?: number
      snapshot: NonNullable<ProcessStepRecord['projectPlanUpdate']>
    }
  | undefined {
  if (!workflow) return undefined
  const event = [...workflow.events]
    .reverse()
    .find(
      (item) => item.nodeName === 'entity_source_binding' && item.type === 'workflow.node.completed'
    )
  if (!event) return undefined
  const detail = workflowEventDetail(event)
  const snapshot = readProjectPlanUpdate(detail.projectPlanUpdate)
  if (!snapshot) return undefined
  return {
    attempt: typeof event.attempt === 'number' ? event.attempt : undefined,
    snapshot
  }
}

/** 按稳定检查 id 合并实时与完成态快照，完成态覆盖同名检查的最终结果。 */
function mergeIntegrationTestChecks(
  current: ProcessStepRecord['checks'],
  finalChecks: NonNullable<ReturnType<typeof readIntegrationTestChecks>>
): NonNullable<ProcessStepRecord['checks']> {
  const checksById = new Map(current?.map((check) => [check.id, check]) ?? [])
  for (const check of finalChecks) checksById.set(check.id, check)
  return [...checksById.values()]
}
