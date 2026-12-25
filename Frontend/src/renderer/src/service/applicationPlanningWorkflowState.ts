import type {
  WorkflowClarification,
  WorkflowClarificationAnswers,
  WorkflowRunPayload
} from '../typings'
import { retainTechnicalPlanningOutput } from './technicalPlanningOutput'
import { retainRequirementThinking } from './requirementThinkingOutput'

/** 本轮界面作用域来自本机现场；阶段交接保留 checkpoint 中的原始作用域。 */
export function planningWorkflowScope(workflow: WorkflowRunPayload | undefined, threadId = ''): string {
  return String(workflow?.state?.planningScopeId || threadId)
}

export type PlanningWorkflowActivity = {
  status: 'running' | 'completed' | 'failed'
  title: string
  detail: string
  intentLabel?: string
}

const PLANNING_ACTIVITY_COPY: Record<
  string,
  { title: string; revisionTitle: string; detail: string; revisionDetail?: string }
> = {
  requirements: {
    title: '正在分析需求',
    revisionTitle: '正在重新分析需求',
    detail: '正在识别产品目标、用户角色、页面与业务流程中的信息缺口。',
    revisionDetail: '正在合并本次补充，并保留未受影响的需求事实。'
  },
  product_planning: {
    title: '正在整理需求',
    revisionTitle: '正在调整需求',
    detail: '正在梳理页面目标、核心操作、状态与产品验收标准。',
    revisionDetail: '正在更新受影响页面的目标、操作、状态与产品验收标准。'
  },
  ui_confirmation: {
    title: '正在生成 UI 设计稿',
    revisionTitle: '正在重新生成 UI 设计稿',
    detail: '正在生成各页面的布局、视觉与交互呈现。',
    revisionDetail: '正在更新受影响页面的布局、视觉与交互呈现。'
  },
  technical_planning: {
    title: '正在生成技术规划',
    revisionTitle: '正在重新生成技术规划',
    detail: '正在根据已确认的上游设计生成技术实现方案。',
    revisionDetail: '正在根据本次设计变更更新技术实现方案。'
  },
  template_preparation: {
    title: '正在准备应用模板',
    revisionTitle: '正在准备应用模板',
    detail: '正在执行 Workspace Bootstrap 并校验工作区就绪状态。'
  },
  template_reconcile: {
    title: '正在更新应用模板',
    revisionTitle: '正在更新应用模板',
    detail: '正在根据已确认的技术规划更新模板能力并校验工作区。'
  },
  project_planning: {
    title: '正在生成项目计划',
    revisionTitle: '正在重新生成项目计划',
    detail: '正在整理页面、接口与工程实施计划。'
  }
}

const DESIGN_INTENT_LABELS: Record<string, string> = {
  requirements: '需求层变更',
  product_planning: '产品行为调整',
  ui_confirmation: 'UI 设计层变更',
  chat: '无需修改正式产物'
}

const PLANNING_CONFIRMATION_ANSWER_KEYS: Record<string, string> = {
  requirement_document_confirmation: 'requirement_document_confirmation',
  ui_design_confirmation: 'ui_design_confirmation',
  technical_plan_confirmation: 'technical_plan_confirmation',
  project_plan_confirmation: 'project_plan_confirmation'
}

const PLANNING_CONFIRMATION_DEFAULTS = new Set([
  '正确，继续',
  '正确，继续规划',
  '确认需求文档，继续',
  '确认全部设计稿'
])

const APPLICATION_PLANNING_CLARIFICATION_PHASES: Record<string, string> = {
  ask_user_question: 'requirements',
  requirement_document_confirmation: 'product_planning',
  ui_design_confirmation: 'ui_confirmation',
  planning_stage_entry_confirmation: 'planning_stage_entry',
  technical_plan_confirmation: 'technical_planning',
  technical_plan_generation_error: 'technical_planning',
  technical_plan_revision_clarification: 'technical_planning',
  project_plan_confirmation: 'project_planning'
}

