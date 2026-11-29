import { DownOutlined, ExclamationCircleOutlined, UpOutlined } from '@ant-design/icons'
import type { ReactElement } from 'react'
import { useState } from 'react'
import type { EntityFieldDifference } from '../../../service/entityTables'
import { cx } from '../../../utils'
import './EntityFieldDifferences.less'

type Props = {
  differences: EntityFieldDifference[]
  description: string
  title?: string
}

/** 在模拟数据表和建表 DDL 中直接列出缺少、多余的字段。 */
export default function EntityFieldDifferences({ differences, description, title = '结构差异' }: Props): ReactElement {
  const [expanded, setExpanded] = useState(false)
  return (
    <section className={cx('entity-field-differences')} aria-label="结构差异">
      <header className={cx('entity-field-differences-header')}>
        <div className={cx('entity-field-differences-summary')} role="status">
          <span className={cx('entity-field-differences-icon')} aria-hidden="true"><ExclamationCircleOutlined /></span>
          <div>
            <div className={cx('entity-field-differences-title')}>
              <strong>{title}</strong>
              <span className={cx('entity-field-differences-count')}>{differences.length} 处</span>
              <span className={cx('entity-field-differences-description')}>{description}</span>
            </div>
          </div>
        </div>
        <button type="button" className={cx('entity-field-differences-toggle')}
          aria-expanded={expanded} aria-label={expanded ? '收起差异' : '展开差异'}
          onClick={() => setExpanded(!expanded)}>{expanded ? <UpOutlined /> : <DownOutlined />}</button>
      </header>
      {expanded ? <EntityFieldDifferenceGroups differences={differences} /> : null}
    </section>
  )
}

/** 按缺少和多余分组展示字段，保持两个对比入口的样式一致。 */
export function EntityFieldDifferenceGroups({ differences }: { differences: EntityFieldDifference[] }): ReactElement {
  return <div className={cx('entity-field-difference-groups')}>
    {(['missing', 'extra'] as const).map((kind) => {
      const fields = differences.filter((item) => item.kind === kind)
      return fields.length ? <div className={cx('entity-field-difference-group')} data-kind={kind} key={kind}>
        <div className={cx('entity-field-difference-group-label')}>
          <strong>{kind === 'missing' ? '缺少字段' : '多余字段'}</strong>
          <span>{fields.length} 处</span>
          {kind === 'extra' ? <small className={cx('entity-field-difference-note')}>可忽略</small> : null}
        </div>
        <div className={cx('entity-field-difference-names')}>
          {fields.map(({ name }) => <code key={name}>{name}</code>)}
        </div>
      </div> : null
    })}
  </div>
}
