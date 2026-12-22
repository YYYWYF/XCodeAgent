import { CheckCircleOutlined, ClockCircleOutlined, CloseCircleOutlined, LoadingOutlined } from '@ant-design/icons'
import { Tooltip } from 'antd'
import { useState, type ReactElement, type ReactNode } from 'react'
import { developmentProcessDetail, type DevelopmentProcessSnapshot } from '../../../../service/developmentProcess'
import { cx } from '../../../../utils'
import { executionTaskGroup } from '../WorkflowRunCard/buildExecutionPresentation'
import TestChecklist from '../ProcessSteps/TestChecklist'
import './PageDevelopmentProcess.less'

const LABELS: Record<string, string> = {
  pending: '待执行', running: '执行中', generating: '生成中', validating: '校验中',
  candidate_ready: '已就绪', not_required: '无需生成', completed: '已完成',
  failed: '失败', round_exhausted: '本轮尝试结束', aborted: '已停止',
  already_satisfied: '已满足', skipped: '已跳过', blocked: '等待依赖'
}
const DONE = new Set(['candidate_ready', 'not_required', 'completed', 'already_satisfied'])
const ACTIVE = new Set(['running', 'generating', 'validating'])

/** 根据真实离散状态画图标，等待和跳过不会被误画为执行成功。 */
function statusIcon(status: string): ReactElement {
  if (ACTIVE.has(status)) return <LoadingOutlined />
  if (DONE.has(status)) return <CheckCircleOutlined />
  if (status === 'failed' || status === 'round_exhausted') return <CloseCircleOutlined />
  return <ClockCircleOutlined />
}

/** 路径只占一行，悬停时仅为被截断的操作提供完整说明。 */
function ProcessOperation({ text }: { text: string }): ReactElement {
  const [overflow, setOverflow] = useState(false)
  return <Tooltip title={overflow ? text : null}>
    <p className={cx('page-development-process-operation')}
      onMouseEnter={({ currentTarget }) => setOverflow(currentTarget.scrollWidth > currentTarget.clientWidth)}>
      {text}
    </p>
  </Tooltip>
}

/** 在步骤条内展示当前节点现场；数据清空后整个组件立即卸载，不保留隐藏历史。 */
export default function PageDevelopmentProcess({ process, actions, workspaceRoot }: {
  process: DevelopmentProcessSnapshot; actions?: ReactNode; workspaceRoot?: string
}): ReactElement {
  const planning = process.stage === 'planning'
  const failed = process.rows.some((row) => row.status === 'failed') && !process.rows.some((row) => ACTIVE.has(row.status))
  const testing = process.stage === 'unit_test'
  // 与右侧使用相同的正式归属规则，待执行和已结束任务也保留在本轮列表中。
  const groups = planning ? [{ key: 'planning', title: '', rows: process.rows }] : [
    { key: 'frontend', title: '前端任务' },
    { key: 'backend', title: '后端任务' },
    { key: 'other', title: '其他任务' }
  ].map((group) => ({ ...group, rows: process.rows.filter((row) => executionTaskGroup(row) === group.key) }))
    .filter((group) => group.rows.length > 0)
  const recent = process.recent.slice(-3)
  return <section className={cx('page-development-process')} aria-label="当前开发过程">
    {!testing && <p className={cx('page-development-eyebrow')}>当前步骤 · {planning ? '生成任务' : '代码开发'}</p>}
    <header>
      {testing ? <p className={cx('page-development-eyebrow')}>当前步骤 · 单元测试</p>
        : <h3>{failed ? <CloseCircleOutlined /> : <LoadingOutlined />}{process.message || (planning ? '正在生成开发任务' : '正在执行开发任务')}</h3>}
      <div className={cx('page-development-process-actions')}>
        <span className={cx('page-development-process-badge')}>{failed ? '失败' : testing ? '测试中' : planning ? '生成中' : '开发中'}</span>
        {actions}
      </div>
    </header>
    {process.summary && <p className={cx('page-development-process-summary')}>{process.summary}</p>}
    {testing && process.checks?.length ? <TestChecklist checks={process.checks} workspaceRoot={workspaceRoot} /> : process.rows.length > 0 ? groups.map((group) => <div key={group.key} className={cx('page-development-process-group')}>
      {group.title && <h4>{group.title}<span>{group.rows.length} 项</span></h4>}
      <ul className={cx('page-development-process-items')}>
      {group.rows.map((row) => <li key={row.id} className={cx(ACTIVE.has(row.status) && 'active', DONE.has(row.status) && 'done',
        (row.status === 'failed' || row.status === 'round_exhausted') && 'failed')}>
        <span className={cx('page-development-process-icon')}>{statusIcon(row.status)}</span>
        <div><strong>{row.title}</strong>
          {row.path ? <ProcessOperation text={developmentProcessDetail(row)} /> : row.detail && <p>{row.detail}</p>}
        </div>
        <small>{LABELS[row.status] || '等待更新'}</small>
      </li>)}
      </ul>
    </div>) : <p className={cx('page-development-process-placeholder')}>正在等待本次执行的详细进度…</p>}
    {recent.length > 0 && <div className={cx('page-development-process-recent')}>
      <span>最近过程</span>
      <ol>{recent.map((item) => <li key={item.id}>
        <time>{new Date(item.time).toLocaleTimeString('zh-CN', { hour12: false })}</time>
        <span>{item.message}</span>
      </li>)}</ol>
    </div>}
    {process.recent.length > 3 && <details className={cx('page-development-process-details')}>
      <summary>展开本次过程（最近 {process.recent.length} 条）</summary>
      <ol>{process.recent.map((item) => <li key={item.id}>
        <time>{new Date(item.time).toLocaleTimeString('zh-CN', { hour12: false })}</time>{item.message}
      </li>)}</ol>
    </details>}
  </section>
}
