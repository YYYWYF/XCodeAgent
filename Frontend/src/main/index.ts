import { clearDevelopmentExecution } from './developmentSessionCleanup'
import { stopProjectPreviewViaAgUi } from './projectPreviewControl'
import { cancelStartupUpdate, focusStartupUpdate, runStartupUpdate } from './appUpdate/window'
import { app, shell, BrowserWindow, ipcMain, dialog, Menu, Tray, nativeImage, Notification } from 'electron'
import { join } from 'path'
import crypto from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import icon from '../../resources/icon.png?asset'
import { PRODUCT_DISPLAY_NAME, WORKSPACE_ARTIFACT_DIR_NAME } from './branding'
import { attachUiDesignPageCode } from './uiDesignPageCode'
import { DEVAGENTSTUDIO_ENV } from './env'
import {
  maintainDiagnostics,
  recordDiagnosticError,
  setDiagnosticExitStatus,
  setDiagnosticStage
} from './diagnostics/runtime'
import { getBackendBaseUrl, isBackendTelemetryEnabled, startBackendService, stopBackendService } from './backendService'
import { installDesignRuntimeProtocol, registerDesignRuntimeScheme } from './designRuntimeProtocol'
import { normalizePersistentSessionMessage } from './sessionMessageNormalization'
import { readStoredSession, readStoredSessionSummary, saveStoredSession } from './sessionStorage'
import { clearApplicationSessions, closeSessionStorage, mutateSession, reopenSessionStorage, sessionMutationKey, trackDevelopmentThread } from './applicationSessions'
import { setupApplicationSettingsIpc } from './applicationSettings'
import { setupClipboardIpc } from './clipboard'
import { setupDesktopNotificationIpc } from './desktopNotification'
import { setupAppVersionIpc } from './appVersion'
import { attachWindowControls, setupWindowControlsIpc } from './windowControls'
import { WINDOW_CONTROLS_ARGUMENT } from '../shared/windowControls'
import { lstatIfPresent, movePathToTrashIfPresent } from './filesystem'
import { assertCurrentApplicationSchema, readManagedWorkspaceApplication } from './managedWorkspace'
import { endpointDesignDocumentStatus } from './planningArtifactStatus'
import { readWorkbenchPlanningArtifacts } from './workbenchPlanningArtifacts'
import type { PlanningCatalogIssue } from '../shared/planningCatalog'
import {
  nextStageSessionSequence,
  stageForWorkbenchPhase,
  withStageSessionCreationLock,
  type AgentStage,
  type EditorMode,
  type WorkbenchPhase
} from './stageSessions'
import {
  clearAuthState,
  ensureDevAgentStudioDataDir,
  getAccessToken,
  getDevAgentStudioDataDir,
  hasValidAuthToken,
  loginWithCmbDeviceFlow
} from './auth'

registerDesignRuntimeScheme()

// 源码开发进程使用独立数据目录，避免被已安装应用的单实例锁拦截。
if (!app.isPackaged) {
  app.setPath('userData', path.join(app.getPath('appData'), `${app.getName()}-source-dev`))
}

let mainWindow: BrowserWindow | null = null
let loginWindow: BrowserWindow | null = null
let tray: Tray | null = null
let isQuitting = false
const useCustomTitleBar = process.platform === 'win32' || process.platform === 'darwin'
const previewWindows = new Set<BrowserWindow>()
const launchedPreviewWorkspaces = new Map<string, string>()
const hasSingleInstanceLock = app.requestSingleInstanceLock()
let primaryStartupPromise: Promise<boolean> | null = null

/** 返回 Electron 用户数据目录中的应用列表文件路径。 */
function getApplicationsFile(): string {
  return path.join(app.getPath('userData'), 'applications.json')
}

/** 返回工作区元数据目录中的应用配置文件路径。 */
function getWorkspaceApplicationFile(workspaceRoot: string): string {
  return path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME, 'application.json')
}

type WorkbenchPageOption = {
  key: string
  pageId: string
  label: string
  path: string
  purpose: string
  designed: boolean
  detailPlanStatus?: string
  hasDetailPlan: boolean
  taskSummary?: WorkbenchTaskSummary
  /** 本轮相对基线的变更类型：新增/修改/继承/删除。deleted 时禁止进入开发流程。 */
  changeStatus?: 'added' | 'modified' | 'unchanged' | 'deleted'
}

type WorkbenchTaskSummary = {
  total: number
  pending: number
  running: number
  completed: number
  failed: number
}

type WorkbenchPageTreeNode = {
  /** 本轮相对基线的变更类型（菜单节点取子页面聚合）。 */
  changeStatus?: 'added' | 'modified' | 'unchanged' | 'deleted'
  key: string
  type: 'menu' | 'page'
  label: string
  uniquePath?: string
  path?: string
  pageId?: string
  purpose?: string
  designed?: boolean
  detailPlanStatus?: string
  hasDetailPlan?: boolean
  children?: WorkbenchPageTreeNode[]
}

/** 规范化页面树节点名称，避免空白字符串在界面上显示为空占位。 */
function normalizeWorkbenchNodeLabel(value: unknown, fallback: string): string {
  const label = String(value || '').trim()
  return label || fallback
}

type WorkbenchApiContract = {
  id: string
  label: string
  name: string
  entityIds: string[]
  /** 本轮相对基线的变更类型。deleted 时整组不再参与开发。 */
  changeStatus?: 'added' | 'modified' | 'unchanged' | 'deleted'
  endpoints: Array<{
    apiContractId: string
    id: string
    name: string
    method: string
    path: string
    summary: string
    detailPlanStatus?: string
    hasDetailPlan?: boolean
    designed?: boolean
    /** 本轮相对基线的变更类型。deleted 时禁止进入开发流程。 */
    changeStatus?: 'added' | 'modified' | 'unchanged' | 'deleted'
  }>
}

type WorkbenchEntityOption = {
  id: string
  label: string
  purpose: string
  /** 本轮相对基线的变更类型。deleted 时禁止进入开发流程。 */
  changeStatus?: 'added' | 'modified' | 'unchanged' | 'deleted'
  dataSourceType: string
  fields?: Array<{
    name: string
    label?: string
    type: string
    required?: boolean
  }>
  detail?: Record<string, unknown>
  designed: boolean
  detailPlanStatus?: string
  hasDetailPlan: boolean
}

/** 将 API 路径统一为带前导斜杠的目录形式。 */
function normalizeApiPath(value: unknown, fallback = '/api'): string {
  const text = String(value || '').trim()
  if (!text) return fallback
  return `/${text}`.replace(/\/+/g, '/').replace(/\/$/, '') || '/'
}

/** 把数组或对象字典统一展开成记录数组，兼容不同 ProjectPlan 保存形态。 */
function recordItems(value: unknown): Array<Record<string, unknown>> {
  const items = Array.isArray(value)
    ? value
    : value && typeof value === 'object'
      ? Object.values(value as Record<string, unknown>)
      : []
  return items.filter(
    (item): item is Record<string, unknown> =>
      Boolean(item) && typeof item === 'object' && !Array.isArray(item)
  )
}

/** 判断当前计划页面节点是否为菜单目录节点。 */
function isFrontendMenuNode(record: Record<string, unknown>): boolean {
  const pageId = String(record.pageId || record.id || '').trim()
  return Array.isArray(record.children) && !pageId
}

/** 递归拍平当前计划页面，仅保留真正的业务页面叶子。 */
function flattenFrontendPageRecords(value: unknown): Array<Record<string, unknown>> {
  const flattened: Array<Record<string, unknown>> = []
  recordItems(value).forEach((record) => {
    const pageId = String(record.pageId || record.id || '').trim()
    if (pageId) flattened.push(record)
    if (Array.isArray(record.children)) {
      flattened.push(...flattenFrontendPageRecords(record.children))
    }
  })
  return flattened
}

/** 将页面 id 转成与后端详情文件一致的安全文件名。 */
function detailFileStem(value: string, prefix: string): string {
  const normalized = value.replace(/[^a-zA-Z0-9_-]+/g, '-').replace(/^[-_]+|[-_]+$/g, '')
  return `${prefix}${normalized || 'unknown'}`
}

/** 读取选中实体的外置 EntitySourceBinding，未绑定或读取失败时返回 undefined。 */
async function readEntitySourceBinding(
  workspaceRoot: string,
  entityId: string
): Promise<Record<string, unknown> | undefined> {
  const detailPath = path.join(
    workspaceRoot,
    WORKSPACE_ARTIFACT_DIR_NAME,
    'plans',
    'entities',
    `${detailFileStem(entityId, 'entity--')}.json`
  )
  try {
    const content = await fs.readFile(detailPath, 'utf8')
    if (!content.trim()) return undefined
    const parsed: unknown = JSON.parse(content)
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : undefined
  } catch {
    return undefined
  }
}

/** 从当前计划的 pages 中按页面标识收集应用大纲页面。 */
function projectPlanPages(value: unknown): Map<string, Record<string, unknown>> {
  const result = new Map<string, Record<string, unknown>>()
  if (!value || typeof value !== 'object' || Array.isArray(value)) return result
  const pages = flattenFrontendPageRecords((value as Record<string, unknown>).pages)
  pages.forEach((page) => {
    const record = page
    const pageId = String(record.id || record.pageId || '').trim()
    if (pageId) result.set(pageId, record)
  })
  return result
}

type WorkbenchChangeStatus = 'added' | 'modified' | 'unchanged' | 'deleted'

/** 读取正式产物上的逐项变更类型；缺失或不认识时返回空对象（不附加字段）。 */
function changeStatusOf(record: Record<string, unknown>): { changeStatus?: WorkbenchChangeStatus } {
  const status = String(record._change_status || '').trim()
  return status === 'added' || status === 'modified' || status === 'unchanged' || status === 'deleted'
    ? { changeStatus: status }
    : {}
}

