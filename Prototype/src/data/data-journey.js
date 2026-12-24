import { createTechConfig, integrationOptions } from './tech-config.js';
import { externalResourceId, operationFields, operationPath } from './external-api.js';
import { newsRequirementConflict, portalNewsColumns, portalNewsExample } from '../../showcase/portal-news.js';

// 清单、技术规划和开发阶段共用的数据来源名称。
export const sourceKindLabels = { table:'存量表', feed:'外部 API', 'new-table':'待新建数据表', custom:'业务编排', planned:'待实现 API' };

const defaultColumns = [{ name:'id', type:'BIGINT', constraints:'NOT NULL AUTO_INCREMENT', purpose:'记录标识' }];

// 使用声明的表名和当前项目的字段生成 MySQL DDL 草稿。
function tableSql(name, columns) {
  const definitions = [...columns.map(({ name, type, constraints }) => [name,type,constraints].filter(Boolean).join(' ')), 'PRIMARY KEY (id)'];
  if (columns === portalNewsColumns) definitions.push('INDEX idx_dimension_date (dimension, publish_date)');
  return `CREATE TABLE \`${name}\` (\n  ${definitions.join(',\n  ')}\n);`;
}

// 设计阶段保留页面和接口素材，技术规划时再确认工程范围。
export function createDataJourney(primaryColor = '#6b3cf0') {
  const tech = createTechConfig();
  return {
    config: { ...tech, primaryColor },
    // 进入计划阶段先落在技术配置，确认后才生成 API 契约清单。
    stage: 'config',
    pages: [{ id:'home', name:'首页', dynamic:false, path:tech.homePath }],
    apiInventory:[], apiInventoryGenerated:false, nextApi:1, inventoryEditor:null,
    bindings:[],
    requirementChange:null,
    newTables:[], nextNewTable:1, declaringTableFor:'', scopes:[],
    verification: {}, draft: null, confirmed: null, revisionFeedback:'',
    development: { tables: {}, mappings: {}, mappingId: '', orchestrations: {} }
  };
}

// 数据表详情和字段映射读取同一份已登记的表结构。
export function databaseTableColumns(state, database, table) {
  return state.databaseTableFields[database]?.[table] || [];
}

// 计划表的普通草稿只有基础主键，案例表结构由演示提供。
function plannedColumns(state) {
  return state.isDemo ? portalNewsColumns : defaultColumns;
}

// 从公共抽屉读取真正已登记的表和接口，允许每条用途引用任何可选条目。
export function planningCatalog(state) {
  const db = state.databases.flatMap(name => (state.databaseTables[name] || []).map(table => ({
    id:`table:${name}/${table}`, pane:'data', db:name, detail:`table:${table}`,
    label:`${name} · ${table}`, kind:'table', sample:state.isDemo,
    schema:state.databaseConfigs[name]?.schema || '',
    fields:databaseTableColumns(state,name,table).map(column => column.name)
  })));
  const apis = state.domains.flatMap(domain => (state.domainApis[domain] || []).map((api, index) => {
    const {request,response,requestDefinition,responseDefinition} = operationFields(api);
    return {
      id:externalResourceId(domain,api), pane:'external', domain, url:api.url, detail:`api:${index}`,
      label:`${domain} · ${api.name}`, operation:operationLabel(api), path:operationPath(api), method:api.method, kind:'feed',
      requestDefinition,responseDefinition,requestFields:request,fields:response,
      sample:state.isDemo && api.url === portalNewsExample.url && api.method === portalNewsExample.method
    };
  }));
  const plannedTables = state.dataJourney.newTables.map(table => ({
    id:table.id, label:`${table.name} · ${sourceKindLabels['new-table']}`, kind:'new-table',
    tableName:table.name, target:table.target, fields:plannedColumns(state).map(column => column.name)
  }));
  const config = state.dataJourney.config;
  const integrations = integrationOptions.filter(({ field }) => config.backend && config[field]).map(({ id, label }) => ({
    id, label, kind:'integration', fields:[]
  }));
  return config.backend ? [...db,...apis,...plannedTables,...integrations] : apis;
}

// 纯前端契约只能绑定所选接口域内、使用同一域名地址的接口。
export function sourceInConfiguredDomain(config, source) {
  return config.backend || Boolean(config.backendUrl && source?.domain === config.backendDomain && source?.url?.startsWith(`${config.backendUrl}/`));
}

