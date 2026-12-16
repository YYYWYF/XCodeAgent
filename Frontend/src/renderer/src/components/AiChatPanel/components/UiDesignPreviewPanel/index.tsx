import { CheckOutlined, InboxOutlined } from '@ant-design/icons'
import { Alert, Button, Typography } from 'antd'
import type { ReactElement, ReactNode } from 'react'
import { useEffect, useMemo } from 'react'
import DesignRenderer from '../../../DesignRenderer/DesignRenderer'
import { UiDesignScreenshotReferenceBadge } from '../../../RequirementDescriptionEditor/ScreenshotReferences'
import RichLoading from '../DesignProgress/RichLoading'
import { cx } from '../../../../utils'
import './index.less'

const { Text } = Typography

/** 该页是否处于后台生成池处理中（queued/generating），尚未产出设计稿。 */
function isPoolGenerating(status?: string): boolean {
  return ['queued', 'generating', 'stopping'].includes(String(status))
}

type UiDesignPage = {
  pageId?: string
  name?: string
  path?: string
  code?: string
  status?: string
}

type Props = {
  readOnly?: boolean
  reading?: boolean
  readError?: string
  onRetryRead?: () => void
  selectionMissing?: boolean
  /** 独立页面入口使用本地已有操作说明，设计阶段保留原提示。 */
  emptyHint?: string
  /** 单页详情不重复展示页面切换栏，其他入口保留原布局。 */
  showPageList?: boolean
  /** 仅替换未生成时的展示，读取、错误与 loading 仍走原分支。 */
  emptyContent?: ReactNode
  /** 当前选中页 id。 */
  activePageId: string
  /** 当前选中页的 .tsx 源码（DesignRenderer 编译渲染）。 */
  code: string
  /** 设计稿生成中（workflow running）。 */
  generating?: boolean
  /** 当前正在执行动作（选模板/换一换）的 pageId 集合，这些页显示加载态。 */
  actingPageIds?: string[]
  /** 切换选中页。 */
  onPageChange: (pageId: string) => void
  /** 全部页面（含未生成）。 */
  pages: UiDesignPage[]
}

/** 右侧「UI设计稿」面板：左侧页面列表 + 右侧 DesignRenderer 预览。
 *  与中间区 UiDesignConfirmationPanel 联动：选中页同步显示设计稿。 */
export default function UiDesignPreviewPanel({
  readOnly = false,
  reading = false,
  readError,
  onRetryRead,
  selectionMissing = false,
  emptyHint,
  showPageList = true,
  emptyContent,
  activePageId,
  code,
  generating,
  actingPageIds,
  onPageChange,
  pages
}: Props): ReactElement {
  const actingSet = useMemo(() => new Set(actingPageIds || []), [actingPageIds])
  // 当前选中页对象 + 是否正在生成（本地 acting 或后台 queued/generating）。
  const activePage = useMemo(
    () => pages.find((p) => (p.pageId || '') === activePageId),
    [pages, activePageId]
  )
  const activePageGenerating = useMemo(
    () =>
      activePage
        ? actingSet.has(activePageId) || isPoolGenerating(activePage.status)
        : false,
    [activePage, activePageId, actingSet]
  )
  // 首次进入或选中页失效时，默认选第一页。
  useEffect(() => {
    if (pages.length === 0 || selectionMissing) return
    const exists = pages.some((p) => (p.pageId || '') === activePageId)
    if (!exists) {
      const first = pages[0]
      if (first?.pageId) onPageChange(first.pageId)
    }
  }, [activePageId, onPageChange, pages, selectionMissing])

  return (
    <div className={cx('ui-design-preview-panel')}>
      {showPageList ? <aside className={cx('ui-design-preview-anchor')}>
        <nav className={cx('ui-design-preview-list')}>
          {pages.map((page, index) => {
            const pageId = page.pageId || `page-${index + 1}`
            const confirmed = Boolean(page.code) && page.status === 'confirmed'
            const active = activePageId === pageId
            const generatingPage = actingSet.has(pageId) || isPoolGenerating(page.status)
            return (
              <button
                className={cx(
                  'ui-design-preview-item',
                  confirmed && !generatingPage && 'is-confirmed',
                  generatingPage && 'is-generating',
                  active && 'is-active'
                )}
                key={pageId}
                onClick={() => onPageChange(pageId)}
                type="button"
              >
                <span className={cx('ui-design-preview-index')}>
                  {generatingPage ? (
                    <span className={cx('ui-design-preview-dots')} aria-label="正在生成设计稿">
                      <span />
                      <span />
                      <span />
                    </span>
                  ) : confirmed ? <CheckOutlined /> : index + 1}
                </span>
                <span className={cx('ui-design-preview-label')}>
                  {page.name || pageId}
                </span>
              </button>
            )
          })}
        </nav>
      </aside> : null}
      <div className={cx('ui-design-preview-stage')}>
        {activePage?.pageId && !selectionMissing && !readOnly ? (
          <UiDesignScreenshotReferenceBadge pageId={activePage.pageId} />
        ) : null}
        {selectionMissing ? <Alert className={cx('ui-design-read-notice')} type="info" showIcon
          message="原选页面已不存在，请从页面列表选择其他设计稿。" /> : null}
        {readError ? <Alert className={cx('ui-design-read-notice')} type="error" showIcon
          message="设计稿读取失败" description={readError}
          action={onRetryRead ? <Button loading={reading} disabled={reading} onClick={onRetryRead}>重新读取</Button> : undefined} /> : null}
        <div className={cx('ui-design-preview-stage-body')}>
          {selectionMissing ? (
            <div className={cx('ui-design-preview-empty')}><Text type="secondary">其他页面的设计稿仍可正常浏览。</Text></div>
          ) : reading && !code ? (
            <div className={cx('ui-design-preview-loading')}><RichLoading bare title="正在读取设计稿…" /></div>
          ) : readError && !code ? null : activePageGenerating || (generating && !code && actingSet.size === 0) ? (
            <div className={cx('ui-design-preview-loading')}>
              <RichLoading bare title="正在生成设计稿…" />
            </div>
          ) : code ? (
            <DesignRenderer
              code={code}
              title={`设计稿-${activePage?.name || activePageId}`}
            />
          ) : emptyContent ?? (
            <div className={cx('ui-design-preview-empty')}>
              <InboxOutlined className={cx('ui-design-preview-empty-icon')} />
              <Text strong>{readOnly ? '暂无设计稿' : '本页尚未生成设计稿'}</Text>
              <Text type="secondary">{emptyHint || (readOnly ? '当前页面暂无可预览的设计稿。' : '在中间区点击「换一换」或「选模板」生成')}</Text>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
