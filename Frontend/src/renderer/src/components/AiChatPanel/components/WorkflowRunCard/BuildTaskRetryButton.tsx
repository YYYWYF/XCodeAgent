import {
  createContext,
  useContext,
  useId,
  useRef,
  useState,
  type ReactElement,
  type ReactNode
} from 'react'
import { Button, Input, Space, Typography } from 'antd'
import type { WorkflowBuildExecutionTask } from '../../../../typings'
import type { RepairTaskAction } from '../../../../service/buildTaskRepair'
import { cx } from '../../../../utils'
import './BuildTaskRetryNotice.less'

type RetryAction = (taskId?: string) => Promise<void>

const MAX_BUILD_TASK_ADVICE_LENGTH = 4000

/** 在重试和修复方案入口使用同一份编辑器，留空时只提交原动作。 */
export function BuildTaskAdviceForm({
  actionLabel,
  disabled,
  onSubmit,
  onCancel
}: {
  actionLabel: string
  disabled?: boolean
  onSubmit: (advice?: string) => void
  onCancel: () => void
}): ReactElement {
  const id = useId()
  const [advice, setAdvice] = useState('')
  return (
    <div className={cx('build-task-advice')}>
      <label htmlFor={id}>指导建议（选填）</label>
      <p id={`${id}-help`}>AI 会核对建议是否适用于当前任务。不相关或冲突的内容将被忽略；留空按原流程处理。</p>
      <Input.TextArea id={id} aria-describedby={`${id}-help`} autoFocus rows={3}
        value={advice} maxLength={MAX_BUILD_TASK_ADVICE_LENGTH} disabled={disabled}
        placeholder="例如：上次失败可能与空值处理有关，请先核对已有实现。"
        onChange={(event) => setAdvice(event.target.value)} />
      <Space wrap>
        <Button size="small" onClick={onCancel}>取消</Button>
        <Button size="small" type="primary" disabled={disabled}
          onClick={() => onSubmit(advice.trim() || undefined)}>{actionLabel}</Button>
      </Space>
    </div>
  )
}

export const BuildTaskRetryContext = createContext<{
  retry?: RetryAction
  repair?: RepairTaskAction
  sourceRunId?: string
  pending: boolean
}>({ pending: false })

/** 同一轮任务共用提交锁，批量与单项重试不能在交接期间重复发送。 */
export function BuildTaskRetryProvider({
  retry,
  repair,
  sourceRunId,
  children
}: {
  retry?: RetryAction
  repair?: RepairTaskAction
  sourceRunId?: string
  children: ReactNode
}): ReactElement {
  const lock = useRef(false)
  const [pending, setPending] = useState(false)
  /** 仅在服务端动作收口后释放锁，原任务状态仍由 AG-UI 权威进度更新。 */
  async function submit(taskId?: string): Promise<void> {
    if (lock.current || !retry) throw new Error('任务重试正在提交，请稍后再试。')
    lock.current = true
    setPending(true)
    try {
      await retry(taskId)
    } finally {
      lock.current = false
      setPending(false)
    }
  }
  /** 修复生成和确认与重试共用提交锁，避免同一执行同时发生两次控制交接。 */
  const submitRepair: RepairTaskAction = async (...args) => {
    if (lock.current || !repair) throw new Error('任务操作正在提交，请稍后再试。')
    lock.current = true
    setPending(true)
    try {
      return await repair(...args)
    } finally {
      lock.current = false
      setPending(false)
    }
  }
  return (
    <BuildTaskRetryContext.Provider value={{ retry: retry ? submit : undefined, repair: repair ? submitRepair : undefined, sourceRunId, pending }}>
      {children}
    </BuildTaskRetryContext.Provider>
  )
}

const retryableFailures = new Set([
  'model_output_truncated',
  'empty_agent_response',
  'model_timeout',
  'model_invocation_error',
  'invalid_structured_response',
  'runner_crash',
  'runner_protocol_error',
  'timeout',
  'tool_error',
  'model_error',
  'sandbox_error',
  'network_error'
])

/** 单项和批量按钮共用当前失败资格，不将修复或确认错误当作普通重试。 */
export function canRetryBuildTask(task: WorkflowBuildExecutionTask): boolean {
  const decision = task.failure_detail?.scheduler_decision as { action?: string } | undefined
  return (
    task.status === 'failed' &&
    Boolean(task.id || task.task_id) &&
    (decision?.action === 'retry' || retryableFailures.has(task.failure_category || ''))
  )
}

/** 在原任务卡片内提交重试并显示局部错误，不新增消息或替其他任务改变状态。 */
export default function BuildTaskRetryButton({
  task
}: {
  task: WorkflowBuildExecutionTask
}): ReactElement | null {
  const { retry, pending: submitting } = useContext(BuildTaskRetryContext)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  if (!retry || !canRetryBuildTask(task)) return null
  /** 防止连续点击重复提交，并把服务端拒绝原因留在当前卡片。 */
  const submit = async (): Promise<void> => {
    if (pending || submitting) return
    setPending(true)
    setError('')
    try {
      await retry(String(task.id || task.task_id))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '任务重试失败。')
    } finally {
      setPending(false)
    }
  }
  return (
    <span>
      <Button
        size="small"
        loading={pending}
        disabled={submitting}
        onClick={(event) => {
          event.stopPropagation()
          void submit()
        }}
      >
        重试任务
      </Button>
      {error && (
        <Typography.Text type="danger" role="alert">
          {error}
        </Typography.Text>
      )}
    </span>
  )
}
