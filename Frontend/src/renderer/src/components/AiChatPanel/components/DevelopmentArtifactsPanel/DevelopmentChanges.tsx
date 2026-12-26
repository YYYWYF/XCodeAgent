import { EditOutlined } from '@ant-design/icons'
import { Button } from 'antd'
import { useState, type ReactElement } from 'react'
import type { PageDevelopmentFlow } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import { modificationReason } from './pageDevelopmentFlowLabels'
import './DevelopmentChanges.less'

type Props = {
  subject: '页面' | '接口'
  changes: PageDevelopmentFlow['changes']
  reason?: string | null
  disabledReason?: string
  submitting?: boolean
  onAction: () => void
}

/** 在上次完成进度下解释本轮差异，仍由原来的开发入口处理点击和确认。 */
export default function DevelopmentChanges({
  subject, changes = [], reason, disabledReason, submitting, onAction
}: Props): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const visible = expanded ? changes : changes.slice(0, 3)
  return (
    <section className={cx('development-changes')} aria-live="polite">
      <div className={cx('development-change-summary')}>
        <h3><EditOutlined aria-hidden="true" />当前{subject}{changes.length ? `有 ${changes.length} 项变更` : '要求已变更'}</h3>
        {visible.length ? (
          <ul>
            {visible.map(({ label, before, after }, index) => (
              <li key={index}>
                <span>{label}</span>
                {before && <code>{before}</code>}
                {before && after && <span aria-label="变更为">→</span>}
                {after && <code className={cx('change-after')}>{after}</code>}
              </li>
            ))}
          </ul>
        ) : <p>{modificationReason(reason) || '当前开发要求与上次完成时不同，暂时无法列出具体差异。'}</p>}
        {changes.length > 3 && (
          <button type="button" className={cx('page-artifact-text-link')} aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}>{expanded ? '收起变更' : `展开其余 ${changes.length - 3} 项`}</button>
        )}
        <p>确认计划后，将在现有代码上按需修改，保留已符合要求的部分。</p>
        {disabledReason && <p>{disabledReason}</p>}
      </div>
      <Button type="primary" disabled={Boolean(disabledReason) || submitting} loading={submitting}
        onClick={onAction}>开始修改</Button>
    </section>
  )
}
