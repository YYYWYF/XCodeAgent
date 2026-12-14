import { randomUUID } from '@ag-ui/client'
import type { AgentSubscriber } from '@ag-ui/client'
import type { Message } from '@ag-ui/core'
import type {
  ApplicationConfig,
  WorkflowConfirmationArtifact,
  WorkflowRevisionContinuation,
  WorkflowRunPayload
} from '../typings'
import { DatasourceEnum } from '../typings'
import { AgUiChatSession } from './agUiAgent'
import { createAgUiHttpAgent } from './authentication'

export type WorkflowRevisionContinuationHandoff = {
  continuation: WorkflowRevisionContinuation
}

export type RequirementSpecDraftSaveResult = {
  artifact: WorkflowConfirmationArtifact
  requirementSpec: Record<string, unknown>
  productPlan: Record<string, unknown>
  requirementSpecDiff?: Record<string, unknown>
}

type RequirementSpecDraftPayload = {
  schemaVersion: 1
  runId: string
  threadId: string
  status: 'completed' | 'failed'
  action?: 'save' | 'read'
  productPlan?: Record<string, unknown>
  requirementSpecDiff?: Record<string, unknown>
  requirementSpec?: Record<string, unknown>
  artifact?: WorkflowConfirmationArtifact
  error?: { message?: string }
}

// 读取包含设计、显式规划入口和 TechnicalPlan 的创建规划 Graph 地址。
export function getApplicationPlanningUrl(): string {
  const agentBaseUrl = window.devAgentStudio?.agentBaseUrl
  return agentBaseUrl
    ? `${agentBaseUrl.replace(/\/$/, '')}/application-page-planning/run`
    : '/api/agent/application-page-planning/run'
}

// 为一次新建应用规划会话创建稳定线程标识。
export function createPagePlanningThreadId(): string {
  return randomUUID()
}

// 创建复用标准 Workflow AG-UI 协议的独立规划会话。
export function createApplicationPlanningSession(threadId: string): AgUiChatSession {
  return new AgUiChatSession(threadId, getApplicationPlanningUrl())
}

/** 从最终规划或工作台草稿快照读取完整的一次性 continuation，不从节点名推导。 */
export function revisionContinuationFromWorkflow(
  workflow: WorkflowRunPayload | undefined
): WorkflowRevisionContinuation | undefined {
  if (!workflow) return undefined
  const candidates = [
    workflow.summary.revisionContinuation,
    workflow.state?.revisionContinuation,
    workflow.state?.revision_continuation,
    workflow.state?.revisionContinuation,
    workflow.state?.revision_continuation
  ]
  return candidates.find((candidate): candidate is WorkflowRevisionContinuation => {
    if (!candidate || typeof candidate !== 'object') return false
    const value = candidate as Partial<WorkflowRevisionContinuation>
    return (
      value.action === 'continue_revision_build' &&
      ['design_stage_revision', 'workbench_plan_revision'].includes(
        String(value.formalBranch || '')
      ) &&
      typeof value.changeId === 'string' &&
      value.changeId.length > 0 &&
      typeof value.planningThreadId === 'string' && value.planningThreadId.length > 0
    )
  })
}

/** 将 checkpoint 已产出的开发交接回执交给原开发入口，不以 lifecycle 判断规划是否能结束。 */
export function revisionContinuationHandoffFromWorkflow(
  workflow: WorkflowRunPayload | undefined
): WorkflowRevisionContinuationHandoff | undefined {
  const continuation = revisionContinuationFromWorkflow(workflow)
  return continuation ? { continuation } : undefined
}

// 校验需求文档草稿保存动作的 AG-UI 响应信封。
function readRequirementSpecDraftPayload(value: unknown): RequirementSpecDraftPayload | undefined {
  if (!value || typeof value !== 'object') return undefined
  const payload = value as Partial<RequirementSpecDraftPayload>
  if (
    payload.schemaVersion !== 1 ||
    typeof payload.runId !== 'string' ||
    typeof payload.threadId !== 'string' ||
    !['completed', 'failed'].includes(String(payload.status))
  ) {
    return undefined
  }
  return payload as RequirementSpecDraftPayload
}

// 从 AG-UI 状态快照中读取需求文档草稿保存结果。
function readRequirementSpecDraftState(value: unknown): RequirementSpecDraftPayload | undefined {
  if (!value || typeof value !== 'object') return undefined
  return readRequirementSpecDraftPayload(
    (value as { requirementSpecDraft?: unknown }).requirementSpecDraft
  )
}

// 调用规划端点的独立保存动作，在不确认需求的前提下重写 Markdown 与 JSON。
export async function saveRequirementSpecDraft(
  workspaceRoot: string,
  spec: Record<string, unknown>,
  threadId: string
): Promise<RequirementSpecDraftSaveResult> {
  return requestPrd(workspaceRoot, threadId, { action: 'save', spec })
}

/** 独立读取同版原稿和两份业务视图，不把只读请求送入生成节点。 */
export function readPrd(workspaceRoot: string, confirmed = false): Promise<RequirementSpecDraftSaveResult> {
  return requestPrd(workspaceRoot, randomUUID(), { action: 'read', confirmed })
}

