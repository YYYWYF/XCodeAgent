import { CloseOutlined, EditOutlined, FileTextOutlined, SaveOutlined } from '@ant-design/icons'
import { Alert, Button, Tag, Typography } from 'antd'
import { useEffect, useRef, useState, type ReactElement } from 'react'
import { cx } from '../../../../utils'
import MarkdownContent from '../../../MarkdownContent/MarkdownContent'
import RichLoading from '../DesignProgress/RichLoading'
import RequirementDocPanel from './RequirementDocPanel'
import ProductPlanDocPanel from './ProductPlanDocPanel'
import TechnicalPlanReviewPanel from './TechnicalPlanReviewPanel'
import './index.less'

const { Text } = Typography

/** 将 TechnicalPlan 的确认状态转换为顶部工具栏中的可读标签。 */
function technicalPlanStatusLabel(plan?: Record<string, unknown>): string {
  const status = plan?.confirmation_status
  return status === 'confirmed'
    ? '已确认'
    : status === 'pending_user_confirmation'
      ? '待确认'
      : '草稿'
}

/** 将需求或产品文档的确认状态转换为顶部工具栏中的可读标签。 */
function documentStatusLabel(spec?: Record<string, unknown>): string {
  const status = spec?.confirmation_status
  return status === 'confirmed'
    ? '已确认'
    : status === 'pending_user_confirmation'
      ? '待确认'
      : '草稿'
}

type Props = {
  content?: string
  title?: string
  generating?: boolean
  error?: string
  onRetry?: () => void
  docName?: string
  productPlan?: Record<string, unknown>
  requirementSpec?: Record<string, unknown>
  /** 跨迭代增量合并产物：带 `_change_status` 标记的"展示版"RequirementSpec。
      仅在"基于历史迭代"场景有值。RequirementDocPanel 用它做"本次变更 vs 未变更内容"
      分区显示；为空时按"全部是本轮新增"展示。 */
  requirementSpecDiff?: Record<string, unknown>
  /** 上一轮需求草稿，仅用于页面风格等按实际内容比较的展示场景。 */
  requirementSpecBaseline?: Record<string, unknown>
  technicalPlan?: Record<string, unknown>
  technicalPlanBaseline?: Record<string, unknown>
  technicalPlanUpdating?: boolean
  sourceBlocked?: boolean
  technicalPlanReviewKey?: string
  technicalPlanStatus?: string
  structuredDocument?: 'requirement-doc' | 'product-plan' | 'technical-plan'
  structuredDocumentLoading?: boolean
  workspaceRoot?: string
  onReviseAuthorization?: () => void
  onSavePrd?: (edit: Record<string, unknown>) => Promise<Record<string, unknown> | undefined>
  onSaveTechnicalPlan?: (markdown: string) => Promise<boolean>
  technicalSourceSha256?: string
  onPrdDirty?: (dirty: boolean) => void
}

