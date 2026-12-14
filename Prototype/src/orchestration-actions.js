import { state } from './state.js';
import { toast } from './components/feedback.js';
import { developmentEndpoints } from './data/development-data.js';
import { caseIssue, hasOrchestrationRules, orchestrationOf, orchestrationSample, orchestrationTemplate, resolveOrchestrationResources, simulateAcceptanceCases } from './data/orchestration.js';

// 案例草稿保留用户逐项填写的值。
function emptyCase() {
  return { name:'', input:{}, expected:{} };
}

// 只允许在开发阶段操作当前接口的业务编排。
function activeEndpoint() {
  if (state.phase !== 2) return null;
  return developmentEndpoints(state).find(endpoint => `api:${endpoint.id}` === state.artifact && endpoint.sources[0]?.kind === 'custom');
}

// 首次编排时加载案例样例或空白模板，再次进入沿用草稿。
export function startOrchestration(endpoint) {
  state.dataJourney.development.orchestrations[endpoint.id] ??= {
    resources:[], results:[],
    ...(orchestrationSample(state, endpoint) || { prompt:orchestrationTemplate, cases:[emptyCase()] })
  };
  state.dev[endpoint.name] = 'orchestration';
}

// 输入时原位保存，切换产物时保留已填写内容。
export function editOrchestrationField(field) {
  const form = field.closest('#orchestration-form');
  if (!form) return false;
  const draft = orchestrationOf(state, activeEndpoint());
  if (!draft) return true;
  if (field.name === 'prompt') draft.prompt = field.value;
  if (field.dataset.caseIndex !== undefined && field.dataset.listCheck === undefined) {
    const test = draft.cases[Number(field.dataset.caseIndex)];
    const { caseField, listField, listIndex } = field.dataset;
    if (caseField === undefined) test.name = field.value;
    else {
      const values = listField === undefined ? test[field.name] : test.expected[listField][Number(listIndex)];
      Object.defineProperty(values, caseField, { value:field.value, writable:true, enumerable:true, configurable:true });
    }
  }
  form.querySelector('[role="alert"]').hidden = true;
  return true;
}

// 启用列表预期后，在原表格单元格展开记录编辑字段。
export function changeOrchestrationList(field, render) {
  if (field.dataset.listCheck === undefined) return false;
  const draft = orchestrationOf(state, activeEndpoint());
  if (!draft) return true;
  const values = draft.cases[Number(field.dataset.caseIndex)].expected;
  const key = field.dataset.listField;
  if (field.value === 'ignore') delete values[key];
  else Object.defineProperty(values, key, { value:field.value === 'empty' ? [] : [{}], writable:true, enumerable:true, configurable:true });
  const id = field.id;
  render();
  document.getElementById(id)?.focus();
  return true;
}

// 检查编排规则和每个验收案例后才进入任务确认。
export function submitOrchestration(form, render) {
  const endpoint = activeEndpoint();
  if (!endpoint || state.dev[endpoint.name] !== 'orchestration') return;
  const draft = orchestrationOf(state, endpoint);
  const error = form.querySelector('[role="alert"]');
  const { resources, missing } = resolveOrchestrationResources(state, draft.prompt);
  const issues = draft.cases.map(item => caseIssue(endpoint, item));
  const invalidIndex = issues.findIndex(Boolean);
  const message = !hasOrchestrationRules(draft.prompt) ? '请填写业务编排规则。'
    : missing ? `找不到资源「${missing}」，请重新引用。`
      : invalidIndex >= 0 ? `案例 ${invalidIndex + 1}：${issues[invalidIndex]}` : '';
  if (message) {
    error.textContent = message;
    error.hidden = false;
    return;
  }
  draft.resources = resources;
  draft.results = [];
  state.dev[endpoint.name] = 'task-ready';
  render();
  document.querySelector('[data-action="task-confirm"]')?.focus();
}

// 处理编排案例的维护、模拟执行和结果确认，单表或外部 API 不进入此分支。
export function handleOrchestrationAction(action, button, render) {
  if (!action.startsWith('orchestration-')) return false;
  const endpoint = activeEndpoint();
  const draft = orchestrationOf(state, endpoint);
  if (!draft) return true;
  const name = endpoint.name;
  const step = state.dev[name];
  if (step === 'orchestration' && action === 'orchestration-add-case') {
    draft.cases.push(emptyCase());
  } else if (step === 'orchestration' && action === 'orchestration-remove-case' && draft.cases.length > 1) {
    const index = Number(button.dataset.caseIndex);
    draft.cases.splice(index, 1);
  } else if (step === 'orchestration' && ['orchestration-add-record','orchestration-remove-record'].includes(action)) {
    const records = draft.cases[Number(button.dataset.caseIndex)].expected[button.dataset.listField];
    if (action === 'orchestration-add-record') records.push({});
    else if (records.length > 1) records.splice(Number(button.dataset.listIndex), 1);
  } else if (['task-ready','testing','orchestration-results'].includes(step) && action === 'orchestration-edit') {
    draft.results = [];
    state.dev[name] = 'orchestration';
  } else if (step === 'testing' && action === 'orchestration-run') {
    draft.results = simulateAcceptanceCases(endpoint, draft.cases, state.isDemo);
    state.dev[name] = 'orchestration-results';
  } else if (step === 'orchestration-results' && action === 'orchestration-finish') {
    if (!draft.results.length || !draft.results.every(result => result.passed)) return true;
    state.unitTests[name] = 'passed';
    delete state.dev[name];
    state.completed.push(name);
    toast('验收案例已通过，接口开发完成。');
  } else return true;
  render();
  if (action === 'orchestration-add-case') document.querySelector('.orchestration-cases tbody tr:last-child input')?.focus();
  return true;
}
