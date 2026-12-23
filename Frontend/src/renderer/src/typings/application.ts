import type { ReactNode } from 'react'
import type { DevelopmentContract } from './developmentContract'
import type { ApplicationLifecycle } from './workflow'

export type ApplicationTerminal = 'PC' | 'Mobile'
export type ApplicationLayoutType = '' | 'side' | 'top' | 'mix'

/** 标识应用支持的数据源大类。 */
export enum DatasourceEnum {
  DB = 'database',
  API = 'external_api',
  STATIC = 'static'
}

/** 描述数据库数据源持久化所需的连接信息。 */
export interface DatabaseDatasourceDetails {
  useBuiltin: boolean
  plantMode?: {
    domain: string
    port: number
    userName: string
    pwd: string
    schema: string
  }
  dbidMode?: {
    dbid: string
    userName: string
    domain: string
    port: number
    schema: string
  }
}

/** 描述最终写入 application.json 的数据库数据源配置。 */
export interface DatabaseDatasourceConfig {
  type: DatasourceEnum.DB
  /** 创建应用时数据库连接配置非必填；实体数据源在项目计划阶段再确认。 */
  db?: DatabaseDatasourceDetails
}

/** 描述最终写入 application.json 的静态数据源配置，不能包含数据库字段。 */
export interface StaticDatasourceConfig {
  type: DatasourceEnum.STATIC
}

/** 描述暂未启用的外部 API 数据源配置。 */
export interface ExternalApiDatasourceConfig {
  type: DatasourceEnum.API
}

/** 描述正式应用配置中的判别联合数据源。 */
export type ApplicationDatasourceConfig =
  | DatabaseDatasourceConfig
  | StaticDatasourceConfig
  | ExternalApiDatasourceConfig

/** 描述新建应用表单中的模拟数据库选项。 */
export interface DatabaseDatasourceDraft {
  type: DatasourceEnum.DB
  db: Pick<DatabaseDatasourceDetails, 'useBuiltin'>
}

/** 描述静态数据源在新建表单中的配置。 */
export interface StaticDatasourceDraft {
  type: DatasourceEnum.STATIC
  db?: never
}

/** 描述外部 API 数据源在新建表单中的配置。 */
export interface ExternalApiDatasourceDraft {
  type: DatasourceEnum.API
  db?: never
}

/** 描述新建应用表单中的判别联合数据源草稿。 */
export type ApplicationDatasourceDraft =
  | DatabaseDatasourceDraft
  | StaticDatasourceDraft
  | ExternalApiDatasourceDraft

export type ApplicationTrackMethod = string
export type DatabaseConnectionMode = 'dbid' | 'connectionString'

export interface EnvironmentVariable {
  key: string
  value: string
  encrypted: boolean
}

export type ApplicationAudience = 'operator' | 'admin' | 'user' | 'customer' | 'developer' | 'other'

export type ApplicationTheme = 'light' | 'dark' | 'enterprise-blue' | 'custom'
export type ApplicationLayout =
  | 'top-nav'
  | 'side-nav'
  | 'top-side-nav'
  | 'immersive'
  | 'login-admin'

/** 描述新建应用阶段声明的内置 RBAC 开关和首次管理员种子。 */
export interface ApplicationAuthorizationSeed {
  enabled: boolean
  /** 新增项为八位员工号/姓名；已保存旧值仅可原样保留和读取。 */
  initialAdministratorSubjects: string[]
  /** 权限服务仅在启用权限能力时参与工程投影。 */
  api?: {
    baseUrl: string
    viewId: string
  }
}

/** 保存 SaaS 返回的应用身份，未知或在途状态禁止再次创建。 */
export type ManagedDatabaseRegistration =
  | { status: 'REGISTERED'; datasourceKey: string; datasourceId: number }
  | { status: 'REGISTERING' | 'FAILED' | 'UNKNOWN' }

