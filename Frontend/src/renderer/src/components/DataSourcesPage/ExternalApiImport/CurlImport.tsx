import { CheckCircleOutlined, CloseCircleOutlined, DeleteOutlined, InfoCircleOutlined } from '@ant-design/icons'
import CurlCommandEditor from './CurlCommandEditor'
import { Alert, Button, Input, Select, Tabs } from 'antd'
import { useId, useRef } from 'react'
import type { ExternalApiDataSource } from '../../../typings'
import type { preview } from './model'
import type { CurlEntry, CurlPreview } from './requests'
import './curl.less'

type Props = {
  domain?: ExternalApiDataSource
  domains: ExternalApiDataSource[]
  saving: boolean
  text: string
  result?: CurlPreview
  problem: string
  item?: ReturnType<typeof preview>['items'][number]
  onText: (text: string) => void
  onName: (name: string) => void
  onDomain: (id: string) => void
}

/** 按请求原顺序显示预览值，重复参数分别保留。 */
function Entries({ entries, header = false }: { entries: CurlEntry[]; header?: boolean }) {
  if (!entries.length) return <small>{header ? '无请求头' : '无查询参数'}</small>
  return <div className="curl-entries" tabIndex={0}>
    <div><span>{header ? '请求头名称' : '参数名'}</span><span>值</span></div>
    {entries.map(([name, value], index) => <div key={index}><code>{name}</code><code>{value}</code></div>)}
  </div>
}

/** 在同一个工作区编辑命令和核对结果，命令文本始终只保存在当前草稿中。 */
export default function CurlImport({ domain, domains, saving, text, result, problem, item, onText, onName, onDomain }: Props) {
  const editor = useRef<HTMLTextAreaElement>(null)
  const id = useId()
  const op = item?.op
  return <section className="curl-import">
    <div className="curl-target">
      <strong>导入到接口域</strong>
      <Select aria-label="导入到接口域" value={domain?.id} disabled={saving} onChange={onDomain}
        placeholder="请选择接口域" popupClassName="source-operation-method-menu"
        options={domains.map(source => ({ value: source.id, label: source.name }))} />
      <code>{domain?.baseUrl}</code>
    </div>
    <div className="curl-split">
      <div>
        <div className="curl-heading">
          <strong><label htmlFor={id}>cURL 命令</label></strong>
          <Button type="link" icon={<DeleteOutlined />} disabled={!text} onClick={() => { onText(''); editor.current?.focus() }}>清空</Button>
        </div>
        <CurlCommandEditor id={id} editor={editor} text={text} onText={onText} />
      </div>
      <div>
        <div className="curl-heading">
          <strong>解析结果</strong>
          <span role="status" className="import-status" data-status={result ? '可导入' : '无法导入'} hidden={!result && !problem}>
            {result ? <><CheckCircleOutlined />解析成功</> : <><CloseCircleOutlined />解析失败</>}
          </span>
        </div>
        {item && op && result ? <>
          <div className="curl-route"><span>请求路径</span><span className="import-method" data-method={op.method}>{op.method}</span><code>{op.path}</code></div>
          <label className="curl-name"><span>接口名称</span>
            <Input required maxLength={256} placeholder="请输入接口名称" value={op.name} onChange={event => onName(event.target.value)} />
          </label>
          <Tabs key={op.id} tabBarGutter={26} defaultActiveKey={result.query.length ? 'query' : result.headers.length ? 'header' : 'body'}
            items={[
              { key: 'query', label: <>查询参数 <span>{result.query.length}</span></>, children: <Entries entries={result.query} /> },
              { key: 'header', label: <>请求头 <span>{result.headers.length}</span></>, children: <Entries entries={result.headers} header /> },
              { key: 'body', label: '请求体', children: op.requestSample === undefined ? <small>无请求体</small> : <pre>{JSON.stringify(op.requestSample, null, 2)}</pre> }
            ]} />
          {!!item.warnings.length && <small>{item.warnings.join('；')}</small>}
          {!item.enabled && <Alert type="warning" showIcon message={item.error || (item.status === '已存在' ? '目标域已存在相同方法和路径的接口' : item.status)} />}
        </> : problem ? <Alert type="error" showIcon message={problem} /> : <small>粘贴命令后，自动显示请求方法、路径和参数。</small>}
      </div>
    </div>
    <small className="curl-note"><InfoCircleOutlined /> cURL 只包含请求信息，响应结构可在调试后补充。</small>
  </section>
}
