import {
  CheckOutlined,
  ClockCircleOutlined,
  CodeOutlined,
  DownOutlined,
  ExclamationCircleOutlined,
  LoadingOutlined,
  PlayCircleOutlined,
  TableOutlined,
  UpOutlined
} from '@ant-design/icons'
import { Button } from 'antd'
import type { ReactElement } from 'react'
import { useState } from 'react'
import type { EntityFieldDifference } from '../../../../service/entityTables'
import type { DevelopmentPlanningEntityOption } from '../../../../typings'
import { cx } from '../../../../utils'
import EntityFieldDifferences, { EntityFieldDifferenceGroups } from '../EntityFieldDifferences'
import type useEntityTable from './useEntityTable'
import type { EntityTableColumn } from './useEntityTable'

type State = ReturnType<typeof useEntityTable>
type EntityFields = NonNullable<DevelopmentPlanningEntityOption['fields']>
type Props = { state: State; entityFields: EntityFields; onReviewDdl: () => void }
const TITLES = {
  SYNCED: '结构一致', NOT_CREATED: '尚未建表',
  STRUCTURE_MISMATCH: '结构差异', TABLE_CONFLICT: '表名冲突'
}
const DESCRIPTIONS = {
  SYNCED: '数据表结构与已确认的 DDL 一致', NOT_CREATED: '按已确认的 DDL 创建数据表',
  STRUCTURE_MISMATCH: '数据表结构与已确认的 DDL 存在差异，请核对后选择变更方式。', TABLE_CONFLICT: '当前表名存在冲突，请核对后刷新结果'
}

/** 按字段标识找出数据表相对实体设计缺少和多余的字段。 */
function compareEntityFields(fields: EntityFields, columns: EntityTableColumn[]): EntityFieldDifference[] {
  if (!fields.length || !columns.length) return []
  const designedNames = new Set(fields.map((field) => field.name))
  const actualNames = new Set(columns.map((column) => column.name))
  return [
    ...fields.filter(({ name }) => !actualNames.has(name)).map(({ name }) => ({ kind: 'missing' as const, name })),
    ...columns.filter(({ name }) => !designedNames.has(name)).map(({ name }) => ({ kind: 'extra' as const, name }))
  ]
}

/** 将服务返回的结构属性映射为易读名称，未知属性保留原始标识。 */
function describeDifference(category: string, target: string): { name: string; type: string } {
  if (category !== 'ATTRIBUTE') {
    const labels: Record<string, string> = { INDEX: '索引', FOREIGN_KEY: '外键' }
    return { name: target, type: labels[category] || category }
  }
  const separator = target.lastIndexOf('.')
  const attribute = separator < 0 ? target : target.slice(separator + 1)
  const labels: Record<string, string> = {
    type: '字段类型', nullable: '是否可空', default: '默认值', autoIncrement: '自增',
    onUpdate: '更新规则', charset: '字符集', collation: '排序规则'
  }
  return { name: separator < 0 ? target : target.slice(0, separator), type: labels[attribute] || attribute }
}

/** 可空性变化导致 NULL 与 NONE 的推导差异时，只展示可空性，避免重复提示。 */
function visibleStructureDifferences<T extends { category: string; target: string; expected?: string | null; actual?: string | null }>(items: T[]): T[] {
  return items.filter((item) => {
    if (item.category !== 'ATTRIBUTE' || !item.target.endsWith('.default')) return true
    const inferred = (item.expected === 'NONE' && item.actual === 'NULL') || (item.expected === 'NULL' && item.actual === 'NONE')
    if (!inferred) return true
    const nullableTarget = `${item.target.slice(0, -'.default'.length)}.nullable`
    return !items.some((other) => other.category === 'ATTRIBUTE' && other.target === nullableTarget
      && ((other.expected === 'true' && other.actual === 'false') || (other.expected === 'false' && other.actual === 'true')))
  })
}