export interface ApplicationSchemaConfig {
  schemaVersion: 6
  /** 标识 application.json 的当前配置事实版本，供规划和模板链路检测过期产物。 */
  configRevision: number
  /** 仅纯前端工程持久化此字段；未设置时即默认前后端工程。 */
  engineering?: { type: 'frontend'; backendSourceId: string; backendUrl: string }
  /** 只保存注册状态与固定绑定，不包含服务密钥和数据库凭据。 */
  managedDatabase?: ManagedDatabaseRegistration
  appName: string
  appIcon: string
  senario: string
  /**
   * 应用的所有分支，按创建时间正序。当前分支可编辑，其余分支只读回看。
   *
   * application.json 确实持久化这份分支表（`applicationSchemaOf` 不剥离它，
   * 前端提交/迭代后经 `saveWorkspaceApplicationConfig` 写回）。它同时是「哪些分支
   * 属于本应用」的登记表 —— 同一个远端仓库里可能有多个应用的分支，不能只按远端
   * 分支列表推断。
   */
  branches?: ApplicationBranch[]
  /** 应用代码提交目标仓库地址（码云/GitHub）。新建应用时默认填平台仓库，用户可改成自己的仓库。 */
  repoUrl: string
  /**
   * 当前正在开发的分支名；指向 branches 中正在编辑的那条。
   *
   * 它同时是工作区仓库实际 checkout 的分支名，也是提交推送的目标分支。
   * 为空表示该应用未配置分支（如「添加本地文件夹」接入的工作区），跳过远端分支动作。
   */
  branchName?: string
  /**
   * 最近一次模板基线的**远端推送**结果。
   *
   * 必须持久化：工作台的「应用模板已就绪」卡要如实说明代码有没有真的到远端。
   * 早先卡片只读本地 git 事实（headMessage/head），推送失败时仍显示"已自动提交到版本 X，
   * 无需手动操作"，用户会以为远端已经有了。
   */
  repositoryBranch?: {
    branchName: string
    status: 'pushed' | 'skipped' | 'failed'
    commitSha: string
    message: string
    updatedAt: number
  }
  terminal: ApplicationTerminal
  layout: {
    type: ApplicationLayoutType
    useHeader: boolean
    useFooter: boolean
  }
  theme: {
    primaryColor: string
  }
  datasource: ApplicationDatasourceConfig
  /** 新建项目时是否启用孺牛模板能力。 */
  runiu?: {
    enabled: boolean
  }
  env: string[]
  menus: {
    enable: boolean
    rootPath: string
    homeMenuKey: string
    items: ApplicationMenuItem[]
    sharedModules?: ApplicationSharedModule[]
    developmentPlan?: {
      schemaVersion: 1
      summary: string
      executionOrder: string[]
    }
  }
  productDefinition?: ProductDefinition
  apis: ApplicationApiDefinition[]
  schemas?: Record<string, Record<string, unknown>>
  dataSources?: ApplicationDataSourceDefinition[]
  auth: {
    enable: boolean
    yht: {
      clientId: string
      privateKey: string
      publicKey: string
      centerPublicKey: string
      centerUri: string
      authorizeUri: string
      redirectUri: string
      endUrl: string
      logoutShareJs: string
    }
  }
  authorization: ApplicationAuthorizationSeed
  track: {
    enable: boolean
    uploadId: string
    apiHost: string
    method: ApplicationTrackMethod
  }
  apiTrack: {
    enable: boolean
    businessId: string
    traceBaggage: string
    apiTrackHost: string
  }
  environment: {
    dev: EnvironmentVariable[]
    prod: EnvironmentVariable[]
  }
  database: {
    connectionMode: DatabaseConnectionMode
    /** DBID 密码服务 — 数据库名称（Schema 名） */
    schema: string
    /** DBID 密码服务 — 开发环境 DBID */
    devDbid: string
    /** DBID 密码服务 — 生产环境 DBID */
    prodDbid: string
    /** 连接字符串方式 — 数据库地址 */
    host: string
    /** 连接字符串方式 — 端口号 */
    port: string
    /** 连接字符串方式 — 用户名 */
    username: string
    /** 连接字符串方式 — 密码（仅限密文类型） */
    password: string
  }
}

