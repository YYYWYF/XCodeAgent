import { planningCatalog, sourceKindLabels, sourceLabel } from './data-journey.js';
import { portalNewsOrchestration } from '../../showcase/portal-news.js';

const templateHeadings = ['业务目标', '前置条件', '数据获取', '处理规则（执行顺序、条件与循环）', '特殊情况', '异常处理', '业务结果'];
export const orchestrationTemplate = templateHeadings.map(title => `【${title}】\n`).join('\n');
const resourceReference = /@「([^」\r\n]+)」/g;

// 资源变量以名称显示，遇到同名资源时用登记标识区分。
export function orchestrationResources(state) {
  const resources = planningCatalog(state).map(resource => ({
    resource,
    label:sourceLabel(resource).replace(/[\r\n]+/g, ' ').replaceAll('」', '』'),
    kind:sourceKindLabels[resource.kind] || '平台资源'
  }));
  const names = new Map();
  resources.forEach(({ label }) => names.set(label, (names.get(label) || 0) + 1));
  return resources.map(entry => names.get(entry.label) === 1 ? entry : {
    ...entry, label:`${entry.label}（${entry.resource.id.replace(/[\r\n]+/g, ' ').replaceAll('」', '』')}）`
  });
}

// 提交时解析提示词中的变量，随草稿保存资源上下文，检查已经删除或修改的变量。
export function resolveOrchestrationResources(state, prompt) {
  const catalog = new Map(orchestrationResources(state).map(entry => [entry.label, entry]));
  const labels = new Set(Array.from(prompt.matchAll(resourceReference), ([, label]) => label));
  const entries = [...labels].map(label => catalog.get(label) || { label });
  return { resources:entries.filter(entry => entry.resource), missing:entries.find(entry => !entry.resource)?.label };
}

// 从案例定义加载预填规则，引用当前已登记的资源。
export function orchestrationSample(state, endpoint) {
  const sample = state.isDemo ? portalNewsOrchestration[endpoint.id] : null;
  if (!sample) return null;
  const catalog = orchestrationResources(state);
  const newsTable = catalog.find(entry => entry.resource.detail === `table:${sample.tableName}`)
    || catalog.find(entry => entry.resource.tableName === sample.tableName);
  const source = newsTable ? `@「${newsTable.label}」` : '演示新闻数据';
  return {
    prompt:sample.rules.map(([heading, detail]) => `【${heading}】\n${detail.replace('{资源}', () => source)}`).join('\n\n')
  };
}

// 每个接口独立保存编排规则与引用资源。
export function orchestrationOf(state, endpoint) {
  return endpoint && state.dataJourney.development.orchestrations[endpoint.id];
}

// 空模板或单纯引用资源都缺少业务规则。
export function hasOrchestrationRules(prompt) {
  return prompt.replace(resourceReference, '').split('\n').map(line => line.trim()).some(line =>
    line && !templateHeadings.some(title => line === `【${title}】`));
}
