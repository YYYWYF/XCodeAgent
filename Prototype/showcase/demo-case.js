import { sampleMaterials, sampleRequirements } from './requirement-case.js';
import { externalResourceId, operationConfig } from '../src/data/external-api.js';
import { buildContract, contractContext, createDataJourney, draftDataPlan } from '../src/data/data-journey.js';
import { settleTechConfig } from '../src/data/tech-config.js';
import { portalNewsApis, portalNewsColumns, portalNewsDemoForms, portalNewsExample, portalNewsExternal, portalNewsTable } from './portal-news.js';
import { orchestrationSample, resolveOrchestrationResources } from '../src/data/orchestration.js';
import { blankProjectState } from '../src/state.js';

// AI 辅助说明按字段展示，只在需要核对的映射旁展开。
// warn = 未找到映射、留待人工填写；info = AI 已填但置信度不高，建议核对。
export const aiMappingHints = {
  total: { level: 'info', text: 'total 与业务处理记录总数的对应基于语义推断，置信度中等。建议核对业务处理的统计口径后再确认。' },
  'list[].sequenceNumber': { level: 'warn', text: '接口字段 list[].sequenceNumber（序号）在 portal_news 表中没有直接对应的字段。可选用 id 作为序号，或补充业务规则说明序号来源，请人工确认。' }
};

// 来源为外部 API 时使用同一套标记，提示文案改为描述接口返回字段；total 直接对应来源字段，无需提示。
export const aiMappingHintsFeed = {
  'list[].sequenceNumber': { level: 'warn', text: '接口字段 list[].sequenceNumber（序号）在来源接口的返回字段中没有直接对应的字段。可选用 id 作为序号，或补充业务规则说明序号来源，请人工确认。' }
};

// 为当前案例的澄清问题填写草稿，提交后才写入需求文档。
export function prefillShowcaseAnswers(review) {
  for (const question of review?.questions || []) {
    const decision = portalNewsDemoForms.clarification[question.id];
    if (question.options.some(option => option.value === decision)) review.answerDrafts[question.id] = { decision };
  }
}

// 初始化演示页面和待核对的契约，资源及绑定留到数据来源步骤填充。
export function showcaseProjectData(journey) {
  journey.pages = [
    {id:'about',name:'分行简介',path:'/page/about',dynamic:false},
    {id:'home',name:'新闻资讯',path:'/page/home',dynamic:true}
  ];
  journey.apiInventory = portalNewsApis.map(({ source, ...api }) => ({...structuredClone(api),pageId:'home'}));
  journey.bindings = portalNewsApis.map(({ id }) => ({apiId:id, sourceType:'', resourceId:'', configured:false}));
  return {...portalNewsDemoForms.release, isDemo:true};
}

// 在纯前端技术配置中提供可选的演示域，接口等到来源绑定再登记。
export function prepareShowcaseDomain(state) {
  const journey = state.dataJourney;
  if (!state.isDemo || journey.config.backend || journey.typeLocked || journey.showcaseDomain) return;
  const { domain, backendUrl } = portalNewsExternal;
  journey.showcaseDomain = domain;
  if (!state.domains.includes(domain)) {
    state.domains.push(domain);
    state.domainApis[domain] = [];
    state.domainConfigs[domain] = {url:backendUrl};
  }
  state.domain ||= domain;
  journey.config.backendDomain ||= domain;
}

// 首次进入来源绑定时按已确认的工程类型预填案例，回退不覆盖用户调整。
export function prepareShowcaseSources(state) {
  const journey = state.dataJourney;
  if (!state.isDemo || !journey.typeLocked || journey.showcaseSourcesPrepared) return;
  if (!journey.config.backend && journey.config.backendDomain !== journey.showcaseDomain) return;
  journey.showcaseSourcesPrepared = true;
  if (journey.config.backend) prepareBackendDemo(state);
  else prepareFrontendDemo(state);
  if (state.phase === 1) prepareNewsConflict(state);
}

