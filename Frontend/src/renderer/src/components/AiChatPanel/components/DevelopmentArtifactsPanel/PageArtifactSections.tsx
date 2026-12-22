import { Alert, Button, Input } from 'antd'
import { ArrowUpOutlined, AuditOutlined, CheckCircleOutlined, DatabaseOutlined, DownOutlined, SearchOutlined } from '@ant-design/icons'
import { useEffect, useId, useRef, useState, type ReactElement, type ReactNode } from 'react'
import type { DevelopmentProcessTarget } from '../../../../service/developmentProcess'
import type { PageArtifactOverview, PageDevelopmentRuntime } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import { useDevelopmentProcess } from '../../hooks/useDevelopmentProcess'
import type { ApplicationOutlineProps } from '../ApplicationOutline'
import { hasVerificationResult, verificationStatus } from './verificationStatus'
import './PageArtifactSections.less'

const acceptanceFilters = [
  'all', 'pending', 'running', 'repairing', 'rechecking', 'failed', 'conflict', 'review', 'passed', 'deferred', 'skipped'
] as const
type AcceptanceFilter = typeof acceptanceFilters[number]

/** 汇总本页关联功能，暂缓和其他页验收的条目不受本页跳过操作影响。 */
export function PageAcceptanceCriteria({ criteria, processTarget, flow, runtime }: {
  criteria: PageArtifactOverview['page']['acceptanceCriteria']
  processTarget: DevelopmentProcessTarget
  flow?: PageArtifactOverview['flow']
  runtime?: PageDevelopmentRuntime
}): ReactElement {
  const [expanded, setExpanded] = useState(true)
  const [filter, setFilter] = useState<AcceptanceFilter>('all')
  const [query, setQuery] = useState('')
  const tableRef = useRef<HTMLDivElement>(null)
  const listId = useId()
  const process = useDevelopmentProcess(processTarget)
  const stage = process?.stage ?? runtime?.stage
  // 重新开发或开始重验时整批切换，不能用旧报告补齐本轮尚无结论的行。
  const showSaved = !stage || stage === 'unit_test' || stage === 'completed'
  const skipped = showSaved && flow?.verificationSkipped
  const report = showSaved && flow?.verification?.pageId === processTarget.targetId ? flow.verification : undefined
  const source = process?.verification?.rows ?? report?.rows.filter((row) => hasVerificationResult(row.status))
  const statuses = new Map(source?.map((row) => [row.id, row]))
  const rows = criteria.map(({ id, title, waitingFor, verificationPage, result }, index) => {
    const waiting = waitingFor?.length && !statuses.has(id)
    const elsewhere = verificationPage && showSaved && !statuses.has(id)
    return {
      id, title, number: String(index + 1).padStart(2, '0'),
      note: waiting ? `等待${waitingFor.join('、')}完成代码开发` : elsewhere ? `由「${verificationPage}」验收`
        : statuses.get(id)?.unitEvidence ?? '',
      status: waiting ? 'deferred' : elsewhere ? result ?? 'pending' : skipped ? 'skipped' : statuses.get(id)?.status ?? 'pending'
    } as const
  })
  // 统计与序号一律来自完整清单，筛选只改变表格中的可见行。
  const counts = new Map<AcceptanceFilter, number>([['all', rows.length]])
  for (const { status } of rows) counts.set(status, (counts.get(status) ?? 0) + 1)
  const checked = rows.filter((row) => hasVerificationResult(row.status)).length
  const passed = counts.get('passed') ?? 0
  const deferred = counts.get('deferred') ?? 0
  const available = rows.length - deferred
  const keyword = query.trim().toLowerCase()
  const visible = rows.filter((row) => (filter === 'all' || row.status === filter) &&
    (!keyword || row.title.toLowerCase().includes(keyword) || row.note.toLowerCase().includes(keyword)))
  // 切换筛选条件时回到首条匹配项，实时验收进度刷新时保留阅读位置。
  useEffect(() => {
    if (tableRef.current) tableRef.current.scrollTop = 0
  }, [filter, keyword])
  return (
    <section aria-label="验收标准" className={cx('page-acceptance')}>
      <h3>
        <button type="button" aria-expanded={expanded} aria-controls={listId}
          onClick={() => setExpanded(!expanded)}>
          <AuditOutlined className={cx('page-artifact-section-icon')} aria-hidden="true" />
          验收标准 <small>{rows.length}</small>
          {rows.length > 0 && <span className={cx('page-acceptance-summary')}>
            {deferred > 0 && <span>暂缓 {deferred} 项</span>}
            {available > 0 && (rows.every((row) => row.status === 'skipped' || row.status === 'deferred')
              ? '已跳过' : <>
                <progress aria-hidden="true" max={available} value={checked} />
                <span>已验收 {checked}/{available}</span>
                <span>已通过 {passed}/{available}</span>
              </>)}
          </span>}
          <DownOutlined rotate={expanded ? 180 : 0} aria-hidden="true" />
        </button>
      </h3>
      <div id={listId} hidden={!expanded}>
        {expanded && (rows.length ? <>
          <div className={cx('page-acceptance-filters')}>
            <div role="group" aria-label="按验收状态筛选">
              {acceptanceFilters.map((value) => {
                const count = counts.get(value) ?? 0
                // 验收中状态会变化，保留当前选项，避免进度刷新后筛选条件突然消失。
                if (!count && value !== filter) return null
                return <button type="button" key={value} aria-pressed={filter === value}
                  onClick={() => setFilter(value)}>
                  {value === 'all' ? '全部' : verificationStatus[value].label} <span>{count}</span>
                </button>
              })}
            </div>
            <Input allowClear prefix={<SearchOutlined aria-hidden />} value={query}
              aria-label="搜索验收项或关联页面" placeholder="搜索验收项或关联页面"
              onChange={(event) => setQuery(event.target.value)} />
          </div>
          <div className={cx('page-artifact-task-table-container')} ref={tableRef}
            role="region" aria-label="验收标准列表" tabIndex={0}>
            <table className={cx('page-artifact-task-table')} aria-label="页面验收标准">
              <thead><tr><th scope="col">序号</th><th scope="col">验收项</th><th scope="col">验收状态</th></tr></thead>
              <tbody>
                {visible.map(({ id, title, status, note, number }) => {
                  const { icon, label } = verificationStatus[status]
                  const Icon = status === 'passed' ? CheckCircleOutlined : icon
                  return <tr key={id} data-status={status}>
                    <td><span>{number}</span></td>
                    <td>{title}{note && <div className={cx('page-acceptance-note')}>{note}</div>}</td>
                    <td><span className={cx('page-acceptance-status')}><Icon aria-hidden />{label}</span></td>
                  </tr>
                })}
                {!visible.length && <tr><td colSpan={3} className={cx('page-artifact-task-empty')}>
                  没有符合筛选条件的验收项
                </td></tr>}
              </tbody>
            </table>
          </div>
        </> : <p className={cx('page-artifact-empty')}>暂无关联的验收标准。</p>)}
      </div>
    </section>
  )
}

