import { useEffect, useState, type ReactElement } from 'react'
import { Button } from 'antd'
import {
  ArrowRightOutlined, ClockCircleOutlined, CodeOutlined,
  DownOutlined, FilterOutlined, LoadingOutlined, ProfileOutlined, QuestionCircleFilled, ReloadOutlined, RightOutlined
} from '@ant-design/icons'
import type { VerificationEvidence, VerificationRow } from '../../../../service/pageArtifacts'
import { readWorkspaceFile } from '../../../../service/workspaceTools'
import { cx } from '../../../../utils'
import { hasVerificationResult, verificationStatus } from './verificationStatus'
import RetryAdviceControls from '../RetryAdviceControls'
import './FeatureVerification.less'

type ReviewActions = {
  onRerun: (advice?: string) => void
  onConfirm?: () => void
  disabledReason?: string
  submitting?: boolean
}

/** 使用本次验收开始时间，仅在实际运行时刷新计时。 */
function Elapsed({ startedAt, elapsedMs }: { startedAt?: number; elapsedMs?: number }): ReactElement {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (startedAt === undefined) return
    const timer = globalThis.setInterval(() => setNow(Date.now()), 1000)
    return () => globalThis.clearInterval(timer)
  }, [startedAt])
  const seconds = Math.floor(Math.max(0, startedAt === undefined ? elapsedMs || 0 : now - startedAt) / 1000)
  return <span className={cx('verification-time')}><ClockCircleOutlined />
    {[Math.floor(seconds / 60), seconds % 60].map((part) => String(part).padStart(2, '0')).join(':')}
  </span>
}

/** 按需读取行号范围。文件已修改时拒绝用新内容冒充该轮证据。 */
function EvidenceLink({ workspace, source }: { workspace: string; source: VerificationEvidence }): ReactElement {
  const [lines, setLines] = useState<string[]>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const range = source.start === source.end ? `L${source.start}` : `L${source.start}–${source.end}`
  const action = busy ? '正在读取' : lines ? '收起代码' : '查看代码'
  /** 收起时清空片段，下次展开重新核对摘要。 */
  const toggle = async (): Promise<void> => {
    if (lines) return setLines(undefined)
    setBusy(true)
    setError('')
    try {
      const file = await readWorkspaceFile({ workspace_root: workspace, path: source.path,
        start_line: source.start, max_lines: source.end - source.start + 1, max_chars: 30000 })
      if (file.sha256 !== source.sha256) throw new Error('源码已变化，请重新验收。')
      setLines(file.content.split(/\r?\n/).slice(0, source.end - source.start + 1))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '代码读取失败，请重试。')
    } finally {
      setBusy(false)
    }
  }
  return <>
    <button type="button" disabled={busy} aria-expanded={Boolean(lines)} onClick={() => void toggle()}
      title={action} aria-label={`${action} ${source.path} ${range}`}>
      {range}
      {busy ? <LoadingOutlined /> : <DownOutlined rotate={lines ? 180 : 0} />}
    </button>
    {error && <div role="alert">{range} · {error}</div>}
    {lines && <pre aria-label={`${source.path} ${range}`}>
      {lines.map((line, index) => <span key={index} data-line={source.start + index}>{line}</span>)}
    </pre>}
  </>
}

/** 同一文件只展示一次路径，各行号范围仍可单独展开、核对与收起。 */
function EvidenceFiles({ workspace, evidence }: { workspace: string; evidence: VerificationEvidence[] }): ReactElement {
  const [open, setOpen] = useState(false)
  const files = new Map<string, VerificationEvidence[]>()
  for (const ref of evidence) {
    const ranges = files.get(ref.path)
    if (ranges) ranges.push(ref)
    else files.set(ref.path, [ref])
  }
  return <>
    <button type="button" className={cx('verification-evidence')} aria-expanded={open}
      onClick={() => setOpen(!open)}>
      <RightOutlined aria-hidden rotate={open ? 90 : 0} />
      查看 AI 核查依据（{files.size} 个文件）
    </button>
    {open && Array.from(files, ([path, ranges]) => (
      <div key={path} className={cx('verification-source')}>
        <span className={cx('verification-path')}><CodeOutlined /><span>{path}</span></span>
        {ranges.map((source, index) => (
          <EvidenceLink key={`${source.start}:${source.end}:${index}`} workspace={workspace} source={source} />
        ))}
      </div>
    ))}
  </>
}

const issueHeadings = {
  failed: '为什么未通过',
  conflict: '为什么需要确认',
  review: '为什么需要验证'
}

/** 只展示当前项实际返回的内容，未生成建议时仍可核对原因和源码。 */
function VerificationExplanation({ row, live }: { row: VerificationRow; live: boolean }): ReactElement {
  const issue = row.status === 'failed' || row.status === 'conflict' || row.status === 'review' ? row.status : null
  if (!issue) return <p>{row.detail}</p>
  const assertion = issue === 'review' && row.unitAssertion
  const { guidance } = row
  return <>
    <div className={cx('verification-reason')}>
      <strong>{issueHeadings[issue]}{issue !== 'failed' && <QuestionCircleFilled aria-hidden />}</strong>
      <p>{row.detail}</p>
    </div>
    {guidance && <div className={cx('verification-guidance')}>
      <strong>{guidance.title}</strong>
      {guidance.items.map((item, index) => <p key={index}><b>{item.label}</b>{item.text}</p>)}
    </div>}
    {assertion && !guidance?.items.some((part) => part.text === assertion) &&
      <p><strong>建议单测验证</strong>　{assertion}</p>}
    {!live && !guidance && !assertion && <p>本次验收未生成该项建议。</p>}
    {row.unitEvidence && <p>{row.unitEvidence}</p>}
  </>
}

