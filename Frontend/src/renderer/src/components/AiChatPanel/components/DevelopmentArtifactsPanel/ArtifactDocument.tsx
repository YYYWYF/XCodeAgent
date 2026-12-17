import { readPrd, readTechnicalDocument } from '../../../../service/applicationPagePlanning'
import type { ReactElement } from 'react'
import { useEffect, useState } from 'react'
import { InboxOutlined } from '@ant-design/icons'
import { WORKSPACE_ARTIFACT_DIR_NAME } from '../../../../constants/branding'
import { useUiDesignPagesWithCode } from '../../../../hooks/useUiDesignPagesWithCode'
import { readWorkspaceFile, WorkspaceToolError } from '../../../../service/workspaceTools'
import { cx } from '../../../../utils'
import type { ArtifactDocumentKey } from '../ApplicationOutline/artifactDocuments'
import DocPanel from '../DocPanel'
import UiDesignPreviewPanel from '../UiDesignPreviewPanel'

type UiPage = { pageId?: string; name?: string; status?: string; code?: string }
type DocumentData = {
  content?: string
  requirementSpec?: Record<string, unknown>
  productPlan?: Record<string, unknown>
  technicalPlan?: Record<string, unknown>
  /** 本迭代的技术规划对比基线；有值才展示"本次变更 / 完整规划"与增删改标识。 */
  technicalPlanBaseline?: Record<string, unknown>
  pages?: UiPage[]
}
type Props = {
  workspaceRoot: string
  documentKey: ArtifactDocumentKey
  catalogLoading?: boolean
  frontendOnly?: boolean
  initialUiDesignPageId?: string
}

/** 沿用工作区文件工具读取当前正式 JSON，截断或格式错误必须可见，避免显示不完整文档。 */
async function readArtifact(
  workspaceRoot: string,
  relativePath: string
): Promise<Record<string, unknown>> {
  const path = `${WORKSPACE_ARTIFACT_DIR_NAME}/${relativePath}`
  const result = await readWorkspaceFile({
    workspace_root: workspaceRoot,
    path,
    max_lines: 5000,
    max_chars: 200000
  })
  if (result.truncated) throw new Error(`${path} 内容超出读取范围，无法完整展示。`)
  const value: unknown = JSON.parse(result.content)
  if (!value || typeof value !== 'object' || Array.isArray(value))
    throw new Error(`${path} 文档格式无效。`)
  return value as Record<string, unknown>
}

/**
 * 读取技术规划基线，用于开发阶段展示增删改标识。
 *
 * 发起新迭代会清空 `plans/`，上一轮已确认的技术规划被 `start_iteration` 登记到
 * `.devagentstudio/technical-plan-carryover.json`（跨迭代存活）。读不到就当作首轮创建
 * （或旧工作区早于该机制），返回 undefined —— 面板会退化成单列表展示，不会报错。
 */
async function readTechnicalPlanBaseline(
  workspaceRoot: string
): Promise<Record<string, unknown> | undefined> {
  try {
    const payload = await readArtifact(workspaceRoot, 'technical-plan-carryover.json')
    const plan = payload.plan
    if (plan && typeof plan === 'object' && !Array.isArray(plan) && Object.keys(plan).length) {
      return plan as Record<string, unknown>
    }
    return undefined
  } catch {
    // 基线缺失是正常空态（首轮创建 / 早于该机制的旧工作区 / 文件损坏），
    // 不能让整个技术规划文档读取失败；面板退化成单列表展示即可。
    return undefined
  }
}

/** 按当前选择读取正式产物；需求文档继续合并 RequirementSpec 与 ProductPlan 的展示。 */
export async function readDocument(
  workspaceRoot: string,
  key: ArtifactDocumentKey
): Promise<DocumentData> {
  if (key === 'product-plan') {
    return { productPlan: (await readPrd(workspaceRoot, true)).productPlan }
  }
  if (key === 'ui-design') {
    try {
      const manifest = await readArtifact(workspaceRoot, 'specs/ui-designs.json')
      if (!Array.isArray(manifest.pages)) throw new Error('UI 设计稿缺少页面清单。')
      return { pages: manifest.pages }
    } catch (error) {
      // 尚未生成清单是正常空态；权限、网络、服务和内容格式故障仍展示读取失败。
      if (error instanceof WorkspaceToolError && error.status === 404) return { pages: [] }
      throw error
    }
  }
  if (key === 'technical-plan') {
    // 技术规划额外读取跨迭代基线，否则开发阶段看不到"新增/修改/未变更"标识。
    const [technicalPlan, productPlan, technicalPlanBaseline] = await Promise.all([
      readTechnicalDocument(workspaceRoot, true),
      readPrd(workspaceRoot, true).then((value) => value.productPlan),
      readTechnicalPlanBaseline(workspaceRoot)
    ])
    return { technicalPlan: technicalPlan.technicalPlan, productPlan, technicalPlanBaseline }
  }
  const { requirementSpec, productPlan, artifact } = await readPrd(workspaceRoot, true)
  return { requirementSpec, productPlan, content: artifact.content }
}

