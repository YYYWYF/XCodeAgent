import { randomUUID } from '@ag-ui/client'
import type { AgentSubscriber } from '@ag-ui/client'
import type { Message } from '@ag-ui/core'
import type {
  DataSourceCatalog,
  DataSourceOperation,
  DataSourceValidation,
  DatabaseDataSourceInput,
  ExternalApiDataSourceInput
} from '../typings'
import { createAgUiHttpAgent } from './authentication'
import { AgUiBusinessError } from './agUiBusinessError'
import { notifyDataSourcesChanged } from './dataSourceEvents'
import type { DatabaseDataPage, DatabaseTableOperation } from '../typings/managedDatabase'

type DataSourceAction =
  | 'list'
  | 'create'
  | 'update'
  | 'delete'
  | 'validate'
  | 'detail'
  | 'database_tables'
  | 'database_columns'
  | 'database_rows' | 'database_operations'
  | 'external_operation'
  | 'import_external_operations'
  | 'selected_tables' | 'add_tables' | 'remove_tables' | 'references'

/** 已添加表只保存资源身份，不复制连接凭据或字段结构。 */
export type SelectedDataTable = { sourceId: string; schema: string; table: string; description: string }

export type ApiDesignDatabaseMetadata = {
  sourceId?: string
  managedDatasourceKey?: string
  schema?: string
  table?: string
  tables?: Array<{ name: string; description?: string; columnCount?: number }>
  columns?: Array<{ name: string; type: string; required?: boolean; description?: string;
    nullable?: boolean; primaryKey?: boolean; autoIncrement?: boolean; defaultValue?: string | null }>
}

export type ApiDesignExternalOperationMetadata = {
  runiuRelatedKey?: string
  sourceId?: string
  sourceName?: string
  directoryId?: string
  directoryName?: string
  operation?: Record<string, unknown>
  fields?: Array<{
    section: string
    path: string
    type: string
    required?: boolean
    description?: string
  }>
}

export type DataSourcesPayload = {
  schemaVersion: 1
  runId: string
  threadId: string
  status: 'completed' | 'failed'
  action?: DataSourceAction
  catalog?: DataSourceCatalog
  metadata?: ApiDesignDatabaseMetadata | ApiDesignExternalOperationMetadata
  validation?: DataSourceValidation
  tables?: SelectedDataTable[]
  references?: string[]
  dataPage?: DatabaseDataPage
  operations?: DatabaseTableOperation[]
  historyLimit?: number
  error?: { type?: string; message?: string }
}

/** 读取应用已添加表，候选与实时元数据分离。 */
export async function requestSelectedTables(workspaceRoot: string): Promise<SelectedDataTable[]> {
  const result = await runDataSourceAction(workspaceRoot, 'selected_tables', {}, '读取已添加表。')
  if (!result.tables) throw new Error('接口未返回表清单。')
  return result.tables
}

/** 增量更新应用表清单，不执行数据库写操作。 */
export async function changeSelectedTables(workspaceRoot: string, sourceId: string, tables: string[], remove = false): Promise<SelectedDataTable[]> {
  const result = await runDataSourceAction(workspaceRoot, remove ? 'remove_tables' : 'add_tables', { sourceId, tables }, '更新已添加表。')
  if (!result.tables) throw new Error('接口未返回表清单。')
  notifyDataSourcesChanged(workspaceRoot)
  return result.tables
}

/** 删除前读取正式映射引用，展示受影响接口。 */
export async function requestSourceReferences(workspaceRoot: string, sourceId: string, target: { table?: string; directoryId?: string; operationId?: string } = {}): Promise<string[]> {
  const result = await runDataSourceAction(workspaceRoot, 'references', { sourceId, ...target }, '读取数据源引用。')
  return result.references || []
}

/** 将内部动作名转换为独立数据源路由的短横线路径。 */
function getDataSourcesUrl(action: DataSourceAction): string {
  const pathAction = action.replace(/_/g, '-')
  const agentBaseUrl = window.devAgentStudio?.agentBaseUrl
  return agentBaseUrl
    ? `${agentBaseUrl.replace(/\/$/, '')}/data-sources/${pathAction}`
    : `/api/agent/data-sources/${pathAction}`
}

