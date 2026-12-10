import { Button, message } from 'antd'
import { useRef, useState, type ReactElement } from 'react'
import type { TestEntryGate } from '../../../typings'
import { testEntryGateReason } from '../../../developmentArtifacts'
import { cx } from '../../../utils'

/** 应用级测试入口只读取当前完成门禁，启动期间阻止连续点击。 */
export default function StartTestingButton({ gate, disabled, onStart }: {
  gate?: TestEntryGate
  disabled?: boolean
  onStart: () => Promise<boolean>
}): ReactElement {
  const lock = useRef(false)
  const [starting, setStarting] = useState(false)
  /** 点击即为明确开始测试；后台再次校验全部产物，拒绝时保留入口供重试。 */
  const start = async (): Promise<void> => {
    if (lock.current || disabled || gate?.allowed !== true) return
    lock.current = true
    setStarting(true)
    try {
      if (!await onStart()) message.error('未能开始测试，请查看错误提示后重试。')
    } catch (error) {
      message.error(error instanceof Error ? error.message : '开始测试失败，请重试。')
    } finally {
      lock.current = false
      setStarting(false)
    }
  }
  return <span title={gate?.allowed ? '开始测试整个应用' : testEntryGateReason(gate)}>
    <Button type="primary" className={cx('start-testing-button')} loading={starting}
      disabled={disabled || gate?.allowed !== true} onClick={() => void start()}>
      开始测试
    </Button>
  </span>
}