export type MenuDataItem = {
  /** @name 子菜单 */
  children?: MenuDataItem[]
  routes?: undefined
  /** @name 在菜单中隐藏子节点 */
  hideChildrenInMenu?: boolean
  /** @name 在菜单中隐藏自己和子节点 */
  hideInMenu?: boolean
  /** @name 菜单的icon */
  icon?: ReactNode
  /** @name 自定义菜单的国际化 key */
  locale?: string | false
  /** @name 菜单的名字 */
  name?: string
  /** @name 用于标定选中的值，默认是 path */
  /** 如果渲染的是特定页面，key必须存在，且与src/page下面的page的引用地址保持一致 */
  key?: string
  /** @name disable 菜单选项 */
  disabled?: boolean
  /** @name disable menu 的 tooltip 菜单选项 */
  disabledTooltip?: boolean
  /** @name 路径,可以设定为网页链接 */
  path?: string
  /**
   * 当此节点被选中的时候也会选中 parentKeys 的节点
   *
   * @name 自定义父节点
   */
  parentKeys?: string[]
  /** @name 隐藏自己，并且将子节点提升到与自己平级 */
  flatMenu?: boolean
  /** @name 指定外链打开形式，同a标签 */
  target?: string
  /**
   * menuItem 的 tooltip 显示的路径
   */
  tooltip?: string
  [key: string]: any
}

export type ApplicationMenuItem = Omit<MenuDataItem, 'routes'> & {
  /** 本轮相对基线的变更类型：新增/修改/继承/删除。deleted 时禁止点选进入开发流程。 */
  changeStatus?: 'added' | 'modified' | 'unchanged' | 'deleted'
  children?: ApplicationMenuItem[]
}

export interface ApplicationDevelopmentTask {
  id: string
  title: string
  description: string
  kind: 'feature' | 'integration' | 'shared'
  status: 'todo' | 'in_progress' | 'completed'
  dependsOn: string[]
  blocks: string[]
  coversFeatures: string[]
  acceptanceCriteria: string[]
}

export interface ApplicationSharedModule {
  id: string
  name: string
  responsibility: string
  usedByMenuKeys: string[]
  tasks: ApplicationDevelopmentTask[]
}

export interface ApplicationPageInteraction {
  id: string
  name: string
  trigger: string
  userAction: string
  systemResponse: string
  bindingType?: 'endpoint' | 'navigation' | 'local' | 'sequence' | 'external'
  endpointId?: string
  targetMenuKey?: string
  localEffect?: string
  externalTarget?: string
  steps?: Array<{
    type: 'endpoint' | 'navigation' | 'local' | 'external'
    endpointId?: string
    targetPageId?: string
    localEffect?: string
    externalTarget?: string
  }>
}

export interface ApplicationApiDefinition {
  id: string
  name: string
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  path: string
  purpose: string
  parameters: ApplicationApiParameter[]
  requestSchemaRef?: string
  responseSchemaRef?: string
  errors: ApplicationApiError[]
  access: ApplicationApiAccess
}

export interface ProductDefinition {
  schemaVersion: 1
  status: 'draft' | 'confirmed'
  revision: number
  generatedAt: string
  confirmedAt?: string
  clarifications: Array<{ questionId: string; question: string; answer: string }>
  requirements: {
    goal: string
    summary: string
    acceptanceCriteria: string[]
  }
  architecture: {
    frontend: string
    backend: string
    data: string
    testing: string
  }
  roles: Array<{ id: string; name: string; responsibilities: string[] }>
  businessFlows: Array<{
    id: string
    name: string
    actorRoleIds: string[]
    steps: Array<{ order: number; menuKey: string; interactionId: string }>
  }>
}

