import { HttpAgent, randomUUID } from '@ag-ui/client'
import { developmentDisplayStatus } from '../developmentArtifacts'
import type { ApplicationBranch, ApplicationConfig, ApplicationLifecycle, DevelopmentArtifactProgress } from '../typings'
import type { inspectWorkspacePlanningArtifacts } from './applicationStorage'
import type { ChatSessionDevelopmentTarget } from './chatSessions'

type TelemetryEventRecord = {
  record_id?: string
  identity?: {
    project_id?: string
    conversation_id?: string
    thread_id?: string
    workflow_scope?: string
  }
  context?: {
    business_stage?: string
    node_name?: string
    target?: { type: 'page' | 'endpoint'; id: string; api_contract_id?: string }
  }
  data?: {
    event_name?: string
    payload?: {
      creation_source?: 'user' | 'new_app' | 'automatic'
      conversation_type?: 'regular' | 'temporary'
      version_key?: string
      completed_page_count?: number | null
      new_page_count?: number | null
      completed_api_count?: number | null
      new_api_count?: number | null
      version_duration_ms?: number | null
    }
  }
}

/** 通过独立 AG-UI 请求提交埋点，失败和超时只写日志，不触发业务或登录状态变化。 */
async function postTelemetryEvent(record: TelemetryEventRecord, workspaceRoot: string): Promise<void> {
  let timeoutId: ReturnType<typeof globalThis.setTimeout> | undefined
  try {
    const baseUrl = window.devAgentStudio?.agentBaseUrl
    // 埋点请求使用独立客户端，不接入会话消息和全局认证失败提示。
    const agent = new HttpAgent({
      url: baseUrl ? `${baseUrl.replace(/\/$/, '')}/telemetry/run` : '/api/agent/telemetry/run',
      threadId: `telemetry-${randomUUID()}`
    })
    await Promise.race([
      agent.runAgent({
        runId: randomUUID(),
        forwardedProps: {
          telemetry: { action: 'emit_event', workspaceRoot, record: { ...record, producer: { source: 'frontend' } } }
        }
      }, {
        onCustomEvent: ({ event }) => {
          if (event.name === 'telemetry' && event.value?.status === 'failed') {
            console.warn('telemetry.submit_rejected')
          }
        }
      }),
      new Promise<never>((_resolve, reject) => {
        timeoutId = globalThis.setTimeout(() => {
          reject(new Error('telemetry.timeout'))
          agent.abortRun()
        }, 5_000)
      })
    ])
  } catch {
    console.warn('telemetry.submit_failed')
  } finally {
    if (timeoutId !== undefined) globalThis.clearTimeout(timeoutId)
  }
}

/** 非阻塞提交业务埋点，不返回发送结果，调用方无需 await。 */
export function emitTelemetryEvent(record: TelemetryEventRecord, workspaceRoot: string): void {
  if (window.devAgentStudio?.telemetryEnabled === true) void postTelemetryEvent(record, workspaceRoot)
}

type VersionApplication = Pick<ApplicationConfig, 'id' | 'workspaceRoot' | 'branchName' | 'engineering'>
type ArtifactLifecycle = Pick<ApplicationLifecycle, 'application' | 'revision' | 'developmentArtifacts'>
type ArtifactCatalog = Pick<Awaited<ReturnType<typeof inspectWorkspacePlanningArtifacts>>, 'pages' | 'apiContracts' | 'catalogIssues'>

/** 首版或新迭代保存成功后记录版本创建。 */
export function emitApplicationVersionCreated(application: VersionApplication): void {
  const versionKey = application.branchName
  if (!versionKey) return
  emitTelemetryEvent({
    record_id: `application_version_created:${application.id}:${versionKey}`,
    identity: { project_id: application.id },
    data: { event_name: 'application_version_created', payload: { version_key: versionKey } }
  }, application.workspaceRoot)
}

/** 最近完成的运行变化时才发快照。重做时仍按首次完成分支计算新增数。 */
function completionSnapshot(
  versionKey: string,
  records: { previous?: DevelopmentArtifactProgress; current?: DevelopmentArtifactProgress }[]
) {
  const completed = records.filter(({ current }) => developmentDisplayStatus(current) === 'completed')
  const runId = completed.find(({ previous, current }) =>
    current?.lastCompletedRunId && current.lastCompletedRunId !== previous?.lastCompletedRunId
  )?.current?.lastCompletedRunId
  if (!runId) return
  return {
    runId,
    total: completed.length,
    added: completed.filter(({ current }) => current?.completedBranchName === versionKey).length
  }
}