/** 判断创建规划确认是否仍属于当前节点，过滤 checkpoint 中已消费但尚未清理的旧确认。 */
function applicationPlanningClarificationMatchesPhase(
  workflow: WorkflowRunPayload,
  clarification: WorkflowClarification
): boolean {
  const expectedPhase = APPLICATION_PLANNING_CLARIFICATION_PHASES[String(clarification.mode || '')]
  const phase = planningWorkflowPhase(workflow)
  return !expectedPhase || !phase || phase === expectedPhase
}

// 从服务端 Workflow 投影中读取原生 LangGraph 审阅中断，不解析或补造其中的门禁字段。
function applicationPlanningInterrupt(
  workflow?: WorkflowRunPayload
): Record<string, unknown> | undefined {
  for (const source of [workflow?.state]) {
    const interrupt = source?.application_planning_interrupt
    if (interrupt && typeof interrupt === 'object' && !Array.isArray(interrupt)) {
      return interrupt as Record<string, unknown>
    }
  }
  return undefined
}

// 合并同一规划线程的连续 AG-UI 快照：新帧未携带中断时保留最近一次服务端中断，
// 新帧一旦投影了新的中断则完整采用新值，客户端不推断 gateId、artifact 或版本号。
export function retainApplicationPlanningInterrupt(
  previous: WorkflowRunPayload | undefined,
  incoming: WorkflowRunPayload
): WorkflowRunPayload {
  incoming = retainTechnicalPlanningOutput(previous, incoming)
  incoming = retainRequirementThinking(previous, incoming)
  const sameRun =
    previous?.threadId === incoming.threadId && previous?.runId === incoming.runId
  // 原生 checkpoint 确认门优先于 UI 预告，不能被此前预测的生成进度判作阶段回退。
  if (!previous || !sameRun || applicationPlanningInterrupt(incoming)) return incoming
  // 没有原生确认门的旧入口进度帧，仍不能覆盖同轮已经开始的技术规划展示。
  if (
    sameRun &&
    planningWorkflowPhase(previous) === 'technical_planning' &&
    planningWorkflowPhase(incoming) === 'planning_stage_entry'
  ) {
    return previous
  }
  const retainedInterrupt = applicationPlanningInterrupt(previous)
  if (!retainedInterrupt) return incoming
  const previousClarification = planningWorkflowClarification(previous)
  if (
    previousClarification &&
    !applicationPlanningClarificationMatchesPhase(incoming, previousClarification)
  ) {
    return incoming
  }
  return {
    ...incoming,
    state: {
      ...incoming.state,
      application_planning_interrupt: retainedInterrupt
    }
  }
}

// 从 Workflow 快照读取当前设计阶段的交互说明，统一覆盖 summary/state/result 的投影差异。
export function planningWorkflowClarification(
  workflow: WorkflowRunPayload
): WorkflowClarification | undefined {
  for (const value of [
    workflow.summary.clarification,
    workflow.state?.clarification,
    workflow.state?.clarification
  ]) {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      const clarification = value as WorkflowClarification
      if (applicationPlanningClarificationMatchesPhase(workflow, clarification)) {
        return clarification
      }
    }
  }
  return undefined
}

// 将聊天区提交的规划答案补齐为服务端中断恢复所需的显式动作。
export function ensureApplicationPlanningAction(
  workflow: WorkflowRunPayload,
  answers: WorkflowClarificationAnswers
): WorkflowClarificationAnswers {
  if (answers.__applicationPlanningAction) return answers

  const clarification = planningWorkflowClarification(workflow)
  const mode = String(clarification?.mode || '')
  if (answers.ui_design_action && typeof answers.ui_design_action === 'object') {
    return { ...answers, __applicationPlanningAction: 'ui_action' }
  }
  if (mode === 'planning_stage_entry_confirmation') {
    return { ...answers, __applicationPlanningAction: 'enter_planning' }
  }
  if (mode === 'technical_plan_generation_error' || typeof answers.planning_recovery === 'string') {
    return { ...answers, __applicationPlanningAction: 'revise' }
  }

  const confirmationKey = PLANNING_CONFIRMATION_ANSWER_KEYS[mode]
  if (confirmationKey) {
    const confirmationValue = answers[confirmationKey]
    const confirmationText = typeof confirmationValue === 'string' ? confirmationValue.trim() : ''
    const action =
      confirmationText && !PLANNING_CONFIRMATION_DEFAULTS.has(confirmationText)
        ? 'revise'
        : 'confirm'
    return { ...answers, __applicationPlanningAction: action }
  }

  // WorkflowRunCard 的需求澄清按钮只传用户答案；此处明确标记为 answer，避免在本地构造请求前失败。
  if (mode === 'ask_user_question' || (clarification?.questions?.length || 0) > 0) {
    return { ...answers, __applicationPlanningAction: 'answer' }
  }
  return answers
}

