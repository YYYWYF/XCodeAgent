import { DownOutlined, UpOutlined } from '@ant-design/icons'
import { Button, Input } from 'antd'
import { useEffect, useState, type ReactElement } from 'react'
import type { WorkflowApiDesignDraft } from '../../../../typings'

type Props = { draft: WorkflowApiDesignDraft; disabled: boolean; readOnly: boolean; onChange: (draft: WorkflowApiDesignDraft) => void; expandSignal?: number }

/** 编辑可选的接口级业务逻辑说明，与当前映射一同暂存和确认。 */
export default function MappingDescription({ draft, disabled, readOnly, onChange, expandSignal }: Props): ReactElement | null {
  const [collapsed, setCollapsed] = useState(!readOnly)
  // 详情默认展示说明，返回编辑模式时默认收起。
  useEffect(() => { setCollapsed(!readOnly) }, [readOnly])
  // 仅在应用映射且有补充说明时展开，普通输入不改变折叠选择。
  const descriptionSignal = draft.implementationDescription?.trim() ? expandSignal : undefined
  useEffect(() => { if (descriptionSignal) setCollapsed(false) }, [descriptionSignal])
  // 详情中没有实际说明时隐藏整个可选卡片；编辑态仍保留填写入口。
  if (readOnly && !draft.implementationDescription?.trim()) return null
  return <section className={`binding-section field-mapping-description${collapsed ? ' is-collapsed' : ''}`} aria-label="接口映射说明">
    <div className="database-section-heading">
      <div className="database-section-title is-card"><h4>接口映射说明</h4><span className="field-mapping-description-optional">非必填</span></div>
      <div>
        <Button className="database-section-toggle" type="text" aria-expanded={!collapsed} aria-label={`${collapsed ? '展开' : '收起'}接口映射说明`}
          icon={collapsed ? <DownOutlined /> : <UpOutlined />} onClick={() => setCollapsed((current) => !current)} /></div>
    </div>
    {!collapsed ? readOnly ? <p className="field-mapping-description-text">{draft.implementationDescription}</p> : <>
      <p>简述从各数据源获取的字段、匹配条件和业务规则。联查时说明表之间如何关联。</p>
      <Input.TextArea aria-label="接口映射说明" spellCheck={false} disabled={disabled} maxLength={4000} showCount autoSize={{ minRows: 2, maxRows: 10 }}
        placeholder="例如，从商品表获取名称和编码，按分类编号左连接分类表获取分类名称。关键词模糊匹配名称或编码，状态精确匹配。"
        value={draft.implementationDescription || ''} onChange={(event) => onChange({ ...draft, implementationDescription: event.target.value })} />
    </> : null}
  </section>
}
