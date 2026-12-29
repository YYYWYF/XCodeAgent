/** 从截图结构化识别候选（recognition）中提取用于卡片展示与材料合并的业务明细。 */

export type ScreenshotRecognitionDetails = {
  visibleInformation: string[]
  visibleControls: string[]
  modules: string[]
  entities: string[]
  businessFlows: string[]
  acceptanceCriteria: string[]
}

const MAX_MERGE_FACTS = 120
const MAX_FACT_CHARS = 4000

/** 读取非空且去重后的字符串数组，忽略非法或空白元素。 */
function collectStrings(items: unknown, limit = 80): string[] {
  if (!Array.isArray(items)) return []
  const seen = new Set<string>()
  const result: string[] = []
  for (const item of items) {
    if (typeof item !== 'string') continue
    const text = item.trim()
    if (!text || seen.has(text)) continue
    seen.add(text)
    result.push(text)
    if (result.length >= limit) break
  }
  return result
}

/** 将「名称 + 补充说明」格式化为单行可读中文条目。 */
function formatNamedDetail(name: unknown, detail: unknown): string {
  const title = typeof name === 'string' ? name.trim() : ''
  const extra = typeof detail === 'string' ? detail.trim() : ''
  if (!title) return extra
  return extra && extra !== title ? `${title}：${extra}` : title
}

/** 从完整截图候选 JSON 中抽取页面可见信息、控件、模块、业务对象、流程与验收要点。 */
export function extractScreenshotDetails(recognition?: Record<string, unknown>): ScreenshotRecognitionDetails {
  const empty: ScreenshotRecognitionDetails = {
    visibleInformation: [],
    visibleControls: [],
    modules: [],
    entities: [],
    businessFlows: [],
    acceptanceCriteria: []
  }
  if (!recognition || typeof recognition !== 'object') return empty

  const visibleInformation: string[] = []
  const visibleControls: string[] = []
  const infoSeen = new Set<string>()
  const controlSeen = new Set<string>()
  const pages = Array.isArray(recognition.pages) ? recognition.pages : []
  for (const page of pages) {
    if (!page || typeof page !== 'object') continue
    const record = page as Record<string, unknown>
    for (const item of collectStrings(record.visible_information)) {
      if (!infoSeen.has(item)) { infoSeen.add(item); visibleInformation.push(item) }
    }
    for (const item of collectStrings(record.visible_controls)) {
      if (!controlSeen.has(item)) { controlSeen.add(item); visibleControls.push(item) }
    }
  }

  const modules: string[] = []
  const rawModules = Array.isArray(recognition.feature_modules) ? recognition.feature_modules : []
  for (const item of rawModules) {
    if (!item || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    const text = formatNamedDetail(record.name, record.description)
    if (text && !modules.includes(text)) modules.push(text)
  }

  const entities: string[] = []
  const rawEntities = Array.isArray(recognition.entities) ? recognition.entities : []
  for (const item of rawEntities) {
    if (!item || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    const name = typeof record.name === 'string' ? record.name.trim() : ''
    if (!name) continue
    const rawFields = Array.isArray(record.fields) ? record.fields : []
    const labels: string[] = []
    for (const field of rawFields) {
      if (!field || typeof field !== 'object') continue
      const label = (field as Record<string, unknown>).label
      if (typeof label === 'string' && label.trim() && !labels.includes(label.trim())) {
        labels.push(label.trim())
      }
    }
    const text = labels.length ? `${name}（${labels.join('、')}）` : name
    if (!entities.includes(text)) entities.push(text)
  }

  const businessFlows: string[] = []
  const rawFlows = Array.isArray(recognition.business_flows) ? recognition.business_flows : []
  for (const item of rawFlows) {
    if (!item || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    const name = typeof record.name === 'string' ? record.name.trim() : ''
    const steps = collectStrings(record.steps, 20)
    const detail = steps.length ? steps.join(' → ') : (typeof record.description === 'string' ? record.description.trim() : '')
    const text = formatNamedDetail(name, detail)
    if (text && !businessFlows.includes(text)) businessFlows.push(text)
  }

  const acceptanceCriteria = collectStrings(recognition.acceptance_criteria)
  return { visibleInformation, visibleControls, modules, entities, businessFlows, acceptanceCriteria }
}

/** 将截图结构化识别明细组装为符合材料合并接口预算（≤120 条）的事实条目。 */
export function extractScreenshotMergeFacts(recognition?: Record<string, unknown>): string[] {
  const details = extractScreenshotDetails(recognition)
  const candidates: string[] = [
    ...details.visibleInformation.map((item) => `可见信息：${item}`),
    ...details.visibleControls.map((item) => `可见控件/操作：${item}`),
    ...details.modules.map((item) => `功能模块：${item}`),
    ...details.entities.map((item) => `业务对象：${item}`),
    ...details.businessFlows.map((item) => `业务流程：${item}`),
    ...details.acceptanceCriteria.map((item) => `可见行为/验收：${item}`)
  ]
  const seen = new Set<string>()
  const facts: string[] = []
  for (const raw of candidates) {
    const text = raw.trim().slice(0, MAX_FACT_CHARS)
    if (!text || seen.has(text)) continue
    seen.add(text)
    facts.push(text)
    if (facts.length >= MAX_MERGE_FACTS) break
  }
  return facts
}
