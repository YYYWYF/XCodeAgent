import { CloseOutlined, PlusOutlined } from '@ant-design/icons'
import { Alert, Button, Form, Input, List, Modal, Space } from 'antd'
import { useEffect, useId, useState } from 'react'
import { createDataSource, requestDataSourceDetails, requestDataSources, updateDataSource } from '../../service/dataSources'
import { cx } from '../../utils'
import type { ExternalApiDataSource } from '../../typings'
import WorkbenchDrawer from '../AiChatPanel/components/WorkbenchDrawer'
import './RuniuApiManager.less'

type Values = { name: string; key: string; fields: { name: string; description?: string }[] }

/** 在独立入口维护孺牛流程，复用数据源 AG-UI 和字段结构存储。 */
export default function RuniuApiManager({ workspace, theme, onClose }: { workspace: string; theme: 'light' | 'dark'; onClose: () => void }) {
  const [sources, setSources] = useState<ExternalApiDataSource[]>([])
  const [editing, setEditing] = useState<ExternalApiDataSource | null>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const formId = useId()
  /** 从公开目录中选取含流程标识的接口。 */
  const list = (items: Awaited<ReturnType<typeof requestDataSources>>['sources']) =>
    items.filter((item): item is ExternalApiDataSource => item.type === 'external_api' && Boolean(item.runiuRelatedKey))

  useEffect(() => {
    let live = true
    requestDataSources(workspace).then((catalog) => { if (live) setSources(list(catalog.sources)) })
      .catch((reason) => { if (live) setError(String(reason)) })
    return () => { live = false }
  }, [workspace])

  /** 新增时清空表单，编辑时按稳定标识读取完整字段说明。 */
  async function open(source?: ExternalApiDataSource) {
    setBusy(true)
    setError('')
    try {
      const current = source ? list((await requestDataSourceDetails(workspace, source.id)).sources).find((s) => s.id === source.id) : null
      if (source && !current) throw new Error('孺牛接口不存在。')
      setEditing(current || null)
    } catch (reason) { setError(String(reason)) }
    finally { setBusy(false) }
  }

  /** 保存模板关联 Key 和一组具名请求字段，编辑时保留已有映射引用的 ID。 */
  async function save(values: Values) {
    const fields = values.fields || []
    if (!fields.length) { setError('请至少配置一个请求字段。'); return }
    const keys = fields.map((field) => field.name.trim())
    if (new Set(keys).size !== keys.length) { setError('请求体字段 Key 不能重复。'); return }
    const name = values.name.trim()
    const directory = editing?.directories[0]
    const operation = directory?.operations[0]
    const source: ExternalApiDataSource = {
      type: 'external_api', id: editing?.id || crypto.randomUUID(), name, runiuRelatedKey: values.key.trim(),
      baseUrl: '${RUNIU_CREATE_TICKET_URL}', baseUrlConfigKey: 'runiu.template.create-ru-niu-ticket-url', timeoutMs: 10000, headers: [],
      directories: [{ id: directory?.id || crypto.randomUUID(), name: '默认目录', operations: [{
        id: operation?.id || crypto.randomUUID(), name, description: '', method: 'POST', path: '/',
        pathParameters: [], queryParameters: [], headers: [], responseStructure: null,
        requestSample: Object.fromEntries(keys.map((key) => [key, null])),
        requestStructure: { type: 'object', properties: Object.fromEntries(fields.map((field) => [field.name.trim(), { type: 'null', description: field.description?.trim() }])) }
      }] }]
    }
    setBusy(true)
    setError('')
    try {
      setSources(list((await (editing ? updateDataSource : createDataSource)(workspace, source)).sources))
      setEditing(undefined)
    } catch (reason) { setError(String(reason)) }
    finally { setBusy(false) }
  }
  const properties = editing?.directories[0]?.operations[0]?.requestStructure?.properties || {}
  const initialValues: Values = {
    name: editing?.name || '',
    key: editing?.runiuRelatedKey || '',
    fields: Object.entries(properties).map(([name, field]) => ({ name, description: field.description }))
  }
  const failure = error && <Alert type="error" showIcon message={error} />
  return <WorkbenchDrawer label="孺牛 API 开发" onClose={busy || editing !== undefined ? undefined : onClose}>
    <div className="runiu-api-drawer">
      <header className="runiu-api-drawer-header">
        <Button type="text" icon={<CloseOutlined />} aria-label="关闭孺牛 API 开发" disabled={busy} onClick={onClose} />
        <h3>孺牛 API 开发</h3>
        <Button type="primary" icon={<PlusOutlined />} disabled={busy} onClick={() => void open()}>新增接口</Button>
      </header>
      <div className="runiu-api-drawer-body">
        {editing === undefined && failure}
        <List dataSource={sources} locale={{ emptyText: '暂无孺牛 API' }} renderItem={(source) =>
          <List.Item><Button type="link" disabled={busy} onClick={() => void open(source)}>{source.name}</Button>{source.runiuRelatedKey}</List.Item>} />
      </div>
    </div>
    {editing !== undefined && <Modal centered className={cx('data-source-editor-modal')} wrapClassName={cx('data-source-editor-modal-wrap', `theme-${theme}`)} open title={editing ? '编辑孺牛 API' : '新增孺牛 API'} okText="保存配置" cancelText="取消" confirmLoading={busy}
      okButtonProps={{ htmlType: 'submit', form: formId }} onCancel={() => { if (!busy) { setEditing(undefined); setError('') } }}>
      {failure}
      <Form id={formId} layout="vertical" initialValues={initialValues} onFinish={save}>
        <Form.Item name="name" label="接口名称" rules={[{ required: true, whitespace: true }]}><Input /></Form.Item>
        <Form.Item name="key" label="关联 Key" rules={[{ required: true, whitespace: true, message: '请输入流程的关联 Key' }]}><Input /></Form.Item>
        <Form.List name="fields">{(rows, { add, remove }) => <>
          <table style={{ width: '100%' }}><caption>请求体</caption><thead><tr><th>字段 Key</th><th>字段描述</th><th /></tr></thead>
            <tbody>{rows.map((row) => <tr key={row.key}>
              <td><Form.Item name={[row.name, 'name']} rules={[{ required: true, whitespace: true }]}><Input aria-label="字段 Key" /></Form.Item></td>
              <td><Form.Item name={[row.name, 'description']}><Input aria-label="字段描述" /></Form.Item></td>
              <td><Button type="link" onClick={() => remove(row.name)}>删除</Button></td>
            </tr>)}</tbody></table><Space><Button onClick={() => add({})}>添加字段</Button></Space>
        </>}</Form.List>
      </Form>
    </Modal>}
  </WorkbenchDrawer>
}
