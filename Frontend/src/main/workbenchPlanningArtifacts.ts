import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import { WORKSPACE_ARTIFACT_DIR_NAME } from './branding'
import type { PlanningCatalogIssue } from '../shared/planningCatalog'

/** 从已核对指纹的技术原稿恢复开发大纲需要的名称和说明。复杂规则由后端校验。 */
function technicalCatalogText(plan: Record<string, unknown>, text: string): void {
  if (createHash('sha256').update(text).digest('hex') !== plan.sourceSha256) {
    throw new SyntaxError('技术规划索引与原文不一致')
  }
  const tables = new Map<string, string[][]>()
  let current: string[][] | undefined
  /** 解开原文表格中为防止断行、断列而保留的转义。 */
  const decode = (value: string): string => value.trim().replace(/^`([^`]+)`$/, '$1')
    .replace(/&#(\d+);/g, (_, code) => String.fromCodePoint(Number(code)))
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&')
  for (const line of text.split(/\r?\n/)) {
    const heading = /^#{1,6}\s+(.+?)\s*$/.exec(line.trim())
    if (heading) {
      current = []
      tables.set(heading[1], current)
    } else if (current && line.includes('|')) {
      current.push(line.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map((s) => decode(s.replace(/\\\|/g, '|'))))
    }
  }
  type Item = Record<string, unknown>
  /** 只按表头和稳定身份关联，防止编辑后把相邻接口名称贴错。 */
  function join(section: string, items: Item[], id: string, columns: Record<string, string>): void {
    if (!items.length) return
    const [headers, , ...rows] = tables.get(section) || []
    if (!headers || rows.length !== items.length) throw new SyntaxError('缺少技术规划目录 ' + section)
    items.forEach((item, i) => {
      if (rows[i][headers.indexOf(id)] !== item[id === '字段' ? 'name' : 'id']) throw new SyntaxError('技术规划身份不匹配')
      for (const [name, key] of Object.entries(columns)) item[key] = rows[i][headers.indexOf(name)]
    })
  }
  // 删除记录只供清理和差异展示，当前原文中没有这些行。
  const entities = (plan.entities as Item[]).filter((item) => item._change_status !== 'deleted')
  const contracts = (plan.api_contracts as Item[]).filter((item) => item._change_status !== 'deleted')
  join('实体', entities, '标识', { 名称: 'name', 说明: 'description' })
  for (const entity of entities) join('实体字段 ' + entity.id, (entity.fields || []) as Item[], '字段', { 名称: 'label' })
  join('接口分组', contracts, '标识', { 名称: 'name' })
  for (const contract of contracts) {
    const endpoints = (contract.endpoints as Item[]).filter((item) => item._change_status !== 'deleted')
    join('接口 ' + contract.id, endpoints, '接口', { 名称: 'name', 说明: 'summary' })
  }
}

/** 校验目录所需的当前数组和稳定标识，避免格式损坏被投影器悄悄转换为空目录。 */
function validCatalog(plan: Record<string, unknown>, source: 'productPlan' | 'technicalPlan'): boolean {
  const legacyTechnical = source === 'technicalPlan' && !('sourceSha256' in plan)
  /** 检查一组目录记录均为具有稳定标识的对象。 */
  const records = (value: unknown, id: string): value is Record<string, unknown>[] =>
    Array.isArray(value) && value.every((item) => item && typeof item === 'object' &&
      !Array.isArray(item) && typeof item[id] === 'string' && item[id].trim()) &&
    (!legacyTechnical || new Set(value.map((item) => item[id])).size === value.length)
  if (!records(plan.pages, 'pageId')) return false
  if (source === 'productPlan') return plan.pages.length > 0
  if (legacyTechnical && (!plan.architecture || typeof plan.architecture !== 'object' ||
    Array.isArray(plan.architecture))) return false
  return records(plan.entities, 'id') && records(plan.api_contracts, 'id') &&
    plan.api_contracts.every((contract) => records(contract.endpoints, 'id') &&
      contract.endpoints.every((endpoint) => typeof endpoint.path === 'string' && endpoint.path.trim()))
}

/** 两份新版文件均缺失时才检查旧需求和产品规划，保持原有确认门。 */
async function legacyProductCatalog(root: string): Promise<Record<string, unknown> | undefined> {
  /** 从固定目录读取旧文件，拒绝目录联接和文件链接。 */
  async function read(name: string): Promise<Record<string, unknown>> {
    const file = path.join(root, name)
    if ((await fs.lstat(path.dirname(file))).isSymbolicLink() || !(await fs.lstat(file)).isFile()) {
      throw new SyntaxError('旧规划路径无效')
    }
    const data: unknown = JSON.parse(await fs.readFile(file, 'utf8'))
    if (!data || typeof data !== 'object' || Array.isArray(data) || 'sourceSha256' in data ||
        !('confirmation_status' in data) || data.confirmation_status !== 'confirmed' ||
        !validCatalog(data as Record<string, unknown>, 'productPlan')) throw new SyntaxError('旧规划无效或未确认')
    return data as Record<string, unknown>
  }
  for (const file of ['specs/product.md', 'specs/product.json']) {
    try {
      await fs.lstat(path.join(root, file))
      return undefined
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
    }
  }
  const spec = await read('specs/requirement-spec.json')
  const product = await read('plans/product-plan.json')
  const ids = new Set((spec.pages as Record<string, unknown>[]).map((page) => page.pageId))
  const pages = product.pages as Record<string, unknown>[]
  if (ids.size !== pages.length || ids.size !== (spec.pages as unknown[]).length ||
      pages.some((page) => !ids.delete(page.pageId) || typeof page.name !== 'string' || !page.name ||
        typeof page.path !== 'string' || !page.path)) throw new SyntaxError('旧规划页面不一致')
  return product
}

/** 读取本轮变更快照：技术规划确认时冻结的"新增/修改/未变更/删除"结论。 */
async function readDevelopmentChangeSnapshot(
  workspaceRoot: string
): Promise<Record<string, unknown> | undefined> {
  try {
    const content = await fs.readFile(
      path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME, 'development-change-snapshot.json'),
      'utf8'
    )
    const value: unknown = JSON.parse(content)
    return value && typeof value === 'object' && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : undefined
  } catch {
    // 快照只用于开发阶段打标与重做判定；缺失时目录仍可浏览，按无变更信息处理。
    return undefined
  }
}

/** 已确认开发目录只保留有效对象和快照认定的真实清理，设计审阅中的墓碑继续原样展示。 */
function currentDevelopmentPlan(
  plan: Record<string, unknown> | undefined,
  snapshot: Record<string, unknown> | undefined,
  kind: 'product' | 'technical'
): Record<string, unknown> | undefined {
  if (!plan || plan.confirmation_status !== 'confirmed' || !snapshot) return plan
  const record = (value: unknown): Record<string, unknown> | undefined =>
    value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined
  const status = (...keys: string[]): string => {
    let value: unknown = snapshot
    for (const key of keys) value = record(value)?.[key]
    return typeof value === 'string' ? value : ''
  }
  const result = { ...plan }
  if (kind === 'product' && record(snapshot.pages)) {
    result.pages = (plan.pages as Record<string, unknown>[]).filter((page) =>
      status('pages', String(page.pageId)) === 'deleted' || page._change_status !== 'deleted')
  }
  if (kind === 'technical' && record(snapshot.entities)) {
    result.entities = (plan.entities as Record<string, unknown>[]).filter((entity) =>
      status('entities', String(entity.id)) === 'deleted' || entity._change_status !== 'deleted')
  }
  if (kind === 'technical' && record(snapshot.endpoints)) {
    result.api_contracts = (plan.api_contracts as Record<string, unknown>[]).flatMap((contract) => {
      const contractId = String(contract.id)
      const endpoints = (contract.endpoints as Record<string, unknown>[]).filter((endpoint) => {
        const endpointStatus = status('endpoints', contractId, String(endpoint.id))
        return endpointStatus === 'deleted' ||
          (contract._change_status !== 'deleted' && endpoint._change_status !== 'deleted')
      })
      if (contract._change_status === 'deleted' && endpoints.length === 0) return []
      return [{ ...contract, endpoints }]
    })
  }
  return result
}

/** 独立读取当前规划供目录浏览，确认状态只影响正式准入，不隐藏结构有效的待确认内容。 */
export async function readWorkbenchPlanningArtifacts(workspaceRoot: string): Promise<{
  missing: string[]
  invalid: string[]
  catalogIssues: PlanningCatalogIssue[]
  productPlan?: Record<string, unknown>
  technicalPlan?: Record<string, unknown>
  changeSnapshot?: Record<string, unknown>
}> {
  const result: {
    missing: string[]
    invalid: string[]
    catalogIssues: PlanningCatalogIssue[]
    productPlan?: Record<string, unknown>
    technicalPlan?: Record<string, unknown>
    changeSnapshot?: Record<string, unknown>
  } = { missing: [], invalid: [], catalogIssues: [] }
  result.changeSnapshot = await readDevelopmentChangeSnapshot(workspaceRoot)
  const artifacts = [
    { relativePath: 'specs/product.md', format: 'markdown' },
    { relativePath: 'specs/product.json', format: 'json', target: 'productPlan' },
    {
      relativePath: 'plans/technical-plan.json', format: 'json',
      draftRelativePath: 'drafts/plans/technical-plan.json',
      contractField: 'artifact_type', contractValue: 'technical-plan', target: 'technicalPlan'
    }
  ] as const

  let prd = ''
  for (const artifact of artifacts) {
    let relativePath: string = artifact.relativePath
    /** 将当前目录源的真实读取失败单独返回，待确认状态不属于读取失败。 */
    const reportIssue = (reason: PlanningCatalogIssue['reason']): void => {
      if ('target' in artifact) result.catalogIssues.push({
        source: artifact.target === 'productPlan' ? 'product' : 'technical', reason
      })
    }
    try {
      let content: string
      try {
        if ('draftRelativePath' in artifact) relativePath = artifact.draftRelativePath
        content = await fs.readFile(path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME, relativePath), 'utf8')
      } catch (error) {
        // 仅在 JSON 草稿不存在时读取正式版，草稿读取失败仍报告错误。
        if (!('draftRelativePath' in artifact) || (error as NodeJS.ErrnoException)?.code !== 'ENOENT') throw error
        const draftSource = path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME, relativePath.replace(/\.json$/, '.md'))
        const hasDraftSource = await fs.stat(draftSource).then(() => true, (reason: NodeJS.ErrnoException) => {
          if (reason.code !== 'ENOENT') throw reason
          return false
        })
        if (hasDraftSource) throw error
        relativePath = artifact.relativePath
        content = await fs.readFile(path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME, relativePath), 'utf8')
      }
      if (!content.trim()) {
        result.invalid.push(relativePath)
        reportIssue('invalid')
        continue
      }
      if (artifact.format === 'markdown') {
        prd = content
        continue
      }
      const value: unknown = JSON.parse(content)
      if (!value || typeof value !== 'object' || Array.isArray(value)) {
        result.invalid.push(relativePath)
        reportIssue('invalid')
        continue
      }
      const plan = value as Record<string, unknown>
      if ('contractField' in artifact && plan[artifact.contractField] !== artifact.contractValue) {
        result.invalid.push(relativePath)
        reportIssue('invalid')
        continue
      }
      if ('target' in artifact && (!validCatalog(plan, artifact.target) ||
        (plan.confirmation_status !== 'confirmed' && plan.confirmation_status !== 'pending_user_confirmation'))) {
        result.invalid.push(relativePath)
        reportIssue('invalid')
        continue
      }
      if ('target' in artifact && artifact.target === 'technicalPlan') {
        if (relativePath === artifact.draftRelativePath && plan.confirmation_status === 'confirmed') {
          throw new SyntaxError('技术规划草稿不能标记为已确认')
        }
        // 旧版完整 JSON 自带目录名称和说明。新版索引即使缺少原文也不能降级为旧版。
        if ('sourceSha256' in plan) {
          const markdownPath = relativePath.replace(/\.json$/, '.md')
          const markdown = await fs.readFile(path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME, markdownPath), 'utf8')
          technicalCatalogText(plan, markdown)
        }
      }
      if ('target' in artifact && artifact.target === 'productPlan') {
        // 先核对原文指纹，再从同一条页面索引读取路由、标题和操作。
        if (!prd || createHash('sha256').update(prd).digest('hex') !== plan.sourceSha256) {
          throw new SyntaxError('产品索引与原文不一致')
        }
        const lines = prd.split(/\r?\n/)
        const seen = new Set<string>()
        const pages = (plan.pages as Record<string, unknown>[]).map((page) => {
          const start = Number(/^L(\d+)-L\d+$/.exec(String(page.sourceRef))?.[1])
          const heading = lines[start - 1] || ''
          // 与后端 parse_prd 一致，页面规划下的二级标题是页面，三级标题是功能。
          const [, id, name] = /^\s*##\s+页面\s+`(\w+)`\s+(.+)$/.exec(heading) || []
          if (!name || id !== page.pageId || seen.has(id) || typeof page.path !== 'string' || !page.path) {
            throw new SyntaxError('页面索引与原文不一致')
          }
          seen.add(id)
          return { ...page, name: name.trim() }
        })
        // 删除页已不在原文中，仍需向开发目录提供清理依据。
        const deleted: Record<string, unknown>[] = []
        if (plan.deletedPages !== undefined) {
          if (!Array.isArray(plan.deletedPages)) throw new SyntaxError('页面删除记录无效')
          for (const page of plan.deletedPages) {
            if (!page || typeof page.pageId !== 'string' || !page.pageId || seen.has(page.pageId) ||
              typeof page.name !== 'string' || typeof page.path !== 'string') {
              throw new SyntaxError('页面删除记录缺失或重复')
            }
            seen.add(page.pageId)
            deleted.push({ pageId: page.pageId, name: page.name, path: page.path, _change_status: 'deleted' })
          }
        }
        plan.pages = [...pages, ...deleted]
      }
      // 保留待确认错误使整体 ready 继续为 false；只向浏览目录提供当前契约内容，不提交或确认草稿。
      if (plan.confirmation_status !== 'confirmed') result.invalid.push(relativePath)
      if ('target' in artifact && (
        plan.confirmation_status === 'confirmed' ||
        plan.confirmation_status === 'pending_user_confirmation'
      )) result[artifact.target] = plan
    } catch (error: unknown) {
      if ((error as NodeJS.ErrnoException)?.code === 'ENOENT') {
        if (relativePath === 'specs/product.json' && result.missing.includes('specs/product.md')) {
          try {
            const legacy = await legacyProductCatalog(path.join(workspaceRoot, WORKSPACE_ARTIFACT_DIR_NAME))
            if (legacy) {
              result.missing = result.missing.filter((item) => item !== 'specs/product.md')
              result.productPlan = legacy
              continue
            }
          } catch (legacyError) {
            if ((legacyError as NodeJS.ErrnoException).code !== 'ENOENT') {
              result.invalid.push('plans/product-plan.json')
              reportIssue(legacyError instanceof SyntaxError ? 'invalid' : 'unreadable')
              continue
            }
          }
        }
        result.missing.push(relativePath)
        reportIssue('missing')
      } else {
        result.invalid.push(relativePath)
        reportIssue(error instanceof SyntaxError ? 'invalid' : 'unreadable')
      }
    }
  }
  result.productPlan = currentDevelopmentPlan(result.productPlan, result.changeSnapshot, 'product')
  result.technicalPlan = currentDevelopmentPlan(result.technicalPlan, result.changeSnapshot, 'technical')
  return result
}
