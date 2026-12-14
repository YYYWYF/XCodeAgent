import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import { WORKSPACE_ARTIFACT_DIR_NAME } from './branding'
import { PRODUCT_PLAN_SCHEMA_VERSION } from './planningArtifactStatus'
import type { PlanningCatalogIssue } from '../shared/planningCatalog'

/** 校验目录所需的当前数组和稳定标识，避免格式损坏被投影器悄悄转换为空目录。 */
function validCatalog(plan: Record<string, unknown>, source: 'productPlan' | 'technicalPlan'): boolean {
  /** 检查一组目录记录均为具有稳定标识的对象。 */
  const records = (value: unknown, id: string): value is Record<string, unknown>[] =>
    Array.isArray(value) && value.every((item) => item && typeof item === 'object' &&
      !Array.isArray(item) && typeof item[id] === 'string' && item[id].trim())
  if (!records(plan.pages, 'pageId')) return false
  if (source === 'productPlan') return plan.pages.length > 0
  return records(plan.entities, 'id') && records(plan.api_contracts, 'id') &&
    plan.api_contracts.every((contract) => records(contract.endpoints, 'id') &&
      contract.endpoints.every((endpoint) => typeof endpoint.path === 'string' && endpoint.path.trim()))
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
        // 草稿尚不存在时仍读取已有正式计划，不要求旧应用创建草稿目录。
        if (!('draftRelativePath' in artifact) || (error as NodeJS.ErrnoException)?.code !== 'ENOENT') throw error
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
        !['confirmed', 'pending_user_confirmation'].includes(String(plan.confirmation_status)))) {
        result.invalid.push(relativePath)
        reportIssue('invalid')
        continue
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
          const [, id, name] = /^\s*###\s+页面\s+`(\w+)`\s+(.+)$/.exec(heading) || []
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
        plan.schema_version = PRODUCT_PLAN_SCHEMA_VERSION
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
        result.missing.push(relativePath)
        reportIssue('missing')
      } else {
        result.invalid.push(relativePath)
        reportIssue(error instanceof SyntaxError ? 'invalid' : 'unreadable')
      }
    }
  }
  return result
}
