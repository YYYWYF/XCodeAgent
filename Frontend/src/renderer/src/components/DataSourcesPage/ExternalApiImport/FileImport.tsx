import { FileTextOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import type { ReactNode } from 'react'
import { Button, Checkbox, Input, Select, Spin } from 'antd'
import { useEffect, useRef, useState } from 'react'
import type { DocumentPreview, preview } from './model'

type Props = {
  target: ReactNode
  beforeList?: ReactNode
  document?: DocumentPreview
  items: ReturnType<typeof preview>['items']
  selected: string[]
  onSelect: (ids: string[]) => void
  onLoad: (doc?: DocumentPreview, error?: string) => void
}

/** 解析线程随文件更换和面板关闭销毁，防止旧结果覆盖当前选择。 */
export default function FileImport({ target, beforeList, document, items, selected, onSelect, onLoad }: Props) {
  const worker = useRef<Worker>()
  const input = useRef<HTMLInputElement>(null)
  const [loading, setLoading] = useState(false)
  const [name, setName] = useState('')
  const [keyword, setKeyword] = useState('')
  const [group, setGroup] = useState('')
  const [status, setStatus] = useState('')
  useEffect(() => () => { worker.current?.terminate(); worker.current = undefined }, [])

  /** 仅接受单个文档，解析失败后仍能再次选择同一文件。 */
  function choose(files: FileList | null): void {
    if (!files?.length) return
    worker.current?.terminate()
    worker.current = undefined
    setName(''); setLoading(false)
    if (files.length !== 1) { onLoad(undefined, '每次仅支持一个 JSON 文件'); return }
    const file = files[0]
    setName(file.name); onLoad(); setKeyword(''); setGroup(''); setStatus('')
    const task = new Worker(new URL('./parse.worker.ts', import.meta.url), { type: 'module' })
    worker.current = task
    setLoading(true)
    /** 限制恶意或异常文档的解析时长。 */
    const timer = setTimeout(() => finish(undefined, '解析超时，请拆分文件后重试'), 15000)
    /** 只处理当前任务的结束通知。 */
    function finish(doc?: DocumentPreview, error?: string): void {
      clearTimeout(timer)
      task.terminate()
      if (worker.current !== task) return
      worker.current = undefined
      setLoading(false); onLoad(doc, error)
    }
    task.onmessage = ({ data }) => finish(data.error ? undefined : data, data.error)
    task.onerror = () => finish(undefined, '文件解析失败，请检查 JSON 格式')
    task.postMessage(file)
  }

  const groups = Array.from(new Set(items.map(row => row.group || '未分类')))
  const states = ['已选择', ...Array.from(new Set(items.map(row => row.status)))]
  const visible = items.filter(row => (!group || group === (row.group || '未分类'))
    && (status === '已选择' ? row.enabled && selected.includes(row.op.id) : !status || status === row.status)
    && (row.op.name + ' ' + row.op.path).toLowerCase().includes(keyword.trim().toLowerCase()))
  const eligible = visible.filter(row => row.enabled).map(row => row.op.id)
  const count = eligible.filter(id => selected.includes(id)).length
  /** 全选只改变筛选范围内的可用行。 */
  function toggle(ids: string[], value: boolean): void {
    onSelect(value ? Array.from(new Set([...selected, ...ids])) : selected.filter(id => !ids.includes(id)))
  }
  const multiSource = new Set(items.map(item => item.servers?.join('、') || '未声明地址')).size > 1
  return <>
    <input ref={input} hidden type="file" accept=".json" onChange={event => { choose(event.target.files); event.target.value = '' }} />
    {!target && document ? <section className="domain-file-summary"
      onDragOver={event => event.preventDefault()} onDrop={event => { event.preventDefault(); choose(event.dataTransfer.files) }}>
      <FileTextOutlined />
      <strong title={name}>{name}</strong>
      <small>{document.title.split(' · ')[0]} · {items.length} 个接口</small>
      <Button type="link" onClick={() => input.current?.click()}>更换文件</Button>
    </section> : <div className={target ? 'import-pair' : 'import-pair import-upload-only'}>
      <section className="import-card import-file" onClick={() => input.current?.click()} onDragOver={event => event.preventDefault()}
        onDrop={event => { event.preventDefault(); choose(event.dataTransfer.files) }}>
        <div className="import-heading">来源文件
          <Button type="link" icon={name ? <ReloadOutlined /> : undefined}>
            {name ? '更换文件' : '选择文件'}
          </Button>
        </div>
        <div className="import-identity">{loading ? <Spin size="small" /> : <FileTextOutlined />}
          <strong title={name}>{name || '选择或拖入 JSON 文件'}</strong>
        </div>
        <small>{loading ? '正在解析…' : document?.title || 'Swagger 2 / 3、Postman Collection · 最大 2 MB'}</small>
      </section>
      {target && <span className="import-direction" aria-hidden="true">{'=>'}</span>}
      {target}
    </div>}
    {document && <>
      {beforeList}
      <div className="import-tools">
        <strong>接口列表</strong><span className="import-count">{visible.length}</span>
        <div className="import-filters">
          <Input allowClear prefix={<SearchOutlined />} aria-label="搜索接口名称或路径" placeholder="搜索接口名称或路径"
            value={keyword} onChange={event => setKeyword(event.target.value)} />
          <Select aria-label="分类" value={group} onChange={setGroup} popupClassName="source-operation-method-menu"
            options={['', ...groups].map(value => ({ value, label: value || '全部分类' }))} />
          <Select aria-label="状态" value={status} onChange={setStatus} popupClassName="source-operation-method-menu"
            options={['', ...states].map(value => ({ value, label: value || '全部状态' }))} />
        </div>
      </div>
      <div className="import-list"><table><thead><tr>
        <th><Checkbox aria-label="全选当前可导入接口" disabled={!eligible.length} checked={!!count && count === eligible.length}
          indeterminate={!!count && count < eligible.length} onChange={event => toggle(eligible, event.target.checked)} /></th>
        <th>方法</th><th>请求路径</th><th>接口名称</th><th>分类</th><th>导入状态</th>
      </tr></thead><tbody>{visible.map(({ op, group, servers, status, enabled, error, warnings }) =>
        <tr key={op.id}>
          <td><Checkbox disabled={!enabled} checked={enabled && selected.includes(op.id)} aria-label={op.method + ' ' + op.path}
            onChange={event => toggle([op.id], event.target.checked)} /></td>
          <td><span className="import-method" data-method={op.method}>{op.method}</span></td>
          <td><code>{op.path}</code>{multiSource && <small>{servers?.join('、') || '未声明地址'}</small>}</td>
          <td>{op.name}</td><td>{group || '未分类'}</td>
          <td><span className="import-status" data-status={status}>{status}</span>
            {(error || warnings.length > 0) && <small>{error || warnings.join('；')}</small>}</td>
        </tr>)}
        {!visible.length && <tr><td colSpan={6}>没有匹配的接口</td></tr>}
      </tbody></table></div>
    </>}
  </>
}
