import { domainInUse, serviceOrigin } from './data/frontend-domain.js';
import { state } from './state.js';
import { toast } from './components/feedback.js';
import { operationInUse } from './components/external-api-workspace.js';
import { changeJsonType, debugDraft, httpMethods, isNoContentStatus, parseBody, pathRows } from './data/api-debug.js';
import { externalResourceId, externalWorkspace, operationAddress, operationConfig, operationPath } from './data/external-api.js';
import { verifyPlanResource } from './data-journey-actions.js';

// 已生成但尚未确认的规划需要重新生成，才可纳入接口的新配置。
function invalidatePlanDraft(previous) {
  const journey = state.dataJourney;
  if (journey?.draft && journey.draft !== journey.confirmed && journey.draft.sources.some(source => source.id === previous)) {
    journey.draft = null;
    journey.stage = 'bindings';
  }
}

// 切换登记地址后，保留清单选择并要求对新地址重新调试。
function updateResourceReference(previous, operation) {
  const journey = state.dataJourney;
  const id = externalResourceId(state.domain,operation);
  if (!journey || id === previous) return;
  delete journey.verification[previous];
  for (const row of journey.bindings.filter(binding => binding.resourceId === previous)) {
    row.resourceId = id;
    row.configured = false;
  }
}

// 创建接口或保存基本信息，只提交当前表单中的基本字段。
export function submitExternalBasic(form, render) {
  const values = new FormData(form);
  const current = externalWorkspace(state);
  const editing = form.dataset.editing === 'true';
  if (state.pane !== 'external' || !state.domainApis[state.domain] || (editing && !current)) return;
  const name = String(values.get('name')).trim();
  const description = String(values.get('description')).trim();
  const method = values.get('method');
  const address = String(values.get('address'));
  const workspace = current?.workspace;
  if (!name || !httpMethods.includes(method)) { toast('请填写接口名称和请求方式。'); return; }
  let url;
  try { url = operationAddress(address,workspace?.base || state.domainConfigs[state.domain]?.url); }
  catch (error) { toast(error.message); return; }
  if (domainInUse(state,state.domain) && new URL(url).origin !== serviceOrigin(state.domainConfigs[state.domain]?.url || '')) {
    toast('接口须使用当前接口域的地址，请填写相对路径。');
    return;
  }
  const list = state.domainApis[state.domain];
  if (list.some(item => item !== current?.operation && item.method === method && item.url === url)) { toast('该请求方式和接口路径已存在。'); return; }
  if (!editing) {
    list.push({name,description,method,url,config:operationConfig({method,url})});
    state.auxDetail = `api:${list.length - 1}`;
    state.externalCreate = null;
  } else {
    const {operation} = current;
    const previous = externalResourceId(state.domain,operation);
    const changed = operation.method !== method || operation.url !== url;
    if (changed || operation.name !== name) invalidatePlanDraft(previous);
    const savedConfig = operationConfig(operation);
    Object.assign(operation,{name,description,method,url});
    if (changed) {
      savedConfig.path = pathRows(operationPath(operation),savedConfig.path);
      operation.config = savedConfig;
      workspace.config.path = pathRows(operationPath(operation),workspace.config.path);
      workspace.base = new URL(url).origin;
      updateResourceReference(previous,operation);
    }
    workspace.basic = null;
    if (workspace.pendingSync && sameOperation(workspace.pendingSync.request,operation)) {
      syncResult(workspace,workspace.pendingSync);
      verifyPlanResource('passed');
    }
    delete workspace.pendingSync;
  }
  render();
  toast(editing ? '基本信息已保存。' : '外部接口已创建。');
}