function readDataSourcesPayload(value: unknown): DataSourcesPayload | undefined {
  if (!value || typeof value !== 'object') return undefined
  const payload = value as Partial<DataSourcesPayload>
  if (
    payload.schemaVersion !== 1 ||
    typeof payload.runId !== 'string' ||
    typeof payload.threadId !== 'string' ||
    !['completed', 'failed'].includes(String(payload.status))
  ) {
    return undefined
  }
  return payload as DataSourcesPayload
}

function readDataSourcesFromState(value: unknown): DataSourcesPayload | undefined {
  if (!value || typeof value !== 'object') return undefined
  return readDataSourcesPayload((value as { dataSources?: unknown }).dataSources)
}

function readDataSourcesFromResult(value: unknown): DataSourcesPayload | undefined {
  if (!value || typeof value !== 'object') return undefined
  return readDataSourcesPayload((value as { dataSources?: unknown }).dataSources)
}

/** 通过标准 AG-UI 客户端执行数据源动作，可由详情面板取消只读请求。 */
export async function runDataSourceAction(
  workspaceRoot: string,
  action: DataSourceAction,
  actionInput: Record<string, unknown>,
  messageContent: string,
  signal?: AbortSignal
): Promise<DataSourcesPayload> {
  const threadId = randomUUID()
  const agent = createAgUiHttpAgent({ url: getDataSourcesUrl(action), threadId })
  const message: Message = { id: randomUUID(), role: 'user', content: messageContent }
  agent.addMessage(message)

  let dataSources: DataSourcesPayload | undefined
  const subscriber: AgentSubscriber = {
    onCustomEvent: ({ event }) => {
      if (event.name === 'data-sources') {
        dataSources = readDataSourcesPayload(event.value) ?? dataSources
      }
    },
    onStateSnapshotEvent: ({ event }) => {
      dataSources = readDataSourcesFromState(event.snapshot) ?? dataSources
    }
  }
  /** 复用客户端取消能力，不自行维护 fetch 或 SSE 连接。 */
  const abort = (): void => agent.abortRun()
  if (signal?.aborted) throw new DOMException('请求已取消', 'AbortError')
  signal?.addEventListener('abort', abort, { once: true })
  let result: Awaited<ReturnType<typeof agent.runAgent>>
  try {
    result = await agent.runAgent(
      { forwardedProps: { dataSources: { workspaceRoot, ...actionInput } } }, subscriber
    )
  } finally {
    signal?.removeEventListener('abort', abort)
  }
  if (signal?.aborted) throw new DOMException('请求已取消', 'AbortError')
  dataSources = readDataSourcesFromResult(result.result) ?? dataSources
  if (!dataSources) throw new Error('数据源接口没有返回有效的 AG-UI 状态。')
  if (dataSources.status === 'failed') {
    throw new AgUiBusinessError(dataSources.error?.message || '数据源操作失败。')
  }
  return dataSources
}

/** 提交已复核的相对路径和参数，域地址仅作为并发校验条件。 */
export async function importExternalOperations(workspaceRoot: string, sourceId: string, directoryId: string,
  baseUrl: string, operations: DataSourceOperation[]): Promise<DataSourceCatalog> {
  const result = await runDataSourceAction(workspaceRoot, 'import_external_operations',
    { sourceId, directoryId, baseUrl, operations }, '导入已选择的外部接口。')
  const catalog = requireCatalog(result)
  notifyDataSourcesChanged(workspaceRoot)
  return catalog
}

function requireCatalog(payload: DataSourcesPayload): DataSourceCatalog {
  if (!payload.catalog) throw new Error('数据源接口没有返回目录。')
  return payload.catalog
}

/** 从独立数据源 AG-UI 动作中提取 API 设计需要的数据库元数据。 */
function requireDatabaseMetadata(payload: DataSourcesPayload): ApiDesignDatabaseMetadata {
  if (!payload.metadata || !Array.isArray((payload.metadata as ApiDesignDatabaseMetadata).tables)) {
    throw new Error('数据库元数据接口没有返回有效的表结构。')
  }
  return payload.metadata as ApiDesignDatabaseMetadata
}

/** 从独立数据源 AG-UI 动作中提取 API 设计需要的外部 Operation Schema。 */
function requireExternalOperationMetadata(payload: DataSourcesPayload): ApiDesignExternalOperationMetadata {
  if (!payload.metadata || !Array.isArray((payload.metadata as ApiDesignExternalOperationMetadata).fields)) {
    throw new Error('外部 Operation 接口没有返回有效的字段结构。')
  }
  return payload.metadata as ApiDesignExternalOperationMetadata
}

