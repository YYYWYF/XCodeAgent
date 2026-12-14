/** 独立数据源目录中的数据库连接模式。 */
export type DatabaseSourceMode = 'builtin' | 'dbid' | 'direct'

/** 描述参数及 JSON 字段可选择的通用类型。 */
export type DataSourceFieldType = 'string' | 'integer' | 'number' | 'boolean' | 'object' | 'array' | 'null'

/** 描述域名级共享 Header 的固定配置。 */
export type DataSourceHeader = {
  name: string
  value: string
}

/** 描述外部 API 的路径、查询或接口级 Header 参数。 */
export type DataSourceParameter = {
  name: string
  type: DataSourceFieldType
  required: boolean
  description: string
}

/** 描述接口级 Header 参数，具体取值由入参映射提供。 */
export type DataSourceOperationHeader = DataSourceParameter

/** 使用 JSON Schema 标准关键词保存请求体或响应体的结构与字段说明。 */
export type DataSourceJsonStructure = {
  type: DataSourceFieldType | DataSourceFieldType[]
  description?: string
  properties?: Record<string, DataSourceJsonStructure>
  items?: DataSourceJsonStructure
}

/** 描述外部 API 操作模板。 */
export type DataSourceOperation = {
  id: string
  name: string
  description: string
  method: 'GET' | 'POST' | 'PUT' | 'DELETE'
  path: string
  pathParameters: DataSourceParameter[]
  queryParameters: DataSourceParameter[]
  headers: DataSourceOperationHeader[]
  requestSample?: unknown
  responseSample?: unknown
  requestStructure: DataSourceJsonStructure | null
  responseStructure: DataSourceJsonStructure | null
}

/** 描述外部 API 编辑器可按需启用的配置模块。 */
export type DataSourceOperationSection = 'path' | 'query' | 'header' | 'requestBody' | 'responseBody'

/** 描述外部 API 域名下的普通接口目录。 */
export type DataSourceDirectory = {
  id: string
  name: string
  operations: DataSourceOperation[]
}

/** 描述数据库连接下由应用管理的表清单条目，不保存字段结构。 */
export type ManagedDataTable = {
  table: string
  description: string
}

/** 描述数据库数据源的脱敏公开信息。 */
export type DatabaseDataSource = {
  type: 'database'
  id: string
  name: string
  mode: DatabaseSourceMode
  domain?: string
  port?: number
  schema?: string
  userName?: string
  dbid?: string
  hasPassword: boolean
  managedTables: ManagedDataTable[]
}

/** 描述外部 API 数据源的公开信息。 */
export type ExternalApiDataSource = {
  type: 'external_api'
  id: string
  name: string
  baseUrl: string
  runiuRelatedKey?: string
  baseUrlConfigKey?: string
  timeoutMs: number
  headers: DataSourceHeader[]
  directories: DataSourceDirectory[]
}

/** 独立数据源目录的前端状态。 */
export type DataSourceCatalog = {
  sources: Array<DatabaseDataSource | ExternalApiDataSource>
}

/** 创建或更新数据库数据源时提交的编辑值。 */
export type DatabaseDataSourceInput = Omit<DatabaseDataSource, 'id' | 'hasPassword' | 'managedTables'> & {
  id?: string
  passwordCiphertext?: string
  managedTables?: ManagedDataTable[]
}

/** 创建或更新外部 API 数据源时提交的编辑值。 */
export type ExternalApiDataSourceInput = Omit<ExternalApiDataSource, 'id'> & {
  id?: string
}

/** 独立数据源动作返回的校验信息。 */
export type DataSourceValidation = {
  valid: boolean
  connection: 'ok' | 'not_tested'
}