// 判断当前应用规划是否已经进入可展示的用户交互阶段，避免被仍在收尾的传输状态遮挡。
export function planningWorkflowRequiresUserInput(workflow?: WorkflowRunPayload): boolean {
  if (!workflow) return false
  // Application Planning 的当前交互能力只能来自 Backend 投影的真实 Native Interrupt；
  // summary、clarification 与 Lifecycle 都可能是已消费 checkpoint 的历史数据。
  return Boolean(applicationPlanningInterrupt(workflow))
}

// 判断通用消息卡片是否需要展示待用户处理状态；开发阶段的 API 映射等门禁不要求规划中断。
export function workflowCardRequiresUserInput(workflow?: WorkflowRunPayload): boolean {
  if (!workflow) return false
  const clarificationCandidates = [
    workflow.summary.clarification,
    workflow.state?.clarification,
    workflow.state?.clarification
  ]
  if (workflow.summary.status === 'requires_user_input') {
    const hasProjectedClarification = clarificationCandidates.some(
      (value) => value && typeof value === 'object'
    )
    if (!hasProjectedClarification) return true
  }
  return clarificationCandidates.some((value) => {
    const clarification =
      value && typeof value === 'object' ? (value as Record<string, unknown>) : undefined
    return clarification?.status === 'requires_user_input'
  })
}

// 判断规划运行是否仍在实际生成；已投影待确认交互时即使 summary 暂留 running 也必须解锁输入。
export function planningWorkflowIsActivelyRunning(workflow?: WorkflowRunPayload): boolean {
  return (
    workflow?.summary.status === 'running' &&
    !planningWorkflowRequiresUserInput(workflow)
  )
}

// 判断规划快照是否已经足以结束聊天占位加载态，覆盖待确认与正常终态。
export function planningWorkflowSettlesLoading(workflow?: WorkflowRunPayload): boolean {
  if (planningWorkflowRequiresUserInput(workflow)) return true
  return ['completed', 'failed'].includes(String(workflow?.summary.status || ''))
}

// 运行中的进度快照可以实时进入聊天区；待输入和终态必须等 AG-UI run 完整结束后再发布，
// 确保用户看到可操作卡片时，对应 LangGraph interrupt 已经稳定写入 checkpoint。
export function planningWorkflowCanPublishDuringRun(workflow?: WorkflowRunPayload): boolean {
  return !planningWorkflowSettlesLoading(workflow)
}

/** 二次修改 TechnicalPlan 已确认时吞掉规划端过渡帧，避免把 checkpoint resume 误画成重新生成。 */
export function shouldSuppressConfirmedTechnicalPlanTransitionChunk(
  workflow: WorkflowRunPayload | undefined,
  confirmationPending: boolean
): boolean {
  if (!confirmationPending) return false
  // AG-UI 文本通常先于 workflow 快照到达；确认交接期间两者都不应创建规划消息卡。
  if (!workflow) return true
  return (
    workflow.summary.status === 'running' &&
    planningWorkflowPhase(workflow) === 'technical_planning' &&
    !planningWorkflowRequiresUserInput(workflow)
  )
}

// 判断权威快照是否可以回填聊天区；用户已提交新一轮时禁止复用上一轮待确认内容。
export function shouldBackfillPlanningWorkflow(
  workflow: WorkflowRunPayload | undefined,
  newRoundPending: boolean
): boolean {
  // 入口门禁是 UI 确认后的权威结果，即使本地仍保留确认轮次标记，
  // 也必须把入口卡补回聊天会话，避免旧技术规划 loading 占据最后一条消息。
  if (planningWorkflowPhase(workflow) === 'planning_stage_entry') return true
  return !newRoundPending && planningWorkflowSettlesLoading(workflow)
}

