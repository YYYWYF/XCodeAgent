import { FormOutlined } from '@ant-design/icons'
import { Button } from 'antd'
import { useState, type ReactElement } from 'react'
import { BuildTaskAdviceForm } from './WorkflowRunCard/BuildTaskRetryButton'

/** 在原快速操作旁提供可展开的本次重试建议，留空仍提交原动作。 */
export default function RetryAdviceControls({
  actionLabel,
  disabled,
  onSubmit
}: {
  actionLabel: string
  disabled?: boolean
  onSubmit: (advice?: string) => void
}): ReactElement {
  const [editing, setEditing] = useState(false)
  if (editing) {
    return <BuildTaskAdviceForm actionLabel={actionLabel} disabled={disabled}
      onCancel={() => setEditing(false)}
      onSubmit={(advice) => { setEditing(false); onSubmit(advice) }} />
  }
  return <Button size="small" icon={<FormOutlined />} disabled={disabled}
    onClick={() => setEditing(true)}>补充建议</Button>
}
