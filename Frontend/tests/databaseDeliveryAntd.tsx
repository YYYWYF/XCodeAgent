import type { ButtonHTMLAttributes, ChangeEvent } from 'react'
export * from './requirementEditorAntd'

/** 耗时字段的原生下拉保留受控值，避免无 DOM 测试加载 Select 的 Portal 与定时器。 */
export function Select({
  options = [],
  value,
  placeholder,
  onChange,
  status: _status,
  ...props
}: Record<string, unknown> & {
  options?: { value: string; label: string }[]
  value?: string
  placeholder?: string
  onChange?: (value: string) => void
  status?: string
}): JSX.Element {
  return (
    <select
      {...props}
      value={value || ''}
      onChange={(event: ChangeEvent<HTMLSelectElement>) => onChange?.(event.target.value)}
    >
      <option value="">{placeholder || ''}</option>
      {options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
    </select>
  )
}

/** 保留按钮事件和无障碍属性，以核对折叠状态。 */
export function Button({
  size: _size,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { size?: string }): JSX.Element {
  return <button type="button" {...props} />
}

/** 使用按钮承载页签事件，验证真实预览组件的切换行为。 */
export function Tabs(props: {
  activeKey: string
  onChange: (key: string) => void
  items: { key: string; label: string }[]
}): JSX.Element {
  return (
    <div>
      {props.items.map((item) => (
        <button
          key={item.key}
          aria-selected={props.activeKey === item.key}
          onClick={() => props.onChange(item.key)}
        >
          {item.label}
        </button>
      ))}
    </div>
  )
}

/** 加载状态无需浏览器动画。 */
export function Spin(): JSX.Element {
  return <span>加载中</span>
}