/** 读取当前工作区的独立数据源目录。 */
export async function requestDataSources(workspaceRoot: string): Promise<DataSourceCatalog> {
  return requireCatalog(await runDataSourceAction(workspaceRoot, 'list', {}, '读取独立数据源。'))
}

/** 通过独立接口读取 API 设计可用的直属 MySQL 表清单。 */
export async function requestApiDesignDatabaseTables(
  workspaceRoot: string,
  sourceId: string,
): Promise<ApiDesignDatabaseMetadata> {
  return requireDatabaseMetadata(
    await runDataSourceAction(
      workspaceRoot,
      'database_tables',
      { sourceId },
      '读取 API 设计数据库表清单。',
    ),
  )
}

/** 通过独立接口读取 API 设计选定数据库表的字段。 */
export async function requestApiDesignDatabaseColumns(
  workspaceRoot: string,
  sourceId: string,
  table: string,
): Promise<ApiDesignDatabaseMetadata> {
  return requireDatabaseMetadata(
    await runDataSourceAction(
      workspaceRoot,
      'database_columns',
      { sourceId, table },
      '读取 API 设计数据库字段。',
    ),
  )
}

/** 通过独立接口读取 API 设计选定的外部 Operation Schema。 */
export async function requestApiDesignExternalOperation(
  workspaceRoot: string,
  sourceId: string,
  directoryId: string,
  operationId: string,
): Promise<ApiDesignExternalOperationMetadata> {
  return requireExternalOperationMetadata(
    await runDataSourceAction(
      workspaceRoot,
      'external_operation',
      { sourceId, directoryId, operationId },
      '读取 API 设计外部 Operation Schema。',
    ),
  )
}

/** 读取指定外部 API 接口的完整配置。 */
export async function requestDataSourceOperation(
  workspaceRoot: string,
  sourceId: string,
  operationId: string
): Promise<DataSourceCatalog> {
  return requireCatalog(
    await runDataSourceAction(
      workspaceRoot,
      'detail',
      { sourceId, operationId },
      '读取外部 API 接口详情。'
    )
  )
}

/** 读取指定外部 API 域名的完整配置，用于保存目录或接口变更时保留未选接口详情。 */
export async function requestDataSourceDetails(
  workspaceRoot: string,
  sourceId: string
): Promise<DataSourceCatalog> {
  return requireCatalog(
    await runDataSourceAction(
      workspaceRoot,
      'detail',
      { sourceId },
      '读取外部 API 域名详情。'
    )
  )
}

/** 创建一个独立数据源。 */
export async function createDataSource(
  workspaceRoot: string,
  source: DatabaseDataSourceInput | ExternalApiDataSourceInput
): Promise<DataSourceCatalog> {
  const catalog = requireCatalog(
    await runDataSourceAction(
      workspaceRoot,
      'create',
      { source },
      `创建数据源 ${source.name}。`
    )
  )
  notifyDataSourcesChanged(workspaceRoot)
  return catalog
}

/** 更新一个独立数据源。 */
export async function updateDataSource(
  workspaceRoot: string,
  source: DatabaseDataSourceInput | ExternalApiDataSourceInput
): Promise<DataSourceCatalog> {
  const catalog = requireCatalog(
    await runDataSourceAction(
      workspaceRoot,
      'update',
      { source },
      `更新数据源 ${source.name}。`
    )
  )
  notifyDataSourcesChanged(workspaceRoot)
  return catalog
}

/** 删除一个独立数据源。 */
export async function deleteDataSource(
  workspaceRoot: string,
  sourceId: string
): Promise<DataSourceCatalog> {
  const catalog = requireCatalog(
    await runDataSourceAction(
      workspaceRoot,
      'delete',
      { sourceId },
      '删除独立数据源。'
    )
  )
  notifyDataSourcesChanged(workspaceRoot)
  return catalog
}

/** 校验一个尚未保存的数据源。 */
export async function validateDataSource(
  workspaceRoot: string,
  source: DatabaseDataSourceInput | ExternalApiDataSourceInput | { sourceId: string }
): Promise<DataSourceValidation> {
  const actionInput = 'sourceId' in source ? { sourceId: source.sourceId } : { source }
  const response = await runDataSourceAction(
    workspaceRoot,
    'validate',
    actionInput,
    'name' in source ? `校验数据源 ${source.name}。` : '校验已保存数据源。'
  )
  if (!response.validation) throw new Error('数据源接口没有返回校验结果。')
  return response.validation
}