// 数据库连接或接口域改名后同步来源标识，已配置的绑定和调试验证结果随之迁移，避免因名称变化而失配。
export function renameCatalogSource(state, kind, previous, next) {
  const journey = state.dataJourney;
  if (!journey || !previous || previous === next) return;
  const prefix = `${kind}:${previous}/`;
  const rename = id => typeof id === 'string' && id.startsWith(prefix) ? `${kind}:${next}/${id.slice(prefix.length)}` : id;
  const paused = Object.values(journey.pausedApis || {}).flat().map(item => item.binding);
  for (const binding of [...journey.bindings,...paused]) binding.resourceId = rename(binding.resourceId);
  if (journey.bindingEditor) journey.bindingEditor.resourceId = rename(journey.bindingEditor.resourceId);
  journey.verification = Object.fromEntries(Object.entries(journey.verification || {}).map(([id, result]) => [rename(id), result]));
}

// 表已登记即可使用，外部 API 仍读取已有抽屉的调试回执。
export function sourceVerification(state, reference) {
  if (!reference) return 'missing';
  return ['table','new-table','integration'].includes(reference.kind)
    ? 'available' : state.dataJourney.verification[reference.id] || 'pending';
}

// 用户决定保留需求后，只接受能满足当前契约的替代资源。
export function replacementSourceAllowed(state, binding, source) {
  if (!binding.awaitingReplacement) return true;
  if (!source || !['table','feed'].includes(source.kind)) return false;
  const api = state.dataJourney.apiInventory.find(item => item.id === binding.apiId);
  if (source.kind === 'feed' && api?.contract?.method && api.contract.method !== source.method) return false;
  const requirement = state.requirementImport?.sections['页面']?.find(item => item.id === api?.pageId);
  return Boolean(api && !newsRequirementConflict({api,source,requirement}));
}

// 校验一条 API 是否已绑定可用的数据来源。
export function apiBindingReady(state, binding) {
  if (!binding?.sourceType) return false;
  if (binding.awaitingReplacement && !['table','external-api'].includes(binding.sourceType)) return false;
  if (binding.sourceType === 'planned') return !state.dataJourney.config.backend && Boolean(state.dataJourney.config.backendUrl);
  if (!state.dataJourney.config.backend && (binding.sourceType !== 'external-api' || !state.dataJourney.config.backendUrl)) return false;
  if (binding.sourceType === 'custom') return true;
  const catalog = planningCatalog(state);
  const reference = catalog.find(resource => resource.id === binding.resourceId);
  const expectedKind = binding.sourceType === 'table' ? 'table'
    : binding.sourceType === 'external-api' ? 'feed' : 'new-table';
  return Boolean(reference && reference.kind === expectedKind && sourceInConfiguredDomain(state.dataJourney.config,reference) &&
    replacementSourceAllowed(state,binding,reference) &&
    (reference.kind !== 'new-table' || reference.tableName?.trim()) &&
    ['available','passed'].includes(sourceVerification(state, reference)));
}

// 清单进入资源绑定前，要求页面和每条 API 都有可识别的名称与描述。
export function apiInventoryReady(journey) {
  return Boolean(!journey?.inventoryEditor && journey?.pages.every(page => String(page.name || '').trim() && Boolean(page.dynamic) === journey.apiInventory.some(api => api.pageId === page.id)) &&
    journey?.apiInventory.every(api => journey.pages.some(page => page.id === api.pageId) && String(api.name || '').trim() && String(api.purpose || '').trim()));
}

// 读取 API 的所属页面；演示用的默认接口归到首页，纯后端接口没有页面。
export function inventoryPageFor(journey, api) {
  return journey.pages.find(page => page.id === api?.pageId) || journey.pages[0] || null;
}

// 只在全部契约与当前输入一致时生成规划；静态页面没有契约。
export function missingPlanContext(state) {
  const journey = state.dataJourney;
  const incomplete = journey.apiInventory.some(api => contractProgress(state,api) !== 'done');
  const missingIntegration = journey.scopes.some(row =>
    row.resourceId.startsWith('integration:') && (!row.scope.trim() || !row.usage.trim()));
  return Boolean(incomplete || missingIntegration || journey.bindingEditor || journey.declaringTableFor || journey.requirementChange);
}

