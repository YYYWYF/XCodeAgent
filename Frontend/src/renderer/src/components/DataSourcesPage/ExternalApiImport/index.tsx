import { Alert, Button, Checkbox, Tabs } from 'antd'
import { useEffect, useId, useState } from 'react'
import type { ExternalApiDataSource } from '../../../typings'
import QuickExternalOperation from '../QuickExternalOperation'
import { preview, type DocumentPreview, type Operation } from './model'
import CurlImport from './CurlImport'
import { curl, type CurlPreview } from './requests'
import TargetCard from './TargetCard'
import FileImport from './FileImport'
import { addressReview, AddressReview } from './AddressReview'
import './index.less'

type Props = {
  domains: ExternalApiDataSource[]
  initial: ExternalApiDataSource
  saving: boolean
  onSave: (sourceId: string, directoryId: string, op: Operation) => Promise<void>
  onClose: () => void
  onDirtyChange: (value: boolean) => void
  onImport: (domain: ExternalApiDataSource, directoryId: string, operations: Operation[]) => Promise<void>
}

/** 保留三种新增方式的独立草稿，共用目标域、地址复核和提交逻辑。 */
export default function ExternalOperationCreate({ initial, domains, saving, onClose, onSave, onDirtyChange, onImport }: Props) {
  const formId = useId()
  const [tab, setTab] = useState('file')
  const [dirty, setDirty] = useState(false)
  const [sourceId, setSourceId] = useState(initial.id)
  const [doc, setDoc] = useState<DocumentPreview>()
  const [selected, setSelected] = useState<string[]>([])
  const [text, setText] = useState('')
  const [result, setResult] = useState<CurlPreview>()
  const [customName, setCustomName] = useState('')
  const [problem, setProblem] = useState('')
  const [fileError, setFileError] = useState('')
  const [error, setError] = useState('')
  const [confirmed, setConfirmed] = useState('')
  const domain = domains.find(item => item.id === sourceId)
  const target = domain || initial
  const file = preview(doc?.rows || [], target)
  const command = preview(result ? [result.row] : [], target)
  const parsed = command.items[0]
  if (parsed) {
    parsed.op.name = customName
    // 目标域有路径前缀时，原始请求已包含此前缀就按相同地址处理。
    if (domain && result?.row.servers?.length === 1 && parsed.enabled) {
      const base = new URL(domain.baseUrl)
      const prefix = base.pathname.replace(/\/+$/, '')
      const original = result.row.op.path
      if (result.row.servers[0] === base.origin && (original === prefix || original.startsWith(prefix + '/'))) {
        parsed.servers = [domain.baseUrl]
      }
    }
  }
  const isFile = tab === 'file'
  const manual = tab === 'manual'
  const rows = manual ? [] : isFile ? file.items.filter(row => row.enabled && selected.includes(row.op.id)) : command.items.filter(row => row.enabled)
  const { directory, remaining } = file
  const { signature, mismatch } = addressReview(rows, target.baseUrl)
  const approved = confirmed === signature
  const issue = !domain || !directory ? '目标域或默认目录不存在，请重新选择' : rows.length > remaining
    ? '所选数量超过剩余容量，请减少选择' : ''
  useEffect(() => onDirtyChange(Boolean(dirty || doc || text)), [dirty, doc, text, onDirtyChange])

  /** 每次切换目标、选择或输入均重新要求确认来源差异。 */
  function reset(): void {
    setConfirmed('')
    setError('')
  }

  /** 编辑命令时保留手填的接口名称，清空命令时一并重置。 */
  function parseCommand(value: string): void {
    reset(); setText(value); setProblem('')
    if (!value.trim()) { setResult(undefined); setCustomName(''); return }
    try { setResult(curl(value)) }
    catch (cause) {
      setResult(undefined)
      setProblem(cause instanceof Error ? cause.message : '解析失败')
    }
  }

  /** 仅提交当前可用且已确认的接口，保存错误保留输入。 */
  async function submit(): Promise<void> {
    if (saving || blocked || !directory || !domain || !rows.length) return
    setError('')
    try { await onImport(domain, directory.id, rows.map(row => ({ ...row.op, name: row.op.name.trim() }))) }
    catch (cause) { setError(cause instanceof Error ? cause.message : '导入失败') }
  }

  const card = <TargetCard domain={domain} domains={domains} onChange={id => { reset(); setSourceId(id) }} />
  const blocked = !!issue || !remaining || (!manual && (!rows.length || (mismatch && !approved) || rows.some(row => !row.op.name.trim())))
  return <div className="external-import">
    <Tabs activeKey={tab} onChange={key => { reset(); setTab(key) }}
      items={[['manual', '手动填写'], ['file', '文件导入'], ['curl', 'cURL 导入']].map(([key, label]) => ({ key, label, disabled: saving }))} />
    <fieldset disabled={saving} className="import-body">
        {manual && card}
        <div hidden={!manual}>
          <QuickExternalOperation formId={formId} saving={saving || !directory || !remaining || !domain}
            onDirtyChange={setDirty} onSave={async op => {
              if (domain && directory && remaining) await onSave(domain.id, directory.id, op)
            }} />
        </div>
        <div hidden={!isFile}>
          <FileImport target={card} document={doc} items={file.items} selected={selected}
            onSelect={ids => { reset(); setSelected(ids) }}
            onLoad={(next, reason) => {
              reset(); setDoc(next); setFileError(reason || '')
              setSelected(next?.rows.filter(row => !row.error).map(row => row.op.id) || [])
            }} />
          {fileError && <Alert type="error" showIcon message={fileError} />}
        </div>
        {tab === 'curl' && <CurlImport domain={domain} domains={domains} saving={saving}
          text={text} result={result} problem={problem} item={parsed} onText={parseCommand} onName={setCustomName}
          onDomain={id => { reset(); setSourceId(id) }} />}
        {isFile && <AddressReview rows={rows} target={target.baseUrl} checked={approved} onChange={value => setConfirmed(value ? signature : '')} />}
        {tab === 'curl' && parsed?.enabled && mismatch && <aside className="import-address">
          <div>
            <strong>请求地址与目标域不一致</strong>
            <div className="import-urls">最终地址　<code>{target.baseUrl.replace(/\/+$/, '') + parsed.op.path}</code></div>
            <Checkbox checked={approved} onChange={event => setConfirmed(event.target.checked ? signature : '')}>确认使用所选接口域</Checkbox>
          </div>
        </aside>}
        {(error || issue) && <Alert type="error" showIcon message={error || issue} />}
    </fieldset>
    <footer className="import-footer">
      <div>{isFile && <div>已选择 <b>{rows.length}</b> 条</div>}<span>当前域还可导入 {tab === 'curl' ? <b>{remaining}</b> : remaining} 条</span></div>
      <Button disabled={saving} onClick={onClose}>取消</Button>
      {manual ? <Button form={formId} htmlType="submit" type="primary" loading={saving} disabled={blocked}>保存接口</Button>
        : <Button type="primary" loading={saving} onClick={submit} disabled={blocked}>
          {isFile ? '导入 ' + rows.length + ' 条接口' : '导入接口'}
        </Button>}
    </footer>
  </div>
}