/** 从本轮变更快照读取某个产物的变更类型；快照缺失或字段不认识时返回 undefined。 */
function snapshotChangeStatus(
  snapshot: Record<string, unknown> | undefined,
  ...keys: string[]
): WorkbenchChangeStatus | undefined {
  let current: unknown = snapshot
  for (const key of keys) {
    if (!current || typeof current !== 'object' || Array.isArray(current)) return undefined
    current = (current as Record<string, unknown>)[key]
  }
  const status = String(current || '').trim()
  return status === 'added' || status === 'modified' || status === 'unchanged' || status === 'deleted'
    ? (status as WorkbenchChangeStatus)
    : undefined
}

/** 从当前计划的 pages 生成工作台页面目录。 */
function projectPlanPageOptions(
  value: unknown,
  changeSnapshot?: Record<string, unknown>
): WorkbenchPageOption[] {
  return [...projectPlanPages(value).entries()].map(([pageId, record], index) => ({
    key: pageId,
    pageId,
    label: normalizeWorkbenchNodeLabel(record.name, pageId),
    path: String(record.path || '/'),
    purpose: normalizeWorkbenchNodeLabel(record.description || record.name, `页面 ${index + 1}`),
    designed: false,
    detailPlanStatus: '',
    hasDetailPlan: false,
    // 变更类型优先取本轮快照（技术规划确认时冻结）；正式产物只在模型漏删时残留 deleted 标记。
    // 两者都没有时不附加字段，界面按"无变更信息"处理。
    ...(snapshotChangeStatus(changeSnapshot, 'pages', pageId)
      ? { changeStatus: snapshotChangeStatus(changeSnapshot, 'pages', pageId) }
      : changeStatusOf(record))
  }))
}

/** 把本轮接口变更类型合并进工作台接口目录，供界面打标与禁用已删除/未变更接口。 */
function applyEndpointChangeStatus(
  contracts: WorkbenchApiContract[],
  changeSnapshot?: Record<string, unknown>
): WorkbenchApiContract[] {
  if (!changeSnapshot) return contracts
  // 分组 id 是规范化后的 base_path（如 `/api/access-cards`），而快照按技术规划的
  // 契约 ID（如 `access_card_contract`）索引，二者不能直接混用；接口自身保留了
  // 真实的 apiContractId，所以按"接口 → 它所属契约"逐项取变更类型。
  return contracts.map((contract) => {
    const statuses = new Map(
      contract.endpoints.map((endpoint) => [
        endpoint.id,
        snapshotChangeStatus(changeSnapshot, 'endpoints', endpoint.apiContractId, endpoint.id)
      ])
    )
    const endpointStatuses = [...statuses.values()].filter(
      (status): status is WorkbenchChangeStatus => Boolean(status)
    )
    // 分组状态取组内接口的汇总：只要还有一个接口有实质变更，分组就不能整体禁用。
    const groupStatus = endpointStatuses.length !== contract.endpoints.length
      ? undefined
      : endpointStatuses.includes('added') || endpointStatuses.includes('modified')
        ? 'modified'
        : endpointStatuses.includes('deleted')
          ? 'deleted'
          : 'unchanged'
    return {
      ...contract,
      ...(groupStatus ? { changeStatus: groupStatus } : {}),
      endpoints: contract.endpoints.map((endpoint) => ({
        ...endpoint,
        ...(statuses.get(endpoint.id) ? { changeStatus: statuses.get(endpoint.id) } : {})
      }))
    }
  })
}

/** 把本轮实体变更类型合并进工作台实体目录。 */
function applyEntityChangeStatus(
  entities: WorkbenchEntityOption[],
  changeSnapshot?: Record<string, unknown>
): WorkbenchEntityOption[] {
  if (!changeSnapshot) return entities
  return entities.map((entity) => ({
    ...entity,
    ...(snapshotChangeStatus(changeSnapshot, 'entities', entity.id)
      ? { changeStatus: snapshotChangeStatus(changeSnapshot, 'entities', entity.id) }
      : {})
  }))
}

/** 把当前计划的 pages 递归转换为工作台可展示的页面目录树。 */
function projectPlanPageTree(value: unknown): WorkbenchPageTreeNode[] {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return []
  return buildWorkbenchPageTree((value as Record<string, unknown>).pages)
}

/** 递归构造工作台侧栏使用的页面树节点。 */
function buildWorkbenchPageTree(value: unknown): WorkbenchPageTreeNode[] {
  const nodes: WorkbenchPageTreeNode[] = []
  recordItems(value).forEach((record, index) => {
    if (isFrontendMenuNode(record)) {
      const uniquePath = String(record.unique_path || '').trim()
      const key = uniquePath || `menu-${index + 1}`
      const children = buildWorkbenchPageTree(record.children)
      if (children.length === 0) return
      nodes.push({
        key,
        type: 'menu',
        label: normalizeWorkbenchNodeLabel(record.name, `菜单 ${index + 1}`),
        uniquePath,
        children
      })
      return
    }
    const pageId = String(record.pageId || record.id || '').trim()
    if (!pageId) return
    nodes.push({
      key: pageId,
      type: 'page',
      label: normalizeWorkbenchNodeLabel(record.name, pageId),
      pageId,
      path: String(record.path || '/'),
      purpose: normalizeWorkbenchNodeLabel(record.description || record.name, `页面 ${index + 1}`),
      designed: false,
      detailPlanStatus: '',
      hasDetailPlan: false
    })
  })
  return nodes
}

/** 按 base_path 合并 TechnicalPlan contracts，并保留其关联实体列表。 */
function projectPlanApiContracts(value: unknown): WorkbenchApiContract[] {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return []
  const contracts = recordItems((value as Record<string, unknown>).api_contracts)
  const groupedContracts = new Map<string, WorkbenchApiContract>()
  contracts.forEach((contract, contractIndex) => {
    const record = contract
    const contractId = String(record.id || `api-contract-${contractIndex + 1}`).trim()
    const entityIds = Array.from(
      new Set(
        (Array.isArray(record.entity_ids) ? record.entity_ids : [])
          .map((entityId) => String(entityId || '').trim())
          .filter(Boolean)
      )
    )
    const basePath = normalizeApiPath(record.base_path, `/${contractId}`)
    const endpoints = recordItems(record.endpoints)
    const group = groupedContracts.get(basePath) || {
      id: basePath,
      label: basePath,
      name: normalizeWorkbenchNodeLabel(record.name, '未命名接口分组'),
      entityIds: [],
      endpoints: [],
      ...changeStatusOf(record)
    }
    entityIds.forEach((entityId) => {
      if (!group.entityIds.includes(entityId)) group.entityIds.push(entityId)
    })
    group.endpoints.push(
      ...endpoints.flatMap((endpoint, endpointIndex) => {
        const endpointRecord = endpoint
        const method = String(endpointRecord.method || 'GET')
          .trim()
          .toUpperCase()
        const endpointPath = String(endpointRecord.path || '').trim()
        if (!endpointPath) return []
        return [
          {
            apiContractId: contractId,
            id: String(endpointRecord.id || endpointIndex + 1),
            name: normalizeWorkbenchNodeLabel(endpointRecord.name, '未命名接口'),
            method,
            path: normalizeApiPath(endpointPath, '/'),
            summary: String(endpointRecord.summary || ''),
            designed: false,
            detailPlanStatus: '',
            hasDetailPlan: false,
            ...changeStatusOf(endpointRecord)
          }
        ]
      })
    )
    groupedContracts.set(basePath, group)
  })
  return [...groupedContracts.values()]
}

/** 从 TechnicalPlan.entities 生成工作台实体大纲选项。 */
function projectPlanEntities(value: unknown): WorkbenchEntityOption[] {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return []
  return recordItems((value as Record<string, unknown>).entities).map((record, index) => {
    const id = String(record.id || `entity-${index + 1}`).trim()
    const fields = Array.isArray(record.fields)
      ? record.fields
          .filter((field): field is Record<string, unknown> =>
            Boolean(field && typeof field === 'object' && !Array.isArray(field))
          )
          .map((field) => ({
            name: String(field.name || '').trim(),
            label:
              typeof field.label === 'string' && field.label.trim()
                ? field.label.trim()
                : undefined,
            type: String(field.type || 'text').trim(),
            required: field.required === true
          }))
          .filter((field) => Boolean(field.name))
      : []
    const sourceBinding =
      record.source_binding &&
      typeof record.source_binding === 'object' &&
      !Array.isArray(record.source_binding)
        ? (record.source_binding as Record<string, unknown>)
        : {}
    const rawDataSource = record.data_source
    const dataSourceType =
      typeof rawDataSource === 'string'
        ? rawDataSource
        : rawDataSource && typeof rawDataSource === 'object' && !Array.isArray(rawDataSource)
          ? String((rawDataSource as Record<string, unknown>).type || '')
          : ''
    return {
      id,
      label: normalizeWorkbenchNodeLabel(record.name, id),
      purpose: normalizeWorkbenchNodeLabel(record.description || record.name, `实体 ${index + 1}`),
      dataSourceType,
      ...(fields.length > 0 ? { fields } : {}),
      ...changeStatusOf(record),
      designed: Boolean(sourceBinding.json_path),
      detailPlanStatus: String(sourceBinding.status || record.source_binding_status || ''),
      hasDetailPlan: Boolean(sourceBinding.json_path)
    }
  })
}

/** 只根据外置 EntitySourceBinding 补充每个实体的绑定状态。 */
async function mergeWorkbenchEntityStatus(
  workspaceRoot: string,
  entities: WorkbenchEntityOption[]
): Promise<WorkbenchEntityOption[]> {
  return Promise.all(
    entities.map(async (entity) => {
      const binding = await readEntitySourceBinding(workspaceRoot, entity.id)
      const hasDetailPlan = Boolean(binding)
      return {
        ...entity,
        designed: hasDetailPlan,
        hasDetailPlan,
        ...(binding ? { detail: binding } : {})
      }
    })
  )
}

