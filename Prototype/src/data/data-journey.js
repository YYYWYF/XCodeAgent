import { createTechConfig, integrationOptions } from './tech-config.js';
import { externalResourceId, operationFields, operationPath } from './external-api.js';
import { portalNewsColumns, portalNewsExample } from '../../showcase/portal-news.js';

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
    // 进入计划阶段先落在技术配置，确认后才生成API契约清单。
    stage: 'config',
    pages: [{ id:'home', name:'首页', dynamic:false, path:tech.homePath }],
    apiInventory:[], apiInventoryGenerated:false, nextApi:1, inventoryEditor:null,
    bindings:[],
    // selectedApiId 记录从产物树跳转过来时要在清单表里高亮的应用 API，没有跳转时为空。
    selectedApiId:'',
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
      apiName:state.dataJourney.config.backend ? '' : api.name, label:`${domain} · ${api.name}`, operation:operationLabel(api), path:operationPath(api), method:api.method, kind:'feed',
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
  journey.verification = Object.fromEntries(Object.entries(journey.verification || {}).map(([id, result]) => [rename(id), result]));
}

// 表已登记即可使用，外部 API 仍读取已有抽屉的调试回执。
export function sourceVerification(state, reference) {
  if (!reference) return 'missing';
  return ['table','new-table','integration'].includes(reference.kind)
    ? 'available' : state.dataJourney.verification[reference.id] || 'pending';
}

// 校验一条 API 是否已绑定可用的数据来源。
export function apiBindingReady(state, binding) {
  if (!binding?.sourceType) return false;
  if (binding.sourceType === 'planned') return !state.dataJourney.config.backend && Boolean(state.dataJourney.config.backendUrl);
  if (!state.dataJourney.config.backend && (binding.sourceType !== 'external-api' || !state.dataJourney.config.backendUrl)) return false;
  if (binding.sourceType === 'custom') return true;
  const catalog = planningCatalog(state);
  const reference = catalog.find(resource => resource.id === binding.resourceId);
  const expectedKind = binding.sourceType === 'table' ? 'table'
    : binding.sourceType === 'external-api' ? 'feed' : 'new-table';
  return Boolean(reference && reference.kind === expectedKind && sourceInConfiguredDomain(state.dataJourney.config,reference) &&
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

// 判定是否完成生成规划所需的来源绑定；无契约时允许静态页面继续。
export function missingPlanContext(state) {
  const journey = state.dataJourney;
  const incomplete = journey.apiInventory.some(api => {
    const binding = journey.bindings.find(item => item.apiId === api.id);
    return !binding?.configured || !apiBindingReady(state,binding);
  });
  const missingIntegration = journey.scopes.some(row =>
    row.resourceId.startsWith('integration:') && (!row.scope.trim() || !row.usage.trim()));
  return Boolean(incomplete || missingIntegration || journey.declaringTableFor);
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

// 冻结页面、应用 API 和数据来源关系，用于生成演示技术规划。
export function draftDataPlan(state) {
  const journey = state.dataJourney;
  if (missingPlanContext(state)) return null;
  const catalog = planningCatalog(state);
  const bindings = journey.apiInventory.map(api => {
    const binding = journey.bindings.find(item => item.apiId === api.id);
    const planned = binding.sourceType === 'planned';
    const reference = binding.sourceType === 'custom'
      ? { id:`custom:${api.id}`, label:sourceKindLabels.custom, kind:'custom', fields:[] }
      : planned
        ? { id:`planned:${api.id}`, label:sourceKindLabels.planned, kind:'planned', domain:journey.config.backendDomain, fields:[] }
        : catalog.find(resource => resource.id === binding.resourceId);
    const source = { ...reference, relation:binding.sourceType };
    // 已登记接口沿用实际定义，待实现接口根据需求形成契约，供前后端实现时共同使用。
    const contract = journey.config.backend || planned ? deriveApiContract(api, reference) : {
      method:reference.method, path:reference.path,
      input:reference.requestFields.join('、') || '无', output:reference.fields.join('、') || reference.responseDefinition || '无'
    };
    const page = inventoryPageFor(journey, api);
    return { ...api, contract, page:page?.name || '', pagePath:page?.path || '',
      ...contract, scope:[page?.name, api.purpose].filter(Boolean).join(' · '), sources:[source],
      logic:binding.sourceType === 'custom'
        ? '技术规划确定出入参，开发时由用户补充编排规则。'
        : planned ? '前端先按契约开发，后端按同一契约实现接口后登记并联调。' : api.purpose };
  });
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

// 读取接口执行所需的本轮来源名称。
export function sourceLabel(value) {
  if (value?.label) return [value.label,value.operation].filter(Boolean).join(' · ');
  if (value?.main) {
    const sources = value.sources || [value.main];
    const labels = sources.filter(item => item.kind !== 'integration').map(item =>
      `${item.label}${item.operation ? ` · ${item.operation}` : ''}`);
    return [...new Set(labels)].join('、');
  }
  const key = value?.source || value;
  if (key === 'static') return '页面静态数据';
  return sourceKindLabels[key] || '';
}
