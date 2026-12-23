import { ArrowRightOutlined, WarningOutlined } from '@ant-design/icons'
import { Button, Checkbox, Modal } from 'antd'
import { useState } from 'react'
import type { Row } from './model'

/** 按协议、主机、有效端口及基路径比较地址，忽略尾斜杠。 */
function normalize(raw: string): string {
  const url = new URL(raw)
  return url.origin + url.pathname.replace(/\/+$/, '')
}

/** 对所选接口的所有来源求并集，缺失、相对或多来源时明确确认目标。 */
export function addressReview(rows: Row[], target: string) {
  const sources = Array.from(new Set(rows.flatMap(row => row.servers?.length ? row.servers : ['未声明地址'])))
  const mismatch = sources.some(source => {
    try { return normalize(source) !== normalize(target) } catch { return true }
  })
  const signature = JSON.stringify([target, sources, rows.map(row => [row.op.id, row.op.path])])
  return { sources, mismatch, signature }
}

/** 展示实际写入后的请求地址，确认仅适用于当前来源和当前选择。 */
export function AddressReview({ rows, target, checked, onChange, creating = false }: {
  rows: Row[]; target: string; checked: boolean; onChange: (value: boolean) => void; creating?: boolean
}) {
  const { sources, mismatch } = addressReview(rows, target)
  const [expanded, setExpanded] = useState(false)
  if (!rows.length || !mismatch) return null
  const unknown = sources.some(source => !/^https?:\/\//i.test(source))
  return <aside className="import-address">
    <WarningOutlined />
    <div>
      <div className="import-heading">
        <strong>{unknown ? '无法确认来源地址' : '来源地址与目标域不一致'}</strong>
        <Button type="link" onClick={() => setExpanded(!expanded)}>{creating && expanded ? '收起' : '查看'}最终请求地址（{rows.length}）</Button>
      </div>
      <div className="import-urls">
        <span>来源　<code>{sources.join('、')}</code></span><ArrowRightOutlined />
        <span>目标　<code>{target}</code></span>
      </div>
      <Checkbox checked={checked} onChange={event => onChange(event.target.checked)}>
        {creating ? '确认所有选中的接口都使用新域地址' : '确认将所选接口导入目标域，保留该域现有设置'}
      </Checkbox>
      {creating ? expanded && <div className="domain-url-list">
        {rows.map(({ op }) => <div key={op.id}><code>{op.method}　{target.replace(/\/+$/, '') + op.path}</code></div>)}
      </div> : <Modal open={expanded} title="最终请求地址" centered width={560} getContainer={false}
        wrapClassName="import-dialog" onCancel={() => setExpanded(false)}
        footer={<Button type="primary" onClick={() => setExpanded(false)}>知道了</Button>}>
        {rows.map(({ op, servers }) => <div className="import-url" key={op.id}>
          <code>{op.method}　{target.replace(/\/+$/, '') + op.path}</code>
          {sources.length > 1 && <small>来源　{servers?.join('、') || '未声明地址'}</small>}
        </div>)}
      </Modal>}
    </div>
  </aside>
}