/** 初始化页面开发状态；页面不再存在独立详设产物。 */
function mergeWorkbenchPageStatus(
  pages: WorkbenchPageOption[],
  buildTaskPlan?: Record<string, unknown>
): WorkbenchPageOption[] {
  return pages.map((page) => {
    const taskSummary = pageBuildTaskSummary(buildTaskPlan, page.pageId)
    const hasBuildArtifact = Boolean(taskSummary)
    return {
      ...page,
      designed: hasBuildArtifact,
      detailPlanStatus: hasBuildArtifact ? 'generated' : '',
      hasDetailPlan: hasBuildArtifact,
      taskSummary
    }
  })
}

/** 把页面叶子的开发状态回写到页面目录树，保留菜单层级不变。 */
/** 递归收集一棵页面树里所有叶子的变更类型，供菜单节点聚合。 */
function collectTreeStatuses(node: WorkbenchPageTreeNode): Array<NonNullable<WorkbenchPageTreeNode['changeStatus']>> {
  const own = node.changeStatus ? [node.changeStatus] : []
  return [...own, ...(node.children || []).flatMap(collectTreeStatuses)]
}

function mergeWorkbenchPageTreeStatus(
  pageTree: WorkbenchPageTreeNode[],
  pagesById: Map<string, WorkbenchPageOption>
): WorkbenchPageTreeNode[] {
  return pageTree.map((node) => {
    if (node.type === 'menu') {
      const children = mergeWorkbenchPageTreeStatus(node.children || [], pagesById)
      const leaves = children.flatMap(collectTreeStatuses)
      // 菜单本身没有独立业务语义：子页面全部删除时整组都不可开发，标 deleted；
      // 否则只要有一个子页面是新增/修改，就把这组视为本轮有变更，便于用户定位。
      const menuStatus = leaves.length && leaves.every((status) => status === 'deleted')
        ? 'deleted'
        : leaves.some((status) => status === 'added' || status === 'modified')
          ? 'modified'
          : leaves.length
            ? 'unchanged'
            : undefined
      return {
        ...node,
        children,
        ...(menuStatus ? { changeStatus: menuStatus } : {})
      }
    }
    const pageId = String(node.pageId || node.key || '').trim()
    const page = pagesById.get(pageId)
    return page
      ? {
          ...node,
          label: page.label,
          path: page.path,
          purpose: page.purpose,
          designed: page.designed,
          detailPlanStatus: page.detailPlanStatus,
          hasDetailPlan: page.hasDetailPlan,
          ...(page.changeStatus ? { changeStatus: page.changeStatus } : {})
        }
      : node
  })
}

/** 读取正式 Build Task Plan；Markdown DAG 仅用于展示，不作为状态解析源。 */
async function readBuildTaskPlan(
  workspaceRoot: string
): Promise<Record<string, unknown> | undefined> {
  try {
    const content = await fs.readFile(
      path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME, 'plans', 'build-task-plan.json'),
      'utf8'
    )
    const value = JSON.parse(content)
    return value && typeof value === 'object' && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : undefined
  } catch {
    return undefined
  }
}

/** 按页面 Unit 及其前置 Unit 汇总正式 Build DAG 中的任务执行状态。 */
function pageBuildTaskSummary(
  buildTaskPlan: Record<string, unknown> | undefined,
  pageId: string
): WorkbenchTaskSummary | undefined {
  if (!buildTaskPlan) return undefined
  const registry =
    buildTaskPlan.task_registry &&
    typeof buildTaskPlan.task_registry === 'object' &&
    !Array.isArray(buildTaskPlan.task_registry)
      ? (buildTaskPlan.task_registry as Record<string, unknown>)
      : {}
  const graph =
    buildTaskPlan.unit_graph &&
    typeof buildTaskPlan.unit_graph === 'object' &&
    !Array.isArray(buildTaskPlan.unit_graph)
      ? (buildTaskPlan.unit_graph as Record<string, unknown>)
      : {}
  const dependencies = new Map<string, string[]>()
  recordItems(graph.edges).forEach((edge) => {
    if (edge.type !== 'depends_on') return
    const source = String(edge.from || '').trim()
    const target = String(edge.to || '').trim()
    if (source && target) dependencies.set(target, [...(dependencies.get(target) || []), source])
  })

  const selectedUnits = new Set<string>()
  const pendingUnits = [`page:${pageId}`]
  while (pendingUnits.length > 0) {
    const unitId = pendingUnits.shift()
    if (!unitId || selectedUnits.has(unitId)) continue
    selectedUnits.add(unitId)
    pendingUnits.push(...(dependencies.get(unitId) || []))
  }

  const tasks = recordItems(registry).filter((task) =>
    selectedUnits.has(String(task.unit_id || task.unitId || 'application:root'))
  )
  if (tasks.length === 0) return undefined
  const statuses = tasks.map((task) => String(task.status || 'pending'))
  return {
    total: tasks.length,
    pending: statuses.filter((status) => status === 'pending').length,
    running: statuses.filter((status) => status === 'running').length,
    completed: statuses.filter((status) => status === 'completed' || status === 'already_satisfied')
      .length,
    failed: statuses.filter((status) => status === 'failed').length
  }
}

/** 按当前版 JSON、确认状态和 TechnicalPlan 指纹合并 Endpoint API 设计状态。 */
async function mergeWorkbenchApiStatus(
  workspaceRoot: string,
  contracts: WorkbenchApiContract[]
): Promise<WorkbenchApiContract[]> {
  return Promise.all(
    contracts.map(async (contract) => ({
      ...contract,
      endpoints: await Promise.all(
        contract.endpoints.map(async (endpoint) => {
          const designStatus = await endpointDesignDocumentStatus(
            workspaceRoot,
            endpoint.apiContractId,
            endpoint.id
          )
          return {
            ...endpoint,
            designed: designStatus.designed,
            detailPlanStatus: designStatus.status,
            hasDetailPlan: designStatus.designed,
            apiDesignMissingReason: designStatus.reason
          }
        })
      )
    }))
  )
}


/** 校验当前正式规划产物，并从 ProductPlan/TechnicalPlan 投射工作台大纲。 */
async function inspectWorkspacePlanningArtifacts(workspaceRoot: string): Promise<{
  ready: boolean
  planningUnconfirmed: boolean
  catalogIssues: PlanningCatalogIssue[]
  missing: string[]
  invalid: string[]
  pages: WorkbenchPageOption[]
  pageTree: WorkbenchPageTreeNode[]
  apiContracts: WorkbenchApiContract[]
  entities: WorkbenchEntityOption[]
}> {
  const { missing, invalid, catalogIssues, productPlan, technicalPlan, changeSnapshot } =
    await readWorkbenchPlanningArtifacts(workspaceRoot)
  // 页面读取当前 ProductPlan，接口和实体读取当前 TechnicalPlan；待确认内容仍可浏览。
  // 整体 ready 仍要求全部正式产物已确认，浏览结果不能解除后端开发准入门禁。
  const plannedPages = projectPlanPages(productPlan)
  const pageTree = projectPlanPageTree(productPlan)
  let apiContracts = projectPlanApiContracts(technicalPlan)
  let entities = projectPlanEntities(technicalPlan)

  const buildTaskPlan = await readBuildTaskPlan(workspaceRoot)
  const pages = mergeWorkbenchPageStatus(
    projectPlanPageOptions({ pages: [...plannedPages.values()] }, changeSnapshot),
    buildTaskPlan
  )
  const pagesById = new Map(pages.map((page) => [page.pageId, page]))
  apiContracts = await mergeWorkbenchApiStatus(workspaceRoot, apiContracts)
  apiContracts = applyEndpointChangeStatus(apiContracts, changeSnapshot)
  entities = await mergeWorkbenchEntityStatus(workspaceRoot, entities)
  entities = applyEntityChangeStatus(entities, changeSnapshot)

  return {
    ready: missing.length === 0 && invalid.length === 0,
    catalogIssues,
    planningUnconfirmed: [productPlan, technicalPlan].some(
      (plan) => plan?.confirmation_status === 'pending_user_confirmation'
    ),
    missing,
    invalid,
    pages,
    pageTree: mergeWorkbenchPageTreeStatus(pageTree, pagesById),
    apiContracts,
    entities
  }
}

type ChatSessionRevisionContext = {
  kind: 'formal_revision'
  sessionRole: 'design'
  formalBranch: 'design_stage_revision' | 'workbench_plan_revision'
  impactInteractionId: string
  sourceSessionId: string
  sourceConversationThreadId: string
  sourceRunId: string
  planningThreadId: string
  changeId?: string
}

type ChatSessionDevelopmentTarget =
  | { type: 'page'; pageId: string; label: string }
  | { type: 'endpoint'; apiContractId: string; endpointId: string; label: string }

type SessionWorkspaceSummary = {
  workspaceRoot: string
  name: string
  sessionCount: number
  frontendCount: number
  backendCount: number
  latestUpdatedAt: number
  latestTitle: string
}

type ChatSessionSummary = {
  id: string
  title: string
  editorMode: EditorMode
  workbenchPhase: WorkbenchPhase
  workflowId: string
  stage?: AgentStage
  sequence?: number
  entryKey?: string
  threadId: string
  developmentTarget?: ChatSessionDevelopmentTarget
  revisionContext?: ChatSessionRevisionContext
  createdAt: number
  updatedAt: number
  messageCount: number | null
}

type JsonRecord = Record<string, unknown>

type NormalizedChatSession = {
  id: string
  title: string
  editorMode: EditorMode
  workbenchPhase: WorkbenchPhase
  workflowId: string
  stage?: AgentStage
  sequence?: number
  entryKey?: string
  threadId: string
  developmentTarget?: ChatSessionDevelopmentTarget
  revisionContext?: ChatSessionRevisionContext
  createdAt: number
  updatedAt: number
  workspaceRoot: string
  messages: JsonRecord[]
}

/** 返回随应用发布的初始应用列表文件路径。 */
function getSeedApplicationsFile(): string {
  return path.join(__dirname, '..', 'data', 'applications.json')
}

