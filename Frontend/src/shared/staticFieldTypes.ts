/** 校验静态 JSON 并推断字段，与服务端保持同一结构和大小限制。 */
export function staticFieldTypes(data: unknown): Record<string, string> {
  if (!data || typeof data !== 'object' || Array.isArray(data) && data.some((item) => !item || typeof item !== 'object' || Array.isArray(item))) throw new Error('静态数据必须是 JSON 对象或对象列表。')
  if (new TextEncoder().encode(JSON.stringify(data)).length > 262144) throw new Error('静态数据不能超过 256 KiB。')
  /** 递归枚举叶子，数组使用 [] 保留每项对应关系。 */
  const visit = (value: unknown, path: string, depth: number): Record<string, string> => {
    if (depth > 12) throw new Error('静态数据最多嵌套 12 层。')
    if (Array.isArray(value)) {
      if (!value.length || value.length > 1000) throw new Error('静态列表需包含 1 至 1000 项，空列表无法推断字段。')
      const first = visit(value[0], `${path}[]`, depth + 1)
      for (const item of value.slice(1)) {
        const other = visit(item, `${path}[]`, depth + 1)
        if (Object.keys(first).length !== Object.keys(other).length || Object.entries(first).some(([key, type]) => other[key] !== type)) throw new Error('同一静态列表中的字段结构和类型必须一致。')
      }
      return first
    }
    if (value && typeof value === 'object') {
      if (!Object.keys(value).length) throw new Error('请填写静态数据，空对象无法推断字段。')
      return Object.fromEntries(Object.entries(value).flatMap(([key, item]) => {
        if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key) || ['__proto__', 'prototype', 'constructor'].includes(key)) throw new Error('字段名须使用字母、数字和下划线，且不能以数字开头或使用保留名称。')
        return Object.entries(visit(item, path ? `${path}.${key}` : key, depth + 1))
      }))
    }
    if (value === null) throw new Error('静态字段暂不支持 null，请填写明确类型的值。')
    if (typeof value === 'number' && (!Number.isFinite(value) || Math.abs(value) > Number.MAX_SAFE_INTEGER)) throw new Error('静态数值必须为有限数，且不能超过安全数值范围。')
    return { [path]: typeof value === 'number' ? Number.isInteger(value) ? 'integer' : 'number' : typeof value }
  }
  return visit(data, '', 0)
}
