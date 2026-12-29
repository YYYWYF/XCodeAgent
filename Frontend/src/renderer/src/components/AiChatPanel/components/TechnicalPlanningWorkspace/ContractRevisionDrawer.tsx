import type { ReactElement } from 'react'
import { Alert, Button, Drawer, Input } from 'antd'
import { MessageOutlined, SendOutlined } from '@ant-design/icons'
import type { SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import { compositionLabels, type CatalogEntry } from './CompositionResources'
import { keyOf } from './planningSources'
import { ContractSidePanel } from './ContractSidePanel'
import './ContractRevisionDrawer.less'

type Props = {
  split: boolean
  name: string
  source: SourceChoice
  catalog: CatalogEntry[]
  changed: boolean
  feedback: string
  pending: boolean
  disabled: boolean
  error: string
  onChange: (value: string) => void
  onSubmit: () => void
  onClose: () => void
}

/** 展示本轮使用的实际来源，允许用户在应用配置时一起补充契约修改意见。 */
export function ContractRevisionDrawer({ split, name, source, catalog, changed, feedback, pending, disabled,
  error, onChange, onSubmit, onClose }: Props): ReactElement {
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
            if (canSend) onSubmit()
          }
        }} />
      <div className="pc-actions">
        <small>{feedback.length} / 4000</small>
        <Button disabled={pending} onClick={onClose}>取消</Button>
        <Button type="primary" icon={<SendOutlined />} loading={pending} disabled={!canSend} onClick={onSubmit}>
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
    <p>{changed
      ? '数据来源配置已变更。我会按新配置更新契约。你也可以补充其他修改意见。'
      : '你希望如何修改这份契约？可以说明要调整的参数、返回字段或业务规则。'}</p>
    {pending && <>
      <p className="pc-revision-message">{feedback.trim() || '按新配置更新契约'}</p>
      <p role="status">正在修改契约…</p>
    </>}
    {error && <Alert type="error" showIcon message={error} />}
  </>
  // 独立详情与修改面板并排展示。清单内的详情已有遮罩，修改入口需要留在遮罩上层。
  if (split) return <ContractSidePanel title="修改 API 契约" disabled={pending} onCancel={onClose} composer={composer}>
    {content}
  </ContractSidePanel>
  return <Drawer open placement="right" width="min(460px, 94vw)" title="修改 API 契约"
    className="planning-contract-drawer pc-conversation pc-revision"
    onClose={onClose} closable={!pending} maskClosable={!pending} keyboard={!pending} footer={composer}>
    {content}
  </Drawer>
}