/** 确保应用列表文件存在，并在首次运行时写入种子数据。 */
async function ensureApplicationsFile(): Promise<string> {
  const applicationsFile = getApplicationsFile()
  await fs.mkdir(path.dirname(applicationsFile), { recursive: true })

  try {
    await fs.access(applicationsFile)
    return applicationsFile
  } catch {
    // Continue and seed the file below.
  }

  let seedValue = '[]\n'
  try {
    seedValue = await fs.readFile(getSeedApplicationsFile(), 'utf8')
  } catch {
    // Keep an empty store when the seed file is not shipped.
  }

  await fs.writeFile(applicationsFile, seedValue, 'utf8')
  return applicationsFile
}

/** 校验 applications.json 索引记录，拒绝混入工作区配置副本。 */
function assertApplicationIndex(value: unknown): void {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('application index must be an object')
  }
  const record = value as Record<string, unknown>
  const allowedKeys = ['id', 'workspaceRoot', 'name', 'lastOpenedAt']
  if (
    Object.keys(record).some((key) => !allowedKeys.includes(key)) ||
    typeof record.id !== 'string' ||
    !record.id.trim() ||
    typeof record.workspaceRoot !== 'string' ||
    !record.workspaceRoot.trim() ||
    typeof record.name !== 'string' ||
    !record.name.trim() ||
    typeof record.lastOpenedAt !== 'number' ||
    !Number.isFinite(record.lastOpenedAt)
  ) {
    throw new Error('application index contains invalid fields')
  }
}

/** 读取持久化应用索引，非数组内容按空列表处理。 */
async function readApplications(): Promise<unknown[]> {
  const applicationsFile = await ensureApplicationsFile()
  const rawValue = await fs.readFile(applicationsFile, 'utf8')
  const parsed: unknown = JSON.parse(rawValue || '[]')
  return Array.isArray(parsed) ? parsed : []
}

/** 校验并持久化不含 application.json 配置副本的应用索引。 */
async function writeApplications(applications: unknown): Promise<void> {
  if (!Array.isArray(applications)) {
    throw new Error('applications must be an array')
  }
  applications.forEach(assertApplicationIndex)

  const applicationsFile = await ensureApplicationsFile()
  await fs.writeFile(applicationsFile, `${JSON.stringify(applications, null, 2)}\n`, 'utf8')
}

/** 仅将带有 DevAgent Studio 项目标识的安全工作区目录移入系统回收站。 */
async function trashProjectDirectory(workspaceRoot: unknown): Promise<void> {
  const projectRoot = resolveWorkspaceRoot(workspaceRoot)
  const protectedRoots = new Set(
    [
      path.parse(projectRoot).root,
      path.resolve(app.getPath('home')),
      path.resolve(app.getPath('userData')),
      path.resolve(getDevAgentStudioDataDir())
    ].map(pathComparisonKey)
  )
  if (protectedRoots.has(pathComparisonKey(projectRoot))) {
    throw new Error('不能删除系统、用户或 DevAgent Studio 数据目录')
  }

  const projectMetadataFile = getWorkspaceApplicationFile(projectRoot)
  const projectStats = await lstatIfPresent(projectRoot)
  if (!projectStats) return
  if (!projectStats.isDirectory() || projectStats.isSymbolicLink()) {
    throw new Error('只能删除非符号链接的项目目录')
  }

  try {
    await fs.access(projectMetadataFile)
  } catch {
    throw new Error('该目录不是由 DevAgent Studio 管理的项目，不能直接删除')
  }

  await movePathToTrashIfPresent(projectRoot, (targetPath) => shell.trashItem(targetPath))
}

/** 校验应用标识，避免 Electron 删除门禁向后端发送空目标。 */
function assertApplicationId(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) {
    throw new Error('applicationId must be a non-empty string')
  }
  return value
}

/** 调用后端统一销毁准备逻辑，并严格核对允许移入回收站的目标身份。 */
async function prepareApplicationDeletionWithBackend(
  applicationId: string,
  workspaceRoot: string
): Promise<void> {
  const response = await fetch(
    `${getBackendBaseUrl().replace(/\/$/, '')}/application-deletion/prepare`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action: 'prepare',
        applicationId,
        workspaceRoot
      })
    }
  )
  const result = (await response.json().catch(() => undefined)) as
    | {
        applicationId?: unknown
        workspaceRoot?: unknown
        readyForTrash?: unknown
        detail?: unknown
      }
    | undefined
  if (!response.ok) {
    throw new Error(
      typeof result?.detail === 'string'
        ? result.detail
        : `Application deletion prepare failed: ${response.status}`
    )
  }
  if (
    result?.readyForTrash !== true ||
    result.applicationId !== applicationId ||
    result.workspaceRoot !== workspaceRoot
  ) {
    throw new Error('Backend did not confirm the requested application is ready for trash')
  }
}

/** 在项目目录移入回收站后通知后端释放该路径的全部删除栅栏。 */
async function completeApplicationDeletionWithBackend(
  applicationId: string,
  workspaceRoot: string
): Promise<void> {
  const response = await fetch(
    `${getBackendBaseUrl().replace(/\/$/, '')}/application-deletion/complete`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action: 'complete',
        applicationId,
        workspaceRoot
      })
    }
  )
  const result = (await response.json().catch(() => undefined)) as
    | {
        applicationId?: unknown
        workspaceRoot?: unknown
        deletionCompleted?: unknown
        detail?: unknown
      }
    | undefined
  if (!response.ok) {
    throw new Error(
      typeof result?.detail === 'string'
        ? result.detail
        : `Application deletion completion failed: ${response.status}`
    )
  }
  if (
    result?.deletionCompleted !== true ||
    result.applicationId !== applicationId ||
    result.workspaceRoot !== workspaceRoot
  ) {
    throw new Error('Backend did not confirm the requested application deletion completion')
  }
}

/** 注册应用列表读取和保存所需的 IPC。 */
function setupApplicationStorageIpc(): void {
  ipcMain.handle('applications:load', async () => ({
    applications: await readApplications()
  }))

  ipcMain.handle('applications:save', async (_event, applications) => {
    await writeApplications(applications)
    return { ok: true }
  })

  ipcMain.handle('applications:delete-project', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    const applicationId = assertApplicationId(payload.applicationId)
    await prepareApplicationDeletionWithBackend(applicationId, workspaceRoot)
    launchedPreviewWorkspaces.delete(pathComparisonKey(workspaceRoot))
    // 先转移环境级会话；即使随后项目目录移动失败，仍可用原工作区重试删除事务。
    await movePathToTrashIfPresent(getWorkspaceSessionRoot(workspaceRoot), (targetPath) =>
      shell.trashItem(targetPath)
    )
    await trashProjectDirectory(workspaceRoot)
    await completeApplicationDeletionWithBackend(applicationId, workspaceRoot)
    return { ok: true }
  })
}

/** 校验并规范化允许由 Electron 打开的外部 HTTP 地址。 */
function normalizeExternalUrl(url: unknown): string {
  if (typeof url !== 'string') {
    throw new Error('url must be a string')
  }

  const parsedUrl = new URL(url)
  if (!['http:', 'https:'].includes(parsedUrl.protocol)) {
    throw new Error('Only http and https URLs can be opened')
  }

  return parsedUrl.toString()
}

/** 注册系统浏览器和独立预览窗口相关 IPC。 */
function setupBrowserIpc(): void {
  ipcMain.handle('browser:open-external', async (_event, url) => {
    await shell.openExternal(normalizeExternalUrl(url))
    return { ok: true }
  })

  ipcMain.handle('browser:open-preview-window', async (_event, url) => {
    const previewWindow = new BrowserWindow({
      fullscreen: true,
      minWidth: 960,
      minHeight: 640,
      title: '全屏预览',
      backgroundColor: '#ffffff',
      ...(process.platform !== 'darwin' ? { icon } : {}),
      webPreferences: {
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true
      }
    })

    previewWindows.add(previewWindow)
    previewWindow.once('closed', () => {
      previewWindows.delete(previewWindow)
    })
    previewWindow.webContents.setWindowOpenHandler(({ url: nextUrl }) => {
      shell.openExternal(nextUrl)
      return { action: 'deny' }
    })
    await previewWindow.loadURL(normalizeExternalUrl(url))
    previewWindow.show()
    return { ok: true }
  })

  ipcMain.handle('browser:open-report-file', async (_event, reportPath) => {
    if (typeof reportPath !== 'string' || !reportPath.trim()) {
      throw new Error('reportPath must be a non-empty string')
    }
    const resolvedPath = path.resolve(reportPath)
    const normalizedPath = resolvedPath.replaceAll('\\', '/').toLowerCase()
    if (
      !normalizedPath.includes(`/${WORKSPACE_ARTIFACT_DIR_NAME}/runtime/tests/frontend_performance/`) ||
      !normalizedPath.endsWith('.html')
    ) {
      throw new Error('Only frontend performance HTML reports can be opened')
    }
    await fs.access(resolvedPath)
    const openError = await shell.openPath(resolvedPath)
    if (openError) {
      throw new Error(openError)
    }
    return { ok: true }
  })
}

/** 记录本次 Electron 会话中手动启动或检测为运行中的项目预览工作区。 */
function setupProjectPreviewIpc(): void {
  ipcMain.handle('project-preview:register-workspace', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    launchedPreviewWorkspaces.set(pathComparisonKey(workspaceRoot), workspaceRoot)
    return { ok: true }
  })

  ipcMain.handle('project-preview:unregister-workspace', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    launchedPreviewWorkspaces.delete(pathComparisonKey(workspaceRoot))
    return { ok: true }
  })
}

/** 请求本地后端停止指定工作区的生成项目预览服务。 */
async function stopGeneratedProjectPreview(workspaceRoot: string): Promise<void> {
  await stopProjectPreviewViaAgUi(getBackendBaseUrl(), workspaceRoot)
}

/** 显式退出 Electron 前停止本次打开过的所有生成项目预览。 */
async function stopGeneratedProjectPreviewsBeforeQuit(): Promise<void> {
  const workspaces = Array.from(launchedPreviewWorkspaces.entries())
  for (const [workspaceKey, workspaceRoot] of workspaces) {
    try {
      await stopGeneratedProjectPreview(workspaceRoot)
      launchedPreviewWorkspaces.delete(workspaceKey)
    } catch (error) {
      console.error(`Failed to stop generated project preview: ${workspaceRoot}`, error)
    }
  }
}