// 只在数据来源确定后，参考来源字段生成应用 API 的契约草稿。
function deriveApiContract(api, reference) {
  const contract = api.contract;
  if (!contract) {
    const input = reference?.kind === 'feed' ? reference.requestFields.join('、') : '';
    const output = reference?.fields?.join('、') || 'success';
    return { method:reference?.kind === 'feed' ? reference.method : 'GET', path:`/api/${api.id}`, input, output };
  }
  if (contract?.input && contract.output) return { ...contract };
  const fields = reference?.fields?.length ? reference.fields : portalNewsColumns.map(column => column.name);
  const writableFields = fields.filter(field => field !== 'id' && field !== 'total');
  const inputFields = writableFields.length
    ? writableFields.join('、')
    : 'title、summary、dimension、publish_date、source、content';
  if (contract?.method === 'POST') {
    return { ...contract, input:inputFields, output:'id' };
  }
  if (contract?.method === 'PUT') {
    return { ...contract, input:`newsId、${inputFields}`, output:`id、${inputFields}` };
  }
  const input = reference?.kind === 'feed' && reference.requestFields?.length
    ? reference.requestFields.join('、')
    : [fields.includes('dimension') ? 'dimension' : '', 'current', 'pageSize'].filter(Boolean).join('、');
  const responseFields = fields.length ? fields.join('、') : '按页面需求定义';
  return { ...contract, input, output:`total、current、pageSize、list（${responseFields}）` };
}

// 每次只读取一条契约的需求和资源。输入变化后，旧结果不能直接交付。
export function contractContext(state, api) {
  const journey = state.dataJourney;
  const row = journey.bindings.find(item => item.apiId === api.id);
  const page = inventoryPageFor(journey, api);
  const planned = row?.sourceType === 'planned';
  const source = row?.sourceType === 'custom'
    ? { id:`custom:${api.id}`, label:sourceKindLabels.custom, kind:'custom', fields:[] }
    : planned
      ? { id:`planned:${api.id}`, label:sourceKindLabels.planned, kind:'planned', domain:journey.config.backendDomain, fields:[] }
      : planningCatalog(state).find(resource => resource.id === row?.resourceId);
  const requirement = state.requirementImport?.sections['页面']?.find(item => item.id === api.pageId);
  const signature = JSON.stringify([api, page, source, api.id === 'news-list' ? requirement?.body : '']);
  return {api, row, page, source, requirement, signature};
}

// 导航、概览和清单共用三态。打开详情本身不改变进度。
export function contractProgress(state, api) {
  const journey = state.dataJourney;
  if (journey.stage === 'confirmed') return 'done';
  const {row, signature} = contractContext(state,api);
  if (!row?.design) return 'pending';
  if (row.design.result && row.design.signature === signature && apiBindingReady(state,row)) return 'done';
  return 'active';
}

// 直连接口保留列表元素的字段，便于核对需求中的显示项。
function responseSignature(source) {
  const body = source.responseDefinition?.trim();
  if (!body?.startsWith('{')) return source.fields.join('、') || body || '无';
  const record = JSON.parse(body);
  return source.fields.map(field => {
    const item = Array.isArray(record[field]) && record[field][0];
    return item && typeof item === 'object' ? `${field}（${Object.keys(item).join('、')}）` : field;
  }).join('、') || '无';
}

// 独立生成契约。直连已有接口沿用原定义，待实现接口与应用后端按需求设计。
export function buildContract(state, context, instruction = '') {
  const {api, row, page, source} = context;
  const planned = source.kind === 'planned';
  const contract = state.dataJourney.config.backend || planned ? deriveApiContract(api,source) : {
    method:source.method, path:source.path,
    input:source.requestFields.join('、') || '无', output:responseSignature(source)
  };
  if (api.id === 'news-list' && state.dataJourney.config.backend && state.dataJourney.hideNewsSource) {
    contract.output = contract.output.replace(/、source(?=、|）|$)/g,'');
  }
  // 案例中分页约定可在首次生成和后续对话中修改，最近一次说明生效。
  const size = instruction.matchAll(/每页(?:默认|显示|返回|改为|调整为|展示|\s)*([1-9]\d{0,3})\s*条/g);
  const requested = Array.from(size).at(-1);
  if (requested && contract.input.includes('pageSize')) contract.pageSize = Number(requested[1]);
  return { ...api, contract, page:page?.name || '', pagePath:page?.path || '', instruction,
    ...contract, scope:[page?.name, api.purpose].filter(Boolean).join(' · '), sources:[{...source,relation:row.sourceType}],
    logic:source.kind === 'custom' ? '开发时补充编排规则。'
      : planned ? '前端先按契约开发，后端按同一契约实现接口后登记并联调。' : api.purpose };
}