// 捕获基本信息及配置草稿，包括当前隐藏页签的数据。
export function handleExternalInput(input, render, isChange = false) {
  if (state.auxDetail === 'api-new' && state.externalCreate?.method === 'manual' && input.form?.id === 'external-basic-form') {
    state.externalCreate.manual[input.name] = input.value;
    return true;
  }
  const current = externalWorkspace(state);
  if (!current || !input.closest('.external-operation')) return false;
  const {workspace} = current;
  const {config} = workspace;
  if (input.closest('#external-basic-form') && workspace.basic && ['name','description','method','address'].includes(input.name)) {
    workspace.basic[input.name] = input.value;
    return true;
  }
  if (!input.closest('[data-api-config]')) return false;
  const section = workspace.configTab === 'response' ? 'response' : 'request';
  const body = `${section}Body`;
  if ('configBody' in input.dataset) config[body] = input.value;
  else if (input.dataset.apiRowField) config[input.dataset.apiRow][Number(input.dataset.index)][input.dataset.apiRowField] = input.value;
  else if (input.dataset.jsonDescription) config[`${section}Descriptions`][input.dataset.jsonDescription] = input.value;
  else if (input.dataset.jsonType) {
    if (!isChange) return true;
    config[body] = JSON.stringify(changeJsonType(parseBody(config[body]),JSON.parse(input.dataset.jsonType),input.value),null,2);
    render();
  } else return false;
  return true;
}

// 校验 JSON 样例及参数名称后提取保存配置，可在保存前先同步到调试。
function validatedConfig(config) {
  for (const [field,label] of [['requestBody','请求体'],['responseBody','响应体']]) {
    try { parseBody(config[field]); }
    catch { throw new Error(`${label}样例不是有效的 JSON。`); }
  }
  const saved = structuredClone(config);
  for (const kind of ['headers','query']) {
    if (saved[kind].some(row => !row.name.trim() && row.value.trim())) throw new Error('请填写已添加参数的键，或移除空行。');
    saved[kind] = saved[kind].filter(row => row.name.trim()).map(row => ({...row,name:row.name.trim()}));
    const normalized = saved[kind].map(row => kind === 'headers' ? row.name.toLowerCase() : row.name);
    if (new Set(normalized).size !== normalized.length) throw new Error('参数键重复，请合并同名条目后再保存或同步。');
  }
  return saved;
}

// 比较调用原始路径与已登记定义，让路径参数值的替换不影响接口识别。
function sameOperation(request, operation) {
  return request.method === operation.method && request.templateUrl === new URL(operation.url).href;
}

// 同步本次调用值，保留配置里已有的参数说明和未在本次调用出现的字段。
function mergeRows(existing, incoming, caseInsensitive = false) {
  const key = name => caseInsensitive ? name.toLowerCase() : name;
  const rows = new Map(existing.map(row => [key(row.name),row]));
  for (const row of incoming) {
    const id = key(row.name);
    rows.set(id,{type:'string',description:'',...rows.get(id),name:row.name,value:row.value,enabled:true});
  }
  return [...rows.values()];
}

// HTTP 成功响应同步为配置草稿，凭据类请求头留在本次调试中。
function syncResult(workspace, result) {
  const {request} = result;
  const config = workspace.config;
  const headers = request.headers.filter(row => !/authorization|cookie|token|api[-_]?key|secret/i.test(row.name));
  config.path = mergeRows(config.path,request.path);
  config.query = mergeRows(config.query,request.query);
  config.headers = mergeRows(config.headers,headers,true);
  if (request.body !== undefined) config.requestBody = JSON.stringify(request.body,null,2);
  const hasResponseDefinition = result.raw || isNoContentStatus(result.status);
  if (hasResponseDefinition) {
    config.responseBody = result.raw ? JSON.stringify(JSON.parse(result.raw),null,2) : '';
    workspace.responseView = 'structure';
  }
  workspace.configTab = hasResponseDefinition ? 'response' : 'params';
  workspace.tab = 'edit';
  workspace.error = '';
}

