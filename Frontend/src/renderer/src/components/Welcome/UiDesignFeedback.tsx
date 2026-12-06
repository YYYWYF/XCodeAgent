import { Input } from 'antd'
import type { ChangeEventHandler, ComponentPropsWithRef, ReactElement, ReactNode } from 'react'

type Props = {
  value: string
  onChange: ChangeEventHandler<HTMLTextAreaElement>
  onSubmit: () => void
  canSubmit: boolean
  inputProps?: Omit<ComponentPropsWithRef<typeof Input.TextArea>, 'value' | 'onChange' | 'onKeyDown'>
  onEscape?: () => boolean
  renderSubmit: (submit: () => void) => ReactNode
}

/** 两个阶段共用修改提交、空输入和输入法/回车行为，宿主仅提供不同布局和当前流程适配。 */
export default function UiDesignFeedback({ value, onChange, onSubmit, canSubmit,
  inputProps, onEscape, renderSubmit }: Props): ReactElement {
  /** 按钮和回车统一校验，避免展示不同造成重复发送或空指令。 */
  const submit = (): void => { if (canSubmit && value.trim()) onSubmit() }
  return <>
    <Input.TextArea {...inputProps} value={value} onChange={onChange} onKeyDown={(event) => {
      if (event.key === 'Escape' && onEscape?.()) event.preventDefault()
      if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
        event.preventDefault()
        submit()
      }
    }} />
    {renderSubmit(submit)}
  </>
}
