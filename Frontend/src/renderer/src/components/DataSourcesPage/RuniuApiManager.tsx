import { ApiOutlined, CloseOutlined, DeleteOutlined } from '@ant-design/icons'
import { Alert, Button, Empty, Form, Input, Modal, Spin } from 'antd'
import { useEffect, useId, useState } from 'react'
import { createDataSource, deleteDataSource, requestDataSourceDetails, requestDataSources, requestSourceReferences, updateDataSource } from '../../service/dataSources'
import { cx } from '../../utils'
import type { ExternalApiDataSource } from '../../typings'
import WorkbenchDrawer from '../AiChatPanel/components/WorkbenchDrawer'
import './DataSourcesDrawer.less'
import './RuniuApiManager.less'

type Values = { name: string; key: string; fields: { name: string; description?: string }[] }

/** 在独立入口维护孺牛流程，复用数据源 AG-UI 和字段结构存储。 */
export default function RuniuApiManager({ workspace, theme, onClose }: { workspace: string; theme: 'light' | 'dark'; onClose: () => void }) {
  const [sources, setSources] = useState<ExternalApiDataSource[]>([])
  const [editing, setEditing] = useState<ExternalApiDataSource | null>()
  const [deleting, setDeleting] = useState<{ source: ExternalApiDataSource; references: string[] }>()
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const formId = useId()
  const requestFieldsLabelId = `${formId}-request-fields`
  /** 从公开目录中选取含流程标识的接口。 */
  const list = (items: Awaited<ReturnType<typeof requestDataSources>>['sources']) =>
    items.filter((item): item is ExternalApiDataSource => item.type === 'external_api' && Boolean(item.runiuRelatedKey))

  useEffect(() => {
    let live = true
    requestDataSources(workspace).then((catalog) => { if (live) setSources(list(catalog.sources)) })
      .catch((reason) => { if (live) setError(String(reason)) })
      .finally(() => { if (live) setLoading(false) })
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

  /** 删除前读取正式映射引用，查询失败时保留列表并显示原因。 */
  async function prepareDelete(source: ExternalApiDataSource) {
    setBusy(true)
    setError('')
    try {
      const references = await requestSourceReferences(workspace, source.id)
      setDeleting({ source, references })
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '读取接口映射引用失败。')
    } finally {
      setBusy(false)
    }
  }

  /** 一条孺牛接口独占一份数据源配置，删除成功后使用服务端返回的目录更新列表。 */
  async function removeSource(sourceId: string) {
    setBusy(true)
    setError('')
    try {
      setSources(list((await deleteDataSource(workspace, sourceId)).sources))
      setDeleting(undefined)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '删除孺牛接口失败。')
    } finally {
      setBusy(false)
    }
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
  const fields = Object.entries(properties).map(([name, field]) => ({ name, description: field.description }))
  const initialValues: Values = {
    name: editing?.name || '',
    key: editing?.runiuRelatedKey || '',
    fields: fields.length ? fields : [{ name: '', description: '' }]
  }
  const failure = error && <Alert type="error" showIcon message={error} />
  return <WorkbenchDrawer label="孺牛 API 开发" size="compact" onClose={busy || editing !== undefined || deleting ? undefined : onClose}>
    <div className="runiu-api-drawer">
      <div className="source-drawer-list">
        <header className="source-drawer-header">
          <ApiOutlined />
          <div>
            <h3>孺牛 API 开发</h3>
            <p>管理孺牛流程接口及其请求字段</p>
          </div>
          <Button type="text" icon={<CloseOutlined />} aria-label="关闭孺牛 API 开发" disabled={busy} onClick={onClose} />
        </header>
        <div className="source-drawer-tools">
          <div className="source-drawer-tool-row">
            <span className="source-drawer-static-hint">接口列表</span>
            <div className="source-drawer-tool-actions">
              <Button type="primary" disabled={busy || loading} onClick={() => void open()}>新增接口</Button>
            </div>
          </div>
        </div>
        <div className="runiu-api-drawer-body">
          {editing === undefined && !deleting && failure}
          <Spin spinning={loading}>
            <ul className="source-drawer-rows" aria-label="孺牛接口">
              {sources.map((source) => (
                <li className="source-api-row" key={source.id}>
                  <button type="button" className="source-api-row-open" disabled={busy} onClick={() => void open(source)}>
                    <code className="source-method">POST</code>
                    <strong title={source.name}>{source.name}</strong>
                    <span className="source-api-row-path" title={source.runiuRelatedKey}>关联 Key {source.runiuRelatedKey}</span>
                  </button>
                  <Button
                    className="source-api-row-delete"
                    size="small"
                    icon={<DeleteOutlined />}
                    disabled={busy}
                    aria-label={`删除接口 ${source.name}`}
                    onClick={() => void prepareDelete(source)}
                  >删除</Button>
                </li>
              ))}
            </ul>
            {!loading && !error && !sources.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无孺牛接口" />}
          </Spin>
        </div>
      </div>
    </div>
    {deleting && (
      <Modal
        centered
        open
        wrapClassName={cx('data-source-editor-modal-wrap', `theme-${theme}`)}
        className={cx('runiu-api-editor')}
        title={`删除孺牛接口「${deleting.source.name}」？`}
        okText="删除"
        cancelText="取消"
        okButtonProps={{ danger: true, disabled: busy }}
        confirmLoading={busy}
        cancelButtonProps={{ disabled: busy }}
        onOk={() => void removeSource(deleting.source.id)}
        onCancel={() => { if (!busy) { setDeleting(undefined); setError('') } }}
      >
        {failure}
        {deleting.references.length
          ? <p>此接口已被 {deleting.references.join('、')} 使用。删除后，请为这些接口重新配置数据来源。</p>
          : <p>此接口暂无正式映射引用。</p>}
      </Modal>
    )}
    {editing !== undefined && <Modal centered className={cx('data-source-editor-modal', 'runiu-api-editor')} wrapClassName={cx('data-source-editor-modal-wrap', `theme-${theme}`)} open title={editing ? '编辑孺牛 API' : '新增孺牛 API'} okText="保存配置" cancelText="取消" confirmLoading={busy}
      okButtonProps={{ htmlType: 'submit', form: formId }} onCancel={() => { if (!busy) { setEditing(undefined); setError('') } }}>
      {failure}
      <Form id={formId} layout="vertical" initialValues={initialValues} onFinish={save}>
        <Form.Item name="name" label="接口名称" rules={[{ required: true, whitespace: true }]}><Input /></Form.Item>
        <Form.Item name="key" label="关联 Key" rules={[{ required: true, whitespace: true, message: '请输入流程的关联 Key' }]}><Input /></Form.Item>
        <Form.Item label={<span id={requestFieldsLabelId}>请求体</span>} required>
          <Form.List name="fields">
            {(rows, { add, remove }) => (
              <>
                <table className="runiu-request-fields" aria-labelledby={requestFieldsLabelId}>
                  <thead>
                    <tr><th scope="col">字段 Key</th><th scope="col">字段描述</th><th /></tr>
                  </thead>
                  <tbody>
                    {rows.map((row) => (
                      <tr key={row.key}>
                        <td><Form.Item name={[row.name, 'name']} rules={[{ required: true, whitespace: true }]}><Input aria-label="字段 Key" /></Form.Item></td>
                        <td><Form.Item name={[row.name, 'description']}><Input aria-label="字段描述" /></Form.Item></td>
                        <td>
                          {rows.length > 1 && <Button type="link" htmlType="button" onClick={() => remove(row.name)}>删除</Button>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <Button className="runiu-add-field" htmlType="button" onClick={() => add({})}>添加字段</Button>
              </>
            )}
          </Form.List>
        </Form.Item>
      </Form>
    </Modal>}
  </WorkbenchDrawer>
}
