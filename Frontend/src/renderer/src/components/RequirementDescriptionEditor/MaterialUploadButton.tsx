import { useState } from 'react'
import type { CSSProperties, ReactElement, ReactNode } from 'react'
import { Button } from 'antd'

type Props = {
  children: string
  icon: ReactNode
  className: string
  color: string
  hoverBorderColor: string
  hoverBackground: string
  disabled?: boolean
  onClick: () => void
}

/** 上传按钮直接以内联样式切换分色 hover，避免通用主题规则覆盖背景。 */
export default function MaterialUploadButton({
  children, icon, className, color, hoverBorderColor, hoverBackground, disabled, onClick
}: Props): ReactElement {
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  const active = !disabled && (hovered || focused)
  const style: CSSProperties = {
    color: disabled ? undefined : color,
    ...(active ? { borderColor: hoverBorderColor, background: hoverBackground } : {})
  }
  return <Button
    className={className}
    style={style}
    icon={icon}
    disabled={disabled}
    htmlType="button"
    onClick={onClick}
    onMouseEnter={() => setHovered(true)}
    onMouseLeave={() => setHovered(false)}
    onFocus={() => setFocused(true)}
    onBlur={() => setFocused(false)}
  >{children}</Button>
}