/** 校验并返回支持的编辑器模式。 */
function assertEditorMode(value: unknown): EditorMode {
  if (value !== 'frontend' && value !== 'backend') {
    throw new Error('editorMode must be frontend or backend')
  }
  return value
}

/** 校验并返回会话所属的工作台阶段，阻止不同阶段的消息在恢复时串台。 */
function assertWorkbenchPhase(value: unknown): WorkbenchPhase {
  if (
    value !== 'product' &&
    value !== 'planning' &&
    value !== 'development' &&
    value !== 'test' &&
    value !== 'review' &&
    value !== 'acceptance' &&
    value !== 'release'
  ) {
    throw new Error('workbenchPhase must be a supported workbench phase')
  }
  return value
}

/** 校验并返回可安全用于文件名的会话标识。 */
function assertSessionId(value: unknown): string {
  if (typeof value !== 'string' || !/^[A-Za-z0-9_-]+$/.test(value)) {
    throw new Error('sessionId contains invalid characters')
  }
  return value
}

/** 校验并解析工作区绝对路径。 */
function resolveWorkspaceRoot(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) {
    throw new Error('workspaceRoot must be a non-empty string')
  }
  return path.resolve(value)
}

/** 生成符合宿主文件系统大小写语义的绝对路径比较键。 */
function pathComparisonKey(value: string): string {
  const resolved = path.normalize(path.resolve(value))
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved
}

/** 根据工作区名称和绝对路径哈希生成稳定的会话目录键。 */
function getWorkspaceSessionKey(workspaceRoot: unknown): string {
  const resolvedWorkspaceRoot = resolveWorkspaceRoot(workspaceRoot)
  const workspaceName =
    path
      .basename(resolvedWorkspaceRoot)
      .replace(/[^A-Za-z0-9._-]/g, '-')
      .slice(0, 80) || 'workspace'
  const workspaceHash = crypto
    .createHash('sha1')
    .update(pathComparisonKey(resolvedWorkspaceRoot))
    .digest('hex')
    .slice(0, 12)
  return `${workspaceName}-${workspaceHash}`
}

/** 返回指定工作区在环境数据目录中的会话根目录。 */
function getWorkspaceSessionRoot(workspaceRoot: unknown): string {
  return path.join(getDevAgentStudioDataDir(), 'sessions', getWorkspaceSessionKey(workspaceRoot))
}

/** 返回当前环境全部会话工作区的存储根目录。 */
function getSessionStorageRoot(): string {
  return path.join(getDevAgentStudioDataDir(), 'sessions')
}

/** 返回指定工作区和编辑器模式对应的会话目录。 */
function getSessionsDir(workspaceRoot: unknown, editorMode: unknown): string {
  return path.join(getWorkspaceSessionRoot(workspaceRoot), assertEditorMode(editorMode))
}

/** 返回校验后的单个会话文件路径。 */
function getSessionFile(workspaceRoot: unknown, editorMode: unknown, sessionId: unknown): string {
  return path.join(getSessionsDir(workspaceRoot, editorMode), `${assertSessionId(sessionId)}.json`)
}

/** 创建环境级会话目录并更新其工作区元数据。 */
async function ensureSessionsDir(workspaceRoot: unknown, editorMode: unknown): Promise<string> {
  const resolvedWorkspaceRoot = resolveWorkspaceRoot(workspaceRoot)
  const workspaceSessionRoot = getWorkspaceSessionRoot(resolvedWorkspaceRoot)
  const sessionsDir = path.join(workspaceSessionRoot, assertEditorMode(editorMode))
  await fs.mkdir(sessionsDir, { recursive: true })
  await fs.writeFile(
    path.join(workspaceSessionRoot, 'workspace.json'),
    `${JSON.stringify({ workspaceRoot: resolvedWorkspaceRoot, updatedAt: Date.now() }, null, 2)}\n`,
    'utf8'
  )
  return sessionsDir
}

/** 将规范化会话转换为列表展示所需的摘要。 */
function sessionSummary(session: NormalizedChatSession): ChatSessionSummary {
  const messages = Array.isArray(session.messages) ? session.messages : []
  return {
    id: String(session.id || ''),
    title: String(session.title || '新对话'),
    editorMode: assertEditorMode(session.editorMode),
    workbenchPhase: assertWorkbenchPhase(session.workbenchPhase),
    workflowId: session.workflowId,
    stage: session.stage,
    sequence: session.sequence,
    entryKey: session.entryKey,
    threadId: String(session.threadId || ''),
    developmentTarget: session.developmentTarget,
    revisionContext: session.revisionContext,
    createdAt: Number(session.createdAt || Date.now()),
    updatedAt: Number(session.updatedAt || Date.now()),
    messageCount: messages.length
  }
}

