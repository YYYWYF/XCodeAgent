const INTERNAL_FIELDS = ['Imports', '引用', '导入', '直接引用', 'Exports', '导出', '公共导出',
  'Input Fingerprint', '输入指纹']

const DISPLAY_HEADINGS = new Map([
  ['# Frontend Implementation Design', '# 前端详细设计'],
  ['# 前端工程设计', '# 前端详细设计'],
  ['## Global Design', '## 全局设计'],
  ['### Files', '### 文件'],
  ['### Dependencies', '### 依赖'],
  ['### Contract', '### 契约'],
  ['### Technical Decisions', '### 技术决策'],
  ['### State and Data Flow', '### 状态与数据流'],
  ['### Verification', '### 验证']
])

/** 统一历史中英文内部标题的装饰和分隔符。 */
function label(value: string): string {
  return value.replace(/[\s_()（）/：:`*#]/g, '').toLowerCase()
}

const internalLabels = new Set(INTERNAL_FIELDS.map(label))
for (const [english, translations] of [
  ['Imports', ['引用', '导入', '直接引用']], ['Exports', ['导出', '公共导出']],
  ['Input Fingerprint', ['输入指纹']]
] as const) {
  for (const translation of translations) {
    internalLabels.add(label(english + translation))
    internalLabels.add(label(translation + english))
  }
}

/** 将既有文档的固定标题和表头显示为中文，保留模块与页面 ID。 */
function displayHeading(line: string): string {
  const section = line.match(/^## (Page|Shared Module):\s*(.+)$/)
  if (section) return `## ${section[1] === 'Page' ? '页面' : '公共模块'}：${section[2]}`
  return DISPLAY_HEADINGS.get(line) ?? line
}

/** 生成只读中文视图，隐藏机器字段并保留技术正文与围栏内容。 */
export function frontendDesignPreview(markdown: string): string {
  const visible: string[] = []
  let fence = ''
  let metadata = false
  let legacy = false
  let section = ''
  for (const line of markdown.replace(/\r\n?/g, '\n').split('\n')) {
    const trimmed = line.trim()
    const marker = trimmed.match(/^(`{3,}|~{3,})(.*)$/)
    if (fence) {
      visible.push(line)
      if (marker && marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2].trim()) fence = ''
      continue
    }
    if (metadata) {
      if (trimmed.endsWith('-->')) metadata = false
      continue
    }
    if (trimmed.startsWith('<!-- frontend-design:')) {
      metadata = !trimmed.endsWith('-->')
      continue
    }
    const heading = trimmed.match(/^#{1,6}\s+(.+?)\s*#*$/)?.[1] ??
      (trimmed.startsWith('**') && trimmed.endsWith('**') ? trimmed.slice(2, -2) : undefined)
    if (internalLabels.has(label(heading ?? trimmed))) {
      legacy = true
      continue
    }
    if (heading) legacy = false
    if (legacy) continue
    if (marker) fence = marker[1]
    if (heading && /^#{1,3}\s/.test(trimmed)) {
      section = displayHeading(trimmed)
      visible.push(section === trimmed ? line : section)
    } else if (section === '### 文件' && trimmed === '| Path | Action | Responsibility |') {
      visible.push('| 文件路径 | 操作 | 文件职责 |')
    } else if (section === '### 依赖' && trimmed === '| Dependency |') {
      visible.push('| 依赖标识 |')
    } else if ((section === '## 全局设计' || section === '### 依赖') && trimmed === 'none') {
      visible.push('无')
    } else {
      visible.push(line)
    }
  }
  return visible.join('\n').trim()
}
