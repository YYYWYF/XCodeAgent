import { type DocumentPreview, type Row, validateRow } from './model'
import { swagger } from './swagger'
import { postman } from './requests'

/** 在隔离线程内读取单个 JSON，限制文件、预览数量和展开后的总大小。 */
async function parse(file: File): Promise<DocumentPreview> {
  if (!/\.json$/i.test(file.name) || !file.size || file.size > 2 * 1024 * 1024) throw Error('请选择不超过 2 MB 的非空 JSON 文件')
  const root = JSON.parse(await file.text())
  const rows: Row[] = []
  let bytes = 0
  /** 单接口转换失败只禁用对应行，文件级限制统一阻止预览。 */
  function add(row: Row, convert: () => void): void {
    if (rows.length >= 400) throw Error('单次最多预览 400 条接口，请拆分文件')
    try { convert(); validateRow(row) }
    catch (error) {
      row.error = error instanceof Error && error.constructor === Error ? error.message : '接口定义或 JSON 样例格式错误'
      // 无效行只展示摘要，不把失败样例带回界面线程。
      delete row.op.requestSample
      delete row.op.responseSample
      row.op.requestStructure = null
      row.op.responseStructure = null
    }
    bytes += new TextEncoder().encode(JSON.stringify(row)).length
    if (bytes > 24 * 1024 * 1024) throw Error('展开后的文档过大，请拆分文件')
    rows.push(row)
  }
  let title: string
  if (root?.swagger === '2.0' || /^3\.[01]\.\d+$/.test(root?.openapi)) {
    title = 'Swagger ' + (root.swagger || root.openapi) + ' · ' + (root.info?.title || '')
    swagger(root, root.swagger === '2.0', add)
  } else if (Array.isArray(root?.item) && /\/collection\/v2\.[01]\.0\/collection\.json$/.test(root.info?.schema)) {
    title = 'Postman Collection · ' + (root.info.name || '')
    postman(root, add)
  } else throw Error('仅支持 Swagger 2.0、OpenAPI 3.0 / 3.1 或 Postman Collection 2.0 / 2.1 JSON')
  if (!rows.length) throw Error('未找到接口定义')
  const name = root.swagger || root.openapi ? root.info?.title : root.info?.name
  return { title, suggestedName: typeof name === 'string' ? name.trim() : '', rows }
}

/** 只回传标准化候选项或错误提示，不回显文档原文。 */
self.onmessage = async (event: MessageEvent<File>) => {
  try { self.postMessage(await parse(event.data)) }
  catch (error) { self.postMessage({ error: error instanceof Error && error.constructor === Error ? error.message : 'JSON 文档格式错误' }) }
}