/** 判断未知值是否为非数组 JSON 对象。 */
function isJsonRecord(value: unknown): value is JsonRecord {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

/** 校验外部会话数据并转换为可持久化的统一结构。 */
function normalizeSession(session: unknown): NormalizedChatSession {
  if (!isJsonRecord(session)) {
    throw new Error('session must be an object')
  }

  const editorMode = assertEditorMode(session.editorMode)
  const workbenchPhase = assertWorkbenchPhase(session.workbenchPhase)
  const workflowId = normalizeSessionEndpointField(session.workflowId)
  if (!workflowId) throw new Error('workflowId must be a non-empty string')
  const stage = stageForWorkbenchPhase(workbenchPhase)
  const id = assertSessionId(session.id)
  const threadId = normalizeSessionEndpointField(session.threadId)
  if (!threadId) throw new Error('threadId must be a non-empty string')
  const messages = Array.isArray(session.messages)
    ? session.messages.filter(isJsonRecord).map(normalizePersistentSessionMessage)
    : []

  const sequence = Number(session.sequence)
  const entryKey = normalizeSessionEndpointField(session.entryKey)
  if (
    stage &&
    (session.stage !== stage || !Number.isInteger(sequence) || sequence < 1 || !entryKey)
  ) {
    throw new Error('stage session identity is incomplete')
  }
  if (!stage && (session.stage || session.sequence || session.entryKey)) {
    throw new Error('non-stage session cannot declare stage identity')
  }
  const developmentTarget = normalizeDevelopmentTarget(session.developmentTarget)
  if (session.developmentTarget !== undefined && !developmentTarget) {
    throw new Error('session developmentTarget is invalid')
  }
  if (developmentTarget && workbenchPhase !== 'development') {
    throw new Error('session developmentTarget requires DEVELOPMENT phase')
  }
  const revisionContext = normalizeSessionRevisionContext(session.revisionContext)
  return {
    id,
    title: String(session.title || '新对话'),
    editorMode,
    workbenchPhase,
    workflowId,
    ...(stage ? { stage, sequence, entryKey } : {}),
    threadId,
    ...(developmentTarget ? { developmentTarget } : {}),
    ...(revisionContext ? { revisionContext } : {}),
    createdAt: Number(session.createdAt || Date.now()),
    updatedAt: Number(session.updatedAt || Date.now()),
    workspaceRoot: typeof session.workspaceRoot === 'string' ? session.workspaceRoot : '',
    messages
  }
}

/** 严格规范化当前契约支持的页面或 Endpoint 会话目标。 */
function normalizeDevelopmentTarget(value: unknown): ChatSessionDevelopmentTarget | undefined {
  if (!isJsonRecord(value)) return undefined
  const label = normalizeSessionEndpointField(value.label)
  if (value.type === 'page') {
    const pageId = normalizeSessionEndpointField(value.pageId)
    return pageId && label ? { type: 'page', pageId, label } : undefined
  }
  if (value.type === 'endpoint') {
    const apiContractId = normalizeSessionEndpointField(value.apiContractId)
    const endpointId = normalizeSessionEndpointField(value.endpointId)
    return apiContractId && endpointId && label
      ? { type: 'endpoint', apiContractId, endpointId, label }
      : undefined
  }
  return undefined
}

/** 比较规范化后的页面或 Endpoint 目标，阻止持久化会话被改绑。 */
function sameDevelopmentTarget(
  left: ChatSessionDevelopmentTarget | undefined,
  right: ChatSessionDevelopmentTarget | undefined
): boolean {
  if (!left || !right) return !left && !right
  if (left.type !== right.type) return false
  return left.type === 'page'
    ? left.pageId === (right.type === 'page' ? right.pageId : '')
    : right.type === 'endpoint' &&
        left.apiContractId === right.apiContractId &&
        left.endpointId === right.endpointId
}

/** 规范化接口会话标识，避免空字符串污染持久化索引。 */
function normalizeSessionEndpointField(value: unknown): string | undefined {
  const text = typeof value === 'string' ? value.trim() : ''
  return text || undefined
}

/** 规范化二次修改会话的来源、业务 change 与原规划 checkpoint 身份。 */
function normalizeSessionRevisionContext(value: unknown): ChatSessionRevisionContext | undefined {
  if (!isJsonRecord(value) || value.kind !== 'formal_revision') return undefined
  const sessionRole = normalizeSessionEndpointField(value.sessionRole)
  const formalBranch = normalizeSessionEndpointField(value.formalBranch)
  const impactInteractionId = normalizeSessionEndpointField(value.impactInteractionId)
  const sourceSessionId = normalizeSessionEndpointField(value.sourceSessionId)
  const sourceConversationThreadId = normalizeSessionEndpointField(value.sourceConversationThreadId)
  const sourceRunId = normalizeSessionEndpointField(value.sourceRunId)
  const planningThreadId = normalizeSessionEndpointField(value.planningThreadId)
  const changeId = normalizeSessionEndpointField(value.changeId)
  if (
    sessionRole !== 'design' ||
    !['design_stage_revision', 'workbench_plan_revision'].includes(formalBranch || '') ||
    !impactInteractionId ||
    !sourceSessionId ||
    !sourceConversationThreadId ||
    !sourceRunId ||
    !planningThreadId
  ) {
    return undefined
  }
  return {
    kind: 'formal_revision',
    sessionRole: 'design',
    formalBranch: formalBranch as ChatSessionRevisionContext['formalBranch'],
    impactInteractionId,
    sourceSessionId,
    sourceConversationThreadId,
    sourceRunId,
    planningThreadId,
    ...(changeId ? { changeId } : {})
  }
}

/** Worker 已规范化正文；主进程只校验身份，避免再次深复制工作流快照。 */
function normalizeStoredSessionPage(value: Record<string, unknown>): NormalizedChatSession {
  const session = normalizeSession({ ...value, messages: [] })
  session.messages = value.messages as JsonRecord[]
  return session
}

/** 校验派生摘要的当前身份字段，不为列表读取消息正文。 */
async function readValidatedSessionSummary(file: string): Promise<ChatSessionSummary> {
  const stored = await readStoredSessionSummary(file)
  const normalized = normalizeSession({ ...stored, messages: [] })
  return { ...sessionSummary(normalized), messageCount: stored.messageCount === null ? null : Number(stored.messageCount) }
}

/** 从目录读取轻量摘要，损坏单份记录不遮蔽其他会话。 */
async function readSessionSummariesFromDir(
  sessionsDir: string,
  editorMode: EditorMode
): Promise<ChatSessionSummary[]> {
  let entries
  try {
    entries = await fs.readdir(sessionsDir, { withFileTypes: true })
  } catch {
    return []
  }

  const sessions: ChatSessionSummary[] = []
  for (const entry of entries) {
    if (!entry.isFile() || !entry.name.endsWith('.json')) continue
    try {
      const summary = await readValidatedSessionSummary(path.join(sessionsDir, entry.name))
      if (summary.editorMode !== editorMode) continue
      sessions.push(summary)
    } catch {
      // Ignore malformed session files so one bad record does not hide the workspace.
    }
  }
  return sessions
}

/** 读取工作区当前契约下的全部会话，供阶段幂等与 sequence 分配使用。 */
async function readWorkspaceSessions(workspaceRoot: string): Promise<ChatSessionSummary[]> {
  const sessions: ChatSessionSummary[] = []
  for (const editorMode of ['frontend', 'backend'] as const) {
    const sessionsDir = getSessionsDir(workspaceRoot, editorMode)
    let entries
    try {
      entries = await fs.readdir(sessionsDir, { withFileTypes: true })
    } catch {
      continue
    }
    for (const entry of entries) {
      if (!entry.isFile() || !entry.name.endsWith('.json')) continue
      try {
        const session = await readValidatedSessionSummary(path.join(sessionsDir, entry.name))
        if (session.editorMode === editorMode) sessions.push(session)
      } catch {
        // 当前契约不读取旧格式或损坏记录。
      }
    }
  }
  return sessions
}

/** 创建当前会话记录；前三阶段在锁内分配新 Thread 与全局递增 sequence。 */
async function createChatSession(
  workspaceRootValue: unknown,
  inputValue: unknown
): Promise<{ session: NormalizedChatSession; created: boolean; history?: import('../shared/sessionHistory').SessionHistoryPage }> {
  if (!isJsonRecord(inputValue)) throw new Error('session create input must be an object')
  const workspaceRoot = resolveWorkspaceRoot(workspaceRootValue)
  const editorMode = assertEditorMode(inputValue.editorMode)
  const workbenchPhase = assertWorkbenchPhase(inputValue.workbenchPhase)
  const workflowId = normalizeSessionEndpointField(inputValue.workflowId)
  if (!workflowId) throw new Error('workflowId must be a non-empty string')
  const stage = stageForWorkbenchPhase(workbenchPhase)
  const entryKey = stage
    ? normalizeSessionEndpointField(inputValue.entryKey) || `session:${crypto.randomUUID()}`
    : undefined
  const lockKey = `${pathComparisonKey(workspaceRoot)}:${workflowId}:${stage || workbenchPhase}`

  return withStageSessionCreationLock(lockKey, async () => {
    const existingSessions = await readWorkspaceSessions(workspaceRoot)
    if (stage && entryKey) {
      const existing = existingSessions.find(
        (session) =>
          session.workflowId === workflowId &&
          session.stage === stage &&
          session.entryKey === entryKey
      )
      if (existing) {
        const identityMatches =
          existing.editorMode === editorMode && existing.workbenchPhase === workbenchPhase
        if (!identityMatches) throw new Error('entryKey is already bound to another phase session')
        const restored = await readStoredSession(getSessionFile(workspaceRoot, editorMode, existing.id))
        return { session: normalizeStoredSessionPage(restored.session), created: false, history: restored.history }
      }
    }
    const sequence = stage
      ? nextStageSessionSequence(existingSessions, workflowId, stage)
      : undefined
    const now = Date.now()
    const session = normalizeSession({
      ...inputValue,
      id: crypto.randomUUID(),
      workflowId,
      workbenchPhase,
      editorMode,
      ...(stage ? { stage, sequence, entryKey } : {}),
      threadId: crypto.randomUUID(),
      workspaceRoot,
      messages: [],
      createdAt: now,
      updatedAt: now
    })
    await ensureSessionsDir(workspaceRoot, editorMode)
    const file = getSessionFile(workspaceRoot, editorMode, session.id)
    await mutateSession(file, () => saveStoredSession(file, session))
    return { session, created: true }
  })
}

async function listSessionWorkspaces(): Promise<SessionWorkspaceSummary[]> {
  const sessionsRoot = getSessionStorageRoot()
  let entries
  try {
    entries = await fs.readdir(sessionsRoot, { withFileTypes: true })
  } catch {
    return []
  }

  const workspaces: SessionWorkspaceSummary[] = []
  for (const entry of entries) {
    if (!entry.isDirectory()) continue

    const workspaceSessionRoot = path.join(sessionsRoot, entry.name)
    let workspaceRoot: string
    try {
      const rawWorkspace = await fs.readFile(
        path.join(workspaceSessionRoot, 'workspace.json'),
        'utf8'
      )
      const workspaceRecord = JSON.parse(rawWorkspace || '{}')
      workspaceRoot = resolveWorkspaceRoot(workspaceRecord.workspaceRoot)
    } catch {
      continue
    }

    const frontendSessions = await readSessionSummariesFromDir(
      path.join(workspaceSessionRoot, 'frontend'),
      'frontend'
    )
    const backendSessions = await readSessionSummariesFromDir(
      path.join(workspaceSessionRoot, 'backend'),
      'backend'
    )
    const allSessions = [...frontendSessions, ...backendSessions].sort(
      (a, b) => b.updatedAt - a.updatedAt
    )
    if (allSessions.length === 0) continue

    const latestSession = allSessions[0]
    workspaces.push({
      workspaceRoot,
      name: path.basename(workspaceRoot) || workspaceRoot,
      sessionCount: allSessions.length,
      frontendCount: frontendSessions.length,
      backendCount: backendSessions.length,
      latestUpdatedAt: latestSession.updatedAt,
      latestTitle: latestSession.title
    })
  }

  return workspaces.sort((a, b) => b.latestUpdatedAt - a.latestUpdatedAt)
}

/** 注册工作区读取、选择和项目创建相关 IPC。 */
function setupWorkspaceIpc(): void {
  ipcMain.handle('workspace:inspect-planning-artifacts', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    return inspectWorkspacePlanningArtifacts(workspaceRoot)
  })

  // 直接读取工作区 specs/ui-designs.json，供前端轮询后台生成池进度。
  // 绕过 Graph run（同 thread 不能并发），避免 no-op resume 被 checkpoint 约束吞掉。
  //
  // 顺带回填每页的 `code`：正式 manifest 刻意只存 `code_path` 不存源码（运行时数据），
  // 但确认界面要靠它渲染预览、「查看设计稿」按钮也按它判可用性。不回填的话，重新打开
  // 工作区后每一页都点不开 —— 本轮新生成的和从上一轮继承来的一视同仁。
  ipcMain.handle('workspace:read-ui-designs', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    const uiDesignsPath = path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME, 'specs', 'ui-designs.json')
    try {
      const content = await fs.readFile(uiDesignsPath, 'utf8')
      const parsed = JSON.parse(content)
      return { uiDesigns: await attachUiDesignPageCode(workspaceRoot, parsed) }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return { uiDesigns: null }
      throw new Error('UI 设计稿清单无法读取，请检查文件后重新读取。')
    }
  })

  ipcMain.handle('workspace:read-application', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    const applicationConfig = await readManagedWorkspaceApplication(workspaceRoot)
    return { application: applicationConfig }
  })

  ipcMain.handle('workspace:write-application', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    if (
      !payload.application ||
      typeof payload.application !== 'object' ||
      Array.isArray(payload.application)
    ) {
      throw new Error('application must be an object')
    }
    const currentApplication = await readManagedWorkspaceApplication(workspaceRoot)
    // 设置页只负责数据源，其余字段在 IPC 写入边界重新取最新磁盘事实。
    const nextApplication: Record<string, unknown> = payload.settingsOnly === true
      ? { ...currentApplication, datasource: (payload.application as Record<string, unknown>).datasource }
      : { ...(payload.application as Record<string, unknown>) }
    const generatedState = path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME, 'template-state.json')
    if (await fs.stat(generatedState).then(() => true, () => false)) {
      const current = currentApplication as Record<string, unknown>
      const currentTheme = current.theme as Record<string, unknown> | undefined
      const nextTheme = nextApplication.theme as Record<string, unknown> | undefined
      const currentAuth = current.auth as Record<string, unknown> | undefined
      const nextAuth = nextApplication.auth as Record<string, unknown> | undefined
      const currentAuthorization = current.authorization as Record<string, unknown> | undefined
      const nextAuthorization = nextApplication.authorization as Record<string, unknown> | undefined
      const managedChanged = current.appName !== nextApplication.appName ||
        current.appIcon !== nextApplication.appIcon ||
        currentTheme?.primaryColor !== nextTheme?.primaryColor ||
        currentAuth?.enable !== nextAuth?.enable ||
        JSON.stringify(currentAuth?.yht) !== JSON.stringify(nextAuth?.yht) ||
        currentAuthorization?.enabled !== nextAuthorization?.enabled ||
        JSON.stringify(currentAuthorization?.initialAdministratorSubjects) !== JSON.stringify(nextAuthorization?.initialAdministratorSubjects) ||
        JSON.stringify(current.engineering) !== JSON.stringify(nextApplication.engineering) ||
        JSON.stringify(current.runiu) !== JSON.stringify(nextApplication.runiu)
      if (managedChanged) {
        throw new Error('已生成应用的配置字段必须通过后端统一配置操作提交。')
      }
    }
    // 只有实际业务配置变化才递增版本，避免打开、刷新或修复分支元数据时制造过期规划产物。
    if (payload.preserveConfigRevision === true) {
      nextApplication.configRevision = currentApplication.configRevision
    } else if (JSON.stringify(currentApplication) !== JSON.stringify(nextApplication)) {
      nextApplication.configRevision = Number(currentApplication.configRevision) + 1
    }
    if (JSON.stringify(currentApplication) === JSON.stringify(nextApplication)) return { application: currentApplication }
    assertCurrentApplicationSchema(nextApplication)
    const applicationFile = getWorkspaceApplicationFile(workspaceRoot)
    await fs.writeFile(applicationFile, `${JSON.stringify(nextApplication, null, 2)}\n`, 'utf8')
    return { application: await readManagedWorkspaceApplication(workspaceRoot) }
  })

  ipcMain.handle('workspace:select-directory', async (_event, options = {}) => {
    const result = await dialog.showOpenDialog(mainWindow!, {
      title: typeof options.title === 'string' ? options.title : '选择工作目录',
      properties: ['openDirectory', 'createDirectory']
    })

    return {
      canceled: result.canceled,
      path: result.filePaths[0]
    }
  })


}