/** 将已确认结构、运行中及未知结果投影到同一状态栏，明确区分受理与成功。 */
export default function EntityTableStatus({ state, entityFields, onReviewDdl }: Props): ReactElement {
  const [targetExpanded, setTargetExpanded] = useState(false)
  const { data, columns, busyAction, tableLoading, error, issue, mustRefresh, autoRefreshScheduled } = state
  const preview = data?.preview
  const table = data?.readiness?.tables.find((item) => item.tableName === preview?.tableName)
  const running = [data?.operation?.status, data?.receipt?.status, data?.readiness?.operationStatus].includes('RUNNING')
  const knownTable = table && ['SYNCED', 'STRUCTURE_MISMATCH'].includes(table.status)
  const canRebuild = Boolean(knownTable)
  const requiresDdl = Boolean(preview?.ddlIssue || issue?.action === 'review_ddl')
  const hasMismatch = table?.status === 'STRUCTURE_MISMATCH'
  const targetDifferences = visibleStructureDifferences(table?.differences || [])
  const targetFields: EntityFieldDifference[] = targetDifferences.filter((item) => item.category === 'COLUMN').map((item) => ({
    kind: item.actual === '缺失' ? 'missing' : 'extra', name: item.target
  }))
  const structureDifferences = targetDifferences.filter((item) => item.category !== 'COLUMN')
  let differences: EntityFieldDifference[] = []
  if (!tableLoading && !running && !mustRefresh) {
    if (data?.tablePresence === 'PRESENT' || knownTable) differences = compareEntityFields(entityFields, columns)
  }
  let title = table ? TITLES[table.status] : '当前结构未检查'
  let description = table ? DESCRIPTIONS[table.status] : '请刷新结果，确认当前数据表状态'
  let tone = table?.status === 'SYNCED' ? 'success' : table?.status === 'NOT_CREATED' ? 'neutral' : 'warning'
  if (tableLoading) {
    if (busyAction === 'execute_upgrade') {
      title = '正在提交保留数据升级'
      description = '正在提交操作，请等待受理结果'
    } else {
      title = busyAction === 'execute' ? '正在创建数据表' : busyAction === 'rebuild' ? '正在重建数据表' : '正在读取数据表状态'
      description = busyAction === 'execute' || busyAction === 'rebuild' ? '正在提交操作，请等待受理结果' : '正在读取当前实体的结构检查结果'
    }
    tone = 'busy'
  } else if (running || mustRefresh) {
    title = running ? '数据表操作执行中' : '执行结果待确认'
    description = autoRefreshScheduled ? '已受理，将于 10 秒后自动刷新一次' : '请刷新原操作结果，确认完成后再进行操作'
    tone = 'warning'
  } else if (requiresDdl) {
    if (data?.tablePresence === 'PRESENT') {
      if (differences.length) {
        description = '请先确认当前版本 DDL，再选择变更方式。'
      } else {
        title = '数据表已存在'
        description = '当前版本 DDL 待确认。确认后可比对实际结构并选择变更方式。'
      }
    } else if (data?.tablePresence === 'NOT_LISTED') {
      title = '当前应用未查到该表'
      description = '请先确认当前版本 DDL，再查看可用的建表操作。'
    } else {
      title = '数据表状态待核对'
      description = '可以刷新表状态。创建或变更数据表前，请先确认当前版本 DDL。'
    }
  } else if (error && !table) {
    title = '操作未完成'
    description = '请查看错误提示并刷新结果'
    tone = 'danger'
  }
  const actions = (
    <div className={cx('entity-table-actions')}>
      {requiresDdl ? <Button type="primary" icon={<CodeOutlined />} onClick={onReviewDdl}>去确认 DDL</Button> : null}
      {!requiresDdl && !knownTable && !canRebuild && table?.status !== 'TABLE_CONFLICT' ? <Button
        type="primary" icon={<PlayCircleOutlined />}
        disabled={state.loading || mustRefresh || !preview || table?.status !== 'NOT_CREATED'}
        onClick={() => state.beginConfirmation('execute')}
      >创建表</Button> : null}
    </div>
  )
  return (
    <>
      {differences.length ? (
        <EntityFieldDifferences title="与实体的差异" differences={differences} description="数据表字段与实体字段设计对比。" />
      ) : null}
      {hasMismatch && !tableLoading && !running && !mustRefresh && !requiresDdl ? (
        <section className={cx('entity-field-differences')} aria-label="与目标建表语句的差异">
          <header className={cx('entity-field-differences-header')}>
            <div className={cx('entity-field-differences-summary')} role="status">
              <span className={cx('entity-field-differences-icon')} aria-hidden="true"><ExclamationCircleOutlined /></span>
              <div className={cx('entity-field-differences-title')}>
                <strong>与目标建表语句的差异</strong>
                <span className={cx('entity-field-differences-count')}>{targetDifferences.length} 处</span>
                <span className={cx('entity-field-differences-description')}>数据表结构与已保存的目标建表语句对比。</span>
              </div>
            </div>
            <button type="button" className={cx('entity-field-differences-toggle')} aria-expanded={targetExpanded}
              aria-label={targetExpanded ? '收起差异' : '展开差异'}
              onClick={() => setTargetExpanded(!targetExpanded)}>{targetExpanded ? <UpOutlined /> : <DownOutlined />}</button>
          </header>
          {targetExpanded ? targetDifferences.length ? <>
            <EntityFieldDifferenceGroups differences={targetFields} />
            {structureDifferences.length ? <div className={cx('entity-field-difference-types')}>
              <div className={cx('entity-field-difference-types-title')}><strong>结构差异</strong><span>{structureDifferences.length} 处</span></div>
              <div className={cx('entity-field-difference-table-wrap')}><table>
                <thead><tr><th>对象</th><th>差异类型</th><th>当前结构（数据表）</th><th>目标结构（建表语句）</th></tr></thead>
                <tbody>{structureDifferences.map((item, index) => {
                  const detail = describeDifference(item.category, item.target)
                  return <tr key={`${item.category}:${item.target}:${index}`}>
                    <td><code>{detail.name}</code></td><td>{detail.type}</td><td><code>{item.actual ?? '未指定'}</code></td><td><code>{item.expected ?? '未指定'}</code></td>
                  </tr>
                })}</tbody>
              </table></div>
            </div> : null}
          </> : <p>未返回差异明细，请刷新结果。</p> : null}
        </section>
      ) : null}
      {!differences.length && (!hasMismatch || tableLoading || running || mustRefresh || requiresDdl) ? (
        <section className={cx('entity-table-status')} data-tone={tone} aria-label="建表状态与结构检查">
          <div className={cx('entity-table-status-row')}>
            <div className={cx('entity-table-status-copy')} role="status" aria-live="polite">
              <span className={cx('entity-table-status-icon')}>
                {tableLoading ? <LoadingOutlined /> : running || mustRefresh ? <ClockCircleOutlined /> : tone === 'success' ? <CheckOutlined /> : tone === 'neutral' ? <TableOutlined /> : <ExclamationCircleOutlined />}
              </span>
              <div><strong>{title}</strong><span>{description}</span></div>
            </div>
          </div>
        </section>
      ) : null}
      {actions}
    </>
  )
}
