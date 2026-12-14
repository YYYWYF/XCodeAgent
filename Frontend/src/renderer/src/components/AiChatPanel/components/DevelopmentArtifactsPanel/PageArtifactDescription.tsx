import { ArrowUpOutlined, DownOutlined, FileTextOutlined, UpOutlined } from '@ant-design/icons'
import { Fragment, useEffect, useId, useRef, useState, type ReactElement, type ReactNode } from 'react'
import type { PageArtifactOverview } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import type { ApplicationOutlineProps } from '../ApplicationOutline'
import './PageArtifactDescription.less'

type Page = PageArtifactOverview['page']
type PageCatalog = Pick<ApplicationOutlineProps, 'pages' | 'onPageSelect' | 'outlineLocked'>

/** 未拆分的信息项在两个字段中保存了同一句话，只展示一次。 */
function informationText(item: Page['informationItems'][number]): string {
  const label = item.label.trim()
  const description = item.description.trim()
  return label && description && label !== description ? `${label}：${description}` : label || description
}

/** 逐栏按实际排版高度折叠，短文案直接显示全文。 */
function DescriptionRow({ label, children }: { label: string; children: ReactNode }): ReactElement {
  const contentId = useId()
  const rowRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  const [overflowing, setOverflowing] = useState(false)
  const [expanded, setExpanded] = useState(false)

  useEffect(() => {
    const content = contentRef.current
    if (!content) return
    /** 观察未裁切的正文，面板变宽或内容变短后及时移除开关。 */
    const measure = (): void => {
      const lineHeight = parseFloat(window.getComputedStyle(content).lineHeight)
      // 三行列表最多含两个 4px 间距，取整避免把间距算成第四行。
      const overflow = Math.round(content.offsetHeight / lineHeight) > 3
      setOverflowing(overflow)
      if (!overflow) setExpanded(false)
    }
    measure()
    const observer = new window.ResizeObserver(measure)
    observer.observe(content)
    return () => observer.disconnect()
  }, [])

  /** 长文滚到底再收起时，等布局更新后让当前栏的预览留在视野内。 */
  const toggle = (): void => {
    setExpanded(!expanded)
    if (expanded) window.requestAnimationFrame(() => rowRef.current?.scrollIntoView({ block: 'nearest' }))
  }

  const toggleText = expanded ? '收起' : '展开'
  return (
    <div ref={rowRef} className={cx('page-artifact-description-row')}>
      <strong className={cx('page-artifact-description-label')}>{label}</strong>
      <div className={cx('page-artifact-purpose', !children && 'page-artifact-description-empty')}>
        <div className={cx('page-artifact-description-preview')} data-expanded={expanded}>
          <div id={contentId} ref={contentRef} onFocus={(event) => {
            // 键盘进入操作链接时展开正文，避免焦点落在裁切区域内。
            if (overflowing && event.target.matches(':focus-visible')) setExpanded(true)
          }}>
            {children || `暂未记录${label}。`}
          </div>
        </div>
        {overflowing && (
          <button
            type="button"
            className={cx('page-artifact-description-toggle')}
            aria-controls={contentId}
            aria-expanded={expanded}
            aria-label={toggleText + label}
            onClick={toggle}
          >
            {expanded ? <UpOutlined aria-hidden="true" /> : <DownOutlined aria-hidden="true" />}
          </button>
        )}
      </div>
    </div>
  )
}

/** 组合操作保持原顺序，只有明确指定跳转目标的步骤才提供页面入口。 */
function ActionItem({ action, catalog }: { action: Page['actions'][number]; catalog: PageCatalog }): ReactElement {
  return (
    <li>
      {action.name && <strong>{action.name}　</strong>}
      {action.requiresConfirmation && '（需确认）'}
      {action.steps.map(({ text, target, requiresConfirmation }, index) => {
        const page = target && catalog.pages.find((entry) => entry.pageId === target.id && entry.changeStatus !== 'deleted')
        return (
          <Fragment key={index}>
            {index > 0 && ' → '}{requiresConfirmation && '（需确认）'}{text}
            {target && <> → {page && !catalog.outlineLocked ? (
              <button type="button" className={cx('page-artifact-text-link')} onClick={() => catalog.onPageSelect(page)}>
                {target.name}<ArrowUpOutlined aria-hidden="true" />
              </button>
            ) : target.name}</>}
          </Fragment>
        )
      })}
      {action.defaultRoles.length > 0 && <small>（默认授权给{action.defaultRoles.join('、')}）</small>}
    </li>
  )
}

/** 展示本页的产品信息与需求原文，不在页面说明中推断验收结果。 */
export default function PageArtifactDescription({ page, catalog, accessError }: {
  page: Pick<Page, 'goal' | 'informationItems' | 'access' | 'actions' | 'businessRules'>
  catalog: PageCatalog
  accessError?: string
}): ReactElement {
  return (
    <section className={cx('page-artifact-description')} aria-label="页面说明">
      <h3 className={cx('page-artifact-description-heading')}>
        <FileTextOutlined aria-hidden="true" />页面说明
      </h3>
      <div className={cx('page-artifact-description-card')}>
        <DescriptionRow label="页面用途">{page.goal}</DescriptionRow>
        <DescriptionRow label="访问权限">
          {accessError ? <span role="alert">{accessError}</span> : page.access}
        </DescriptionRow>
        <DescriptionRow label="展示内容">
          {page.informationItems.length > 0 && <ul>
            {page.informationItems.map((item) => (
              <li key={item.id}>{informationText(item) || '暂未记录展示内容。'}</li>
            ))}
          </ul>}
        </DescriptionRow>
        <DescriptionRow label="用户操作">
          {page.actions.length > 0 && <ul>
            {page.actions.map((action) => <ActionItem key={action.id} action={action} catalog={catalog} />)}
          </ul>}
        </DescriptionRow>
        <DescriptionRow label="业务规则">
          {page.businessRules.length > 0 && <ul>
            {page.businessRules.map((rule) => (
              <li key={rule.id}>{page.businessRules.length > 1 && <strong>{rule.name}　</strong>}{rule.text}</li>
            ))}
          </ul>}
        </DescriptionRow>
      </div>
    </section>
  )
}
