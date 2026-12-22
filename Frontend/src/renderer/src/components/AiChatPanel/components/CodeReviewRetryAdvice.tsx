import { FormOutlined } from '@ant-design/icons'
import { Button } from 'antd'
import { useState, type ReactElement, type ReactNode } from 'react'
import { BuildTaskAdviceForm } from './WorkflowRunCard/BuildTaskRetryButton'

/** 在原错误卡下提供可选建议，不替代原快速重试按钮。 */
export default function CodeReviewRetryAdvice({
  enabled,
  disabled,
  actionLabel = '重试代码审查',
  onSubmit,
  children
}: {
  enabled: boolean
  disabled?: boolean
  actionLabel?: string
  onSubmit: (advice?: string) => void
  children: ReactNode
}): ReactElement {
  const [editing, setEditing] = useState(false)
  if (!enabled) return <>{children}</>
  return (
    <>
      {children}
      {editing ? (
        <BuildTaskAdviceForm actionLabel={actionLabel} disabled={disabled}
          onCancel={() => setEditing(false)}
          onSubmit={(advice) => { setEditing(false); onSubmit(advice) }} />
      ) : (
        <Button size="small" icon={<FormOutlined />} disabled={disabled}
          onClick={() => setEditing(true)}>补充建议</Button>
      )}
    </>
  )
}
