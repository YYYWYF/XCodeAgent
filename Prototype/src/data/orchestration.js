import { demoApiResponse } from '../../showcase/demo-response.js';
import { planningCatalog, sourceKindLabels, sourceLabel } from './data-journey.js';
import { apiCaseFields, filledCaseValues } from './api-case-fields.js';
import { portalNewsOrchestration } from '../../showcase/portal-news.js';

const templateHeadings = ['业务目标', '前置条件', '数据获取', '处理规则（执行顺序、条件与循环）', '特殊情况', '异常处理', '业务结果', '验收案例'];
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

// 从案例定义加载预填规则和用例，引用当前已登记的资源。
export function orchestrationSample(state, endpoint) {
  const sample = state.isDemo ? portalNewsOrchestration[endpoint.id] : null;
  if (!sample) return null;
  const catalog = orchestrationResources(state);
  const newsTable = catalog.find(entry => entry.resource.detail === `table:${sample.tableName}`)
    || catalog.find(entry => entry.resource.tableName === sample.tableName);
  const source = newsTable ? `@「${newsTable.label}」` : '演示新闻数据';
  return {
    prompt:sample.rules.map(([heading, detail]) => `【${heading}】\n${detail.replace('{资源}', () => source)}`).join('\n\n'),
    cases:structuredClone(sample.cases)
  };
}

// 每个接口独立保存编排规则、验收案例及最近一轮结果。
export function orchestrationOf(state, endpoint) {
  return endpoint && state.dataJourney.development.orchestrations[endpoint.id];
}

// 空模板或单纯引用资源都缺少业务规则。
export function hasOrchestrationRules(prompt) {
  return prompt.replace(resourceReference, '').split('\n').map(line => line.trim()).some(line =>
    line && !templateHeadings.some(title => line === `【${title}】`));
}

// 将界面草稿转换为接口调用值和需要对照的结果字段。
export function casePayload(endpoint, test) {
  return {
    input:filledCaseValues(apiCaseFields(endpoint.input), test.input),
    expected:filledCaseValues(apiCaseFields(endpoint.output), test.expected)
  };
}

// 每个案例至少有一项验收条件；新增列表记录后至少填写该记录的一项字段。
export function caseIssue(endpoint, test) {
  const { expected } = casePayload(endpoint, test);
  if (!Object.keys(expected).length) return '请至少填写一项预期结果。';
  for (const [field, value] of Object.entries(expected)) {
    if (Array.isArray(value) && value.some(item => !Object.keys(item).length)) return `请为 ${field} 中的每条记录至少填写一个字段。`;
  }
  return '';
}

// 对照用户指定的字段。列表按填写顺序和记录条数校验。
function matchesExpected(actual, expected) {
  if (Array.isArray(expected)) return Array.isArray(actual) && actual.length === expected.length && expected.every((value, index) => matchesExpected(actual[index], value));
  if (expected && typeof expected === 'object') return actual != null && Object.entries(expected).every(([key, value]) => matchesExpected(actual[key], value));
  return actual === expected;
}

// 用原型响应演示从案例输入到结果对照的流程，实际工程将在开发环境中执行接口。
export function simulateAcceptanceCases(endpoint, cases, showcase = false) {
  return cases.map(test => {
    const { input, expected } = casePayload(endpoint, test);
    const actual = demoApiResponse(endpoint, input, showcase);
    return { actual, passed:matchesExpected(actual, expected) };
  });
}
