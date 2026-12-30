import fs from 'node:fs/promises'
import path from 'node:path'

/** 只接受工作区内的普通映射文件，目录联接、失效链接和无权读取均不能触发旧版回退。 */
async function mappingExists(file: string): Promise<boolean> {
  try {
    const stat = await fs.lstat(file)
    if (!stat.isFile() || stat.isSymbolicLink()) throw new Error('映射文件路径无效')
    return true
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return false
    throw error
  }
}

/** 仅用旧版命名定位候选，调用者还须校验正文中的两个原始标识。 */
export async function endpointMappingFile(
  root: string, current: string, contract: string, endpoint: string
): Promise<string | undefined> {
  let file = current
  if (!await mappingExists(current)) {
    const stem = `${contract}--${endpoint}`.replace(/[^a-zA-Z0-9_-]+/g, '-').replace(/^[-_]+|[-_]+$/g, '') || 'unknown'
    const name = `endpoint--${stem}.json`
    if (name.length > 255 || /^[a-f0-9]{64}$/i.test(stem)) return undefined
    file = path.join(path.dirname(current), name)
    if (!await mappingExists(file)) return undefined
  }
  const resolved = path.resolve(await fs.realpath(root), path.relative(root, file))
  if (path.relative(resolved, await fs.realpath(file))) throw new Error('映射文件路径无效')
  return file
}

/** 与后端右值模型一致，业务值必须带有处理说明和有效的依赖清单。 */
export function validMappingValue(right: Record<string, unknown> | null): boolean {
  if (!right || 'missingBehavior' in right || 'defaultValue' in right) return false
  if (right.kind === 'fixed') return 'value' in right
  if (right.kind === 'endpoint') {
    const field = right.endpointField as Record<string, unknown> | undefined
    return field?.side === 'request' && Boolean(field.path && field.location)
  }
  if (right.kind !== 'business' || typeof right.businessDescription !== 'string' ||
    !right.businessDescription.trim() || right.businessDescription.length > 2000) return false
  const inputs = right.endpointFields ?? []
  const builtins = right.builtinFields ?? []
  if (!Array.isArray(inputs) || !Array.isArray(builtins) || inputs.length > 100 || builtins.length > 2 ||
    inputs.some((field) => !field?.path || !field.location || field.side !== 'request') ||
    builtins.some((field) => !['current_user_id', 'current_time'].includes(field))) return false
  if (new Set(inputs.map((field) => JSON.stringify([field.location, field.path]))).size !== inputs.length ||
    new Set(builtins).size !== builtins.length) return false
  return right.origin === 'endpoint' ? inputs.length > 0 : right.origin === 'builtin' ? builtins.length > 0
    : right.origin === undefined || right.origin === 'business'
}
