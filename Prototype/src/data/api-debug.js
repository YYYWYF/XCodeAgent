export const httpMethods = ['GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'];
export const jsonTypes = ['object','array','string','integer','number','boolean','null'];

// 无响应体的成功状态不生成正文或 JSON 响应头。
export function isNoContentStatus(status) {
  return status === 204 || status === 205;
}

// 从路径占位符提取唯一参数，保留它们出现的顺序。
export function pathNames(address) {
  return [...new Set([...address.matchAll(/\{([^{}]+)\}/g)].map(match => match[1]))];
}

// 复用名称相同的路径参数；路径本身负责定义参数名称。
export function pathRows(address, previous = []) {
  return pathNames(address.split('?')[0]).map(name => previous.find(row => row.name === name) || {name,value:'',description:'',type:'string',enabled:true});
}

// 以 HTTP(S) 解析绝对地址，或组合接口域的地址与相对路径。
export function apiUrl(address, base) {
  const value = address.trim();
  if (!value || (!/^https?:\/\//i.test(value) && !value.startsWith('/'))) throw new Error('请输入 HTTP(S) 地址或以 / 开头的接口路径。');
  let url;
  try { url = new URL(value, base || undefined); }
  catch { throw new Error('请检查请求地址，使用相对路径时请先填写域名地址。'); }
  if (!['http:','https:'].includes(url.protocol) || url.username || url.password || url.hash || value.startsWith('//')) {
    throw new Error('请求地址须使用 HTTP(S)，且不能包含账号、密码或片段。');
  }
  return url;
}

// 地址预览保留可读的路径占位符，尚未填完时保持为空。
export function addressPreview(draft, base) {
  try {
    const address = draft.address.replace(/\{([^{}]+)\}/g, (token,name) => {
      const row = draft.path.find(item => item.name === name);
      return row?.value.trim() ? encodeURIComponent(row.value) : token;
    });
    const url = apiUrl(address,base);
    draft.query.filter(row => row.enabled && row.name.trim()).forEach(row => url.searchParams.append(row.name,row.value));
    return url.href.replace(/%7B/gi,'{').replace(/%7D/gi,'}');
  }
  catch { return ''; }
}

// 调试草稿使用独立副本，修改参数时不会改动接口配置。
export function debugDraft({ method = 'GET', address = '', path = [], query = [], headers = [], body = '' } = {}) {
  return {
    method,address,path:pathRows(address,structuredClone(path)),query:structuredClone(query),headers:structuredClone(headers),body,
    presets:[], preset:'', initialFields:{method,address,path:pathRows(address),query:query.map(row=>({...row,value:'',enabled:false})),body:'',requestTab:'params'},
    auth:'none', token:'', username:'', password:'', timeout:'30000', redirects:true,
    requestTab:body ? 'body' : 'params', responseTab:'body', responseView:'formatted',
    result:null, history:[], error:''
  };
}

// 读取 JSON 样例。空值表示当前没有正文，JSON 的 null 仍然是有效正文。
export function parseBody(text) {
  if (!text.trim()) return undefined;
  return JSON.parse(text);
}

// 读取一个 JSON 节点的声明类型，区分整数、数组和 null。
function jsonType(value) {
  return value === null ? 'null' : Array.isArray(value) ? 'array' : Number.isInteger(value) ? 'integer' : typeof value;
}

// 把样例展开为树形表格，数组用第一项表达元素结构。
export function jsonTree(value, name = '$', path = [], depth = 0) {
  if (value === undefined) return [];
  const type = jsonType(value);
  const row = { name, path, depth, type, key:JSON.stringify(path) };
  if (depth >= 10) return [row];
  if (type === 'array') return [row,...jsonTree(value[0],'[]',[...path,null],depth + 1)];
  if (type !== 'object') return [row];
  return [row,...Object.entries(value).flatMap(([key, entry]) => jsonTree(entry,key,[...path,key],depth + 1))];
}

// 按结构表中明确选中的类型调整样例，同一数组字段应用到各元素。
export function changeJsonType(value, path, type) {
  if (path.length) {
    const [key,...rest] = path;
    if (key === null && Array.isArray(value)) return value.map(item => changeJsonType(item,rest,type));
    if (value && Object.hasOwn(value,key)) return {...value,[key]:changeJsonType(value[key],rest,type)};
    return value;
  }
  if (jsonType(value) === type) return value;
  const numeric = typeof value === 'string' || typeof value === 'number' ? Number(value) : 0;
  const number = Number.isFinite(numeric) ? numeric : 0;
  return {
    object:{},array:[],string:value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value),
    integer:Math.trunc(number),number,boolean:value === true || value === 'true' || value === 1,null:null
  }[type];
}

// 构造本次调用的快照，路径参数与查询参数分别编码，便于后续同步和复用。
export function debugSnapshot(draft, base) {
  const path = pathRows(draft.address,draft.path);
  const missing = path.find(row => !row.value.trim());
  if (missing) throw new Error(`请填写路径参数 ${missing.name}。`);
  const address = draft.address.replace(/\{([^{}]+)\}/g, (token,name) => {
    const row = path.find(item => item.name === name);
    return row ? encodeURIComponent(row.value) : token;
  });
  const templateUrl = apiUrl(draft.address,base);
  templateUrl.search = '';
  const url = apiUrl(address,base);
  const query = [...[...url.searchParams].map(([name,value]) => ({name,value,enabled:true})),...draft.query.filter(row => row.enabled && row.name.trim())];
  url.search = '';
  query.forEach(row => url.searchParams.append(row.name,row.value));
  const headers = draft.headers.filter(row => row.enabled && row.name.trim());
  let body;
  try { body = parseBody(draft.body); }
  catch { throw new Error('请求体不是有效的 JSON，请检查后再发送。'); }
  const timeout = Number(draft.timeout);
  if (!Number.isInteger(timeout) || timeout <= 0) throw new Error('请求超时须填写大于 0 的毫秒数。');
  if (draft.auth === 'bearer' && !draft.token.trim()) throw new Error('请填写 Bearer Token。');
  if (draft.auth === 'basic' && !draft.username.trim()) throw new Error('请填写 Basic Auth 用户名。');
  return {method:draft.method,address:draft.address,templateUrl:templateUrl.href,url:url.href,path,query,headers,body,timeout};
}

// 记录模拟结果及可复用的参数，历史中不保留请求头、鉴权信息或正文。
export function recordDebug(draft, request, { status = 200, payload, elapsed = 24, error = '' } = {}) {
  const raw = isNoContentStatus(status) || payload === undefined ? '' : JSON.stringify(payload);
  draft.result = {request,status,raw,elapsed,bytes:new TextEncoder().encode(raw).length,
    headers:raw ? {'Content-Type':'application/json; charset=utf-8'} : {},error};
  const {method,address,path,query} = request;
  // 地址栏的查询参数已归入 query，重新载入时避免重复拼接。
  draft.history.unshift({method,address:address.split('?')[0],path:structuredClone(path),query:structuredClone(query),status,elapsed});
  draft.history.splice(10);
  draft.error = '';
  draft.responseTab = 'body';
  draft.responseView = 'formatted';
}
