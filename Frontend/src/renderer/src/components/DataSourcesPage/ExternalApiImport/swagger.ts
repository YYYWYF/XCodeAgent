import type { DataSourceJsonStructure as Structure, DataSourceFieldType } from '../../../typings'
import { candidate, parameter, warn, type Row } from './model'

// 外部文档的动态字段仅在解析边界访问，转换结果由接口模型约束。
type Spec = Record<string, any>
const types = ['string', 'integer', 'number', 'boolean', 'object', 'array', 'null']

/** 仅沿当前文档的 JSON Pointer 查找，不请求外部文件。 */
function resolve(root: Spec, input: Spec): Spec {
  let node = input
  for (let depth = 0; node?.$ref; depth++) {
    if (depth >= 24) throw Error('引用层级过深或存在循环')
    if (typeof node.$ref !== 'string' || !node.$ref.startsWith('#/')) throw Error('不支持外部引用')
    node = node.$ref.slice(2).split('/').reduce((obj: Spec, part: string) => {
      const key = decodeURIComponent(part).replace(/~1/g, '/').replace(/~0/g, '~')
      if (!obj || !Object.prototype.hasOwnProperty.call(obj, key)) throw Error('找不到引用定义')
      return obj[key]
    }, root)
  }
  if (!node || typeof node !== 'object' || Array.isArray(node)) throw Error('接口定义格式错误')
  return node
}

/** 生成样例和结构，保留字段描述、声明类型及数组元素。 */
function body(root: Spec, row: Row, media: Spec, side: 'request' | 'response'): void {
  let remaining = 3000
  /** 限制引用展开规模，组合模型存在歧义时提示核对。 */
  function visit(input: Spec, example: any, depth: number): [unknown, Structure] {
    if (--remaining < 0 || depth > 16) throw Error('结构过大、嵌套过深或存在循环引用')
    let node = resolve(root, input)
    if (node.allOf) {
      const properties = new Map<string, unknown>()
      for (const part of [...node.allOf, node]) {
        const obj = resolve(root, part)
        if (!obj.properties || (obj !== node && obj.allOf)) {
          if (obj === node && (!obj.type || obj.type === 'object')) continue
          throw Error('无法合并组合结构')
        }
        for (const [key, value] of Object.entries(obj.properties)) {
          if (properties.has(key) && JSON.stringify(properties.get(key)) !== JSON.stringify(value)) throw Error('组合结构字段冲突')
          properties.set(key, value)
        }
      }
      node = { ...node, type: 'object', properties: Object.fromEntries(properties) }
    }
    const choices = node.oneOf || node.anyOf
    if (choices) {
      warn(row, '多选结构仅展示首个分支')
      node = resolve(root, choices[0])
    }
    const sample = example ?? node.example ?? node.examples?.[0] ?? node.default ?? node.enum?.[0]
    const declared = Array.isArray(node.type) ? node.type.filter((t: string) => t !== 'null') : [node.type]
    if (declared.length > 1 || node.not || node.additionalProperties) warn(row, '请核对联合类型或动态字段')
    const type: DataSourceFieldType = declared[0] || (node.properties ? 'object' : node.items || Array.isArray(sample) ? 'array'
      : sample != null ? typeof sample : 'string')
    if (!types.includes(type)) throw Error('无法识别字段类型')
    const structure: Structure = { type }
    if (typeof node.description === 'string') structure.description = node.description.slice(0, 1024)
    if (type === 'object') {
      const obj = sample && typeof sample === 'object' && !Array.isArray(sample) ? sample : {}
      const props = node.properties || {}
      const keys = new Set([...Object.keys(props), ...Object.keys(obj)])
      const pairs = Array.from(keys, key => [key, visit(Object.prototype.hasOwnProperty.call(props, key) ? props[key] : {}, obj[key], depth + 1)] as const)
      structure.properties = Object.fromEntries(pairs.map(([key, pair]) => [key, pair[1]]))
      return [Object.fromEntries(pairs.map(([key, pair]) => [key, pair[0]])), structure]
    }
    if (type === 'array') {
      const values = Array.isArray(sample) && sample.length ? sample : [undefined]
      const results = values.map(item => visit(node.items || {}, item, depth + 1))
      structure.items = results[0][1]
      return [results.map(pair => pair[0]), structure]
    }
    const matches = type === 'integer' ? Number.isInteger(sample) : typeof sample === type
    return [matches ? sample : type === 'string' ? '' : type === 'boolean' ? false : type === 'null' ? null : 0, structure]
  }
  const example = media.example ?? (Object.values(media.examples || {})[0] as Spec)?.value
  if (!media.schema && example == null) { warn(row, '缺少 JSON 结构'); return }
  const [value, structure] = visit(media.schema || {}, example, 0)
  row.op[side === 'request' ? 'requestSample' : 'responseSample'] = value
  row.op[side === 'request' ? 'requestStructure' : 'responseStructure'] = structure
}

