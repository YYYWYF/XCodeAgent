import { CaretDownOutlined, FileTextOutlined, FolderOutlined } from '@ant-design/icons'
import { Tooltip } from 'antd'
import { createContext, useContext, useState, type ReactElement } from 'react'
import type { WorkflowRunPayload } from '../../../../typings'
import { readPlanningInputs, technicalPlanningGate, type PlanningInputs } from '../../../../service/technicalPlanningConfiguration'
import { cx } from '../../../../utils'
import { asRecord, recordItems } from '../DocPanel/TechnicalPlanDocPanelData'
import { contractListView } from '../TechnicalPlanningWorkspace/planningBatch'
import './DevelopmentStatusDot.less'

type Focus = { name: string; pageId: string }
type QuestionStatus = { thread: string; problems: Map<string, string> }
type Navigation = {
  problems?: Map<string, string>
  reportQuestions?: (status: QuestionStatus) => void
  inputs?: PlanningInputs
  baselineNames?: Set<string>
  focus?: Focus
  open: (focus?: Focus) => void
}

export const PlanningContractContext = createContext<Navigation | undefined>(undefined)

/** 从已确认清单投影产物，切换线程或重新确认清单时丢弃失效选择。 */
export function usePlanningContracts(workflow?: WorkflowRunPayload, selected?: boolean): Navigation {
  const gate = technicalPlanningGate(workflow)
  const inputs = gate ? gate.reachedStep >= 3 ? gate.inputs : undefined
    : readPlanningInputs(workflow?.state?.technical_planning_inputs)
  const [questions, reportQuestions] = useState<QuestionStatus>()
  const [choice, setChoice] = useState<{ thread?: string; focus?: Focus }>()
  const focus = selected && choice?.thread === workflow?.threadId ? choice?.focus : undefined
  const baseline = asRecord(workflow?.state?.technical_plan_baseline)
  const baselineNames = new Set(recordItems(baseline.api_contracts).flatMap(group =>
    recordItems(group.endpoints).map(endpoint => String(endpoint.name ?? ''))))
  const problems = questions && questions.thread === workflow?.threadId ? questions.problems : undefined
  return { inputs, baselineNames, problems, reportQuestions, focus: focus && inputs?.items?.some(row => row.name === focus.name && row.pageId === focus.pageId)
    ? focus : undefined, open: next => setChoice({ thread: workflow?.threadId, focus: next }) }
}

/** 按页面列出接口，跨页共用的契约只在总进度中计一次。 */
export default function PlanningContractOutline({ query, onSelect }: { query: string; onSelect: () => void }): ReactElement | null {
  const navigation = useContext(PlanningContractContext)
  const [expanded, setExpanded] = useState(true)
  const [collapsed, setCollapsed] = useState(new Set<string>())
  const inputs = navigation?.inputs
  if (!inputs?.items?.length || !navigation) return null
  const names = new Set(inputs.items.map(item => item.name))
  const confirmed = new Set(Object.keys(inputs.contracts || {}).filter(name => !navigation.problems?.has(name)))
  const keyword = query.trim().toLocaleLowerCase()
  const pages = new Map(inputs.pages.map(page => [page.pageId, page.name]))
  const groups = Array.from(contractListView(inputs.items), ([pageId, indexes]) => {
    const title = pages.get(pageId) || '独立接口'
    const visible = title.toLocaleLowerCase().includes(keyword) ? indexes
      : indexes.filter(i => inputs.items[i].name.toLocaleLowerCase().includes(keyword))
    const done = indexes.filter(i => confirmed.has(inputs.items[i].name)).length
    return { pageId, title, visible, done, total: indexes.length }
  }).filter(group => group.visible.length)

  /** 只切换当前页面，保留其他页面的展开状态。 */
  function togglePage(pageId: string): void {
    setCollapsed(previous => {
      const next = new Set(previous)
      if (next.has(pageId)) next.delete(pageId)
      else next.add(pageId)
      return next
    })
  }

  /** 状态通过右侧圆点与悬停提示表达，名称过长时保留完整的无障碍标签。 */
  const renderItem = (index: number): ReactElement => {
    const { name, pageId } = inputs.items[index]
    const selected = navigation.focus?.name === name && navigation.focus.pageId === pageId
    const done = confirmed.has(name)
    const bound = inputs.sources?.[index]
    const status = navigation.problems?.get(name) ?? (done ? '已完成' : inputs.pendingUpdates?.includes(name) ? '待更新' : bound ? '待生成契约' : '待配置来源')
    const change = done ? inputs.contracts?.[name]?.group.endpoints[0]?._change_status : undefined
    const added = change ? change === 'added' : !navigation.baselineNames?.has(name)
    const label = name + ' · ' + status
    return <Tooltip key={name} trigger={['hover', 'focus']} placement="right" mouseEnterDelay={0.35}
      overlayClassName={cx('api-hover-tooltip')} title={label}>
      <button type="button" className={cx('document-row', selected && 'selected')}
        aria-current={selected ? 'page' : undefined} aria-label={added ? label + ' · 新增' : label}
        onClick={() => { navigation.open({ name, pageId }); onSelect() }}>
        <span className={cx('contract-braces')} aria-hidden="true">{'{ }'}</span>
        <span className={cx('contract-outline-name')}>{name}</span>
        {added && <span className={cx('contract-added')}>新增</span>}
        <span aria-hidden="true" className={cx('development-status-dot')}
          data-status={done ? 'completed' : bound ? 'changed' : 'pending'} />
      </button>
    </Tooltip>
  }

  return <section className={cx('outline-section', 'contract-outline')}>
    <button type="button" className={cx('outline-section-heading')} aria-expanded={expanded}
      onClick={() => setExpanded(current => !current)}>
      <CaretDownOutlined className={cx(!expanded && 'collapsed')} />
      <FolderOutlined /><span>接口</span>
      <span className={cx('development-count')}>{[...names].filter(name => confirmed.has(name)).length} / {names.size}</span>
    </button>
    {expanded && <>
      {groups.map(({ pageId, title, visible, done, total }) => {
        const closed = collapsed.has(pageId)
        return <div key={pageId}>
          <button type="button" className={cx('api-group-title')} aria-expanded={!closed}
            title={title} onClick={() => togglePage(pageId)}>
            <CaretDownOutlined className={cx(closed && 'collapsed')} />
            <FileTextOutlined /><span className={cx('contract-outline-name')}>{title}</span>
            <span className={cx('development-count')}>{done} / {total}</span>
          </button>
          {!closed && visible.map(renderItem)}
        </div>
      })}
      {!groups.length && <div className={cx('outline-empty')}>没有匹配的接口</div>}
    </>}
  </section>
}