/** 可疑和失败结果默认展开。行状态发生变化时重建详情，避免沿用等待态的折叠状态。 */
function VerificationItem({ row, workspace, live }: { row: VerificationRow; workspace?: string; live: boolean }): ReactElement {
  const [open, setOpen] = useState(row.status === 'failed' || row.status === 'conflict' || row.status === 'review')
  const { icon: Icon, label } = verificationStatus[row.status]
  const active = ['running', 'repairing', 'rechecking'].includes(row.status)
  const expandable = !active && Boolean(row.detail || row.evidence.length)
  return (
    <li className={cx('verification-item')} data-status={row.status}>
      <button type="button" className={cx('verification-title')} disabled={!expandable}
        aria-expanded={expandable ? open : undefined} onClick={() => setOpen(!open)}>
        <span className={cx('verification-status')}><Icon aria-hidden />{row.status === 'pending' ? '等待中' : label}</span>
        <span>{row.title}{active && row.detail && <small>{row.detail}</small>}</span>
        {expandable && <DownOutlined aria-hidden rotate={open ? 180 : 0} />}
      </button>
      {open && expandable && <div className={cx('verification-detail')}>
        <VerificationExplanation row={row} live={live} />
        {workspace && row.evidence.length > 0 && <EvidenceFiles workspace={workspace} evidence={row.evidence} />}
      </div>}
    </li>
  )
}

/** 清单总数始终来自服务端完整列表，筛选只改变可见行。 */
export default function FeatureVerification({
  rows, workspace, startedAt, elapsedMs, review, reviewed, repairRound = 0, repairNote
}: {
  rows: VerificationRow[]
  workspace?: string
  startedAt?: number
  elapsedMs?: number
  review?: ReviewActions
  reviewed?: boolean
  repairRound?: number
  repairNote?: string
}): ReactElement {
  const [onlyIssues, setOnlyIssues] = useState(false)
  const repairing = rows.some((item) => item.status === 'repairing')
  const checked = rows.filter((item) => hasVerificationResult(item.status)).length
  const issues = rows.filter((item) => ['failed', 'review', 'conflict', 'repairing'].includes(item.status))
  const progress = repairing ? `第 ${repairRound} 轮自动修复`
    : repairRound && startedAt !== undefined ? `第 ${repairRound} 轮整页复验`
      : repairRound ? `已尝试修复 ${repairRound} 轮` : ''
  const visible = onlyIssues ? issues : rows
  const disabled = Boolean(review?.disabledReason) || review?.submitting
  return (
    <section className={cx('verification')} aria-label="功能验收清单">
      <header>
        <strong><ProfileOutlined />功能验收清单</strong>
        <div className={cx('verification-progress')}>
          <progress aria-label="验收进度" max={rows.length || 1} value={checked} />
          {progress && <span role="status">{progress}</span>}
          {!repairing && <span aria-live="polite">已检查 {checked} / {rows.length} 项</span>}
          {reviewed && <span>已人工核对</span>}
        </div>
        <div className={cx('verification-tools')}>
          <Elapsed startedAt={startedAt} elapsedMs={elapsedMs} />
          <label>
            <input type="checkbox" checked={onlyIssues} onChange={(event) => setOnlyIssues(event.target.checked)} />
            <FilterOutlined aria-hidden />仅看问题 <span>{issues.length}</span>
          </label>
        </div>
      </header>
      <ul>
        {visible.map((row) => <VerificationItem key={row.id + ':' + row.status} row={row}
          workspace={workspace} live={startedAt !== undefined} />)}
      </ul>
      {!visible.length && <p>{onlyIssues && repairRound && startedAt !== undefined
        ? '正在重新验收全部功能，发现问题后将在这里显示。'
        : onlyIssues ? '当前没有待核对的项目' : '正在读取验收清单…'}</p>}
      {repairNote && <p role="status">{repairNote}</p>}
      {review && <footer aria-live="polite">
        <div>
          <div className={cx('verification-summary')}>
            <strong>{issues.length} 项功能需要关注</strong>
            {(['failed', 'conflict', 'review'] as const).map((status) => {
              const count = issues.filter((item) => item.status === status).length
              return count > 0 && <span key={status} data-status={status}>{count} 项{verificationStatus[status].label}</span>
            })}
          </div>
          <p>{review.disabledReason || '继续单元测试不会改变本次验收结果。'}</p>
        </div>
        <div className={cx('verification-actions')}>
          <Button icon={<ReloadOutlined aria-hidden />} onClick={() => review.onRerun()} disabled={disabled} loading={review.submitting}>
            重新验收
          </Button>
          <RetryAdviceControls actionLabel="重新验收" disabled={disabled}
            onSubmit={(advice) => review.onRerun(advice)} />
          {review.onConfirm && <Button type="primary" disabled={disabled} onClick={review.onConfirm}>
            已知晓，继续单元测试<ArrowRightOutlined aria-hidden />
          </Button>}
        </div>
      </footer>}
    </section>
  )
}
