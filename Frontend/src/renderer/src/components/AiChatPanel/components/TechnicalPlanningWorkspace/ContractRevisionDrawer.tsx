import type { ReactElement, ReactNode } from 'react'
import { Alert, Button, Drawer, Input } from 'antd'
import { MessageOutlined, SendOutlined } from '@ant-design/icons'
import type { SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import { compositionLabels, type CatalogEntry } from './CompositionResources'
import { keyOf } from './planningSources'
import { ContractSidePanel } from './ContractSidePanel'
import './ContractRevisionDrawer.less'

export type RevisionEditor = {
  name: string
  source: SourceChoice
  catalog: CatalogEntry[]
  changed: boolean
  feedback: string
  onChange: (value: string) => void
  onSubmit: (value: string) => void
}

type Props = RevisionEditor & {
  pending: boolean
  disabled: boolean
  error: string
  onClose: () => void
}

/** 展示本轮使用的实际来源，允许用户在应用配置时一起补充契约修改意见。 */
export function revisionContent({ name, source, catalog, changed, feedback, pending, disabled,
  error, onChange, onSubmit, onClose }: Props): { content: ReactElement; composer: ReactElement } {
  const resources = source.kind === 'external'
    ? [catalog.find(option => keyOf(option.ref) === keyOf(source))?.label || source.operationId]
    : compositionLabels(source, catalog)
  const kind = source.kind === 'table' ? '数据库' : source.kind === 'external' ? '外部 API' : '业务编排'
  const canSend = !disabled && !pending && (changed || !!feedback.trim())
  const composer = <div className="pc-revision-input">
      <Input.TextArea autoFocus autoSize={{ minRows: 3, maxRows: 8 }} maxLength={4000}
        value={feedback} aria-label="契约修改意见" disabled={disabled || pending}
        placeholder={changed ? '补充修改意见（选填）' : '描述请求参数、返回字段或业务规则的调整…'}
        onChange={event => onChange(event.target.value)}
        onKeyDown={event => {
          if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
            event.preventDefault()
            if (canSend) onSubmit(feedback)
          }
        }} />
      <div className="pc-actions">
        <small>{feedback.length} / 4000</small>
        <Button disabled={pending} onClick={onClose}>取消</Button>
        <Button type="primary" icon={<SendOutlined />} loading={pending} disabled={!canSend} onClick={() => onSubmit(feedback)}>
          {changed ? '应用配置并修改契约' : '发送修改意见'}
        </Button>
      </div>
    </div>
  const content = <>
    <section className="pc-revision-target">
      <MessageOutlined />
      <div><strong>{name}</strong><small>{[kind, ...resources].filter(Boolean).join(' · ')}</small></div>
    </section>
    <div className="pc-revision-agent"><span>AI</span>规划 Agent</div>
    {!pending && <p>{changed
      ? '数据来源配置已变更。我会按新配置更新契约。你也可以补充其他修改意见。'
      : '你希望如何修改这份契约？可以说明要调整的参数、返回字段或业务规则。'}</p>}
    {pending && <>
      <p className="pc-revision-message">{feedback.trim() || '按新配置更新契约'}</p>
      <p role="status">正在修改契约…</p>
    </>}
    {error && <Alert type="error" showIcon message={error} />}
  </>
  return { content, composer: pending ? <></> : composer }
}

/** 修改意见和保存后的需求询问共用右侧对话，清单内则沿用详情上层的抽屉。 */
export function ContractRevisionPanel({ split, pending, onClose, composer, children }: {
  split: boolean
  pending: boolean
  onClose: () => void
  composer: ReactElement
  children: ReactNode
}): ReactElement {
  if (split) return <ContractSidePanel title="修改 API 契约" disabled={pending} onCancel={onClose} composer={composer}>
    {children}
  </ContractSidePanel>
  return <Drawer open placement="right" width="min(460px, 94vw)" title="修改 API 契约"
    className="planning-contract-drawer pc-conversation pc-revision"
    onClose={onClose} closable={!pending} maskClosable={!pending} keyboard={!pending} footer={composer}>
    {children}
  </Drawer>
}