/** 关联项名称沿用目录跳转，展开说明与跳转使用独立按钮。 */
export function PageRelationRow({ icon, title, children }: {
  icon: ReactElement
  title: string
  children: ReactNode
}): ReactElement {
  return (
    <div className={cx('page-relation-row')}>
      <h3>{icon}{title}</h3>
      {children}
    </div>
  )
}

/** 只允许打开当前目录中仍可访问的实体，避免点击失效记录。 */
export function PageRelatedEntities({ entities, catalog, error, onReload }: {
  entities: PageArtifactOverview['entities']
  catalog: Pick<ApplicationOutlineProps, 'entities' | 'onEntitySelect'>
  error?: string
  onReload: () => void
}): ReactElement {
  return (
    <section aria-label="关联实体">
      <PageRelationRow icon={<DatabaseOutlined aria-hidden="true" />}
        title={error ? '关联实体' : '关联实体 · ' + entities.length}>
        {error ? <Alert type="warning" showIcon message={error}
          action={<Button onClick={onReload}>重试</Button>} /> : entities.length ? entities.map(({ id, name }) => {
          const entity = catalog.entities.find((entry) => entry.id === id && entry.changeStatus !== 'deleted')
          return entity ? (
            <button type="button" key={id} className={cx('page-artifact-text-link')}
              onClick={() => catalog.onEntitySelect(entity)}>
              {name}<ArrowUpOutlined aria-hidden="true" />
            </button>
          ) : <span key={id}>{name}（目录中不可用）</span>
        }) : <span>关联接口分组未声明实体。</span>}
      </PageRelationRow>
    </section>
  )
}