function setupSessionStorageIpc(): void {
  ipcMain.handle('sessions:list-workspaces', async () => ({
    workspaces: await listSessionWorkspaces()
  }))

  ipcMain.handle('sessions:list', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    const editorMode = assertEditorMode(payload.editorMode)
    const sessionsDir = await ensureSessionsDir(workspaceRoot, editorMode)

    const entries = await fs.readdir(sessionsDir, { withFileTypes: true })
    const sessions: ChatSessionSummary[] = []
    for (const entry of entries) {
      if (!entry.isFile() || !entry.name.endsWith('.json')) continue
      try {
        sessions.push(await readValidatedSessionSummary(path.join(sessionsDir, entry.name)))
      } catch {
        // Ignore malformed session files so one bad record does not hide the full history.
      }
    }

    sessions.sort((a, b) => b.updatedAt - a.updatedAt)
    return { sessions }
  })

  ipcMain.handle('sessions:read', async (_event, payload = {}) => {
    const sessionFile = getSessionFile(payload.workspaceRoot, payload.editorMode, payload.sessionId)
    if (payload.before !== undefined && (!Number.isSafeInteger(payload.before) || payload.before < 0)) {
      throw new Error('invalid history cursor')
    }
    const result = await readStoredSession(sessionFile, payload.before, payload.limit)
    return { ...result, session: normalizeStoredSessionPage(result.session) }
  })

  // 工作区和线程只用于定位清理文件，不创建聊天会话，也不改变任务计划的归属。
  ipcMain.handle('sessions:track-development-thread', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    const threadId = assertSessionId(payload.threadId)
    const id = 'thread-' + threadId
    await trackDevelopmentThread(getSessionFile(workspaceRoot, payload.editorMode, id), { workspaceRoot, id, threadId })
  })

  ipcMain.handle('sessions:create', async (_event, payload = {}) => {
    const result = await createChatSession(payload.workspaceRoot, payload.session)
    return { ok: true, ...result }
  })

  ipcMain.handle('sessions:save', async (_event, payload = {}) => {
    const workspaceRoot = resolveWorkspaceRoot(payload.workspaceRoot)
    const session = normalizeSession({
      ...payload.session,
      workspaceRoot,
      messages: []
    })
    // 这里只校验消息对象边界，深层规范化由 Worker 执行，避免大快照阻塞主进程。
    session.messages = Array.isArray(payload.session?.messages)
      ? payload.session.messages.filter(isJsonRecord) : []
    const sessionFile = getSessionFile(workspaceRoot, session.editorMode, session.id)
    return mutateSession(sessionFile, async () => {
      const existing = await readValidatedSessionSummary(sessionFile)
      const immutableIdentityChanged =
        existing.workflowId !== session.workflowId ||
        existing.workbenchPhase !== session.workbenchPhase ||
        existing.stage !== session.stage ||
        existing.sequence !== session.sequence ||
        existing.entryKey !== session.entryKey ||
        existing.threadId !== session.threadId ||
        !sameDevelopmentTarget(existing.developmentTarget, session.developmentTarget)
      if (immutableIdentityChanged) {
        throw new Error('session phase identity is immutable')
      }
      const loaded = payload.loadedMessageIds
      if (loaded !== undefined && (!Array.isArray(loaded) || loaded.some((id) => !Number.isSafeInteger(id)))) {
        throw new Error('invalid loaded message identities')
      }
      const summary = await saveStoredSession(sessionFile, session, loaded)
      return { ok: true, session: summary }
    })
  })

  ipcMain.handle('sessions:delete', async (_event, payload = {}) => {
    const sessionFile = getSessionFile(payload.workspaceRoot, payload.editorMode, payload.sessionId)
    await mutateSession(sessionFile, async () => {
      await fs.rm(sessionFile, { force: true })
      await fs.rm(`${sessionFile}.index`, { force: true })
    })
    return { ok: true }
  })

  // 发起新迭代时清空当前工作区的全部会话历史，避免上一版本的对话卡片串入新迭代。
  ipcMain.handle('sessions:clear-workspace', async (_event, payload = {}) => {
    const workspaceSessionRoot = getWorkspaceSessionRoot(payload.workspaceRoot)
    await fs.rm(workspaceSessionRoot, { recursive: true, force: true })
    return { ok: true }
  })
}

/** 注册登录、内存 token 读取和重新认证所需的 Electron IPC。 */
function setupAuthIpc(): void {
  ipcMain.handle('auth:status', async () => ({
    authenticated: hasValidAuthToken()
  }))

  ipcMain.handle('auth:get-access-token', async () => ({
    accessToken: getAccessToken()
  }))

  ipcMain.handle('auth:login', async () => {
    await loginWithCmbDeviceFlow()
    if (loginWindow && !loginWindow.isDestroyed()) {
      loginWindow.destroy()
    }
    loginWindow = null
    createMainWindow()
    return { ok: true }
  })

  ipcMain.handle('auth:reauthenticate', async () => {
    await clearAuthState()
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.hide()
    }
    createLoginWindow()
    return { ok: true }
  })
}

type RendererPage = 'index' | 'login'

function loadRendererPage(targetWindow: BrowserWindow, pageName: RendererPage): void {
  const rendererUrl = process.env['ELECTRON_RENDERER_URL']
  if (rendererUrl) {
    const pageUrl =
      pageName === 'index' ? rendererUrl : `${rendererUrl.replace(/\/$/, '')}/${pageName}.html`
    void targetWindow.loadURL(pageUrl)
    return
  }

  void targetWindow.loadFile(join(__dirname, `../renderer/${pageName}.html`))
}

/** 创建或聚焦主窗口，Windows 和 macOS 共用自绘标题栏。 */
function createMainWindow(): void {
  if (mainWindow && !mainWindow.isDestroyed()) {
    if (mainWindow.isMinimized()) mainWindow.restore()
    mainWindow.show()
    mainWindow.focus()
    return
  }

  mainWindow = new BrowserWindow({
    width: 1440,
    height: 920,
    minWidth: 720,
    minHeight: 600,
    title: PRODUCT_DISPLAY_NAME,
    backgroundColor: '#f5f7fb',
    frame: !useCustomTitleBar,
    show: false,
    autoHideMenuBar: true,
    ...(process.platform !== 'darwin' ? { icon } : {}),
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      sandbox: false,
      contextIsolation: true,
      nodeIntegration: false,
      additionalArguments: [
        `--devagentstudio-base-url=${getBackendBaseUrl()}`,
        ...(useCustomTitleBar ? [WINDOW_CONTROLS_ARGUMENT] : []),
        ...(isBackendTelemetryEnabled() ? ['--devagentstudio-telemetry-enabled'] : [])
      ]
    }
  })

  mainWindow.setMenuBarVisibility(false)
  if (useCustomTitleBar) attachWindowControls(mainWindow)
  mainWindow.on('close', (event) => {
    if (isQuitting) return
    event.preventDefault()
    mainWindow?.hide()
  })
  mainWindow.on('closed', () => {
    mainWindow = null
  })
  mainWindow.on('ready-to-show', () => {
    mainWindow?.show()
  })

  mainWindow.webContents.setWindowOpenHandler((details) => {
    shell.openExternal(details.url)
    return { action: 'deny' }
  })

  loadRendererPage(mainWindow, 'index')
}

/** 创建或聚焦带有自定义关闭控件的无边框登录窗口。 */
function createLoginWindow(): void {
  if (loginWindow && !loginWindow.isDestroyed()) {
    loginWindow.show()
    loginWindow.focus()
    return
  }

  loginWindow = new BrowserWindow({
    width: 880,
    height: 620,
    minWidth: 840,
    minHeight: 580,
    title: `${PRODUCT_DISPLAY_NAME} 登录`,
    backgroundColor: '#2f1d49',
    frame: false,
    hasShadow: false,
    show: false,
    autoHideMenuBar: true,
    minimizable: false,
    maximizable: false,
    resizable: false,
    ...(process.platform !== 'darwin' ? { icon } : {}),
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      sandbox: false,
      contextIsolation: true,
      nodeIntegration: false,
      additionalArguments: [
        `--devagentstudio-base-url=${getBackendBaseUrl()}`,
        ...(isBackendTelemetryEnabled() ? ['--devagentstudio-telemetry-enabled'] : [])
      ]
    }
  })

  loginWindow.setMenuBarVisibility(false)
  loginWindow.on('close', (event) => {
    if (isQuitting) return
    event.preventDefault()
    loginWindow?.hide()
  })
  loginWindow.on('closed', () => {
    loginWindow = null
  })
  loginWindow.on('ready-to-show', () => {
    loginWindow?.show()
  })

  loadRendererPage(loginWindow, 'login')
}

