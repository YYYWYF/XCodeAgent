/** 材料识别与需求合并期间的实时模型思考/正文尾流快照结构。 */
export type MaterialLiveOutput = {
  thinkingChars: number
  outputChars: number
  thinkingTail: string
  outputTail: string
  truncatedThinking?: boolean
  truncatedOutput?: boolean
  streamKind?: 'thinking' | 'output' | ''
}

/** 校验并提取 AG-UI 状态快照中的实时模型尾流，异常字段安全忽略。 */
export function readMaterialLiveOutput(value: unknown): MaterialLiveOutput | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const record = value as Record<string, unknown>
  const thinkingChars = typeof record.thinkingChars === 'number' && Number.isFinite(record.thinkingChars)
    ? Math.max(0, Math.floor(record.thinkingChars)) : 0
  const outputChars = typeof record.outputChars === 'number' && Number.isFinite(record.outputChars)
    ? Math.max(0, Math.floor(record.outputChars)) : 0
  const thinkingTail = typeof record.thinkingTail === 'string' ? record.thinkingTail : ''
  const outputTail = typeof record.outputTail === 'string' ? record.outputTail : ''
  const streamKind = record.streamKind === 'thinking' || record.streamKind === 'output' ? record.streamKind : ''
  if (!thinkingChars && !outputChars && !thinkingTail && !outputTail) return undefined
  return {
    thinkingChars,
    outputChars,
    thinkingTail,
    outputTail,
    truncatedThinking: Boolean(record.truncatedThinking),
    truncatedOutput: Boolean(record.truncatedOutput),
    streamKind
  }
}

/** 把字符数格式化为紧凑中文标签，便于折叠栏展示实时生成量。 */
export function formatMaterialLiveChars(count: number): string {
  if (count < 1000) return `${count} 字`
  return `${(count / 1000).toFixed(1)}k 字`
}
