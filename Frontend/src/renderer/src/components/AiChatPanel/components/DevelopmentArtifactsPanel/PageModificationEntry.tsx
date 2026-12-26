import { EditOutlined } from '@ant-design/icons'
import { Button, message } from 'antd'
import { useRef, useState, type ReactElement } from 'react'

/** 只打开当前页的原二次修改输入框，不在点击入口时启动修改或开发。 */
export default function PageModificationEntry({
  disabledReason, onOpen, subject = '页面'
}: {
  subject?: '页面' | '接口' | '契约'
  disabledReason?: string
  onOpen: () => Promise<void>
}): ReactElement {
  const [opening, setOpening] = useState(false)
  const lock = useRef(false)
  /** 防止重复创建会话；打开失败时保留入口，沿原提示反馈错误。 */
  const open = async (): Promise<void> => {
    if (disabledReason || lock.current) return
    lock.current = true
    setOpening(true)
    try {
      await onOpen()
    } catch (reason) {
      message.error(reason instanceof Error ? reason.message : `打开${subject}修改对话失败，请重试。`)
    } finally {
      lock.current = false
      setOpening(false)
    }
  }
  const contract = subject === '契约'
  return (
    <Button icon={<EditOutlined />} type={contract ? 'primary' : 'default'}
      aria-label={contract ? 'AI 修改契约' : `修改当前${subject}`} loading={opening}
      disabled={Boolean(disabledReason)} title={disabledReason || `在右侧描述当前${subject}的修改要求`}
      onClick={() => { void open() }}>{contract ? 'AI 修改契约' : '修改'}</Button>
  )
}
