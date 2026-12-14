import { state } from './state.js';
import { toast } from './components/feedback.js';
import { exchangeRows } from './components/api-exchange.js';
import { addressPreview, debugSnapshot, pathRows, recordDebug } from './data/api-debug.js';
import { debugEndpoint } from './data/development-data.js';
import { externalWorkspace, operationConfig } from './data/external-api.js';
import { verifyPlanResource } from './data-journey-actions.js';
import { demoApiResponse } from '../showcase/demo-response.js';

// 取当前可见调试器的草稿，事件按所属面板路由。
function debugContext(control) {
  if (!control.closest('[data-api-debug]')) return null;
  const external = control.closest('.external-operation') ? externalWorkspace(state) : null;
  return external ? {draft:external.workspace.debug,external} : {draft:state.apiDebug,external:null};
}

// 调试地址变动时更新路径占位符和展开地址，不重绘当前正在输入的控件。
export function handleDebugInput(input) {
  if (!input.dataset.debugField && !input.dataset.apiRowField) return false;
  const context = debugContext(input);
  if (!context?.draft) return false;
  const {draft,external} = context;
  const field = input.dataset.debugField;
  const value = input.type === 'checkbox' ? input.checked : input.value;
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

// 切换鉴权类型后显示对应的输入字段。
export function handleDebugChange(input, render) {
  if (input.dataset.debugField !== 'auth' || !debugContext(input)?.draft) return false;
  handleDebugInput(input);
  render();
  return true;
}

// 调试只走原型模拟器，保留组件真实的请求准备、响应查看和失败分支。
function sendRequest(draft, external) {
  let request;
  try { request = debugSnapshot(draft,external?.workspace.base); }
  catch (error) { draft.error = error.message; return; }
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
  } else {
    const params = Object.fromEntries([...request.query,...request.path].map(row => [row.name,row.value]));
    recordDebug(draft,request,{payload:demoApiResponse(endpoint,params,state.isDemo)});
  }
}

// 公共调试器处理页签、试填行、复制和历史回放。
export function handleDebugClick(button, render) {
  const context = debugContext(button);
  if (!context?.draft) return false;
  const {draft,external} = context;
  const data = button.dataset;
  if (data.apiRequestTab) draft.requestTab = data.apiRequestTab;
  else if (data.apiResponseTab) draft.responseTab = data.apiResponseTab;
  else if (data.apiResponseView) draft.responseView = data.apiResponseView;
  else if (data.apiRowAdd) draft[data.apiRowAdd].push({name:'',value:'',enabled:true});
  else if (data.apiRowRemove) draft[data.apiRowRemove].splice(Number(data.index),1);
  else if ('apiSend' in data) {
    try { sendRequest(draft,external); }
    catch (error) { draft.error = error.message; }
  } else if ('apiLoadCall' in data) {
    const {method,address,path,query} = draft.history[Number(data.apiLoadCall)];
    Object.assign(draft,{method,address,path:structuredClone(path),query:structuredClone(query),requestTab:'params',error:''});
  } else if (data.apiCopy && draft.result?.raw) {
    const body = draft.responseView === 'raw' ? draft.result.raw : JSON.stringify(JSON.parse(draft.result.raw),null,2);
    navigator.clipboard.writeText(body).then(() => toast('响应体已复制。'),() => toast('复制失败，请重试。'));
    return true;
  } else return false;
  render();
  return true;
}
