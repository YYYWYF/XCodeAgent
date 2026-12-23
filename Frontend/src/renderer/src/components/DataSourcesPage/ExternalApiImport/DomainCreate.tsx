import { ControlOutlined, DownOutlined } from '@ant-design/icons'
import { Alert, AutoComplete, Button, Input, InputNumber } from 'antd'
import { useEffect, useState } from 'react'
import type { DataSourceValidation, ExternalApiDataSource, ExternalApiDataSourceInput } from '../../../typings'
import { AddressReview, addressReview } from './AddressReview'
import FileImport from './FileImport'
import { preview, type DocumentPreview } from './model'
import './domain.less'

type Props = {
  editing?: ExternalApiDataSource
  onDelete?: () => void
  deleteDisabledReason?: string
  importing: boolean
  domains: ExternalApiDataSource[]
  saving: boolean
  onDirtyChange: (dirty: boolean) => void
  onClose: () => void
  onValidate: (source: ExternalApiDataSourceInput) => Promise<DataSourceValidation>
  onSave: (source: ExternalApiDataSourceInput) => Promise<void>
}

/** 只建议可直接使用的绝对服务地址，避免将变量、凭据或查询参数带入新域。 */
function serviceAddress(value: string): boolean {
  try {
    const url = new URL(value)
    return /^https?:\/\/[^/]/i.test(value) && !/[\s\\{}?#]/.test(value) && !url.username && !url.password
  } catch { return false }
}

type Draft = { name: string; address: string; configKey: string; timeout: number | null }
const emptyDraft: Draft = { name: '', address: '', configKey: '', timeout: 10000 }

/** 从可用接口收集服务地址，多个候选保留给用户选择。 */
function documentAddresses(doc?: DocumentPreview): string[] {
  return Array.from(new Set(doc?.rows.filter(row => !row.error).flatMap(row => row.servers || []).filter(serviceAddress)))
}

/** 新增和配置接口域共用表单，文件导入只在创建时提供。 */
export default function DomainCreate({ editing, onDelete, deleteDisabledReason, importing, domains, saving, onDirtyChange, onClose, onValidate, onSave }: Props) {
  const [doc, setDoc] = useState<DocumentPreview>()
  const [selected, setSelected] = useState<string[]>([])
  const [fileError, setFileError] = useState('')
  const initial = editing ? {
    name: editing.name, address: editing.baseUrl, configKey: editing.baseUrlConfigKey ?? '', timeout: editing.timeoutMs
  } : emptyDraft
  // 只保存尚未提交的输入，保存成功后直接展示父组件更新的域配置。
  const [draft, setDraft] = useState<Draft>()
  const [approved, setApproved] = useState('')
  const [error, setError] = useState('')
  const [validated, setValidated] = useState(false)
  const [checking, setChecking] = useState(false)

  const options = documentAddresses(doc)
  const { name: domainName, address: baseUrl, configKey, timeout } = draft ?? initial
  const awaitingFile = importing && !doc
  const target = baseUrl.trim()
  const validUrl = serviceAddress(target)
  const { items, remaining } = preview(doc?.rows || [], { baseUrl: validUrl ? target : '', directories: [] })
  const rows = importing ? items.filter(row => row.enabled && selected.includes(row.op.id)) : []
  const { mismatch, signature } = addressReview(rows, target)
  const dirty = !!doc || domainName !== initial.name || baseUrl !== initial.address ||
    configKey !== initial.configKey || timeout !== initial.timeout
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange])

  const duplicate = domains.some(domain => domain.id !== editing?.id && domain.name.trim().toLowerCase() === domainName.trim().toLowerCase())
  const issue = duplicate ? '接口域名称已存在，请修改名称。'
    : domainName.trim().length > 256 ? '域名称不能超过 256 个字符。'
    : target.length > 2048 ? '域名地址不能超过 2048 个字符。'
    : importing && target && !validUrl ? '导入时请填写完整的 HTTP 或 HTTPS 服务地址，不含凭据、查询参数或片段。'
    : timeout == null || timeout < 100 || timeout > 120000 ? '超时范围为 100 到 120000 毫秒。'
    : rows.length > remaining ? '新域最多可导入 50 条接口，请减少选择。' : ''
  const blocked = saving || !!issue || !domainName.trim() || !target || (importing && !rows.length)

  /** 配置变化后撤销旧的静态校验和来源确认。 */
  function reset(): void {
    setError(''); setValidated(false); setApproved('')
  }

  /** 编辑当前面板的草稿并清除旧的校验结果。 */
  function update(change: Partial<Draft>): void {
    reset()
    setDraft(previous => ({ ...(previous ?? initial), ...change }))
  }

  /** 每份文件独立生成域草稿，直接展示可编辑的识别结果。 */
  function loadDocument(next?: DocumentPreview, reason?: string): void {
    reset(); setDoc(next); setFileError(reason || '')
    const addresses = documentAddresses(next)
    setDraft({ ...emptyDraft, name: next?.suggestedName || '', address: addresses.length === 1 ? addresses[0] : '' })
    setSelected(next?.rows.filter(row => !row.error).map(row => row.op.id) || [])
  }

  /** 校验和保存共用域配置，编辑时保留域标识、请求头和目录。 */
  async function submit(check: boolean): Promise<void> {
    if (blocked || timeout == null || (!check && mismatch && approved !== signature)) return
    const source: ExternalApiDataSourceInput = {
      type: 'external_api', id: editing?.id, name: domainName.trim(), baseUrl: target,
      baseUrlConfigKey: configKey.trim() || undefined, timeoutMs: timeout, headers: editing?.headers ?? [],
      directories: importing ? [{
        id: 'directory-' + crypto.randomUUID(), name: '默认目录', operations: rows.map(row => row.op)
      }] : editing?.directories ?? []
    }
    setChecking(check); setError(''); setValidated(false)
    try {
      if (check) {
        const result = await onValidate(source)
        if (!result.valid) throw Error('配置校验未通过。')
        setValidated(true)
      } else {
        await onSave(source)
        if (editing) setDraft(undefined)
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '操作失败，请检查接口域配置。')
    } finally { setChecking(false) }
  }

  const fields = <>
    <section className="domain-fields">
      <div className="domain-grid">
        <label><span>域名称</span>
          <Input autoFocus={!importing} required maxLength={256} value={domainName} placeholder="例如：商品中心"
            onChange={event => update({ name: event.target.value })} />
        </label>
        <label><span>域名地址</span>
          <AutoComplete aria-label="域名地址" value={baseUrl} options={importing ? options.map(value => ({ value })) : []}
            popupClassName="source-operation-method-menu" disabled={saving} onChange={value => update({ address: value })}>
            <Input required maxLength={2048} placeholder="https://api.example.com" />
          </AutoComplete>
        </label>
      </div>
      {importing && !target && <small>{options.length ? '请选择或填写目标地址。' : '未找到完整服务地址，请填写目标地址。'}</small>}
    </section>
    <details className="domain-settings" open={!importing}>
      <summary><ControlOutlined /> 更多设置<DownOutlined /></summary>
      <div className="domain-grid">
        <label><span>配置键 <span className="domain-optional">（选填）</span></span>
          <Input maxLength={256} value={configKey} placeholder="services.product.base-url"
            onChange={event => update({ configKey: event.target.value })} />
        </label>
        <label>请求超时
          <div className="domain-timeout">
            <InputNumber min={100} max={120000} controls={false} precision={0} value={timeout}
              onChange={value => update({ timeout: value == null ? null : Number(value) })} />
            <span>毫秒</span>
          </div>
        </label>
      </div>
    </details>
  </>

  return <div className={importing ? 'external-import domain-create' : 'external-import domain-create domain-manual'}>
    <fieldset className="import-body" disabled={saving}>
      {!importing ? fields : <div>
        <FileImport target={null} beforeList={importing && doc ? fields : null} document={doc} items={items} selected={selected}
          onSelect={ids => { reset(); setSelected(ids) }}
          onLoad={loadDocument} />
        {fileError && <Alert showIcon type="error" message={fileError} />}
        <AddressReview creating rows={rows} target={target} checked={approved === signature}
          onChange={checked => setApproved(checked ? signature : '')} />
      </div>}
      {(issue || error) && <Alert showIcon type="error" message={issue || error} />}
      {deleteDisabledReason && <Alert showIcon type="info" message={deleteDisabledReason} />}
      {validated && <Alert showIcon type="success" message="配置校验通过，未连接外部服务。" />}
    </fieldset>
    <footer className="import-footer">
      {onDelete && <div><Button danger disabled={saving || !!deleteDisabledReason} onClick={onDelete}>删除域</Button></div>}
      {importing && <div>{awaitingFile ? <span>选择文件后自动识别域名称和服务地址</span> : <><div>已选择 <b>{rows.length}</b> 条</div><span>最多导入 {remaining} 条</span></>}</div>}
      <Button disabled={saving} onClick={onClose}>取消</Button>
      {!awaitingFile && <>
        <Button disabled={blocked} loading={checking} onClick={() => void submit(true)}>校验配置</Button>
        <Button type="primary" loading={saving && !checking} disabled={blocked || (mismatch && approved !== signature)}
          onClick={() => void submit(false)}>{editing ? '保存' : importing ? '确认创建并导入 ' + rows.length + ' 条接口' : '创建接口域'}</Button>
      </>}
    </footer>
  </div>
}