/** 右侧产物面板：需求、产品与技术规划使用结构化视图，其余文档只读展示 Markdown。 */
export default function DocPanel({
  content,
  title,
  generating,
  error,
  onRetry,
  docName,
  productPlan,
  requirementSpec,
  requirementSpecDiff,
  requirementSpecBaseline,
  technicalPlan,
  technicalPlanBaseline,
  technicalPlanUpdating,
  sourceBlocked,
  technicalPlanReviewKey,
  technicalPlanStatus,
  structuredDocument,
  structuredDocumentLoading,
  workspaceRoot,
  onReviseAuthorization,
  onSavePrd,
  onSaveTechnicalPlan,
  technicalSourceSha256,
  onPrdDirty
}: Props): ReactElement {
  const isTechnicalPlan = structuredDocument === 'technical-plan'
  const isRequirementDoc = structuredDocument === 'requirement-doc'
  const isProductPlan = structuredDocument === 'product-plan'
  const reviewDocument = isProductPlan ? productPlan : requirementSpec
  const requirementReady =
    isRequirementDoc && Boolean(requirementSpec && Object.keys(requirementSpec).length)
  // 重新生成时可保留上一版的可视化内容，但不能打开或继续显示原文。
  const sourceReady =
    !generating &&
    !structuredDocumentLoading &&
    !sourceBlocked &&
    !technicalPlanUpdating &&
    Boolean(content && (requirementReady || (isTechnicalPlan && technicalPlan)))
  const [source, setSource] = useState<string>()
  const lastTechnicalVersion = useRef(technicalSourceSha256)
  const [saving, setSaving] = useState(false)
  const editing = source !== undefined && (isRequirementDoc || isTechnicalPlan)
  const dirty = editing && source !== content
  const editable = isTechnicalPlan
    ? Boolean(onSaveTechnicalPlan && technicalSourceSha256 && technicalPlan?.confirmation_status === 'pending_user_confirmation')
    : Boolean(isRequirementDoc && onSavePrd && requirementSpec?.confirmation_status === 'pending_user_confirmation')
  const showEditButton = editable && !editing
  useEffect(() => {
    setSource(undefined)
  }, [workspaceRoot, requirementSpec?.sourceSha256, structuredDocument])
  // 只有新版本到达才丢弃旧稿，保存失败和中间进度帧都保留输入。
  useEffect(() => {
    if (!technicalSourceSha256) return
    if (lastTechnicalVersion.current !== technicalSourceSha256) setSource(undefined)
    lastTechnicalVersion.current = technicalSourceSha256
  }, [technicalSourceSha256])
  useEffect(() => {
    onPrdDirty?.(dirty || saving)
    return () => onPrdDirty?.(false)
  }, [dirty, saving, onPrdDirty])

  /** 使用原稿的指纹保存并等待服务器返回两份新视图，失败时保留输入。 */
  const saveSource = async (): Promise<void> => {
    if (!editable || source === undefined || saving) return
    setSaving(true)
    try {
      const saved = isTechnicalPlan
        ? await onSaveTechnicalPlan?.(source)
        : await onSavePrd?.({ markdown: source, sourceSha256: requirementSpec?.sourceSha256 })
      if (saved) setSource(undefined)
    } finally {
      setSaving(false)
    }
  }
  const ready = Boolean(
    content ||
      technicalPlan ||
      isTechnicalPlan ||
      requirementReady ||
      (isProductPlan && productPlan) ||
      error ||
      structuredDocumentLoading
  )
  const showingEmptyState = !ready && !generating

  return (
    <div className={cx('doc-panel', showingEmptyState && 'empty-state', editing && sourceReady && !error && 'source-open')}>
      <header className={cx('doc-panel-toolbar')}>
        {isTechnicalPlan ? (
          <div className={cx('doc-panel-path', 'doc-panel-technical-path')}>
            <FileTextOutlined aria-hidden="true" />
            <span>
              <strong>技术规划</strong>
              <small>technical-plan.md</small>
            </span>
            {technicalPlan ? (
              <Tag className={cx('doc-panel-technical-status')}>
                {technicalPlanStatus || technicalPlanStatusLabel(technicalPlan)}
              </Tag>
            ) : null}
          </div>
        ) : isRequirementDoc || isProductPlan ? (
          <div className={cx('doc-panel-path', 'doc-panel-technical-path')}>
            <FileTextOutlined aria-hidden="true" />
            <span>
              <strong>{isProductPlan ? '产品规划' : '需求文档'}</strong>
              <small>
                {title?.split('/').pop() ||
                  'product.md'}
              </small>
            </span>
            {reviewDocument ? (
              <Tag
                className={cx(
                  'doc-panel-technical-status',
                  reviewDocument.confirmation_status === 'confirmed' &&
                    'doc-panel-technical-status-confirmed'
                )}
              >
                {documentStatusLabel(reviewDocument)}
              </Tag>
            ) : null}
          </div>
        ) : (
          <div className={cx('doc-panel-path')}>{title || '文档'}</div>
        )}
        {sourceReady && (
          <div className={cx('doc-panel-edit-actions')}>
            {editing && editable ? (
              <>
                <Button
                  className={cx('doc-panel-edit-button')}
                  icon={<SaveOutlined aria-hidden="true" />}
                  aria-label="保存"
                  title="保存"
                  disabled={!dirty}
                  loading={saving}
                  onClick={saveSource}
                />
                <Button
                  className={cx('doc-panel-edit-button', 'doc-panel-cancel-button')}
                  icon={<CloseOutlined aria-hidden="true" />}
                  aria-label="取消修改"
                  title="取消修改"
                  disabled={saving}
                  onClick={() => setSource(undefined)}
                />
              </>
            ) : (
              <Button
                size="small"
                className={showEditButton ? cx('doc-panel-edit-button') : undefined}
                icon={showEditButton ? <EditOutlined aria-hidden="true" /> : undefined}
                disabled={saving}
                onClick={() => setSource(editing ? undefined : content)}
              >
                {editing ? '可视化' : editable ? '编辑' : '原文'}
              </Button>
            )}
          </div>
        )}
      </header>
      <div className={cx('doc-panel-stage', ready && 'editor')}>
        {generating || structuredDocumentLoading ? (
          <div className={cx('doc-panel-generating')}>
            <RichLoading
              bare
              title={structuredDocumentLoading ? '正在读取文档…' : `正在生成${docName || '文档'}…`}
            />
          </div>
        ) : error ? (
          <div className={cx('doc-panel-empty', 'doc-panel-error')}>
            <Alert
              message="文档读取失败"
              description={error}
              showIcon
              type="error"
              action={onRetry ? <Button onClick={onRetry}>重新读取</Button> : undefined}
            />
          </div>
        ) : editing && sourceReady ? (
          <textarea
            aria-label={isTechnicalPlan ? '技术规划 Markdown 原文' : '需求文档 Markdown 原文'}
            className={cx('doc-panel-editor')}
            value={source}
            readOnly={!editable || saving}
            spellCheck={false}
            onChange={(event) => setSource(event.target.value)}
          />
        ) : ready ? (
          <div
            className={cx(
              'doc-panel-viewer',
              isTechnicalPlan || requirementReady || isProductPlan
                ? 'doc-panel-structured'
                : 'doc-panel-markdown'
            )}
          >
            {isTechnicalPlan ? (
              technicalPlan && productPlan ? (
                <TechnicalPlanReviewPanel
                  key={technicalPlanReviewKey}
                  plan={technicalPlan}
                  productPlan={productPlan}
                  baseline={technicalPlanBaseline}
                  updating={technicalPlanUpdating}
                  onReviseAuthorization={onReviseAuthorization}
                />
              ) : (
                <div className={cx('doc-panel-empty')}>
                  <Text strong>技术规划可视化暂不可用</Text>
                  <Text type="secondary">未读取到需求或技术规划的结构化数据</Text>
                </div>
              )
            ) : requirementReady ? (
              <RequirementDocPanel
                productPlan={productPlan || {}}
                spec={requirementSpec || {}}
                specDiff={requirementSpecDiff}
                specBaseline={requirementSpecBaseline}
                workspaceRoot={workspaceRoot}
              />
            ) : isProductPlan && productPlan ? (
              <ProductPlanDocPanel productPlan={productPlan} />
            ) : (
              <MarkdownContent content={content ?? ''} />
            )}
          </div>
        ) : (
          <div className={cx('doc-panel-empty')}>
            <span className={cx('doc-panel-orb')}>
              <FileTextOutlined />
            </span>
            <Text strong>{docName ? `${docName}待生成` : '文档将在此生成'}</Text>
            <Text type="secondary">文档生成后会展示在这里</Text>
          </div>
        )}
      </div>
    </div>
  )
}