/** 复用应用规划 AG-UI 客户端，严格消费同一次动作的状态。 */
async function requestPrd(
  workspaceRoot: string,
  threadId: string,
  input: { action: 'save'; spec: Record<string, unknown> } | { action: 'read'; confirmed: boolean }
): Promise<RequirementSpecDraftSaveResult> {
  const agent = createAgUiHttpAgent({ url: getApplicationPlanningUrl(), threadId })
  const userMessage: Message = {
    id: randomUUID(),
    role: 'user',
    content: input.action === 'save' ? '保存当前需求文档编辑草稿。' : '读取当前需求文档。'
  }
  agent.addMessage(userMessage)

  let draftPayload: RequirementSpecDraftPayload | undefined
  const subscriber: AgentSubscriber = {
    onCustomEvent: ({ event }) => {
      if (event.name !== 'requirement-spec-draft') return
      draftPayload = readRequirementSpecDraftPayload(event.value) ?? draftPayload
    },
    onStateSnapshotEvent: ({ event }) => {
      draftPayload = readRequirementSpecDraftState(event.snapshot) ?? draftPayload
    }
  }
  const result = await agent.runAgent(
    { forwardedProps: { requirementSpecDraft: { workspaceRoot, ...input } } },
    subscriber
  )
  draftPayload = readRequirementSpecDraftState(result.result) ?? draftPayload
  if (!draftPayload) throw new Error('需求文档接口没有返回有效的 AG-UI 状态。')
  if (draftPayload.status === 'failed') {
    throw new Error(draftPayload.error?.message || '需求文档保存失败。')
  }
  if (!draftPayload.artifact || !draftPayload.requirementSpec || !draftPayload.productPlan) {
    throw new Error('需求文档接口没有返回更新后的文档。')
  }
  return {
    artifact: draftPayload.artifact,
    requirementSpec: draftPayload.requirementSpec,
    productPlan: draftPayload.productPlan,
    requirementSpecDiff: draftPayload.requirementSpecDiff
  }
}

/** 在冷启动和开发阶段通过 AG-UI 读取同一版本的原文和结构化技术规划。 */
export async function readTechnicalDocument(
  workspaceRoot: string, confirmed = false
): Promise<{ technicalPlan: Record<string, unknown>; markdown: string; sourceSha256: string }> {
  const agent = createAgUiHttpAgent({ url: getApplicationPlanningUrl(), threadId: randomUUID() })
  agent.addMessage({ id: randomUUID(), role: 'user', content: '读取技术规划。' })
  type Payload = { status?: string; error?: { message?: string }; technicalPlan?: Record<string, unknown>
    markdown?: string; sourceSha256?: string }
  let latest: Payload | undefined
  /** 校验独立读取动作返回的快照，不使用其他运行的结构化数据。 */
  const receive = (value: unknown): void => {
    if (value && typeof value === 'object' && 'status' in value) latest = value as Payload
  }
  const result = await agent.runAgent({
    forwardedProps: { technicalPlanDocument: { action: 'read', workspaceRoot, confirmed } }
  }, {
    onCustomEvent: ({ event }) => { if (event.name === 'technical-plan-document') receive(event.value) },
    onStateSnapshotEvent: ({ event }) => receive((event.snapshot as { technicalPlanDocument?: unknown })?.technicalPlanDocument)
  })
  receive((result.result as { technicalPlanDocument?: unknown })?.technicalPlanDocument)
  if (latest?.status !== 'completed' || !latest.technicalPlan || !latest.markdown || !latest.sourceSha256) {
    throw new Error(latest?.error?.message || '未能读取完整的技术规划。')
  }
  return { technicalPlan: latest.technicalPlan, markdown: latest.markdown, sourceSha256: latest.sourceSha256 }
}

// 把创建表单配置转换为 requirements 节点可直接分析的原始需求。
export function buildApplicationPlanningRequest(application: ApplicationConfig): string {
  const appName = application.appName || application.name || '未命名应用'
  const scenario = application.senario || '用户暂未补充场景说明。'
  const terminal = application.terminal || 'PC'
  const layout = application.layout || {
    type: '',
    useHeader: true,
    useFooter: false
  }
  const datasource = application.datasource?.type || DatasourceEnum.DB
  const authEnabled = application.auth?.enable ?? false
  // 规划页可能先于完整 application.json 恢复，缺失权限种子时按未启用处理，避免启动阶段白屏。
  const authorizationEnabled = application.authorization?.enabled ?? false
  const initialAdministratorSubjects = authorizationEnabled
    ? (application.authorization?.initialAdministratorSubjects ?? [])
    : []
  return [
    `请为新应用「${appName}」完成需求、产品、UI（可跳过）和技术规划。`,
    `应用场景：${scenario}`,
    `目标终端：${terminal}。`,
    `导航布局：${layout.type || '由计划阶段确定'}，页头=${layout.useHeader ? '启用' : '禁用'}，页脚=${layout.useFooter ? '启用' : '禁用'}。`,
    `数据源类型：${datasource}。`,
    `认证：${authEnabled ? '启用' : '不启用'}。`,
    `涉及权限控制：${authorizationEnabled ? '是' : '否'}。`,
    `初始管理员成员标识：${initialAdministratorSubjects.length ? initialAdministratorSubjects.join('、') : '未提供'}。`,
    '本轮按需求文档、产品规划、UI 设计（可按需跳过）和技术规划顺序推进，不直接生成业务代码。'
  ].join('\n')
}
