import { CheckOutlined, ControlOutlined, DatabaseOutlined, DownOutlined, SearchOutlined } from '@ant-design/icons'
import { Button, Input, type InputRef } from 'antd'
import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import type { ExternalApiDataSource } from '../../typings'
import './ExternalDomainPicker.less'

type Props = {
  domains: ExternalApiDataSource[]
  current: ExternalApiDataSource
  disabled: boolean
  count: number
  canAdd: boolean
  creating?: boolean
  onPick: (id: string) => void
  onCreate: (importing: boolean) => void
  onSettings: () => void
  onAdd: () => void
}

/** 在抽屉内搜索和切换已有接口域，新增菜单与选择列表互斥。 */
export default function ExternalDomainPicker({ domains, current, disabled, count, canAdd, creating, onPick, onCreate, onSettings, onAdd }: Props) {
  const [panel, setPanel] = useState<'pick' | 'add'>()
  const [query, setQuery] = useState('')
  const root = useRef<HTMLDivElement>(null)
  const search = useRef<InputRef>(null)
  const picker = useRef<HTMLButtonElement>(null)
  const add = useRef<HTMLButtonElement>(null)
  const term = query.trim().toLowerCase()
  const matches = [current, ...domains.filter(item => item.id !== current.id)]
    .filter(item => [item.name, item.baseUrl].some(field => field.toLowerCase().includes(term)))

  /** 将焦点交给搜索框，点击面板之外时关闭浮层。 */
  useEffect(() => {
    if (!panel) return
    if (panel === 'pick') search.current?.focus()
    /** 浮层留在抽屉内部，避免误触抽屉的离开保护。 */
    function outside(event: PointerEvent): void {
      if (!root.current?.contains(event.target as Node)) setPanel(undefined)
    }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [panel])

  /** 关闭后将焦点还给原按钮。 */
  function close(): void {
    setPanel(undefined)
    if (panel === 'pick') picker.current?.focus()
    else add.current?.focus()
  }

  /** 方向键逐项移动，回车选择首个搜索结果，Esc 返回触发按钮。 */
  function navigate(event: KeyboardEvent<HTMLDivElement>): void {
    if (!panel || event.nativeEvent.isComposing) return
    const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('.domain-popup button:not(:disabled)'))
    const index = buttons.indexOf(event.target as HTMLButtonElement)
    if (event.key === 'Escape') {
      event.preventDefault(); event.stopPropagation(); close()
    } else if (event.key === 'Enter' && event.target === search.current?.input) {
      event.preventDefault(); buttons[0]?.click()
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      const next = index + (event.key === 'ArrowDown' ? 1 : -1)
      if (next < 0 && panel === 'pick') search.current?.focus()
      else buttons[Math.max(0, Math.min(next, buttons.length - 1))]?.focus()
    }
  }

  return <div className="external-domain">
    <div className="domain-bar" ref={root} onKeyDown={navigate}
      onBlur={event => { if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setPanel(undefined) }}>
      <button type="button" className="domain-current" title={current.name} disabled={disabled} ref={picker}
        aria-expanded={panel === 'pick'} onClick={() => { setQuery(''); setPanel(panel === 'pick' ? undefined : 'pick') }}>
        <DatabaseOutlined /><strong>{current.name}</strong><DownOutlined />
      </button>
      <button type="button" className="domain-add" disabled={disabled} ref={add} aria-expanded={panel === 'add'}
        onClick={() => setPanel(panel === 'add' ? undefined : 'add')}>
        新增域<DownOutlined />
      </button>
      {panel === 'pick' && <div className="domain-popup">
        <Input allowClear ref={search} prefix={<SearchOutlined />} placeholder="搜索域名称或地址" aria-label="搜索域名称或地址"
          value={query} onChange={event => setQuery(event.target.value)} />
        <small role="status">{term ? '找到 ' + matches.length + ' 个接口域' : '全部接口域（' + matches.length + '）'}</small>
        <div className="domain-choices" key={term}>
          {matches.map(item => <button key={item.id} type="button" title={item.name + ' · ' + item.baseUrl}
            aria-current={item.id === current.id} onClick={() => { close(); if (item.id !== current.id) onPick(item.id) }}>
            <span><strong>{item.name}</strong><small>{item.baseUrl}</small></span>
            {item.id === current.id && <CheckOutlined />}
          </button>)}
          {!matches.length && <p>未找到匹配的接口域</p>}
        </div>
      </div>}
      {panel === 'add' && <div className="domain-popup domain-actions">
        <button type="button" disabled={creating === false} onClick={() => { close(); onCreate(false) }}>手动创建</button>
        <button type="button" disabled={creating === true} onClick={() => { close(); onCreate(true) }}>从文件导入</button>
      </div>}
    </div>
    <div className="domain-list-heading"><strong>接口列表</strong><span>{count}</span>
      <Button title="配置当前接口域" disabled={disabled} icon={<ControlOutlined />} onClick={onSettings}>配置</Button>
      <Button type="primary" disabled={disabled || !canAdd} onClick={onAdd}>新增接口</Button>
    </div>
  </div>
}
