import hljs from 'highlight.js/lib/core'
import sql from 'highlight.js/lib/languages/sql'
import { useMemo } from 'react'
import type { ReactElement, ReactNode } from 'react'
import { cx } from '../../../utils'
import './EntitySqlBlock.less'

hljs.registerLanguage('sql', sql)

/** 展示带行号的实体 SQL，由高亮库转义原文并标记语法。 */
export default function EntitySqlBlock({ text, title, action }: {
  text: string; title: string; action?: ReactNode
}): ReactElement {
  const lines = useMemo(
    () => text.split('\n').map((line) => hljs.highlight(line, { language: 'sql' }).value),
    [text]
  )
  return (
    <div className={cx('entity-sql-block')}>
      <div className={cx('entity-sql-scroll')}>
        <ol className={cx('entity-sql-lines')} aria-label={title}>
          {lines.map((line, index) => <li key={index}><code dangerouslySetInnerHTML={{ __html: line || ' ' }} /></li>)}
        </ol>
      </div>
      {action ? <div className={cx('entity-sql-action')}>{action}</div> : null}
    </div>
  )
}