/** 直接按实时节点事件或当前 Thread 快照判断可见阶段。 */
export function planningWorkflowPhase(workflow?: WorkflowRunPayload): string {
  const events = workflow?.events || []
  const last = events.length ? events[events.length - 1] : undefined
  const running = ['running', 'in_progress'].includes(String(workflow?.summary.status || ''))
  const node = String((running && last?.type === 'workflow.node.started' ? last.nodeName || last.node?.id : '') ||
    workflow?.state?.planning_node || workflow?.state?.phase || workflow?.summary.phase || '')
  if (node.startsWith('technical_planning')) return 'technical_planning'
  // 首次需求输入及需求文档确认门都归入需求阶段，统一供阶段和导航判断使用。
  return ({ initial_request: 'requirements', requirements_review: 'requirements', requirement_document: 'product_planning', requirement_document_review: 'product_planning',
    ui_confirmation_review: 'ui_confirmation' } as Record<string, string>)[node] || node
}
// 从 Workflow 或生命周期快照读取当前需求是否已通过用户确认门禁。
export function planningRequirementsConfirmed(
  workflow?: WorkflowRunPayload,
  requirementSpecPath?: string
): boolean {
  // UI 与 TechnicalPlan 只能消费已联合确认的需求文档；节点切换的增量帧
  // 可能暂时缺少该字段或把缺失值投影为 false，此时以下游阶段门禁为权威。
  // 但只有 lifecycle.stage 的冷启动校准快照不足以证明本轮需求确认已经完成，
  // 需要同时有 Workflow 的 phase/node 投影，避免把“正在整理需求”误标为正式需求文档。
  const projectedPhase =
    String(
      workflow?.summary?.phase || workflow?.state?.phase || ''
    ) ||
    [...(workflow?.events || [])]
      .reverse()
      .filter((event) => event.type === 'workflow.node.started')
      .map((event) => String(event.nodeName || event.node?.id || '').trim())
      .find(Boolean) ||
    ''
  if (
    projectedPhase.startsWith('technical_planning') ||
    [
      'ui_confirmation',
      'ui_confirmation_review',
      'planning_stage_entry',
      'project_planning',
      'template_preparation',
      'template_reconcile',
      'completed'
    ].includes(projectedPhase)
  ) {
    return true
  }
  // 以当前 state/summary 中第一个明确布尔值为准；修订首帧的 false 必须覆盖旧快照里的 true。
  for (const source of [workflow?.state, workflow?.summary]) {
    const value = source?.requirementsConfirmed ?? source?.requirements_confirmed
    if (typeof value === 'boolean') return value
  }
  // 内存已有当前 Workflow 时不再按预填路径猜测已确认：失败重试或首次生成期
  // checkpoint 的 requirement_spec_path 已指向 specs/product.md，但文档尚未生成更未确认。
  if (workflow) return false
  // 重新打开应用时可能没有内存 Workflow；此时只以本次真实读取到的正式 Markdown 路径兜底。
  return Boolean(requirementSpecPath && !requirementSpecPath.match(/[\\/]drafts[\\/]/))
}

/** 将本次 Runtime/checkpoint/文档事实转换为现有界面的阶段标签，不读取 lifecycle。 */
export function planningWorkflowStage(workflow?: WorkflowRunPayload): string {
  if (!workflow) return ''
  // 首次需求尚未提交时显示收集需求，不能把等待首次输入误判为需求澄清。
  if (workflow.state?.awaiting_initial_request === true) return 'collecting_requirement'
  const phase = planningWorkflowPhase(workflow)
  const waiting = workflow.summary.status === 'requires_user_input'
  const template = workflow.state?.template_bootstrap as { status?: string; error?: string } | undefined
  if (planningTemplateAwaitingStart(workflow)) return 'awaiting_application_template_generation'
  if (phase === 'completed' || (phase === 'template_preparation' && template?.status === 'completed')) return 'ready_for_workbench'
  if (phase === 'template_preparation') return template?.error ? 'application_template_generation_failed' : 'generating_application_template_files'
  if (phase === 'template_reconcile') return workflow.summary.status === 'completed' ? 'ready_for_workbench' : 'generating_technical_plan'
  if (phase === 'planning_stage_entry') return 'awaiting_planning_stage_entry'
  if (phase === 'technical_planning') {
    if (workflow.summary.status === 'completed' && workflow.state?.application_planning_confirmation) return 'generating_application_template_files'
    return waiting ? 'awaiting_technical_plan_confirmation' : 'generating_technical_plan'
  }
  if (phase === 'ui_confirmation') return waiting ? 'awaiting_ui_design_confirmation' : 'generating_ui_designs'
  if (phase === 'product_planning') return waiting ? 'awaiting_requirement_document_confirmation' : 'generating_requirement_document'
  return waiting ? 'awaiting_requirement_clarification' : 'analyzing_requirement'
}