// 规划仅引用已完成的契约快照，不重新推导出入参。
export function draftDataPlan(state) {
  const journey = state.dataJourney;
  if (missingPlanContext(state)) return null;
  const catalog = planningCatalog(state);
  const bindings = journey.apiInventory.map(api =>
    structuredClone(journey.bindings.find(row => row.apiId === api.id).design.result));
  const references = bindings.flatMap(binding => binding.sources);
  const usedTableIds = new Set(references.filter(item => item.kind === 'new-table').map(item => item.id));
  const columns = plannedColumns(state);
  const newTables = journey.newTables.filter(table => usedTableIds.has(table.id)).map(table => ({
    ...table, label:`${table.name} · ${sourceKindLabels['new-table']}`, kind:'new-table',
    fields:columns.map(column => column.name),
    columns,
    sql:tableSql(table.name, columns),
    usage:bindings.filter(binding => binding.sources.some(source => source.id === table.id)).map(binding => binding.name).join('、')
  }));
  const main = bindings[0]?.sources?.[0] || null;
  const source = main?.kind === 'new-table' ? 'new' : main?.kind === 'custom' ? 'custom' : main ? 'existing' : 'static';
  const uniqueSources = [...new Map(references.map(item => [item.id,item])).values()];
  const integrations = journey.scopes.filter(row => row.resourceId.startsWith('integration:')).map(row => ({
    ...catalog.find(resource => resource.id === row.resourceId), scope:row.scope, usage:row.usage
  })).filter(item => item.id);
  const integrationScopes = Object.fromEntries(integrations.map(item => [
    item.id.slice('integration:'.length), { scope:item.scope, usage:item.usage }
  ]));
  const approvalScope = integrationScopes.approval;
  const spec = state.requirementImport?.sections;
  // 冻结配置和页面，回退修改时保留上次确认的规划。一事通密钥仅留在配置表单中。
  const { clientId, privateKey, publicKey, centerPublicKey, ...configuration } = journey.config;
  // 不将暂时隐藏的后端配置带入纯前端规划。
  if (!configuration.backend) {
    configuration.bankLogin = configuration.permissions = false;
    integrationOptions.forEach(({field}) => { configuration[field] = false; });
  }
  if (configuration.bankLogin) configuration.clientId = clientId;
  const approvalTemplate = approvalScope ? 'rn-approval' : '';
  return {
    configuration, pages:journey.pages.map(page => ({ ...page })),
    source, main, sources:uniqueSources, newTables, hasDDL:newTables.length > 0,
    revisionFeedback:journey.revisionFeedback || '',
    pageApiRelations:bindings.map(binding => ({ page:binding.page, pagePath:binding.pagePath, api:binding.name, method:binding.method, path:binding.path, source:binding.sources[0] })),
    bindings,
    target:journey.config.target || (newTables[0]?.target === 'simulated' ? 'managed' : 'test'),
    authTemplate:configuration.bankLogin ? 'yitong' : '',
    approvalTemplate,
    integrations:{
      approval:approvalScope ? { ...approvalScope, template:approvalTemplate } : null,
      objectStorage:integrationScopes['object-storage'] || null,
      redis:integrationScopes.redis || null
    },
    design: {
      // 不生成前端的应用没有页面，不用默认首页名称占位。
      page:journey.pages[0]?.name || '',
      pageGoal:spec?.['概览']?.[0]?.body || state.description,
      rules:(spec?.['业务流程与规则'] || []).filter(row => !state.isDemo || ['ordering','empty','profile-update'].includes(row.id)).map(({ title,body }) => ({ title,body })),
      // 逐页记录正式使用的依据，不把待选模板或跳过页面当成已生成稿。
      visuals:Object.fromEntries(journey.pages.map(page => {
        const result = state.designResults[page.id];
        return [page.id, result?.name ? `采用 UI 设计稿（${result.mode === 'template' ? '页面模板' : '参考材料'} · ${result.name}）` : '依据已确认的页面需求'];
      }))
    }
  };
}

// 用登记时的请求方法和路径标识外部接口。
function operationLabel(api) {
  try { return `${api.method} ${new URL(api.url).pathname.replace(/%7B/gi, '{').replace(/%7D/gi, '}')}`; }
  catch { return `${api.method} ${api.url}`; }
}

// 把公共抽屉当前查看的外部 API 关联到验证回执。
export function resourceAtDetail(state) {
  if (!state.auxDetail.startsWith('api:')) return null;
  return planningCatalog(state).find(resource => resource.domain === state.domain && resource.detail === state.auxDetail);
}

// 资源引用统一显示名称层级，接口方法和路径由详情字段单独展示。
export function sourceLabel(value) {
  if (value?.label) return value.label;
  if (value?.main) {
    const sources = value.sources || [value.main];
    const labels = sources.filter(item => item.kind !== 'integration').map(item => item.label);
    return [...new Set(labels)].join('、');
  }
  const key = value?.source || value;
  if (key === 'static') return '页面静态数据';
  return sourceKindLabels[key] || '';
}