/** 在应用产物内部只读展示上游正式文档；切换工作区、目录刷新和重试均重新读取当前文件。 */
export default function ArtifactDocument({
  workspaceRoot,
  documentKey,
  catalogLoading,
  frontendOnly,
  initialUiDesignPageId
}: Props): ReactElement {
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState<{ identity: string; data?: DocumentData; error?: string }>()
  const [activePageId, setActivePageId] = useState(initialUiDesignPageId || '')
  const identity = `${workspaceRoot}:${documentKey}:${attempt}`
  const current = loaded?.identity === identity ? loaded : undefined
  const loading = !current || catalogLoading === true
  const designRead = useUiDesignPagesWithCode(
    documentKey === 'ui-design' ? workspaceRoot : undefined,
    current?.data?.pages
  )
  const pages = designRead.pages
  const activePage = activePageId ? pages.find((page) => page.pageId === activePageId) : pages[0]
  // 从页面概览指定页面时，不能用其他页面的设计稿冒充该页设计。
  const requestedPageMissing = Boolean(
    activePageId &&
      current?.data?.pages &&
      !current.data.pages.some((page) => page.pageId === activePageId)
  )

  useEffect(() => {
    // 页面概览发出新的定位请求时重新选择；失效目标由预览区提示，不能清空其他页面。
    setActivePageId(initialUiDesignPageId || '')
  }, [workspaceRoot, initialUiDesignPageId])

  useEffect(() => {
    if (catalogLoading) return
    let cancelled = false
    setLoaded(undefined)
    void readDocument(workspaceRoot, documentKey).then(
      (data) => {
        if (!cancelled) setLoaded({ identity, data })
      },
      (error: unknown) => {
        if (!cancelled)
          setLoaded({ identity, error: error instanceof Error ? error.message : String(error) })
      }
    )
    return () => {
      cancelled = true
    }
  }, [workspaceRoot, documentKey, identity, catalogLoading])

  if (documentKey === 'ui-design' && !loading && !current?.error) {
    if (pages.length === 0) {
      return (
        <div className={cx('development-artifacts-placeholder')} role="status">
          <InboxOutlined aria-hidden="true" />
          <h3>暂无设计稿</h3>
          <p>当前应用尚未生成 UI 设计稿。</p>
        </div>
      )
    }
    return (
      <UiDesignPreviewPanel
        activePageId={activePageId}
        code={activePage?.code || ''}
        pages={pages}
        onPageChange={setActivePageId}
        selectionMissing={requestedPageMissing}
        reading={designRead.loading}
        readError={designRead.error || designRead.pageErrors[activePage?.pageId || '']}
        onRetryRead={designRead.retry}
        readOnly
      />
    )
  }
  return (
    <DocPanel
      docName={documentKey === 'ui-design' ? 'UI 设计稿' : undefined}
      title={documentKey === 'ui-design' ? 'UI 设计稿' : undefined}
      workspaceRoot={workspaceRoot}
      content={current?.data?.content}
      requirementSpec={current?.data?.requirementSpec}
      productPlan={current?.data?.productPlan}
      technicalPlan={current?.data?.technicalPlan}
      technicalPlanBaseline={current?.data?.technicalPlanBaseline}
      frontendOnly={frontendOnly}
      structuredDocument={
        documentKey === 'requirement-spec'
          ? 'requirement-doc'
          : documentKey === 'product-plan'
            ? 'product-plan'
            : documentKey === 'technical-plan'
              ? 'technical-plan'
              : undefined
      }
      structuredDocumentLoading={loading}
      error={current?.error}
      onRetry={() => setAttempt((value) => value + 1)}
    />
  )
}
