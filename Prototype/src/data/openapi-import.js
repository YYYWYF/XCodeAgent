import { apiUrl, httpMethods, isNoContentStatus, pathRows } from './api-debug.js';
import { operationAddress, operationPath } from './external-api.js';

const scalarTypes = ['string','integer','number','boolean'];
const operationKeys = new Set([...httpMethods.map(method => method.toLowerCase()),'trace']);
const maxOpenApiFileSize = 2 * 1024 * 1024;

// 规范声明使用映射对象，缺失的可选段落按空对象处理。
function record(value) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
}

// 处理同一份文档内的 JSON Pointer，遇到跨文件引用或循环时交给预览提示。
function resolve(root, value, refs = new Set()) {
  value = record(value);
  if (!Object.hasOwn(value,'$ref')) return value;
  const ref = value.$ref;
  if (typeof ref !== 'string' || !ref.startsWith('#/')) throw new Error('需补齐跨文件引用，提供一份完整文档。');
  if (refs.has(ref) || refs.size >= 24) throw new Error('引用层级过深或存在循环。');
  let pointer;
  try { pointer = decodeURIComponent(ref.slice(2)); }
  catch { throw new Error('文档引用地址格式有误。'); }
  const target = pointer.split('/').reduce((node, key) => {
    const name = key.replaceAll('~1','/').replaceAll('~0','~');
    return node && Object.hasOwn(node,name) ? node[name] : undefined;
  },root);
  if (!target || typeof target !== 'object') throw new Error(`找不到文档引用 ${ref}。`);
  return resolve(root,target,new Set([...refs,ref]));
}

// 提取服务地址，保留路径前缀，并使用文档为服务器变量声明的默认值。
function serverValues(servers) {
  return (Array.isArray(servers) ? servers : []).flatMap(server => {
    if (typeof server?.url !== 'string') return [];
    return [server.url.replace(/\{([^{}]+)\}/g,(token, key) => record(record(server.variables)[key]).default ?? token)];
  });
}

// 允许指定域地址作为相对服务器的基准，过滤无法直接用于调试的地址。
function validBase(value, fallback = '') {
  if (!value || /[{}\\]/.test(value)) return '';
  try {
    const url = apiUrl(value,fallback);
    return url.search ? '' : url.href.replace(/\/+$/,'');
  } catch { return ''; }
}

// 同名操作级参数覆盖路径级参数，并映射到现有参数表的类型、说明与样例。
function parameterRows(root, parameters, swagger, warnings) {
  const rows = new Map();
  for (const definition of parameters) {
    const parameter = resolve(root,definition);
    const {in: location,name} = parameter;
    if (location === 'body') continue;
    if (location === 'formData') throw new Error('该接口使用表单或文件请求体。');
    if (!['path','query','header'].includes(location)) {
      warnings.add('部分参数位置需手动配置');
      continue;
    }
    if (typeof name !== 'string' || !name.trim()) throw new Error('存在缺少名称的请求参数。');
    const schema = swagger ? parameter : resolve(root,parameter.schema);
    const example = parameter.example ?? schema.example ?? schema.default ?? schema.enum?.[0];
    const scalar = scalarTypes.includes(schema.type);
    if (schema.type && !scalar) warnings.add('复合参数需核对序列化');
    const credential = /authorization|cookie|token|key|secret|password/i.test(name);
    const value = !credential && scalarTypes.includes(typeof example) ? String(example) : '';
    const key = location === 'header' ? name.toLowerCase() : name;
    rows.set(`${location}:${key}`,{location,name,value,type:scalar ? schema.type : 'string',
      description:String(parameter.description ?? schema.description ?? ''),required:parameter.required === true,
      enabled:location === 'path' || Boolean(value)});
  }
  return [...rows.values()];
}