export interface ApplicationPageDesign {
  pageGoal: string
  layout: {
    overall: string
    regions: Array<{
      id: string
      name: string
      responsibility: string
      presentation: string
      actions: string[]
    }>
    responsiveStrategy: string
    density: 'compact' | 'medium' | 'comfortable'
  }
  states: Array<{ state: string; behavior: string; feedbackComponent: string }>
  interactions: ApplicationPageInteraction[]
  responseBindings: Array<{ endpointId: string; sourcePath: string; target: string }>
  access: {
    roleIds: string[]
    operationRoles: Record<string, string[]>
    unauthorizedBehavior: string
  }
  acceptanceCriteria: string[]
}

export interface ApplicationApiParameter {
  name: string
  in: 'path' | 'query' | 'header' | 'cookie'
  required: boolean
  schema: Record<string, unknown>
}

export interface ApplicationApiError {
  code: string
  httpStatus: number
  description: string
}

export interface ApplicationApiAccess {
  authenticationRequired: boolean
  roleIds: string[]
}

export interface ApplicationEntityFieldDefinition {
  name: string
  label: string
  type: 'text' | 'long_text' | 'number' | 'decimal' | 'date' | 'datetime' | 'enum' | 'boolean'
  required: boolean
  description: string
}

export interface ApplicationDataSourceDefinition {
  id: string
  name: string
  type: DatasourceEnum
  entities: Array<{
    name: string
    schemaRef: string
    description?: string
    fields?: ApplicationEntityFieldDefinition[]
  }>
  relations: Array<{
    from: string
    to: string
    type: 'one-to-one' | 'one-to-many' | 'many-to-one' | 'many-to-many'
  }>
  seedStrategy: string
}

/** 描述 Electron applications.json 中仅用于定位工作区的应用索引。 */
export interface ApplicationIndex {
  id: string
  name: string
  workspaceRoot: string
  lastOpenedAt: number
}

/** 描述由工作区 application.json 与应用索引实时组装的应用视图。 */
export interface ApplicationConfig extends ApplicationSchemaConfig, ApplicationIndex {
  projectParentPath?: string
  projectDirectoryName?: string
  source?: 'new' | 'existing-workspace'
  audience?: ApplicationAudience
  legacyTheme?: ApplicationTheme
  legacyLayout?: ApplicationLayout
  enableTabs?: boolean
  pages: string[]
  defaultPage: string
  hasDynamicRoutes?: boolean
  dynamicRouteDescription?: string
  requirementPlan?: RequirementDevelopmentPlan
  /** 应用规划线程 id，模板生成时持久化，供从历史恢复设计阶段历史卡片使用
   *  （后端在 lifecycle=ready_for_workbench 时会清空 threadId，前端需自行保留）。 */
  planningThreadId?: string
}

/**
 * 应用分支。分支是代码的组织单位：一个应用可以有多条分支，当前分支可编辑，
 * 其余分支只读回看。
 *
 * 每条分支自带私有 lifecycle —— 旅程按分支隔离，回看历史分支时阶段条停在
 * 该分支冻结的那一刻。分支名同时是 Git 分支名，也是远端仓库里的分支名。
 */
export interface ApplicationBranch {
  /** 分支名，同时是 Git 分支名（唯一标识）。 */
  name: string
  /** 分支创建时间（发起迭代选择新建分支的时刻，或首个分支的创建时刻）。 */
  createdAt: number
  /**
   * 本分支的基线分支名：从哪一条分支派生出来。
   * - 发起新迭代 → 当前查看的分支名（如 v1_0 → v1_1 时填 v1_0）；
   * - 基于此版本迭代 → 选中的历史分支名（如基于 v1_0 → v1_2 时填 v1_0）；
   * - 第一个分支（首个分支由 createInitialBranch 创建）→ 不存在此字段。
   * 用于在版本切换下拉里给每条分支标注"基线"——用户能直观看到迭代链路。
   */
  baseBranch?: string
  /** 分支开发日志（提交推送时用户输入的变更说明）。 */
  description?: string
  /** 分支私有生命周期。旅程阶段由它推导。 */
  lifecycle: ApplicationLifecycle
  /** 提交推送时冻结的资产快照（历史分支回看用）。 */
  artifactSummary?: {
    pageIds?: string[]
    endpointIds?: string[]
    requirementSummary?: string
    /** 生成的可部署脚本产物标识（本平台仅产出代码与脚本，不提供运行环境）。 */
    deployableScript?: string
  }
  /** 提交推送时冻结的内容快照（历史分支回看用）。 */
  snapshot?: {
    pageIds?: string[]
    endpointIds?: string[]
    requirementSummary?: string
  }
  /** 最近一次成功推送到远端时的提交事实。 */
  gitRef?: {
    commitSha: string
    committedAt: number
  }
}

