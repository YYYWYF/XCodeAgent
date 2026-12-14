const integerFields = new Set(['id','newsId','current','pageSize','total','sequenceNumber']);

// 技术规划用顿号分隔字段，括号内列出数组的记录字段。演示契约未另存类型，按已知字段选控件。
export function apiCaseFields(signature) {
  return (signature?.match(/[^、（]+(?:（[^）]*）)?/g) || []).map(part => {
    const [key, items] = part.trim().split('（');
    const name = key.trim();
    if (items !== undefined) return { name, items:apiCaseFields(items.slice(0, -1)) };
    return { name, type:integerFields.has(name) ? 'number' : name === 'success' ? 'boolean' : 'text' };
  }).filter(field => field.name);
}

// 只发送填写过的字段。空列表是明确的期望，空白输入框则省略对应字段。
export function filledCaseValues(fields, values) {
  return Object.fromEntries(fields.flatMap(({ name, type, items }) => {
    const value = Object.hasOwn(values, name) ? values[name] : undefined;
    if (value === undefined || value === '') return [];
    if (items) return [[name, value.map(record => filledCaseValues(items, record))]];
    if (type === 'number') return [[name, Number(value)]];
    if (type === 'boolean') return [[name, value === 'true']];
    return [[name, value]];
  }));
}