// 简版资源缺少新闻来源，保留完整资源供用户在坚持原需求时切换。
function prepareNewsConflict(state) {
  const journey = state.dataJourney;
  const row = journey.bindings.find(item => item.apiId === 'news-list');
  if (!row) return;
  if (journey.config.backend) {
    const {database} = portalNewsTable;
    const brief = 'portal_news_brief';
    const {domain,backendUrl} = portalNewsExternal;
    if (!state.domains.includes(domain)) {
      state.domains.push(domain);
      state.domainConfigs[domain] = {url:backendUrl};
      state.domain ||= domain;
    }
    registerShowcaseApi(state,domain,{...portalNewsExample,description:'按板块分页查询新闻，返回新闻来源。'});
    if (state.databaseTables[database].includes(brief)) return;
    state.databaseTables[database].push(brief);
    state.databaseTableFields[database][brief] = structuredClone(portalNewsColumns.filter(field => field.name !== 'source'));
    row.resourceId = `table:${database}/${brief}`;
  } else {
    const domain = journey.config.backendDomain;
    const full = state.domainApis[domain].find(item => item.contractId === row.apiId);
    if (!full) return;
    const brief = structuredClone(full);
    brief.name = '查询新闻简表';
    brief.url += '/brief';
    brief.description = '按板块分页查询新闻，不返回新闻来源。';
    const response = JSON.parse(brief.config.responseBody);
    for (const item of response.list) delete item.sourceName;
    brief.config.responseBody = JSON.stringify(response,null,2);
    row.resourceId = registerShowcaseApi(state,domain,brief);
  }
}

// 登记前后端案例使用的数据库和外部接口，保留用户提前登记的同名资源。
function prepareBackendDemo(state) {
  const journey = state.dataJourney;
  const { database, name:table, connection } = portalNewsTable;
  const { domain, operations } = portalNewsExternal;
  const rows = portalNewsApis.filter(api => journey.bindings.some(row => row.apiId === api.id));
  if (rows.some(api => ['table','custom'].includes(api.source.type))) {
    if (!state.databases.includes(database)) state.databases.push(database);
    state.database ||= database;
    state.databaseConfigs[database] ??= {...connection};
    const tables = state.databaseTables[database] ??= [];
    if (!tables.includes(table)) tables.push(table);
    const fields = state.databaseTableFields[database] ??= {};
    fields[table] ??= structuredClone(portalNewsColumns);
  }
  for (const {id, source} of rows) {
    const binding = journey.bindings.find(row => row.apiId === id);
    let resourceId = source.type === 'table' ? `table:${database}/${table}` : '';
    if (source.operation) {
      const api = operations[source.operation];
      if (!state.domains.includes(domain)) {
        state.domains.push(domain);
        state.domainConfigs[domain] = {url:portalNewsExternal.backendUrl};
      }
      state.domain ||= domain;
      resourceId = registerShowcaseApi(state,domain,api);
    }
    Object.assign(binding,{sourceType:source.type,resourceId,configured:true});
  }
}

// 按请求方式和完整地址复用已登记接口，并记录新加演示接口的验证结果。
function registerShowcaseApi(state, domain, api) {
  const operations = state.domainApis[domain] ??= [];
  const existing = operations.find(item => item.method === api.method && item.url === api.url);
  if (existing) return externalResourceId(domain,existing);
  operations.push(structuredClone(api));
  const id = externalResourceId(domain,api);
  state.dataJourney.verification[id] = 'passed';
  return id;
}

// 纯前端案例预留删除接口，其他接口按已有服务的定义和调试样例登记。
function prepareFrontendDemo(state) {
  const journey = state.dataJourney;
  const apis = structuredClone(portalNewsExternal.direct.filter(api => journey.bindings.some(row => row.apiId === api.contractId)));
  for (const api of apis) {
    const row = journey.bindings.find(item => item.apiId === api.contractId);
    if (api.contractId === 'news-delete') {
      const inventoryApi = journey.apiInventory.find(item => item.id === api.contractId);
      inventoryApi.contract = { method:api.method, path:api.url, input:'id', output:'success' };
      row.sourceType = 'planned';
      continue;
    }
    // 直接调用的调试样例按路径、查询、请求体分别预填。
    const config = operationConfig(api);
    const sample = portalNewsExternal.samples[api.method];
    for (const row of [...config.path,...config.query]) row.value = String(sample.params[row.name]);
    config.requestBody = sample.body ? JSON.stringify(sample.body,null,2) : '';
    config.responseBody = JSON.stringify(sample.response,null,2);
    api.config = config;
    api.url = journey.config.backendUrl + api.url;
    row.resourceId = registerShowcaseApi(state,journey.config.backendDomain,api);
  }
}

