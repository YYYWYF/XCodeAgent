import { state } from './state.js';
import { toast } from './components/feedback.js';
import { exchangeRows } from './components/api-exchange.js';
import { changeBodyView, editBodyRows, syncBodyRows } from './components/debug-body.js';
import { updatePreset } from './components/debug-presets.js';
import { addressPreview, debugSnapshot, pathRows, recordDebug } from './data/api-debug.js';
import { debugEndpoint } from './data/development-data.js';
import { loadDebugPreset } from './data/development-debug.js';
import { externalWorkspace, operationConfig } from './data/external-api.js';
import { verifyPlanResource } from './data-journey-actions.js';
import { demoApiResponse } from '../showcase/demo-response.js';

// 取当前可见调试器的草稿，事件按所属面板路由。
function debugContext(control) {
  if (!control.closest('[data-api-debug]')) return null;
  const external = control.closest('.external-operation') ? externalWorkspace(state) : null;
  return external ? {draft:external.workspace.debug,external} : {draft:state.apiDebug,external:null};
}

// 修改请求后保留上次响应供对照，验收必须以重新发送的结果为准。
function markRequestChanged(draft, custom = true) {
  if (custom) {
    draft.presetDirty = true;
    const hint = document.querySelector('.api-debugger [data-preset-change]');
    if (hint && draft.preset) hint.textContent = '已修改';
  }
  draft.changed = true;
  const footer = document.querySelector('.debug-check-actions');
  if (!footer) return;
  footer.querySelector('[data-action="debug-confirm"]').disabled = true;
  footer.querySelector('[role="status"]').textContent = '请求已修改，请重新发送。';
}

// 调试地址变动时更新路径占位符和展开地址，不重绘当前正在输入的控件。
export function handleDebugInput(input) {
  if (!input.matches('[data-debug-field],[data-api-row-field],[data-body-field],[data-preset-name]')) return false;
  const context = debugContext(input);
  if (!context?.draft) return false;
  const {draft,external} = context;
  const field = input.dataset.debugField;
  if ('presetName' in input.dataset) { draft.presetName = input.value; return true; }
  const custom = Boolean(input.dataset.bodyField) || ['address','method','body'].includes(field) || ['path','query'].includes(input.dataset.apiRow);
  if (!external) markRequestChanged(draft,custom);
  else if (custom) draft.presetDirty = true;
  const value = input.type === 'checkbox' ? input.checked : input.value;
  if (input.dataset.bodyField) {
    editBodyRows(draft)[Number(input.dataset.index)][input.dataset.bodyField] = value;
    try { syncBodyRows(draft); } catch { /* 允许输入过程中暂时缺少名称或值，发送时完整校验。 */ }
    return true;
  }
  if (!field) draft[input.dataset.apiRow][Number(input.dataset.index)][input.dataset.apiRowField] = value;
  else if (['address','method','body','auth','token','username','password','timeout','redirects'].includes(field)) {
    draft[field] = value;
    if (field === 'address') {
      const panel = input.closest('[data-api-debug]');
      const previous = draft.path;
      draft.path = pathRows(value,previous);
      if (previous.length !== draft.path.length || draft.path.some((row,index) => row !== previous[index])) {
        const pathFields = panel.querySelector('[data-exchange-fields="path"]');
        if (pathFields) pathFields.outerHTML = exchangeRows('path','路径参数',draft.path);
      }
    }
  }
  const preview = input.closest('[data-api-debug]').querySelector('[data-api-url-preview]');
  if (preview) preview.textContent = addressPreview(draft,external?.workspace.base);
  return true;
}

// 切换调试参数或鉴权类型后显示对应字段。
export function handleDebugChange(input, render) {
  if ('debugPreset' in input.dataset) {
    const {draft} = debugContext(input);
    loadDebugPreset(draft, input.value);
    draft.bodyIssue = '';
    const scope = input.closest('.external-operation') ? '.external-operation' : '.api-debugger';
    render();
    document.querySelector(scope+' [data-debug-preset]')?.focus();
    return true;
  }
  if (input.dataset.debugField !== 'auth' || !debugContext(input)?.draft) return false;
  handleDebugInput(input);
  render();
  return true;
}

