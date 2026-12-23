import type { ApplicationConfig, ApplicationSchemaConfig } from '../../typings'
import {
  applyConfigChanges,
  type ConfigChanges,
  type ConfigOperation
} from '../../service/applicationConfigOperation'
import { normalizeSettingsConfiguration } from './settingsDraft'
import { validateAdminChange } from '../../utils/initialAdministrators'

/** 声明设置页提交所依赖的统一配置提交，便于保持 UI 与测试的调用边界一致。 */
export type ApplySettingsConfigChanges = (
  workspaceRoot: string,
  changes: ConfigChanges,
  afterApply?: () => Promise<void>
) => Promise<ConfigOperation>

/** 把后端返回的已安装能力转换为用户可核对的工程代码变更说明。 */
function capabilityEffectMessage(capabilities: string[] | undefined): string | undefined {
  const labels = [...new Set(capabilities || [])]
    .map((capability) => ({ login: '登录', authorization: '权限' }[capability]))
    .filter((label): label is string => Boolean(label))
  return labels.length ? `已向工程注入${labels.join('、')}能力相关代码。` : undefined
}

/** 汇总已实际写入工程的配置副作用，未知文件也必须向用户展示其路径。 */
export function configOperationEffectMessages(operation: ConfigOperation | undefined): string[] {
  const messages = [capabilityEffectMessage(operation?.installedCapabilities)].filter(
    (message): message is string => Boolean(message)
  )
  for (const file of [...new Set(operation?.changedFiles || [])]) {
    if (file === '.devagentstudio/application.json') continue
    if (file === 'frontend/.env') {
      messages.push('已更新 frontend/.env；请重新构建或重启前端服务以加载新配置。')
    } else if (file === 'backend/src/main/resources/application-dev.yml') {
      messages.push('已更新 application-dev.yml；请重启后端服务以加载新配置。')
    } else {
      messages.push(`已更新工程文件：${file}。`)
    }
  }
  return messages
}

/** 在配置失败时说明哪些工程变更未能确认完成，避免将部分写入误报为成功。 */
export function configOperationFailureMessage(error: unknown, changes: ConfigChanges): string {
  void changes
  return error instanceof Error ? error.message : '应用配置提交失败，请重试。'

}

/** 汇总设置保存后的工程同步提醒，确保界面一次只显示一个反馈弹框。 */
export function settingsSaveNoticeMessages(operation: ConfigOperation | undefined): string[] {
  return ['应用配置已保存。', ...configOperationEffectMessages(operation)]
}

/** 控制设置页提交的字段分区，避免隐藏区块的未挂载字段混入配置提案。 */
export type SettingsConfigChangeOptions = {
  includeBackendCapabilities?: boolean
  includeFrontendProxy?: boolean
}

