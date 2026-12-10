import { message } from 'antd'
import { useRef, useState, type ComponentProps, type ReactElement } from 'react'
import type { WorkflowApiDesignGateAction } from '../../../../typings'
import { cx } from '../../../../utils'
import ApiDesignReadinessGateCard from '../WorkflowRunCard/ApiDesignReadinessGateCard'
import './PagePrerequisiteBinding.less'

export type PagePrerequisiteBindingProps = Omit<
  ComponentProps<typeof ApiDesignReadinessGateCard>, 'onConfirm' | 'configureLabel'
> & {
  onConfirm: (action: WorkflowApiDesignGateAction) => Promise<boolean>
}

/** 在步骤条下展示产物当前映射缺项，绑定沿原编辑器，检测由宿主提交目标动作。 */
export default function PagePrerequisiteBinding({
  disabled, onConfirm, ...props
}: PagePrerequisiteBindingProps): ReactElement {
  const [submitting, setSubmitting] = useState(false)
  const lock = useRef(false)
  /** 提交明确的重新检测动作，失败保留缺项和绑定入口供用户继续处理。 */
  const confirm = async (action: WorkflowApiDesignGateAction): Promise<void> => {
    if (disabled || lock.current) return
    lock.current = true
    setSubmitting(true)
    try {
      // 返回 false 时宿主已提示操作失败，避免再追加重复或常驻错误。
      await onConfirm(action)
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : '继续检查失败，请重试。')
    } finally {
      lock.current = false
      setSubmitting(false)
    }
  }
  return (
    <div className={cx('page-prerequisite-binding')} aria-busy={submitting}>
      <ApiDesignReadinessGateCard {...props} configureLabel="配置映射" confirmLabel="重新检测"
        message={props.designs.some((item) => item.status === 'stale') ? '接口映射需要更新' : '接口映射需要检测'}
        showNotice hideReasons
        disabled={disabled || submitting} onConfirm={(action) => { void confirm(action) }} />
    </div>
  )
}