/** 技术规划已确认，模板服务等待用户主动启动。 */
export function planningTemplateAwaitingStart(workflow?: WorkflowRunPayload): boolean {
  const phase = planningWorkflowPhase(workflow)
  return workflow?.state?.template_start_pending === true &&
    ['technical_planning', 'template_preparation', 'template_reconcile', 'completed'].includes(phase) &&
    !['running', 'requires_user_input'].includes(String(workflow.summary.status))
}

// 只在本轮 TechnicalPlan 已确认并进入模板阶段时允许触发模板初始化，拒绝上游修订快照携带的旧终态确认。
export function planningTechnicalPlanConfirmed(workflow?: WorkflowRunPayload): boolean {
  const phase = planningWorkflowPhase(workflow)
  const stage = planningWorkflowStage(workflow)
  const templateUpdated = phase === 'template_reconcile' && stage === 'ready_for_workbench'
  if (
    !(templateUpdated || (phase === 'technical_planning' && stage === 'generating_application_template_files')) ||
    workflow?.summary.status !== 'completed'
  ) {
    return false
  }
  // 当前版本确认事实与正式文件回执须同时就绪，不依赖正文加载；旧回执不能推进新草稿。
  const confirmation = readRecord(workflow?.state?.application_planning_confirmation)
  const technicalPlan = readRecord(readRecord(confirmation.artifacts).technicalPlan)
  return Boolean(
    workflow?.state?.technicalPlanConfirmed === true &&
    readText(confirmation.confirmedAt) &&
    readText(readRecord(technicalPlan.json).sha256)
  )
}

// 判断当前是否正在生成由需求事实与产品规划共同组成的需求文档。
export function planningRequirementsDocumentGenerating(
  workflow?: WorkflowRunPayload
): boolean {
  for (const source of [workflow?.state]) {
    const interaction = source?.application_planning_interaction
    if (
      interaction &&
      typeof interaction === 'object' &&
      (interaction as Record<string, unknown>).action === 'confirm' &&
      (interaction as Record<string, unknown>).artifact === 'requirement_document'
    ) {
      return planningWorkflowPhase(workflow) === 'requirements'
    }
  }
  return (
    planningWorkflowPhase(workflow) === 'product_planning' &&
    planningWorkflowStage(workflow) === 'generating_requirement_document'
  )
}

