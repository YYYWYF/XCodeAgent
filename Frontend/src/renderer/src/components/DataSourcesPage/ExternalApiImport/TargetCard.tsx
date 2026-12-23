import { DatabaseOutlined } from '@ant-design/icons'
import { Button, Modal, Select } from 'antd'
import { useState } from 'react'
import type { ExternalApiDataSource } from '../../../typings'

type Props = {
  domain?: ExternalApiDataSource
  domains: ExternalApiDataSource[]
  onChange: (id: string) => void
}

/** 先在弹窗里预览候选域的地址，确认后再更新列表和重复判断。 */
export default function TargetCard({ domain, domains, onChange }: Props) {
  const [pending, setPending] = useState<string>()
  const next = domains.find(item => item.id === pending)
  /** 取消时丢弃临时选择，保持原域及核对状态。 */
  function close(): void { setPending(undefined) }
  return <section className="import-card import-domain">
    <div className="import-heading">目标接口域
      <Button type="link" onClick={() => setPending(domain?.id || '')}>切换接口域</Button>
    </div>
    <div className="import-identity"><DatabaseOutlined /><strong title={domain?.name}>{domain?.name || '请选择接口域'}</strong></div>
    <small>{domain?.baseUrl}</small>
    <Modal open={pending !== undefined} title="切换接口域" centered width={490} getContainer={false}
      wrapClassName="import-dialog" onCancel={close} cancelText="取消" okText="确定" okButtonProps={{ disabled: !next }}
      onOk={() => { if (next && next.id !== domain?.id) onChange(next.id); close() }}>
      <p>请选择目标接口域</p>
      <Select aria-label="目标接口域" value={next?.id} onChange={setPending} popupClassName="source-operation-method-menu"
        options={domains.map(item => ({ value: item.id, label: item.name }))} />
      <small>{next?.baseUrl}</small>
    </Modal>
  </section>
}
