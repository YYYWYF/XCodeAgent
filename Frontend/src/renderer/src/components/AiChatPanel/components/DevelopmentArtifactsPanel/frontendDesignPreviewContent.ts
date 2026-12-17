const INTERNAL_FIELDS = ['Imports', '引用', '导入', '直接引用', 'Exports', '导出', '公共导出',
  'Input Fingerprint', '输入指纹']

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

/** 生成只读视图，隐藏平台注释和历史机器字段，保留正文标题、表格及围栏内容。 */
export function frontendDesignPreview(markdown: string): string {
  const visible: string[] = []
  let fence = ''
  let metadata = false
  let legacy = false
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
    visible.push(line)
  }
  return visible.join('\n').trim()
}