// 现有结构视图以 JSON 样例为基础，用已声明类型补齐样例中缺少的字段。
function bodyExample(root, schema, example, warnings) {
  const descriptions = Object.create(null);
  let remaining = 1200;

  // 沿当前分支检查循环，同时限制展开量，避免大型引用树拖慢工作台。
  function visit(definition, sample, path, parents) {
    if (--remaining < 0 || path.length > 10) throw new Error('结构过大或嵌套过深。');
    const node = resolve(root,definition);
    if (parents.has(definition) || parents.has(sample)) throw new Error('结构或样例包含循环引用。');
    const next = new Set(parents);
    if (definition) next.add(definition);
    if (sample && typeof sample === 'object') next.add(sample);
    if (node.description) descriptions[JSON.stringify(path)] = String(node.description);
    if (node.oneOf || node.anyOf || node.allOf || node.not) warnings.add('组合结构需手动核对');
    const documented = sample !== undefined ? sample : Object.hasOwn(node,'example') ? node.example
      : Object.hasOwn(node,'default') ? node.default : node.enum?.[0];
    const type = node.type || (node.properties ? 'object' : node.items ? 'array' : undefined);
    if (type === 'object' || (!type && documented && typeof documented === 'object' && !Array.isArray(documented))) {
      const fields = record(node.properties);
      const values = record(documented);
      return Object.fromEntries([...new Set(Object.keys(fields).concat(Object.keys(values)))].map(key =>
        [key,visit(fields[key],values[key],[...path,key],next)]));
    }
    if (type === 'array' || (!type && Array.isArray(documented))) {
      if (Array.isArray(documented) && documented.length) return documented.map(value => visit(node.items,value,[...path,null],next));
      return node.items ? [visit(node.items,undefined,[...path,null],next)] : [];
    }
    if (documented === null && node.nullable) warnings.add('可空字段按声明类型展示');
    if (type === 'integer' && Number.isInteger(documented)) return documented;
    if (type === typeof documented && scalarTypes.includes(type)) return documented;
    if (!type && documented !== undefined) return documented;
    return ({string:'',integer:0,number:0,boolean:false,null:null})[type] ?? null;
  }

  if (!schema && example === undefined) return {body:'',descriptions};
  return {body:JSON.stringify(visit(schema,example,[],new Set()),null,2),descriptions};
}

// 按现有编辑器能接收的 JSON 媒体类型取出正文及样例。
function jsonContent(root, content) {
  const entries = Object.entries(record(content));
  const media = entries.find(([key]) => key === 'application/json') || entries.find(([key]) => /\+json$/i.test(key));
  if (!media) return null;
  const spec = record(media[1]);
  const example = Object.hasOwn(spec,'example') ? spec.example
    : Object.values(record(spec.examples)).map(item => resolve(root,item)).find(item => Object.hasOwn(item,'value'))?.value;
  return {schema:spec.schema,example};
}

// 解析请求体及首个具有 JSON 正文的成功响应，空响应按文档保持为空。
function operationBodies(root, operation, parameters, swagger, warnings) {
  let request;
  if (swagger) {
    const bodyParameter = parameters.map(item => resolve(root,item)).findLast(item => item.in === 'body');
    const consumes = operation.consumes || root.consumes;
    if (bodyParameter && consumes?.length && !consumes.includes('application/json')) throw new Error('该接口的请求体不是 JSON。');
    request = bodyParameter && {schema:bodyParameter.schema};
  } else if (operation.requestBody) {
    request = jsonContent(root,resolve(root,operation.requestBody).content);
    if (!request) throw new Error('该接口的请求体不是 JSON。');
  }
  let response, responseStatus;
  for (const [code, definition] of Object.entries(record(operation.responses))) {
    if (!/^2(?:\d\d|XX)$/.test(code)) continue;
    const status = code === '2XX' ? 200 : Number(code);
    responseStatus ??= status;
    const item = resolve(root,definition);
    if (isNoContentStatus(status)) continue;
    const produces = operation.produces || root.produces;
    response = swagger ? {
      schema:!produces?.length || produces.includes('application/json') ? item.schema : undefined,
      example:record(item.examples)['application/json']
    } : jsonContent(root,item.content);
    if (response?.schema || response?.example !== undefined) { responseStatus = status; break; }
    if (item.schema || Object.keys(record(item.content)).length) warnings.add('非 JSON 响应需手动配置');
  }
  return {request:bodyExample(root,request?.schema,request?.example,warnings),
    response:bodyExample(root,response?.schema,response?.example,warnings),responseStatus};
}