// 已完成版本的各阶段产物与状态保持一致。
export function completedDemo(project) {
  const { primaryColor, repoUrl } = portalNewsDemoForms.creation;
  const journey = createDataJourney(primaryColor);
  const demo = {
    ...blankProjectState(), ...project, ...showcaseProjectData(journey), dataJourney:journey, hasProject:true,
    requirementImport:{sections:structuredClone(sampleRequirements), materials:structuredClone(sampleMaterials),questions:[],answers:{},references:{},answerDrafts:{}},
    repoUrl,
    phase: 5, reached: 5, designStep: 1,
    designResults: { about:{mode:'reference',key:'html:0',name:'苏州分行门户原型.zip'}, home:{ mode:'template', key:'tabsTable', name:'多标签页表格' } },
    requirementFeedback: '不需要点击某条新闻查看完整内容', planFeedback: '维度字段改为文本类型',
    section: '概览', selectedFilePath: 'docs/requirement-spec.md',
    mappingConfirmed: false, mappingGenerating: false,
    mappingStep: '', mappingDescription: '', mappingPanel: '', mappingManualFields: {}, fieldMappings: {}, mappingHints: {},
    testStep: 1, performanceSkipped: true, reviewStep: 1, accepted: true, released: false, releaseNote: '',
    frontendServiceRunning: true, backendServiceRunning: true, serviceStarting: { frontend:false, backend:false }, pageDebugUrl: '', debugServiceMenuOpen: false, debugLogOpen: false, serviceLogs: {frontend:['[安装 · stdout] frontend-install.stdout.log\n依赖安装完成','[启动 · stdout] frontend.stdout.log\nVite 服务已就绪'],backend:['[构建 · stdout] backend-build.stdout.log\n后端构建完成','[启动 · stdout] backend.stdout.log\nAPI 服务已就绪']}, serviceLogFollowing: {frontend:true,backend:true}, serviceRepairStep: '', serviceFailure: '',
    acceptancePreflightStatus: 'ready', acceptancePreflightOriginPhase: 5, acceptancePreflightServices: {frontend:'ready',backend:'ready'}, acceptancePreflightError: '', acceptancePreflightRun: 0,
    pane: '', auxModal: '', auxDetail: '', modal: '', versionMenu: false,
    sessionTab: '常规对话',
    // 已完成案例保留两段修改对话，对应需求文档与技术规划的修改记录。
    chats: {
      'doc:requirement': [{ role:'user', text:'不需要点击某条新闻查看完整内容' }, { role:'agent', text:'已按意见更新需求文档，并重新确认。' }],
      'doc:technical': [{ role:'user', text:'维度字段改为文本类型' }, { role:'agent', text:'已按修改意见更新技术规划草稿，并重新确认。' }]
    }
  };
  settleTechConfig(journey);
  Object.assign(journey, { stage:'bindings', apiInventoryGenerated:true });
  prepareShowcaseSources(demo);
  for (const api of journey.apiInventory) {
    const context = contractContext(demo,api);
    context.row.design = {signature:context.signature, result:buildContract(demo,context)};
  }
  journey.confirmed = journey.draft = draftDataPlan(demo);
  journey.stage = 'confirmed';
  for (const endpoint of journey.confirmed.bindings.filter(item => item.sources[0].kind === 'custom')) {
    const sample = orchestrationSample(demo, endpoint);
    if (!sample) continue;
    const { resources } = resolveOrchestrationResources(demo, sample.prompt);
    journey.development.orchestrations[endpoint.id] = { ...sample, resources };
  }
  demo.completed = [...journey.pages, ...journey.confirmed.bindings].map(item => item.name);
  demo.unitTests = Object.fromEntries(demo.completed.map(name => [name,'passed']));
  demo.debugChecks = Object.fromEntries(journey.confirmed.bindings.map(api => [api.name,'passed']));
  demo.selectedEndpointId = demo.debugEndpointId = '';
  return demo;
}
