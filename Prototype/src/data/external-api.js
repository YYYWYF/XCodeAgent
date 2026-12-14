import { apiUrl, debugDraft, parseBody, pathRows } from './api-debug.js';

const sessions = new WeakMap();

// 提取已登记的请求路径，保留契约里的花括号。
export function operationPath(operation) {
  if (!operation?.url) return '';
  try { return new URL(operation.url).pathname.replace(/%7B/gi,'{').replace(/%7D/gi,'}'); }
  catch { return operation.url; }
}

// 规划引用按域、方法和完整地址标识，与列表位置无关。
export function externalResourceId(domain, operation) {
  return `api:${domain}/${operation.method} ${operation.url}`;
}

// 将原型案例提供的简短字段说明整理成样例，供案例初始化使用。
function exampleFields(definition = '') {
  return definition.split(/[·；;、,\/\r\n]+/).map(field => field.trim().split(/[：:\s]/)[0]).filter(Boolean);
}

// 创建独立的配置草稿。案例中的旧式字段描述只在初次加载示例时展开。
export function operationConfig(operation) {
  if (operation.config) return structuredClone(operation.config);
  const fields = exampleFields(operation.request);
  const path = pathRows(operationPath(operation));
  const hasBody = ['POST','PUT','PATCH'].includes(operation.method);
  const response = exampleFields(operation.response);
  const sample = names => JSON.stringify(Object.fromEntries(names.map(name => [name,name === 'id' ? 1 : ''])),null,2);
  return {
    path, query:hasBody ? [] : fields.filter(name => !path.some(row => row.name === name)).map(name => ({name,value:'',description:'',type:'string',enabled:true})),
    headers:[], requestBody:hasBody && fields.length ? sample(fields) : '', responseBody:response.length ? sample(response) : '',
    requestDescriptions:{},responseDescriptions:{}
  };
}

// 为计划阶段提供实际登记过的字段定义，避免保存配置后丢失映射上下文。
export function operationFields(operation) {
  if (!operation.config) return {request:exampleFields(operation.request),response:exampleFields(operation.response),requestDefinition:operation.request,responseDefinition:operation.response};
  const {path,query,requestBody,responseBody} = operation.config;
  const keys = text => {
    const data = parseBody(text);
    const record = Array.isArray(data) ? data[0] : data;
    return record && typeof record === 'object' ? Object.keys(record) : [];
  };
  return {
    request:[...new Set([...path,...query].map(row => row.name).concat(keys(requestBody)))],
    response:keys(responseBody), requestDefinition:requestBody, responseDefinition:responseBody
  };
}

// 编辑和调试使用同一个接口，但各有草稿。域内不同接口互不共享试填参数。
export function externalWorkspace(state) {
  if (state.pane !== 'external' || !state.auxDetail.startsWith('api:')) return null;
  const index = Number(state.auxDetail.slice(4));
  const operation = state.domainApis[state.domain]?.[index];
  if (!operation) return null;
  if (!sessions.has(operation)) {
    const base = new URL(operation.url).origin;
    const address = operationPath(operation) + new URL(operation.url).search;
    const config = operationConfig(operation);
    sessions.set(operation,{
      tab:'basic', configTab:'params', config, requestView:'structure', responseView:'structure', basic:null, error:'',
      debug:debugDraft({method:operation.method,address,path:config.path,query:config.query,headers:config.headers,body:config.requestBody}),
      base
    });
  }
  return {index,operation,workspace:sessions.get(operation)};
}

// 基本信息以相对路径展示，允许通过同一表单登记完整地址。
export function operationAddress(address, base) {
  const parsed = apiUrl(address,base);
  if (parsed.search) throw new Error('请在「请求参数」中配置查询参数。');
  return parsed.href.replace(/%7B/gi,'{').replace(/%7D/gi,'}');
}
