import { asRecord, recordItems, stringItems, textValue, type JsonRecord } from './TechnicalPlanDocPanelData'

export type RoleResourceView = {
  key: string
  name: string
  description: string
  permissionDescription: string
}

export type RequirementRoleView = {
  key: string
  name: string
  description: string
  resources: RoleResourceView[]
}

/** 按正式绑定引用说明权限允许做什么，不从资源标识猜测业务含义。 */
function resourcePermissionDescriptions(productPlan: JsonRecord, manifest?: JsonRecord): Map<string, string> {
  const targets = new Map<string, string>()
  const pages = new Map(recordItems(productPlan.pages).map((page) => [textValue(page.pageId), page]))
  const bindings = asRecord(manifest?.bindings)
  for (const binding of recordItems(bindings.pages)) {
    const name = textValue(pages.get(textValue(binding.pageId))?.name)
    if (name) targets.set(textValue(binding.resourceKey), `允许访问「${name}」页面。`)
  }
  for (const binding of recordItems(bindings.actions)) {
    const page = pages.get(textValue(binding.pageId))
    const action = recordItems(page?.actions).find((item) => item.actionId === binding.actionId)
    const pageName = textValue(page?.name)
    const actionName = textValue(action?.name)
    if (pageName && actionName) targets.set(textValue(binding.resourceKey), `允许在「${pageName}」页面执行「${actionName}」操作。`)
  }
  const systemKey = textValue(asRecord(manifest?.systemAuthorization).managementResourceKey)
  if (systemKey) targets.set(systemKey, '允许管理角色、成员角色和权限分配。')
  return targets
}

/** 在权限开关尚未于计划阶段启用时，直接从需求与产品草稿投影角色及已声明的页面/操作权限预览。 */
export function declaredRequirementAuthorizationRoles(
  spec: JsonRecord,
  productPlan: JsonRecord
): { hasDeclaredRules: boolean; roles: RequirementRoleView[] } {
  const authorization = asRecord(spec.authorization_requirements)
  const restrictedPages = recordItems(authorization.restrictedPages)
  const restrictedOperations = recordItems(authorization.restrictedOperations)
  const hasDeclaredRules = restrictedPages.length > 0 || restrictedOperations.length > 0
  const targets = asRecord(productPlan.authorizationTargets)
  const pages = new Map(recordItems(productPlan.pages).map((page) => [textValue(page.pageId), page]))
  const pageRuleTargets = new Map(
    recordItems(targets.pageRules).map((item) => [textValue(item.ruleId), textValue(item.pageId)])
  )
  const operationRuleTargets = new Map(
    recordItems(targets.operationRules).map((item) => [
      textValue(item.ruleId),
      { pageId: textValue(item.pageId), actionId: textValue(item.actionId) }
    ])
  )
  const grants = new Map<string, RoleResourceView[]>()

  for (const rule of restrictedPages) {
    const ruleId = textValue(rule.ruleId)
    const pageId = pageRuleTargets.get(ruleId) || textValue(rule.targetPageId)
    const pageName = textValue(pages.get(pageId)?.name, textValue(rule.name, pageId))
    const rawDesc = textValue(rule.description)
    const resource: RoleResourceView = {
      key: `page:${ruleId || pageId}`,
      name: pageName,
      description: /^受控(?:页面|操作)[。.]?$/.test(rawDesc) ? '' : rawDesc,
      permissionDescription: pageName ? `允许访问「${pageName}」页面。` : '允许访问受控页面。'
    }
    for (const roleId of stringItems(rule.defaultGrantedRoleIds)) {
      const list = grants.get(roleId) || []
      list.push(resource)
      grants.set(roleId, list)
    }
  }

  for (const rule of restrictedOperations) {
    const ruleId = textValue(rule.ruleId)
    const target = operationRuleTargets.get(ruleId)
    const page = target ? pages.get(target.pageId) : undefined
    const action = target
      ? recordItems(page?.actions).find((item) => textValue(item.actionId) === target.actionId)
      : undefined
    const pageName = textValue(page?.name, target?.pageId || '')
    const actionName = textValue(action?.name, textValue(rule.name, target?.actionId || ''))
    const rawDesc = textValue(rule.description)
    const resource: RoleResourceView = {
      key: `operation:${ruleId || `${target?.pageId || ''}:${target?.actionId || ''}`}`,
      name: actionName,
      description: /^受控(?:页面|操作)[。.]?$/.test(rawDesc) ? '' : rawDesc,
      permissionDescription:
        pageName && actionName
          ? `允许在「${pageName}」页面执行「${actionName}」操作。`
          : actionName
            ? `允许执行「${actionName}」操作。`
            : '允许执行受控操作。'
    }
    for (const roleId of stringItems(rule.defaultGrantedRoleIds)) {
      const list = grants.get(roleId) || []
      list.push(resource)
      grants.set(roleId, list)
    }
  }

  const roles = recordItems(spec.user_roles).map((role) => {
    const key = textValue(role.id)
    return {
      key,
      name: textValue(role.name, key),
      description: textValue(role.description),
      resources: grants.get(key) || []
    }
  })
  return { hasDeclaredRules, roles }
}

/** 只投影服务端编译的业务授权；未启用权限时仍展示需求中的业务角色。 */
export function requirementAuthorizationRoles(spec: JsonRecord, productPlan: JsonRecord, manifest?: JsonRecord): RequirementRoleView[] {
  const authorization = asRecord(manifest?.defaultRoleAuthorization)
  const compiledRoles = recordItems(authorization.roles)
  const roles = compiledRoles.length ? compiledRoles : recordItems(spec.user_roles).map((role) => ({
    ...role, roleSeedKey: role.id
  }))
  const resources = new Map(recordItems(manifest?.resources).map((item) => [textValue(item.resourceKey), item]))
  const permissionDescriptions = resourcePermissionDescriptions(productPlan, manifest)
  const grants = new Map(recordItems(authorization.roleResourceGrants).map((item) => [
    textValue(item.roleSeedKey), stringItems(item.resourceKeys)
  ]))
  const result = roles.map((role) => ({
    key: textValue(role.roleSeedKey), name: textValue(role.name), description: textValue(role.description),
    resources: (grants.get(textValue(role.roleSeedKey)) || []).map((key) => {
      const item = resources.get(key)
      const description = textValue(item?.description)
      return {
        key, name: textValue(item?.name, '引用未解析'),
        // 通用占位说明由具体权限含义替代，业务补充说明仍然保留。
        description: /^受控(?:页面|操作)[。.]?$/.test(description) ? '' : description,
        permissionDescription: permissionDescriptions.get(key) || '暂时无法确定这项权限允许访问哪个页面或执行什么操作。'
      }
    })
  }))
  const system = asRecord(manifest?.systemAuthorization)
  const key = textValue(system.managementResourceKey)
  if (system.adminRoleSeedKey && key) result.unshift({
    key: textValue(system.adminRoleSeedKey), name: '系统权限管理员',
    description: '系统固定角色，仅负责权限管理。',
    resources: [{ key, name: textValue(resources.get(key)?.name, '权限管理'), description: '', permissionDescription: permissionDescriptions.get(key)! }]
  })
  return result
}