/** 提取服务器默认值及路径前缀，不携带 URL 凭据、查询和片段。 */
function addresses(row: Row, servers: Spec[]): void {
  row.servers = servers.map(server => {
    const raw = server.url.replace(/\{([^}]+)\}/g, (_: string, name: string) => server.variables?.[name]?.default ?? '{}')
    if (raw.includes('{}') || raw.startsWith('//')) return '地址未解析'
    const url = new URL(raw, 'https://local.invalid/')
    if (!/^https?:$/.test(url.protocol) || url.username || url.password) throw Error('服务地址格式错误')
    const prefix = url.pathname.replace(/\/+$/, '')
    return /^https?:\/\//i.test(raw) ? url.origin + prefix : prefix || '/'
  })
  if (row.servers[0]?.startsWith('/')) row.prefix = row.servers[0].replace(/\/+$/, '')
  else if (row.servers[0]?.startsWith('http')) row.prefix = new URL(row.servers[0]).pathname.replace(/\/+$/, '')
}

/** 读取 JSON 和带有 +json 后缀的媒体类型。 */
function json(content: Spec = {}): Spec | undefined {
  const key = Object.keys(content).find(type => /^application\/(?:[^;]+\+)?json(?:;|$)/i.test(type))
  return key ? content[key] : undefined
}

/** 共用路径参数及样例转换，分别处理 Swagger 2 和 OpenAPI 3 的正文与地址。 */
export function swagger(root: Spec, v2: boolean, add: (row: Row, parse: () => void) => void): void {
  for (const [path, raw] of Object.entries<Spec>(root.paths || {})) {
    let item: Spec
    try { item = resolve(root, raw) }
    catch { add(candidate('?', path), () => { throw Error('路径引用无效') }); continue }
    for (const method of Object.keys(item).filter(key => /^(get|post|put|delete|options|head|trace|patch)$/i.test(key))) {
      const row = candidate(method, path)
      add(row, () => {
        const op = resolve(root, item[method])
        row.op.name = op.summary?.trim() || op.operationId?.trim() || row.op.name
        row.op.description = op.description?.trim() || ''
        row.group = op.tags?.join('、') || ''
        const schemes = op.schemes || root.schemes
        addresses(row, v2 ? root.host ? (schemes?.length ? schemes : ['https']).map((s: string) =>
          ({ url: s + '://' + root.host + (root.basePath || '') })) : root.basePath ? [{ url: root.basePath }] : []
          : op.servers || item.servers || root.servers || [])
        if ((op.security ?? root.security)?.length) warn(row, '需单独配置鉴权')
        let request: Spec | undefined
        for (const rawParam of [...(item.parameters || []), ...(op.parameters || [])]) {
          const p = resolve(root, rawParam)
          if (p.in === 'body' && v2) { request = p; continue }
          if (p.in === 'formData') throw Error('暂不支持表单或文件请求')
          if (!['path', 'query', 'header'].includes(p.in)) { warn(row, '部分参数需手动配置'); continue }
          const schema = resolve(root, p.schema || p)
          const scalar = types.slice(0, 4).includes(schema.type)
          if (!scalar) warn(row, '复合或缺失类型的参数已按字符串处理')
          parameter(row, p.in, p.name, { type: scalar ? schema.type : 'string', required: p.in === 'path' || p.required === true,
            description: (p.description || schema.description || '').slice(0, 1024) })
        }
        if (v2 && request && (op.consumes || root.consumes)?.length && !(op.consumes || root.consumes).some((t: string) => json({ [t]: {} }))) throw Error('仅支持 JSON 请求体')
        if (!v2 && op.requestBody) {
          request = json(resolve(root, op.requestBody).content)
          if (!request) throw Error('仅支持 JSON 请求体')
        }
        if (request) body(root, row, request, 'request')
        for (const code of Object.keys(op.responses || {}).filter(c => /^2\d\d$|^2XX$/.test(c))) {
          const res = resolve(root, op.responses[code])
          const media = v2 ? res.schema && { schema: res.schema, example: json(res.examples) } : json(res.content)
          if (media) { body(root, row, media, 'response'); break }
          if (res.content) warn(row, '非 JSON 响应请手动核对')
        }
      })
    }
  }
}