// 调试只走原型模拟器，保留组件真实的请求准备、响应查看和失败分支。
function sendRequest(draft, external) {
  syncBodyRows(draft);
  const request = debugSnapshot(draft,external?.workspace.base);
  const registered = external && request.method === external.operation.method &&
    request.templateUrl === new URL(external.operation.url).href;
  if (request.timeout < 24) {
    recordDebug(draft,request,{status:0,elapsed:request.timeout,error:'请求超时。'});
    if (registered) verifyPlanResource('failed');
    return;
  }
  if (external) {
    const {operation} = external;
    const {responseBody,responseStatus} = operationConfig(operation);
    const status = registered ? responseStatus : undefined;
    const payload = responseBody ? JSON.parse(responseBody) : status ? undefined : request.body ?? {success:true};
    recordDebug(draft,request,{status,payload});
    if (registered) verifyPlanResource('passed');
    return;
  }
  const endpoint = debugEndpoint(state);
  if (!endpoint || !state.backendServiceRunning) {
    recordDebug(draft,request,{status:0,elapsed:0,error:'无法连接后端服务，请先启动服务。'});
  } else if (request.method !== endpoint.method) {
    recordDebug(draft,request,{status:405,payload:{message:`当前 API 契约使用 ${endpoint.method}。`}});
  } else if (request.templateUrl !== new URL(endpoint.path,'http://localhost:8000').href) {
    recordDebug(draft,request,{status:404,payload:{message:`请使用当前接口路径 ${endpoint.path}。`}});
  } else {
    const params = {...request.body,...Object.fromEntries([...request.query,...request.path].map(row => [row.name,row.value]))};
    recordDebug(draft,request,{payload:demoApiResponse(endpoint,params,state.isDemo)});
  }
}

// 公共调试器处理页签、试填行、复制和历史回放。
export function handleDebugClick(button, render) {
  const context = debugContext(button);
  if (!context?.draft) return false;
  const {draft,external} = context;
  const data = button.dataset;
  if (data.apiRowAdd || data.apiRowRemove || 'apiLoadCall' in data) {
    const custom = (data.apiRowAdd || data.apiRowRemove) !== 'headers';
    if (!external) markRequestChanged(draft, custom);
    else if (custom) draft.presetDirty = true;
  }
  draft.bodyIssue = '';
  if (data.presetAction) updatePreset(draft,data.presetAction);
  else if (data.bodyView) {
    try { changeBodyView(draft,data.bodyView); } catch (error) { draft.bodyIssue = error.message; }
  } else if ('bodyAdd' in data || 'bodyRemove' in data) {
    const rows = editBodyRows(draft);
    if ('bodyAdd' in data) rows.push({name:'',type:'string',value:''});
    else rows.splice(Number(data.bodyRemove),1);
    if (!external) markRequestChanged(draft);
    else draft.presetDirty = true;
    if (!rows.length) draft.body = '';
  } else if (data.apiRequestTab) draft.requestTab = data.apiRequestTab;
  else if (data.apiResponseTab) draft.responseTab = data.apiResponseTab;
  else if (data.apiResponseView) draft.responseView = data.apiResponseView;
  else if (data.apiRowAdd) draft[data.apiRowAdd].push({name:'',value:'',enabled:true});
  else if (data.apiRowRemove) draft[data.apiRowRemove].splice(Number(data.index),1);
  else if ('apiSend' in data) {
    if (!external) draft.changed = false;
    try { sendRequest(draft,external); }
    // 本次请求在发送前就校验失败，不能把上一次的成功响应显示在错误旁边。
    catch (error) { Object.assign(draft, { result:null, responseTab:'body', error:error.message }); }
  } else if ('apiLoadCall' in data) {
    const {method,address,path,query} = draft.history[Number(data.apiLoadCall)];
    Object.assign(draft,{method,address,path:structuredClone(path),query:structuredClone(query),requestTab:'params',error:''});
  } else if (data.apiCopy && draft.result?.raw) {
    const body = draft.responseView === 'raw' ? draft.result.raw : JSON.stringify(JSON.parse(draft.result.raw),null,2);
    navigator.clipboard.writeText(body).then(() => toast('响应体已复制。'),() => toast('复制失败，请重试。'));
    return true;
  } else return false;
  render();
  const scope = external ? '.external-operation' : '.api-debugger';
  if (data.presetAction === 'edit') document.querySelector(scope+' [data-preset-name]')?.select();
  if ('bodyAdd' in data) document.querySelector(scope+' .body-fields tbody tr:last-child input')?.focus();
  if (!external) {
    const panel = document.querySelector('.api-debug-content');
    if ('apiSend' in data) panel?.querySelector('.api-exchange-response')?.scrollIntoView({ block:'nearest' });
    if (panel && (data.apiRequestTab || 'apiLoadCall' in data)) panel.scrollTop = 0;
  }
  return true;
}
