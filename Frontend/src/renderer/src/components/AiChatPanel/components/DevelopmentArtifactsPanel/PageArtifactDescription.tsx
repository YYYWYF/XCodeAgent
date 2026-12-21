import {
  AimOutlined, ArrowUpOutlined, DownOutlined, FileTextOutlined, InteractionOutlined,
  ProfileOutlined, RightOutlined, SafetyOutlined
} from '@ant-design/icons'
import { Fragment, type ReactElement, type ReactNode } from 'react'
import type { PageArtifactOverview } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import type { ApplicationOutlineProps } from '../ApplicationOutline'
import './PageArtifactDescription.less'

type Page = PageArtifactOverview['page']
type PageCatalog = Pick<ApplicationOutlineProps, 'pages' | 'onPageSelect' | 'outlineLocked'>

/** 原文包含“名称 → 说明”时只强调名称，保留后续步骤及无分隔符的整句。 */
function highlightName(text: string): ReactNode {
  const split = text.indexOf(' → ')
  return split > 0 ? <><strong>{text.slice(0, split)}</strong>{text.slice(split)}</> : text
}

/** 未拆分的信息项在两个字段中保存了同一句话，只展示一次。 */
function informationText(item: Page['informationItems'][number]): ReactNode {
  const label = item.label.trim()
  const description = item.description.trim()
  if (label && description && label !== description) return <><strong>{label}</strong>：{description}</>
  return highlightName(label || description)
}

type DescriptionData = {
  page: Pick<Page, 'goal' | 'informationItems' | 'access' | 'actions' | 'businessRules'>
  accessError?: string
}

/** 概览只显示用途、权限和实际条数，长文与操作链接留在下一级。 */
export function PageArtifactSummary({ page, accessError, onOpen }: DescriptionData & {
  onOpen: () => void
}): ReactElement {
  const access = page.access === '所有访问者，无需登录' ? '无需登录' : page.access
  return (
    <section className={cx('page-artifact-summary')} aria-label="页面摘要">
      <p title={page.goal}>{page.goal || '暂未记录页面用途。'}</p>
      <div className={cx('page-artifact-summary-meta')}>
        <span title={accessError || page.access} role={accessError ? 'alert' : undefined}>
          <SafetyOutlined aria-hidden="true" />{accessError || access || '暂未记录访问权限'}
        </span>
        <span>展示内容 {page.informationItems.length}</span>
        <span>用户操作 {page.actions.length}</span>
        <span>业务规则 {page.businessRules.length}</span>
        <button type="button" className={cx('page-artifact-text-link')} onClick={onOpen}>
          查看完整说明<RightOutlined aria-hidden="true" />
        </button>
      </div>
    </section>
  )
}

/** 用途和权限常显，三组清单默认展示全文，可按组独立收起。 */
function DescriptionRow({ label, icon, count, children }: {
  label: string
  icon: ReactElement
  count?: number
  children: ReactNode
}): ReactElement {
  const content = <div className={cx('page-artifact-purpose', !children && 'page-artifact-description-empty')}>
    {children || `暂未记录${label}。`}
  </div>
  const title = <strong>{icon}{label}</strong>
  if (count === undefined) return <div className={cx('page-artifact-description-fact')}>{title}{content}</div>
  return (
    <details className={cx('page-artifact-description-row')} open>
      <summary>
        {title}
        <span className={cx('page-artifact-description-count')}>{count}</span>
        <DownOutlined aria-hidden="true" />
      </summary>
      {content}
    </details>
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
            {index > 0 && ' → '}{requiresConfirmation && '（需确认）'}{action.name ? text : highlightName(text)}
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
export default function PageArtifactDescription({ page, catalog, accessError }: DescriptionData & {
  catalog: PageCatalog
}): ReactElement {
  return (
    <section className={cx('page-artifact-description')} aria-label="页面说明">
      <div className={cx('page-artifact-description-card')}>
        <DescriptionRow label="页面用途" icon={<AimOutlined />}>{page.goal}</DescriptionRow>
        <DescriptionRow label="访问权限" icon={<SafetyOutlined />}>
          {accessError ? <span role="alert">{accessError}</span> : page.access}
        </DescriptionRow>
        <DescriptionRow label="展示内容" icon={<ProfileOutlined />} count={page.informationItems.length}>
          {page.informationItems.length > 0 && <ul>
            {page.informationItems.map((item) => (
              <li key={item.id}>{informationText(item) || '暂未记录展示内容。'}</li>
            ))}
          </ul>}
        </DescriptionRow>
        <DescriptionRow label="用户操作" icon={<InteractionOutlined />} count={page.actions.length}>
          {page.actions.length > 0 && <ul>
            {page.actions.map((action) => <ActionItem key={action.id} action={action} catalog={catalog} />)}
          </ul>}
        </DescriptionRow>
        <DescriptionRow label="业务规则" icon={<FileTextOutlined />} count={page.businessRules.length}>
          {page.businessRules.length > 0 && <ol>
            {page.businessRules.map((rule) => (
              <li key={rule.id}>{rule.name && <strong>{rule.name}</strong>}{rule.text}</li>
            ))}
          </ol>}
        </DescriptionRow>
      </div>
    </section>
  )
}