// 只有外部 API 区域处理接口详情、配置编辑、同步和删除。
export function handleExternalClick(button, render) {
  const data = button.dataset;
  const action = data.externalAction;
  if (action === 'delete') {
    const list = state.domainApis[state.domain];
    const index = Number(data.index);
    const target = list?.[index];
    if (target && !operationInUse(target) && window.confirm(`删除「${target.name}」？`)) {
      list.splice(index,1);
      state.auxDetail = '';
      render();
    }
    return true;
  }
  if (action === 'close') { state.auxDetail = ''; state.externalCreate = null; render(); return true; }
  const current = externalWorkspace(state);
  if (!current || !button.closest('.external-operation')) return false;
  const {workspace,operation} = current;
  if (data.externalTab) workspace.tab = data.externalTab;
  else if (data.apiConfigTab) workspace.configTab = data.apiConfigTab;
  else if (data.apiConfigView) workspace[workspace.configTab === 'response' ? 'responseView' : 'requestView'] = data.apiConfigView;
  else if (data.apiRowAdd && button.closest('[data-api-config]')) workspace.config[data.apiRowAdd].push({name:'',value:'',type:'string',description:'',enabled:true});
  else if (data.apiRowRemove && button.closest('[data-api-config]')) workspace.config[data.apiRowRemove].splice(Number(data.index),1);
  else if (action === 'edit-basic') workspace.basic = {name:operation.name,description:operation.description,method:operation.method,address:operationPath(operation)};
  else if (action === 'cancel-basic') { workspace.basic = null; delete workspace.pendingSync; }
  else if (action === 'copy-path') {
    navigator.clipboard.writeText(operationPath(operation)).then(() => toast('接口路径已复制。'),() => toast('复制失败，请重试。'));
    return true;
  }
  else if (action === 'cancel-sync') workspace.confirmSync = '';
  else if (action === 'confirm-sync' && workspace.confirmSync) {
    const pending = workspace.confirmSync;
    workspace.confirmSync = '';
    return applyExternalConfig(pending,workspace,operation,render,true);
  }
  else if (action === 'clear-body') {
    const section = workspace.configTab === 'response' ? 'response' : 'request';
    workspace.config[`${section}Body`] = '';
    workspace.config[`${section}Descriptions`] = {};
    workspace[`${section}View`] = 'structure';
  } else if (['save-config','sync-debug','sync-edit'].includes(action)) {
    return applyExternalConfig(action,workspace,operation,render);
  } else return false;
  workspace.error = '';
  if (action !== 'confirm-sync') workspace.confirmSync = '';
  render();
  return true;
}

// 开启同步时区分接口草稿、本次请求和已保存配置。
function applyExternalConfig(action, workspace, operation, render, confirmed = false) {
  try {
    if (action === 'save-config') {
      const config = validatedConfig(workspace.config);
      if (JSON.stringify(config) !== JSON.stringify(operationConfig(operation))) invalidatePlanDraft(externalResourceId(state.domain,operation));
      operation.config = config;
      workspace.config = structuredClone(operation.config);
      toast('接口配置已保存。');
    } else if (action === 'sync-debug') {
      const config = validatedConfig(workspace.config);
      const saved = operationConfig(operation);
      const {debug} = workspace;
      if (!confirmed && JSON.stringify([debug.method,debug.address,debug.path,debug.query,debug.headers,debug.body]) !==
        JSON.stringify([operation.method,operationPath(operation),saved.path,saved.query,saved.headers,saved.requestBody])) {
        workspace.confirmSync = action;
        render();
        return true;
      }
      workspace.debug = {...debugDraft({method:operation.method,address:operationPath(operation),path:config.path,query:config.query,headers:config.headers,body:config.requestBody}),
        presets:debug.presets,history:debug.history,auth:debug.auth,token:debug.token,username:debug.username,password:debug.password,timeout:debug.timeout,redirects:debug.redirects};
      workspace.tab = 'debug';
    } else {
      const {result} = workspace.debug;
      if (!result || result.status < 200 || result.status >= 300) return true;
      if (!sameOperation(result.request,operation)) {
        workspace.pendingSync = result;
        workspace.tab = 'basic';
        workspace.basic = {name:operation.name, description:operation.description, method:result.request.method,
          address:result.request.templateUrl.replace(/%7B/gi,'{').replace(/%7D/gi,'}')};
        workspace.error = '本次请求方式或路径与接口定义不同。请先保存基本信息，再同步本次调用。';
        render();
        return true;
      }
      if (!confirmed && JSON.stringify(workspace.config) !== JSON.stringify(operationConfig(operation))) {
        workspace.confirmSync = action;
        render();
        return true;
      }
      syncResult(workspace,result);
      toast('已同步到编辑草稿，请核对后保存配置。');
    }
    workspace.error = '';
    workspace.confirmSync = '';
  } catch (error) { workspace.error = error.message; }
  render();
  return true;
}
