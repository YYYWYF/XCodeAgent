import { Popover } from 'antd'
import { ArrowRightOutlined, CloseCircleFilled, DownOutlined } from '@ant-design/icons'
import { useRef, useState, type FocusEvent, type KeyboardEvent, type ReactElement } from 'react'
import type { PageArtifactTask, PageDevelopmentFlow } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import './PageTaskFailurePopover.less'
import { FAILURE_RECOVERY } from './pageDevelopmentFlowLabels'

type FailureProps = {
  task: PageArtifactTask
  flow?: PageDevelopmentFlow
  hasRetryAction: boolean
  retryError?: string
}

/** 将已有说明拆成简短原因和处理建议，不解析或改写原始错误的业务含义。 */
function failureGuidance({ task, flow, hasRetryAction, retryError }: FailureProps) {
  if (flow?.stage === 'deletion') {
    return { canRetry: false, reasons: ['删除未完成'], nextStep: '请按开发进度中的提示重新检查或重试删除。' }
  }
  if (flow?.failureOrigin) {
    const recovery = FAILURE_RECOVERY[flow.failureOrigin]
    return { canRetry: false, reasons: [recovery.title], nextStep: `在开发进度中点击“${recovery.label}”。` }
  }
  const canRetry = Boolean(task.retryable && hasRetryAction)
  const [reason, ...advice] = (task.retryUnavailableReason || '').split('。').filter(Boolean)
  const reasons: string[] = []
  let nextStep = canRetry ? '点击任务旁的“重试”，再次执行此任务。'
    : advice.join('。') || '根据错误详情处理问题，再点击上方“开发”重新发起。'
  if (!canRetry && reason) reasons.push(reason)
  if (!hasRetryAction) {
    if (flow?.status === 'invalid_plan' || flow?.status === 'needs_regeneration') {
      reasons.push('当前任务计划已变化')
      nextStep = '处理错误后，点击上方“开发”，重新生成并确认任务。'
    } else if (flow?.status === 'awaiting_confirmation') {
      reasons.push('当前任务计划尚待确认')
      nextStep = '先确认任务计划，再继续开发。'
    } else if (flow?.stage === 'prerequisites') {
      reasons.push('前置检查尚未完成')
      nextStep = '按上方开发进度中的提示完成前置检查，再继续开发。'
    }
  }
  if (reasons.length === 0) {
    const detail = retryError || task.failureReason
    reasons.push(canRetry && detail && detail.length <= 60 ? detail
      : canRetry ? '任务未能完成，可以再次尝试' : '当前任务暂不支持直接重试')
  }
  return { canRetry, reasons, nextStep }
}

/** 默认只展示结论和下一步，完整错误由用户主动展开，避免长技术说明占满浮层。 */
export function PageTaskFailureCard(props: FailureProps): ReactElement {
  const { canRetry, reasons, nextStep } = failureGuidance(props)
  const details = [props.task.failureReason, props.retryError].filter(Boolean).join('\n\n')
  return <div className={cx('page-task-failure-card')}>
    <div className={cx('page-task-failure-heading')}>
      <span className={cx('page-task-failure-title')}><CloseCircleFilled aria-hidden="true" />任务执行失败</span>
      <span className={cx('page-task-failure-badge')}>{canRetry ? '可重试' : '暂不可重试'}</span>
    </div>
    <ul className={cx('page-task-failure-reasons')} aria-label="失败原因">
      {reasons.map((reason) => <li key={reason}>{reason}</li>)}
    </ul>
    <div className={cx('page-task-failure-next')}>
      <span><ArrowRightOutlined aria-hidden="true" />下一步</span>
      <p>{nextStep}</p>
    </div>
    {details && <details className={cx('page-task-failure-details')}>
      <summary>查看错误详情<DownOutlined aria-hidden="true" /></summary>
      <div>{details}</div>
    </details>}
  </div>
}

/** 失败状态可悬停、聚焦或点击打开，浮层允许进入并展开详情，成功状态不生成空浮层。 */
export default function PageTaskFailurePopover({ children, ...props }: FailureProps & { children: ReactElement }): ReactElement {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLSpanElement>(null)
  const popup = useRef<HTMLDivElement>(null)
  /** 只将键盘聚焦作为打开动作，避免鼠标先聚焦后点击造成反向关闭。 */
  const focus = (event: FocusEvent<HTMLElement>): void => {
    if (event.target.matches(':focus-visible')) setOpen(true)
  }
  /** 焦点移入浮层仍保持打开，只有离开触发器和详情区域才关闭。 */
  const blur = (event: FocusEvent<HTMLElement>): void => {
    const target = event.relatedTarget
    if (target instanceof Node && !trigger.current?.contains(target) && !popup.current?.contains(target)) setOpen(false)
  }
  /** 触发器与详情区都支持 Escape 收起，不触发任务重试。 */
  const keyDown = (event: KeyboardEvent<HTMLElement>): void => {
    if (event.key === 'Escape') { setOpen(false); event.stopPropagation() }
  }
  if (props.task.status !== 'failed' && !props.retryError) return children
  return <Popover open={open} onOpenChange={setOpen} content={
    <div ref={popup} onFocusCapture={focus} onBlurCapture={blur} onKeyDown={keyDown}>
      <PageTaskFailureCard {...props} />
    </div>
  } trigger={['hover', 'click']}
    placement="topRight" overlayClassName={cx('page-task-failure-popover')} destroyTooltipOnHide>
    <span ref={trigger} onFocusCapture={focus} onBlurCapture={blur} onKeyDown={keyDown}>{children}</span>
  </Popover>
}
