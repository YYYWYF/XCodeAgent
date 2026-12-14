import { DatasourceEnum } from '../../typings'
import { validateAdminChange } from '../../utils/initialAdministrators'
import type {
  ApplicationDatasourceConfig,
  ApplicationDraft,
  ApplicationSchemaConfig
} from '../../typings'

/** 生成仅用于本地应用索引的新应用标识。 */
export function createApplicationId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

/** 从跨平台路径中提取最后一级目录名。 */
export function pathBasename(value: string): string {
  const normalizedValue = value.replace(/[\\/]+$/, '')
  return normalizedValue.split(/[\\/]/).pop() || normalizedValue || '未命名项目'
}

/** 从跨平台路径中提取父目录。 */
export function pathDirname(value: string): string {
  const normalizedValue = value.replace(/[\\/]+$/, '')
  const index = Math.max(normalizedValue.lastIndexOf('/'), normalizedValue.lastIndexOf('\\'))
  return index > 0 ? normalizedValue.slice(0, index) : ''
}

/** 把未知异常转换成可展示的错误文案。 */
export function formatError(error: unknown, fallback: string): string {
  const message = error instanceof Error ? error.message : fallback
  // 浏览器原生网络异常转为产品文案，业务错误仍保留原始说明。
  return /^(?:TypeError:\s*)?(?:Failed to fetch|fetch failed|NetworkError when attempting to fetch resource\.?|Load failed)$/i.test(message.trim())
    ? '后端服务不可用'
    : message
}

export function formatHistoryTime(value: number): string {
  if (!value) return '未知时间'
  return new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit'
  }).format(value)
}

/** 把表单中的环境标签文本拆分为非空字符串列表。 */
function parseEnv(value?: string): string[] {
  return (value ?? '')
    .split(/[\n,，、]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

// 把新建应用表单转换为可写入 application.json 的初始配置。
export function buildApplicationSchema(values: ApplicationDraft): ApplicationSchemaConfig {
  const authorizationEnabled = values.authorization.enabled === true
  // 新建应用只接收模拟数据库开关，连接信息由应用内的数据源页面管理。
  const datasource: ApplicationDatasourceConfig = values.datasource.db?.useBuiltin === true
    ? { type: DatasourceEnum.DB, db: { useBuiltin: true } }
    : { type: DatasourceEnum.DB }
  if (authorizationEnabled && values.auth.enable !== true) {
    throw new Error('启用权限控制时必须同时启用认证。')
  }
  const initialAdministratorSubjects = authorizationEnabled
    ? validateAdminChange([], values.authorization.initialAdministratorSubjects ?? [])
    : []
  if (authorizationEnabled && initialAdministratorSubjects.length === 0) {
    throw new Error('启用权限控制时至少填写一个初始管理员 subjectId。')
  }
  if (initialAdministratorSubjects.some((subject) => subject === 'current-user')) {
    throw new Error('初始管理员必须使用真实 subjectId，不能使用 current-user。')
  }

  return {
    schemaVersion: 6,
    configRevision: 1,
    appName: values.appName.trim(),
    appIcon: values.appIcon.trim(),
    senario: values.senario.trim(),
    repoUrl: values.repoUrl.trim(),
    branchName: values.branchName.trim(),
    terminal: values.terminal,
    layout: values.layout,
    theme: values.theme,
    datasource,
    runiu: {
      enabled: values.runiu?.enabled === true
    },
    env: parseEnv(values.envText),
    menus: { ...values.menus, homeMenuKey: '', items: [] },
    apis: [],
    auth: values.auth,
    authorization: {
      enabled: authorizationEnabled,
      initialAdministratorSubjects,
      ...(authorizationEnabled ? { api: values.authorization.api } : {})
    },
    track: values.track,
    apiTrack: values.apiTrack,
    environment: values.environment,
    database: values.database
  }
}