/** 页面开发也可能同时完成多个接口，按两类产物分别上报本次登记后的数量。 */
export function emitCompletedArtifacts(
  application: VersionApplication,
  previous?: ArtifactLifecycle,
  current?: ArtifactLifecycle,
  catalog?: ArtifactCatalog
): void {
  const versionKey = application.branchName
  if (!window.devAgentStudio?.telemetryEnabled || !versionKey || !catalog ||
    previous?.application.id !== application.id || current?.application.id !== application.id ||
    current.revision <= previous.revision) return
  const before = previous.developmentArtifacts
  const after = current.developmentArtifacts
  if (!before || !after || after.catalogError) return

  if (!catalog.catalogIssues.some((issue) => issue.source === 'product')) {
    const pages = completionSnapshot(versionKey, catalog.pages
      .filter((page) => page.changeStatus !== 'deleted')
      .map(({ pageId }) => ({ previous: before.pages[pageId], current: after.pages[pageId] })))
    if (pages) emitTelemetryEvent({
      record_id: `page_completed:${application.id}:${versionKey}:${pages.runId}`,
      identity: { project_id: application.id },
      data: {
        event_name: 'page_completed',
        payload: { version_key: versionKey, completed_page_count: pages.total, new_page_count: pages.added }
      }
    }, application.workspaceRoot)
  }

  if (application.engineering?.type === 'frontend' || catalog.catalogIssues.some((issue) => issue.source === 'technical')) return
  const apis = completionSnapshot(versionKey, catalog.apiContracts.flatMap((contract) => contract.endpoints
    .filter((endpoint) => endpoint.changeStatus !== 'deleted')
    .map((endpoint) => {
      const key = endpoint.apiContractId || contract.id
      return { previous: before.endpoints[key]?.[endpoint.id], current: after.endpoints[key]?.[endpoint.id] }
    })))
  if (apis) emitTelemetryEvent({
    record_id: `api_completed:${application.id}:${versionKey}:${apis.runId}`,
    identity: { project_id: application.id },
    data: {
      event_name: 'api_completed',
      payload: { version_key: versionKey, completed_api_count: apis.total, new_api_count: apis.added }
    }
  }, application.workspaceRoot)
}

/** 首次提交并推送成功后，仅上报版本号和从分支创建到本次成功的总耗时。 */
export function emitVersionPublished(
  application: Pick<ApplicationConfig, 'id' | 'workspaceRoot'>,
  branch: Pick<ApplicationBranch, 'name' | 'createdAt' | 'gitRef'>,
  publishedAt: number
): void {
  if (branch.gitRef) return
  emitTelemetryEvent({
    record_id: `version_published:${application.id}:${branch.name}`,
    identity: { project_id: application.id },
    data: {
      event_name: 'version_published',
      payload: {
        version_key: branch.name,
        version_duration_ms: branch.createdAt > 0 && publishedAt >= branch.createdAt ? publishedAt - branch.createdAt : null
      }
    }
  }, application.workspaceRoot)
}

/** 构建阶段会话创建事件，以已持久化会话 ID 标识创建事实。 */
export function emitPlanningConversationCreated(
  workspaceRoot: string,
  projectId: string,
  conversationId: string,
  threadId: string,
  stage: 'requirements' | 'technical_planning'
): void {
  emitTelemetryEvent({
    record_id: `conversation_created:${projectId}:${conversationId}`,
    identity: { project_id: projectId, conversation_id: conversationId, thread_id: threadId },
    context: {
      business_stage: stage,
      node_name: stage === 'requirements' ? 'requirements' : 'technical_planning_begin'
    },
    data: { event_name: 'conversation_created', payload: { creation_source: 'automatic' } }
  }, workspaceRoot)
}

/** 构建用户新建对话事件，使用创建时绑定的目标区分页面、API 和直接需求。 */
export function emitConversationCreated(input: {
  workspaceRoot: string
  projectId: string
  conversationId: string
  threadId: string
  conversationType: 'regular' | 'temporary'
  businessStage?: string
  target?: ChatSessionDevelopmentTarget
}): void {
  const target = input.target
  emitTelemetryEvent({
    record_id: `conversation_created:${input.projectId}:${input.conversationId}`,
    identity: {
      project_id: input.projectId,
      conversation_id: input.conversationId,
      thread_id: input.threadId
    },
    context: {
      ...(input.businessStage ? { business_stage: input.businessStage } : {}),
      ...(target ? {
        target: target.type === 'page'
          ? { type: 'page', id: target.pageId }
          : { type: 'endpoint', id: target.endpointId, api_contract_id: target.apiContractId }
      } : {})
    },
    data: {
      event_name: 'conversation_created',
      payload: { creation_source: 'user', conversation_type: input.conversationType }
    }
  }, input.workspaceRoot)
}