// 把创建规划 Graph 的实时节点和意图结果转换为聊天区可直接展示的进度文案。
export function planningWorkflowActivity(
  workflow?: WorkflowRunPayload
): PlanningWorkflowActivity | undefined {
  if (!workflow) return undefined
  const phase = planningWorkflowPhase(workflow)
  const status = String(workflow.summary.status || 'running')
  const intent = readDesignIntent(workflow)
  const designChangeSubmission =
    workflow.state?.design_change_submission === true ||
    workflow.state?.design_change_submission === true

  if (phase === 'design_intent_analysis') {
    if (status === 'failed') {
      return {
        status: 'failed',
        title: '设计变更意图识别失败',
        detail: String(workflow.summary.message || '未能判断这次变更应回到哪个设计阶段。')
      }
    }
    const targetCopy = PLANNING_ACTIVITY_COPY[intent.target]
    if (targetCopy) {
      const isRevision = hasExistingPlanningArtifact(workflow, intent.target)
      return {
        status: 'running',
        title: isRevision ? targetCopy.revisionTitle : targetCopy.title,
        detail:
          intent.reason ||
          (isRevision ? targetCopy.revisionDetail || targetCopy.detail : targetCopy.detail),
        intentLabel: isRevision ? DESIGN_INTENT_LABELS[intent.target] || intent.target : undefined
      }
    }
    if (intent.target === 'chat') {
      return {
        status: 'completed',
        title: '这次输入无需修改正式设计产物',
        detail: intent.reason || '已按设计对话处理。',
        intentLabel: DESIGN_INTENT_LABELS.chat
      }
    }
    return {
      status: 'running',
      title: '正在识别设计变更意图',
      detail: '正在判断这次输入属于需求事实、产品行为还是 UI 设计。'
    }
  }

  if (phase === 'design_chat_response') {
    return {
      status: status === 'failed' ? 'failed' : 'completed',
      title: '这次输入无需修改正式设计产物',
      detail:
        readText(workflow.state?.conversation_response) ||
        readText(workflow.state?.conversation_response) ||
        intent.reason ||
        '已按设计对话处理。',
      intentLabel: DESIGN_INTENT_LABELS.chat
    }
  }

  const copy = PLANNING_ACTIVITY_COPY[phase]
  const isRevision =
    designChangeSubmission && Boolean(intent.target) && hasExistingPlanningArtifact(workflow, phase)
  const requirementsDocumentGenerating = planningRequirementsDocumentGenerating(workflow)
  const effectiveCopy =
    copy && phase === 'product_planning' && requirementsDocumentGenerating
      ? {
          ...copy,
          title: isRevision ? '正在重新生成需求文档' : '正在生成需求文档',
          revisionTitle: '正在重新生成需求文档',
          detail: '正在把已确认的需求草稿写入正式 Markdown 文档。',
          revisionDetail: '正在把本次确认后的需求修订写入正式 Markdown 文档。'
        }
      : copy
  // 首次创建的需求、产品和技术阶段使用活动块；UI 首次生成由设计预览区反馈。
  // 只有设计变更显示“重新生成”和意图标签。
  // UI 设计卡片的结构化动作会保留历史意图但显式关闭设计变更，此时沿用卡片自身加载态。
  if (
    !effectiveCopy ||
    (phase === 'ui_confirmation' && !isRevision) ||
    (!designChangeSubmission && Boolean(intent.target)) ||
    !['running', 'failed'].includes(status)
  ) {
    return undefined
  }
  const title = isRevision ? effectiveCopy.revisionTitle : effectiveCopy.title
  return {
    status: status === 'failed' ? 'failed' : 'running',
    title: status === 'failed' ? `${title.replace('正在', '')}失败` : title,
    detail:
      status === 'failed'
        ? String(workflow.summary.message || '当前设计产物生成失败，请重试。')
        : isRevision
          ? intent.reason || effectiveCopy.revisionDetail || effectiveCopy.detail
          : effectiveCopy.detail,
    intentLabel: isRevision ? DESIGN_INTENT_LABELS[intent.target] || intent.target : undefined
  }
}

// 只读取服务端创建修订事务时冻结的产物状态；缺少快照一律按首次生成展示。
function hasExistingPlanningArtifact(workflow: WorkflowRunPayload, phase: string): boolean {
  for (const source of [workflow.state]) {
    const presence = readRecord(source?.design_change_existing_artifacts)
    if (typeof presence[phase] === 'boolean') return presence[phase] === true
  }

  return false
}

// 从公开 Workflow 状态或意图节点完成事件中读取设计变更路由结果。
function readDesignIntent(workflow: WorkflowRunPayload): { target: string; reason: string } {
  const stateTarget = readText(
    workflow.state?.design_change_target ?? workflow.state?.design_change_target
  )
  const stateReason = readText(
    workflow.state?.design_change_reason ?? workflow.state?.design_change_reason
  )
  if (stateTarget) return { target: stateTarget, reason: stateReason }

  const event = [...(workflow.events || [])]
    .reverse()
    .find(
      (item) =>
        item.type === 'workflow.node.completed' && item.nodeName === 'design_intent_analysis'
    )
  const eventData = readRecord(event?.data)
  const detail = readRecord(eventData.detail)
  return {
    target: readText(detail.target),
    reason: readText(detail.reason)
  }
}

// 仅接受普通对象，避免直接读取未知 AG-UI 扩展值。
function readRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

// 把未知字段收窄为可展示文本。
function readText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}
