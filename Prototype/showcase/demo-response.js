import { apiCaseFields } from '../src/data/api-case-fields.js';
import { portalNewsListResponse, portalNewsOrchestration } from './portal-news.js';

// 调试与编排验收复用模拟器，已定义响应的接口优先使用案例数据。
export function demoApiResponse(endpoint, params = {}, showcase = false) {
  const orchestration = showcase && endpoint.sources?.[0]?.kind === 'custom' && portalNewsOrchestration[endpoint.id];
  if (orchestration) return orchestration.response(params);
  if (showcase && endpoint.id === 'news-list') return portalNewsListResponse(params);
  return demoResponseFields(apiCaseFields(endpoint.output), params);
}

// 其余接口按出参结构构造示例值，数组用一条样例记录表示。
function demoResponseFields(fields, params) {
  return Object.fromEntries(fields.map(({ name, type, items }) => {
    const value = items ? [demoResponseFields(items, params)] : type === 'boolean' ? true : type === 'number' ? Number(params[name]) || 1 : '示例值';
    return [name, value];
  }));
}
