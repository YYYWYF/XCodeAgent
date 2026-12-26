import { requestDataSources, requestSelectedTables } from '../../../../service/dataSources'
import { requestTechnicalConfiguration, type SourceChoice, type TableRef } from '../../../../service/technicalPlanningConfiguration'
import { selectionKey, type CatalogEntry as Resource } from './CompositionResources'

/** 数据库表使用连接与表名共同定位。 */
export function tableKey(table: TableRef): string {
  return JSON.stringify([table.sourceId, table.table])
}

/** 仅对单个目录资源生成标识，多表选择先按表拆分。 */
export function keyOf(ref?: SourceChoice | null): string {
  if (ref?.kind === 'table' && ref.tables?.length === 1) return tableKey(ref.tables[0])
  return JSON.stringify([ref?.kind, ref?.sourceId || '', ref?.directoryId || '', ref?.operationId || '', ref?.table || ''])
}

/** 只比较实际资源，编辑使用规则时保留推荐理由和已核验表方案。 */
export function sameResources(a?: SourceChoice | null, b?: SourceChoice | null): boolean {
  if (!a || !b || a.kind !== b.kind) return false
  if (a.kind === 'external') return keyOf(a) === keyOf(b)
  return selectionKey(a) === selectionKey(b)
}

/** 资源相同但使用规则变化时，旧契约也需要重新生成。 */
export function sameSource(a?: SourceChoice | null, b?: SourceChoice | null): boolean {
  if (!a || !b || !sameResources(a, b) || (a.usageRules || '').trim() !== (b.usageRules || '').trim()) return false
  return a.kind !== 'compose' || (!!a.rules && a.rules === b.rules)
}

/** 具体表绑定保留已核对的数据使用规则，移除仅用于选择的数据库标识。 */
export function confirmedSource(ref: SourceChoice | null): SourceChoice | null {
  if (ref?.kind !== 'table' || !ref.tables?.length) return ref
  return { kind: 'table', tables: ref.tables, ...(ref.usageRules && { usageRules: ref.usageRules }) }
}

/** 读取数据库目录，纯前端工程只展示已绑定接口域的外部 API。 */
export async function resources(workspace: string, builtin: boolean, context: Parameters<typeof requestTechnicalConfiguration>[0],
  frontendOnly: boolean, backendSourceId?: string, runiuEnabled = false): Promise<{ options: Resource[]; registration?: string }> {
  const catalog = await requestDataSources(workspace)
  const options: Resource[] = []
  let registration: string | undefined
  const hasExternalDatabase = catalog.sources.some(s => s.type === 'database' && s.mode !== 'builtin')
  const tables = frontendOnly || builtin || !hasExternalDatabase ? [] : await requestSelectedTables(workspace)
  if (builtin) {
    const sourceId = 'application-database'
    const result = await requestTechnicalConfiguration(context, { action: 'inspectTables', source: { kind: 'table', sourceId } })
    registration = result.registration
    if (registration === 'REGISTERED') {
      options.push({ ref: { kind: 'table', sourceId }, label: '平台内置数据库' })
      for (const table of result.availableTables || []) {
        options.push({ ref: { kind: 'table', tables: [{ sourceId, table }] }, label: table })
      }
    }
  }
  for (const source of catalog.sources) {
    if (source.type === 'database') {
      if (frontendOnly || builtin || source.mode === 'builtin') continue
      options.push({ ref: { kind: 'table', sourceId: source.id }, label: source.name })
      const available = new Set(tables.filter(t => t.sourceId === source.id).map(t => t.table))
      for (const table of available) {
        options.push({ ref: { kind: 'table', tables: [{ sourceId: source.id, table }] }, label: table })
      }
    } else {
      if (backendSourceId && source.id !== backendSourceId) continue
      const runiu = Boolean(source.runiuRelatedKey)
      if (runiu && (frontendOnly || !runiuEnabled)) continue
      for (const dir of source.directories) for (const op of dir.operations) {
        options.push({ ref: { kind: 'external', sourceId: source.id, directoryId: dir.id, operationId: op.id },
          runiu, label: runiu ? '孺牛 API / ' + op.name : [source.name, dir.name, op.name, op.method + ' ' + op.path].join(' / ') })
      }
    }
  }
  return { options, registration }
}

/** 依据清单、当前目录及纯前端模式约束计算行状态，保留失效项以提示重新选择。 */
export function sourceStatus(ref: SourceChoice | null, options: Resource[], frontendOnly = false): string {
  if (!ref) return '待选择'
  if (frontendOnly && ref.kind !== 'external') return '纯前端仅支持外部 API'
  if (ref.kind === 'table') {
    const sid = ref.sourceId || ref.tables?.[0]?.sourceId
    if (!sid || !options.some(o => o.ref.kind === 'table' && o.ref.sourceId === sid)) return '请配置数据源'
    if (!ref.tables?.length) return ''
    return ref.tables.every(t => options.some(o => keyOf(o.ref) === tableKey(t))) ? '' : '存在失效表'
  }
  if (ref.kind === 'compose') {
    // 编排可能只包含纯计算。凡是已指定的依赖都需要在最新目录中找到。
    const unavailableTable = ref.tables?.some(t => !options.some(o => keyOf(o.ref) === tableKey(t)))
    const unavailableApi = ref.operations?.some(op =>
      !options.some(o => keyOf(o.ref) === keyOf({ kind: 'external', ...op })))
    return unavailableTable || unavailableApi ? '编排资源失效' : ''
  }
  if (!ref.operationId) return '待选接口'
  return options.some(item => keyOf(item.ref) === keyOf(ref)) ? '' : '接口已失效'
}