// 单个操作无法转换时保留行与原因，其余可导入接口仍可继续登记。
function readOperation(root, path, pathItem, method, raw, swagger) {
  const operation = record(raw);
  const title = [operation.summary,operation.operationId].find(value => typeof value === 'string' && value.trim());
  const row = {path,method:method.toUpperCase(),name:title?.trim() || `${method.toUpperCase()} ${path}`,
    description:typeof operation.description === 'string' ? operation.description : '',
    tags:Array.isArray(operation.tags) ? operation.tags.filter(value => typeof value === 'string').join('、') : ''};
  try {
    if (operation !== raw) throw new Error('接口定义格式有误。');
    if (!httpMethods.includes(row.method)) throw new Error('当前调试器不支持该请求方式。');
    if (!path.startsWith('/') || /^\/\/|[?#\\]/.test(path)) throw new Error('接口路径格式有误。');
    const warnings = new Set();
    const parameters = [...(pathItem.parameters || []),...(operation.parameters || [])];
    const rows = parameterRows(root,parameters,swagger,warnings);
    const {request,response,responseStatus} = operationBodies(root,operation,parameters,swagger,warnings);
    if ((operation.security ?? root.security)?.some?.(requirement => Object.keys(record(requirement)).length)) warnings.add('鉴权需在调试时配置');
    if (!swagger && (operation.servers || pathItem.servers)) warnings.add('文档有独立服务地址，请核对');
    return {...row,warnings:[...warnings],config:{
      path:pathRows(path,rows.filter(item => item.location === 'path')),
      query:rows.filter(item => item.location === 'query'),headers:rows.filter(item => item.location === 'header'),
      requestBody:request.body,responseBody:response.body,responseStatus,
      requestDescriptions:request.descriptions,responseDescriptions:response.descriptions
    }};
  } catch (error) { return {...row,error:error instanceof TypeError ? '接口定义格式有误。' : error.message}; }
}

// 仅解析本地文件，YAML 解析器按需加载，欢迎页和普通新建入口无需请求它。
export async function readOpenApi(file) {
  if (!/\.(?:json|ya?ml)$/i.test(file.name) || !file.size) throw new Error('请选择有效的 JSON 或 YAML 文档。');
  if (file.size > maxOpenApiFileSize) throw new Error('文档不能超过 2 MB。');
  const source = (await file.text()).replace(/^\uFEFF/,'');
  let root;
  if (/\.json$/i.test(file.name)) {
    try { root = JSON.parse(source); }
    catch { throw new Error('JSON 格式有误，请检查文档后重新选择。'); }
  } else {
    const {load,CORE_SCHEMA} = await import(new URL('vendor/js-yaml.mjs', document.baseURI).href);
    try { root = load(source,{schema:CORE_SCHEMA,maxDepth:40}); }
    catch (error) { throw new Error(`YAML 格式有误${error.mark ? `（第 ${error.mark.line + 1} 行）` : ''}，请检查后重试。`); }
  }
  const swagger = root?.swagger === '2.0';
  if (!swagger && (typeof root?.openapi !== 'string' || !/^3\.0\.\d+$/.test(root.openapi))) {
    throw new Error('请选择 Swagger 2.0 或 OpenAPI 3.0 定义文件。');
  }
  const rows = [];
  for (const [path, raw] of Object.entries(record(root.paths))) {
    if (!path.startsWith('/')) continue;
    if (rows.length >= 400) throw new Error('单次最多预览 400 个接口，请先拆分文档。');
    let item;
    try { item = resolve(root,raw); }
    catch (error) { rows.push({path,method:'—',name:path,error:error.message}); continue; }
    for (const [method, operation] of Object.entries(item)) {
      if (!operationKeys.has(method)) continue;
      if (rows.length >= 400) throw new Error('单次最多预览 400 个接口，请先拆分文档。');
      rows.push(readOperation(root,path,item,method,operation,swagger));
    }
  }
  if (!rows.length) throw new Error('文档中没有可预览的接口，请检查 paths 定义。');
  const addresses = swagger && root.host ? (Array.isArray(root.schemes) && root.schemes.length ? root.schemes : ['https'])
    .map(scheme => `${scheme}://${root.host}${root.basePath || ''}`) : swagger ? [root.basePath] : serverValues(root.servers);
  const servers = [...new Set(addresses.filter(address => typeof address === 'string' && address.trim()))];
  return {rows,servers,title:typeof root.info?.title === 'string' ? root.info.title.trim() : '',
    version:swagger ? 'Swagger 2.0' : `OpenAPI ${root.openapi}`};
}

// 使用所选域的服务器地址。域只配置主机时沿用文档前缀，域未配地址时使用文档的绝对地址。
export function importBase(servers, domainUrl = '') {
  const base = validBase(domainUrl);
  if (domainUrl.trim() && !base) return '';
  const documentBase = servers.map(address => validBase(address,base)).find(Boolean);
  if (!base) return documentBase || '';
  const domain = new URL(base);
  if (!documentBase || domain.pathname !== '/') return base;
  return domain.origin + new URL(documentBase).pathname.replace(/\/+$/,'');
}

// 预览和最终登记共用同一地址规范化与重复判定，现有登记按同域的方式和路径匹配。
export function importCandidates(rows, address, existing) {
  const base = validBase(address);
  const identity = (method,path) => `${method} ${path.replace(/\{[^{}]+\}/g,'{}')}`;
  const seen = new Set(existing.map(item => identity(item.method,operationPath(item))));
  return rows.map(row => {
    if (row.error || !base) return row;
    try {
      const url = operationAddress(`${base}${row.path}`);
      const path = operationPath({url});
      const key = identity(row.method,path);
      const duplicate = seen.has(key);
      seen.add(key);
      return {...row,path,url,duplicate};
    } catch { return {...row,error:'无法组合服务地址和接口路径。'}; }
  });
}
