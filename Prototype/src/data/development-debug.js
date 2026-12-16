import { portalNewsDebugInputs } from '../../showcase/portal-news.js';
import { debugDraft, pathRows } from './api-debug.js';

// 只取当前契约声明的字段，按请求方式放入路径、查询参数或请求体。
function requestFields(endpoint, input = {}) {
  const address = `http://localhost:8000${endpoint.path}`;
  const path = pathRows(address).map(row => ({ ...row, value:String(input[row.name] ?? '') }));
  const fields = (endpoint.input || '').split('、').filter(name => name && !path.some(row => row.name === name));
  const hasBody = ['POST','PUT','PATCH'].includes(endpoint.method);
  const body = hasBody ? JSON.stringify(Object.fromEntries(fields.map(name => [name,input[name] ?? ''])),null,2) : '';
  const query = hasBody ? [] : fields.map(name => ({ name, value:String(input[name] ?? ''), enabled:Object.hasOwn(input,name) }));
  return { method:endpoint.method, address, path, query, body, requestTab:body ? 'body' : 'params' };
}

// 调试草稿随接口保留，切换产物不串用响应。普通项目从空参数开始。
export function endpointDebugDraft(state, endpoint) {
  const presets = state.isDemo ? portalNewsDebugInputs[endpoint.id] || [] : [];
  return {
    ...debugDraft({ ...requestFields(endpoint,presets[0]?.input), headers:[{name:'Accept',value:'application/json',enabled:true}] }),
    initialFields:requestFields(endpoint),
    presets:presets.map(({name,input}) => ({name,fields:requestFields(endpoint,input)})), preset:presets.length ? '0' : ''
  };
}

// 只替换调用参数，保留请求头、鉴权、设置和本接口的调用记录。
export function loadDebugPreset(draft, preset) {
  const fields = draft.presets[preset]?.fields || draft.initialFields;
  Object.assign(draft, structuredClone(fields), {
    preset, result:null, error:'', responseTab:'body', changed:false, bodyRows:null, bodyView:'fields', presetDirty:false, editingPreset:false
  });
}

// 调试验收只接受当前接口最近一次有效请求，业务结果由用户对照需求判断。
export function canConfirmDebug(draft) {
  return Boolean(draft?.result && !draft.error && !draft.changed && draft.result.status >= 200 && draft.result.status < 300);
}