/** 材料识别返回的需求观察、完整候选与布局笔记，不包含图片字节。 */
export interface RequirementImageEvidence {
  pageName: string
  observations: string
  visualNotes: string
  recognition?: Record<string, unknown>
}

/** 文档或 HTML 项目展开后的单份材料结果，名称保留 ZIP 内虚拟路径。 */
export interface RequirementMaterialEntry {
  materialId: string
  name: string
  kind: 'document' | 'html'
  observations: string
  visualNotes: string
  issues: string[]
  sourceLocations?: Array<Record<string, unknown>>
}

export interface RequirementFileEvidence {
  entries: RequirementMaterialEntry[]
}

/** 创建时携带本地图片及原始文件名，后端据此保存工作区原图副本。 */
export interface RequirementImageUpload extends RequirementImageEvidence {
  name: string
  image: { mediaType: 'image/png' | 'image/jpeg' | 'image/webp'; data: string }
}

/** 创建时携带原文件及已识别结果，后端重新安全解析并逐条核对后落盘。 */
export interface RequirementFileUpload extends RequirementFileEvidence {
  kind: 'document' | 'html'
  name: string
  mediaType: string
  data: string
}

/** 原始文件和识别状态只存在于当前新建表单，不进入应用配置。 */
export interface RequirementImageDraft {
  id: string
  file: File
  status: 'pending' | 'recognizing' | 'recognized' | 'failed'
  evidence?: RequirementImageEvidence
  error?: string
}

/** 文档、HTML 或 ZIP 在新建表单中的临时识别状态。 */
export interface RequirementFileDraft {
  id: string
  file: File
  kind: 'document' | 'html'
  status: 'pending' | 'recognizing' | 'recognized' | 'failed'
  evidence?: RequirementFileEvidence
  error?: string
}

export interface ApplicationDraft {
  /** 仅当 type === 'frontend' 时表示纯前端模式；为空即默认前后端模式。 */
  engineering?: { type?: 'frontend' | ''; backendSourceId?: string; backendUrl?: string }
  appName: string
  appIcon: string
  senario: string
  requirementImages?: RequirementImageDraft[]
  requirementFiles?: RequirementFileDraft[]
  /** 有材料时只有显式执行合并并把识别摘要回填到需求描述后才允许创建。 */
  requirementMaterialsMerged?: boolean
  projectPath: string
  repoUrl: string
  /**
   * 应用代码在远端仓库中的分支名；默认 v1_0（表单标签为「版本号」），用户可改。
   *
   * 默认值用下划线而不是点号：公司内 Gitee 的分支名白名单只允许字母、数字、下划线
   * （服务端错误码 git017），`v1.0` 会在推送时被 pre-receive hook 拒绝。
   */
  branchName: string
  terminal: ApplicationTerminal
  layout: ApplicationSchemaConfig['layout']
  theme: ApplicationSchemaConfig['theme']
  datasource: ApplicationDatasourceDraft
  /** 新建项目时是否启用孺牛模板能力。 */
  runiu?: NonNullable<ApplicationSchemaConfig['runiu']>
  envText: string
  menus: {
    enable: boolean
    rootPath: string
  }
  auth: ApplicationSchemaConfig['auth']
  authorization: ApplicationSchemaConfig['authorization']
  track: ApplicationSchemaConfig['track']
  apiTrack: ApplicationSchemaConfig['apiTrack']
  environment: ApplicationSchemaConfig['environment']
  database: ApplicationSchemaConfig['database']
}

export type RequirementDevelopmentPlan = DevelopmentContract
