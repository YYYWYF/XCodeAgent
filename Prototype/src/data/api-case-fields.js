const integerFields = new Set(['id','newsId','current','pageSize','total','sequenceNumber']);

// 技术规划用顿号分隔字段，括号内列出数组的记录字段。演示契约未另存类型，按已知字段生成调试响应。
export function apiCaseFields(signature) {
  return (signature?.match(/[^、（]+(?:（[^）]*）)?/g) || []).map(part => {
    const [key, items] = part.trim().split('（');
    const name = key.trim();
    if (items !== undefined) return { name, items:apiCaseFields(items.slice(0, -1)) };
    return { name, type:integerFields.has(name) ? 'number' : name === 'success' ? 'boolean' : 'text' };
  }).filter(field => field.name);
}