/** 从设置表单提取应用配置白名单字段，避免提交整份旧 application.json。 */
export function settingsConfigChanges(
  current: ApplicationConfig,
  next: ApplicationConfig,
  includeUnchanged = false,
  options: SettingsConfigChangeOptions = {}
): ConfigChanges {
  const includeBackendCapabilities = options.includeBackendCapabilities !== false
  const includeFrontendProxy = options.includeFrontendProxy === true
  // 草稿展示会为旧快照补默认地址；比较两端也必须使用同一语义基线，避免“未编辑”被提交为字段更新。
  const normalizedCurrent = normalizeSettingsConfiguration(current)
  const normalizedNext = normalizeSettingsConfiguration(next)
  const changes: ConfigChanges = {}
  const scalar: Array<[string, string | boolean, string | boolean]> = [
    ['appName', normalizedCurrent.appName, normalizedNext.appName],
    ['appIcon', normalizedCurrent.appIcon, normalizedNext.appIcon],
    ['repoUrl', normalizedCurrent.repoUrl, normalizedNext.repoUrl],
    ['theme.primaryColor', normalizedCurrent.theme.primaryColor, normalizedNext.theme.primaryColor]
  ]
  if (includeFrontendProxy) {
    scalar.push([
      'engineering.backendSourceId',
      (normalizedCurrent.engineering?.backendSourceId ?? '').trim(),
      (normalizedNext.engineering?.backendSourceId ?? '').trim()
    ])
  }
  if (includeBackendCapabilities) {
    // 登录关闭时，表单不会注册一号通字段；此时既不应读取缺失的 yht，也不应把它们作为配置提案提交。
    const loginEnabled = normalizedNext.auth.enable
    scalar.push(
      ['auth.enable', normalizedCurrent.auth.enable, normalizedNext.auth.enable],
      ['authorization.enabled', normalizedCurrent.authorization.enabled, normalizedNext.authorization.enabled]
    )
    // 启用登录的当前或目标状态需要完整比较凭据；关闭时保留磁盘上的已有值即可。
    if (loginEnabled) {
      // 旧应用未启用登录时不会保存 yht；首次启用时以当前默认契约作为比较基线。
      const currentYht = normalizedCurrent.auth.yht
      const nextYht = normalizedNext.auth.yht
      scalar.push(
        ['auth.yht.clientId', currentYht.clientId, nextYht.clientId],
        ['auth.yht.privateKey', currentYht.privateKey, nextYht.privateKey],
        ['auth.yht.publicKey', currentYht.publicKey, nextYht.publicKey],
        ['auth.yht.centerPublicKey', currentYht.centerPublicKey, nextYht.centerPublicKey],
        ['auth.yht.centerUri', currentYht.centerUri, nextYht.centerUri],
        ['auth.yht.authorizeUri', currentYht.authorizeUri, nextYht.authorizeUri],
        ['auth.yht.redirectUri', currentYht.redirectUri, nextYht.redirectUri],
        ['auth.yht.endUrl', currentYht.endUrl, nextYht.endUrl],
        ['auth.yht.logoutShareJs', currentYht.logoutShareJs, nextYht.logoutShareJs]
      )
    }
  }
  for (const [path, before, after] of scalar) {
    if (after !== undefined && (includeUnchanged || before !== after)) changes[path] = after
  }
  if (!includeBackendCapabilities) {
    return changes
  }
  // 权限未启用时表单不注册管理员字段（ApplicationConfigEditor 里 authorizationEnabled && 才渲染），
  // validateFields 读不到该字段，updatedApplication.authorization.initialAdministratorSubjects 为
  // undefined。这里必须兜底为 []，否则会把 undefined 传给 validateAdminChange，
  // 触发「初始管理员数量不得超过100」的误报（!Array.isArray(undefined) 走了数量上限分支）。
  const beforeSubjects = normalizedCurrent.authorization.initialAdministratorSubjects ?? []
  const afterSubjects = normalizedNext.authorization.initialAdministratorSubjects ?? []
  if (normalizedNext.authorization.enabled && (includeUnchanged || JSON.stringify(beforeSubjects) !== JSON.stringify(afterSubjects))) {
    changes['authorization.initialAdministratorSubjects'] = validateAdminChange(
      current.authorization.enabled ? beforeSubjects : [], afterSubjects
    )
  }
  // 首次启用权限时，磁盘旧快照可以尚无 api；即使界面补出的默认值与比较基线相同，
  // 也必须随开关提交，后端才能构造满足当前合同的 authorization.api。
  // 权限关闭时不提交 API 值，避免把隐藏表单字段误写入 Desired。
  if (normalizedNext.authorization.enabled) {
    const afterApi = normalizedNext.authorization.api
    if (afterApi?.baseUrl !== undefined && (includeUnchanged || (!current.authorization.enabled && normalizedNext.authorization.enabled) || normalizedCurrent.authorization.api?.baseUrl !== afterApi.baseUrl)) {
      changes['authorization.api.baseUrl'] = afterApi?.baseUrl || ''
    }
    if (afterApi?.viewId !== undefined && (includeUnchanged || (!current.authorization.enabled && normalizedNext.authorization.enabled) || normalizedCurrent.authorization.api?.viewId !== afterApi.viewId)) {
      changes['authorization.api.viewId'] = afterApi?.viewId || ''
    }
  }
  return changes
}

/** 合并设置保存后的磁盘受管字段与当前分支状态，保留设计阶段尚未落盘的首条分支生命周期。 */
export function settingsApplicationForPersistence(
  current: ApplicationConfig,
  updated: ApplicationConfig,
  disk: ApplicationSchemaConfig
): ApplicationConfig {
  const branchName = disk.branchName
  const merged: ApplicationConfig = {
    ...updated,
    appName: disk.appName,
    appIcon: disk.appIcon,
    repoUrl: disk.repoUrl,
    datasource: disk.datasource,
    branchName,
    // 磁盘分支表优先；新建应用的磁盘表仍为空时，不能用空数组抹掉内存中的当前分支。
    branches: disk.branches?.length ? disk.branches : current.branches,
    theme: disk.theme,
    menus: disk.menus,
    auth: disk.auth,
    authorization: disk.authorization,
    configRevision: disk.configRevision
  }
  if (disk.engineering?.type === 'frontend') {
    merged.engineering = disk.engineering
  } else {
    delete merged.engineering
  }
  return merged
}

/** 提交当前有效受管值，即使同值也核对工程实际同步情况。 */
export async function applySettingsConfigChanges(
  current: ApplicationConfig,
  next: ApplicationConfig,
  apply: ApplySettingsConfigChanges = applyConfigChanges,
  afterApply?: () => Promise<void>,
  options?: SettingsConfigChangeOptions
): Promise<ConfigOperation | undefined> {
  const changes = settingsConfigChanges(current, next, true, options)
  return apply(current.workspaceRoot, changes, afterApply)
}