/** 根据主进程内存中的登录态打开主窗口或登录窗口。 */
async function openAuthenticatedWindow(): Promise<void> {
  if (hasValidAuthToken()) {
    if (loginWindow && !loginWindow.isDestroyed()) {
      loginWindow.hide()
    }
    createMainWindow()
    return
  }

  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.hide()
  }
  createLoginWindow()
}

/** 从托盘发起统一的应用退出流程。 */
function quitFromTray(): void {
  isQuitting = true
  app.quit()
}

function setupTray(): void {
  if (tray) return

  const trayIcon =
    process.platform === 'darwin'
      ? nativeImage.createFromPath(icon).resize({ width: 16, height: 16 })
      : nativeImage.createFromPath(icon)
  if (process.platform === 'darwin') {
    trayIcon.setTemplateImage(true)
  }
  tray = new Tray(trayIcon)
  tray.setToolTip(PRODUCT_DISPLAY_NAME)
  tray.setContextMenu(
    Menu.buildFromTemplate([
      {
        label: '打开主窗口',
        click: () => {
          void openAuthenticatedWindow()
        }
      },
      { type: 'separator' },
      {
        label: '退出',
        click: () => {
          quitFromTray()
        }
      }
    ])
  )
  tray.on('click', () => {
    void openAuthenticatedWindow()
  })
}

/** 在冷启动阶段清除残留认证；失败时提示用户并阻止应用继续初始化。 */
async function clearAuthStateBeforeStartup(): Promise<boolean> {
  try {
    await ensureDevAgentStudioDataDir()
    await clearAuthState()
    return true
  } catch (error) {
    const authFile = path.join(getDevAgentStudioDataDir(), 'auth.json')
    recordDiagnosticError('startup_auth_cleanup_failed', error)
    setDiagnosticExitStatus('startup_failed')
    console.error('Failed to clear auth token during startup', error)
    dialog.showErrorBox(
      '认证状态清理失败',
      `无法清理本地登录凭证，应用将退出。\n请检查文件权限后重试：\n${authFile}`
    )
    app.quit()
    return false
  }
}

/** 初始化获得单实例锁的主进程，成功后才允许窗口恢复。 */
async function initializePrimaryApplication(): Promise<boolean> {
  setDiagnosticStage('initialize_primary')
  installDesignRuntimeProtocol()

  // macOS dev 模式下 dock 图标默认是 Electron 启动器自带图标（看起来像 React logo），
  // 不是应用自己的。在 `app.whenReady()` 后立即用 app.dock.setIcon 强制换成
  // resources/icon.png —— 必须在 runStartupUpdate（更新检测界面）**之前**调用，
  // 否则用户看到检测界面时 dock 还是默认图标。打包后的 mac 应用走 build/icon.icns，
  // 这里的 setIcon 会被.icns 覆盖，不影响；Windows/Linux 没有 dock 概念，跳过。
  if (process.platform === 'darwin') {
    app.dock?.setIcon(nativeImage.createFromPath(icon))
  }

  // Set app user model id for windows
  if (process.platform === 'win32') {
    // 安装包需与 NSIS 开始菜单快捷方式的 appId 一致，开发模式沿用 Electron 路径。
    app.setAppUserModelId(app.isPackaged ? 'com.devagentstudio.app' : process.execPath)
  }

  if (!(await clearAuthStateBeforeStartup())) return false

  setupApplicationSettingsIpc()
  let backendStartupPromise: Promise<string> | undefined
  /** 复用同一个 Python 就绪请求，更新页异常也不能重复启动后端或跳过健康等待。 */
  const ensureBackendReady = (): Promise<string> => {
    backendStartupPromise ??= startBackendService()
    return backendStartupPromise
  }
  setDiagnosticStage('startup_update')
  const continueStartup = await runStartupUpdate(
    ensureBackendReady,
    async () => {
      isQuitting = true
      await cleanupBeforeQuit()
      // 安装器接管前若失败，必须重新启动已被清理的 Python 后端。
      backendStartupPromise = undefined
      quitCleanupCompleted = true
    }
  )
  if (!continueStartup) {
    app.quit()
    return false
  }
  // 安装器接管前失败时允许正常启动，后续退出仍执行原有清理。
  isQuitting = false
  quitCleanupCompleted = false
  reopenSessionStorage()

  // 仅非生产环境开放跨平台开发者工具快捷键。
  if (DEVAGENTSTUDIO_ENV.WORKING_DIR !== WORKSPACE_ARTIFACT_DIR_NAME) {
    app.on('browser-window-created', (_, window) => {
      window.webContents.on('before-input-event', (_event, input) => {
        const isDevToolsShortcut =
          input.key === 'F12' ||
          ((input.control || input.meta) && input.alt && input.key.toLowerCase() === 'i')
        if (isDevToolsShortcut) {
          window.webContents.toggleDevTools()
        }
      })
    })
  }

  // IPC test
  ipcMain.on('ping', () => console.log('pong'))
  const backendBaseUrl = await ensureBackendReady()
  // 真正启动时先清理上次异常退出的开发现场，再开放会话读取。
  await clearDevelopmentSessions()
  console.log(`DevAgent Studio backend URL: ${backendBaseUrl}`)
  setupApplicationStorageIpc()
  setupDesktopNotificationIpc(ipcMain, Notification, () => mainWindow, openAuthenticatedWindow, {
    platform: process.platform,
    app,
    icon
  })
  setupAuthIpc()
  setupBrowserIpc()
  setupClipboardIpc()
  setupAppVersionIpc()
  if (useCustomTitleBar) setupWindowControlsIpc(() => mainWindow)
  setupProjectPreviewIpc()
  setupWorkspaceIpc()
  setupSessionStorageIpc()
  setupTray()

  setDiagnosticStage('opening_application_window')
  await openAuthenticatedWindow()
  setDiagnosticStage('running')

  app.on('activate', function () {
    // On macOS it's common to re-create a window in the app when the
    // dock icon is clicked and there are no other windows open.
    void openAuthenticatedWindow()
  })

  return true
}

/** 处理主实例初始化中的非认证清理异常。 */
function handlePrimaryStartupFailure(error: unknown): boolean {
  recordDiagnosticError('primary_startup_failed', error)
  setDiagnosticExitStatus('startup_failed')
  console.error('Failed to start DevAgent Studio', error)
  app.quit()
  return false
}

/** 第二实例启动时等待主实例完成初始化，然后聚焦当前登录窗口或主窗口。 */
async function focusPrimaryWindowAfterStartup(): Promise<void> {
  if (focusStartupUpdate()) return
  const startupPromise = primaryStartupPromise
  if (!startupPromise || !(await startupPromise)) return
  await openAuthenticatedWindow()
}

/** 接收第二实例通知，避免第二进程触碰当前实例的认证文件。 */
function handleSecondInstance(): void {
  void focusPrimaryWindowAfterStartup().catch((error) => {
    console.error('Failed to focus the primary DevAgent Studio window', error)
  })
}

if (!hasSingleInstanceLock) {
  setDiagnosticExitStatus('second_instance')
  app.quit()
} else {
  maintainDiagnostics()
  app.on('second-instance', handleSecondInstance)
  app.on('activate', () => {
    focusStartupUpdate()
  })
  primaryStartupPromise = app
    .whenReady()
    .then(initializePrimaryApplication)
    .catch(handlePrimaryStartupFailure)
}

let quitCleanupCompleted = false
let quitCleanupStarted = false

/** 只允许当前环境、工作区和会话文件一致的开发记录触发后端清理。 */
async function clearDevelopmentSessions(): Promise<void> {
  try {
    await clearApplicationSessions(getSessionStorageRoot(), readStoredSessionSummary, async (session, file) => {
      const mode = path.basename(path.dirname(file))
      const expected = getSessionFile(session.workspaceRoot, mode, session.id)
      if (sessionMutationKey(expected) !== sessionMutationKey(file)) {
        throw new Error('开发会话与工作区目录不匹配。')
      }
      await clearDevelopmentExecution(getBackendBaseUrl(), session)
    })
  } catch (error) {
    recordDiagnosticError('development_session_cleanup_failed', error)
    console.error('开发会话清理未完成', error)
  }
}

/** 在应用退出前清除认证状态并停止本地后端服务。 */
async function cleanupBeforeQuit(): Promise<void> {
  await closeSessionStorage()
  try {
    await clearAuthState()
  } catch (error) {
    console.error('Failed to clear auth token', error)
  }

  try {
    await stopGeneratedProjectPreviewsBeforeQuit()
  } catch (error) {
    console.error('Failed to stop generated project previews', error)
  }

  await clearDevelopmentSessions()
  try {
    await stopBackendService()
  } catch (error) {
    console.error('Failed to stop backend service', error)
  }
}

if (hasSingleInstanceLock) {
  app.on('before-quit', (event) => {
    isQuitting = true
    cancelStartupUpdate()
    if (quitCleanupCompleted) return

    event.preventDefault()
    if (quitCleanupStarted) return
    quitCleanupStarted = true
    setDiagnosticStage('quit_cleanup')

    void cleanupBeforeQuit().finally(() => {
      quitCleanupCompleted = true
      app.quit()
    })
  })

  // 普通关闭窗口时保持托盘运行，显式退出由 before-quit 统一清理。
  app.on('window-all-closed', () => {
    // 不在此处退出应用。
  })
}

// In this file you can include the rest of your app's specific main process
// code. You can also put them in separate files and require them here.
