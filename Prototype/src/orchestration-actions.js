import { state } from './state.js';
import { developmentEndpoints } from './data/development-data.js';
import { hasOrchestrationRules, orchestrationOf, orchestrationSample, orchestrationTemplate, resolveOrchestrationResources } from './data/orchestration.js';

// 只允许在开发阶段操作当前接口的业务编排。
function activeEndpoint() {
  if (state.phase !== 2) return null;
  return developmentEndpoints(state).find(endpoint => `api:${endpoint.id}` === state.artifact && endpoint.sources[0]?.kind === 'custom');
}

// 首次编排时加载案例样例或空白模板，再次进入沿用草稿。
export function startOrchestration(endpoint) {
  state.dataJourney.development.orchestrations[endpoint.id] ??= {
    resources:[],
    ...(orchestrationSample(state, endpoint) || { prompt:orchestrationTemplate })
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
  form.querySelector('[role="alert"]').hidden = true;
  return true;
}

// 只校验编排规则及其引用的资源。
export function submitOrchestration(form, render) {
  const endpoint = activeEndpoint();
  if (!endpoint || state.dev[endpoint.name] !== 'orchestration') return;
  const draft = orchestrationOf(state, endpoint);
  const error = form.querySelector('[role="alert"]');
  const { resources, missing } = resolveOrchestrationResources(state, draft.prompt);
  const message = !hasOrchestrationRules(draft.prompt) ? '请填写业务编排规则。'
    : missing ? `找不到资源「${missing}」，请重新引用。` : '';
  if (message) {
    error.textContent = message;
    error.hidden = false;
    return;
  }
  draft.resources = resources;
  state.dev[endpoint.name] = 'task-ready';
  render();
  document.querySelector('[data-action="task-confirm"]')?.focus();
}

// 任务确认前允许返回编辑，保留原规则和引用。
export function handleOrchestrationAction(action, render) {
  if (action !== 'orchestration-edit') return false;
  const endpoint = activeEndpoint();
  if (!endpoint || state.dev[endpoint.name] !== 'task-ready') return true;
  state.dev[endpoint.name] = 'orchestration';
  render();
  document.getElementById('orchestration-prompt')?.focus();
  return true;
}
