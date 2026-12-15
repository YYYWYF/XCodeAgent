import { aiMappingHints, aiMappingHintsFeed } from '../../showcase/demo-case.js';
import { portalNewsDemoForms } from '../../showcase/portal-news.js';
import { orchestrationOf } from './orchestration.js';

const newsListFields = ['total','pageSize','current','list[].sequenceNumber','list[].title','list[].summary','list[].dimension','list[].publishDate','list[].source','list[].content'];
const draftDefaults = { mappingStep:'', mappingConfirmed:false, mappingDescription:'', fieldMappings:{}, mappingHints:{}, mappingManualFields:{} };
const backendFiles = { feed:'backend/NewsApiClient.java', table:'backend/NewsMapper.xml', 'new-table':'backend/NewsMapper.xml' };
const progressNames = ['前置检查','生成任务','代码开发','单元测试','开发完成'];
// 各开发步骤对应的进行中步骤下标与状态文案；空步骤且未完成表示尚未开始。
const activeSteps = { mapping:[0,'需要处理'], orchestration:[0,'待编排'], 'task-ready':[1,'待确认'], running:[2,'执行中'], testing:[3,'待确认'], tested:[3,'执行中'], 'orchestration-results':[3,'待核对'] };

// 已确认的技术规划即开发阶段承接的接口清单。
export function developmentEndpoints(state) {
  return state.dataJourney?.confirmed?.bindings || [];
}

// 预览与调试引用的主页面名称：跟随清单中的第一个页面，避免页面在清单阶段改名后被硬编码名称卡住。
export function primaryPageName(state) {
  return state.dataJourney?.pages[0]?.name || '首页';
}

// 页面预览的数据可用性：任一接口完成开发后即可联调数据，不依赖某个固定接口名。
export function pageDataReady(state) {
  return developmentEndpoints(state).some(endpoint => state.completed.includes(endpoint.name));
}

// 调试只选择已完成的接口，当前选择不可用时切换到第一个已完成接口。
export function debugEndpoint(state) {
  const endpoints = developmentEndpoints(state).filter(endpoint => state.completed.includes(endpoint.name));
  return endpoints.find(endpoint => endpoint.id === state.debugEndpointId) || endpoints[0];
}

// 获取当前正在编辑字段映射的接口，避免产物浏览改变映射对象。
export function mappingEndpoint(state) {
  return developmentEndpoints(state).find(endpoint => endpoint.id === state.dataJourney?.development.mappingId);
}

// 按开发推荐顺序读取本轮目标：接口在前，页面在后。
export function developmentTargets(state) {
  const config = state.dataJourney?.config;
  return [
    ...developmentEndpoints(state).map(({ id, name, method, path, purpose, sources }) => ({ id, name, kind: 'api', path: `${method} ${path}`, purpose, sourceKind:sources[0]?.kind })),
    ...(config?.frontend === false ? [] : (state.dataJourney?.pages || []).map(({ id, name, path }) => ({ id, name, kind: 'page', path })))
  ];
}

// 未完成的接口排在页面前，作为推荐顺序供开发入口和完成后的推荐共用；页面可随时开始，不等待接口。
export function pendingDevelopmentTargets(state) {
  return developmentTargets(state).filter(target => !state.completed.includes(target.name));
}

// 生成本次实际完成的页面与接口清单，用于验收和提交说明。
export function completedWorkSummary(state) {
  const names = developmentTargets(state).filter(target => state.completed.includes(target.name)).map(target => target.name);
  return names.length ? `已完成：${names.join('、')}。` : '';
}

// 判断接口引用的数据来源在开发环境是否就绪：存量表和外部接口直接可用，新表需先确认结构。
export function endpointSourceReady(state, endpoint) {
  const source = endpoint?.sources?.[0];
  return Boolean(['table','feed','new-table'].includes(source?.kind) &&
    (source.kind !== 'new-table' || source.target === 'simulated' || state.dataJourney.development.tables[source.id] === 'ready'));
}

// 当前正在编辑映射的接口，其数据来源是否就绪。
export function mappingResourceReady(state) {
  return endpointSourceReady(state, mappingEndpoint(state));
}

// 按本轮已选 API 或表给出可复核的映射样例。
function suggestedDataMapping(state) {
  const endpoint = mappingEndpoint(state);
  const external = endpoint?.sources?.[0]?.kind === 'feed';
  const candidates = {
    total:external ? 'total' : '业务处理', pageSize:'pageSize', current:'current',
    'list[].title':'title', 'list[].summary':'summary', 'list[].dimension':external ? 'category' : 'dimension',
    'list[].publishDate':external ? 'publishedAt' : 'publish_date',
    'list[].source':external ? 'sourceName' : 'source',
    'list[].content':'content'
  };
  const values = endpoint?.id === 'news-list' ? Object.entries(candidates) : mappingFields(state).map(({ key,name }) =>
    [key, name === 'success' ? '业务处理' : name === 'newsId' ? 'id' : external ? ({ dimension:'category', publish_date:'publishedAt', source:'sourceName' }[name] || name) : name]);
  const available = mappingValues(state);
  const resolve = value => available.find(option => option === value || option.endsWith(` · ${value}`)) || '';
  return Object.fromEntries(values.map(([field,value]) => [field,resolve(value)]).filter(([,value]) => value));
}

// 限定某个接口的字段下拉可用的来源字段与外部接口返回字段。
function endpointMappingValues(endpoint) {
  const source = endpoint?.sources?.[0];
  const fields = [...(source?.fields || []), ...(source?.requestFields || [])];
  const params = endpoint?.id === 'news-list' ? ['pageSize','current'] : [];
  return [...new Set(['','业务处理',...params,...fields])];
}

// 当前接口的字段下拉可选值。
export function mappingValues(state) {
  return endpointMappingValues(mappingEndpoint(state));
}

// 从已确认契约拆出接口的请求和响应字段，查询列表接口沿用固定的新闻列表字段。
export function endpointMappingFields(endpoint) {
  if (!endpoint) return [];
  if (endpoint.id === 'news-list') return newsListFields.map(name => ({ key:name, name, side:'返回字段' }));
  return [['请求字段',endpoint.input],['返回字段',endpoint.output]].flatMap(([side,fields]) =>
    (fields || '').split('、').filter(Boolean).map(name => ({ key:`${side}:${name}`, name, side })));
}

// 当前接口需要配置映射的字段。
export function mappingFields(state) {
  return endpointMappingFields(mappingEndpoint(state));
}

// 仅在契约字段都配置完成后允许确认。
export function mappingComplete(state) {
  const fields = mappingFields(state);
  return fields.length > 0 && fields.every(({ key }) => Boolean(state.fieldMappings[key]));
}

// 读取某个接口已保存的映射草稿；正在编辑的接口直接返回当前状态，未碰过的接口返回空草稿。
export function mappingDraftOf(state, endpoint) {
  if (!endpoint) return null;
  const development = state.dataJourney.development;
  return development.mappingId === endpoint.id ? state : development.mappings[endpoint.id] || draftDefaults;
}

// 切换开发目标时按接口保存和恢复映射草稿，包括人工调整与确认状态。
export function selectMappingEndpoint(state, endpoint) {
  const development = state.dataJourney?.development;
  if (!development || development.mappingId === endpoint?.id) return;
  if (development.mappingId) development.mappings[development.mappingId] = Object.fromEntries(Object.keys(draftDefaults).map(key => [key,state[key]]));
  development.mappingId = endpoint?.id || '';
  Object.assign(state, structuredClone(draftDefaults), development.mappings[development.mappingId], { mappingPanel:'', mappingGenerating:false });
}

// 自动首稿与手动生成共用同一套演示映射，始终保留人工调整。
export function applyMappingDraft(state, rules = '') {
  const endpoint = mappingEndpoint(state);
  const source = endpoint?.sources?.[0];
  const useId = /序号[^\n。；;]*\bid\b|\bid\b[^\n。；;]*序号/i.test(rules);
  const suggestions = suggestedDataMapping(state);
  const canUseId = useId && endpoint?.id === 'news-list' && mappingValues(state).includes('id');
  if (canUseId) suggestions['list[].sequenceNumber'] = 'id';
  const manualValues = Object.fromEntries(Object.keys(state.mappingManualFields).map(field => [field,state.fieldMappings[field] || '']));
  // 序号字段在存量表和外部接口里都没有直接对应的来源，两种来源都要提示人工确认。
  const hints = endpoint?.id === 'news-list' ? { ...(source?.kind === 'feed' ? aiMappingHintsFeed : aiMappingHints) } : {};
  if (hints['list[].sequenceNumber'] && source) {
    const tableName = source.tableName || source.detail?.slice('table:'.length);
    if (tableName) hints['list[].sequenceNumber'] = { ...hints['list[].sequenceNumber'], text:hints['list[].sequenceNumber'].text.replace('portal_news',tableName) };
  }
  if (canUseId) hints['list[].sequenceNumber'] = { level:'info', text:'已按补充规则将序号映射到 id，请核对是否符合业务口径。' };
  Object.assign(state, { fieldMappings:{ ...suggestions,...manualValues }, mappingHints:hints, mappingStep:'draft', mappingConfirmed:false });
}

// 有已确认且可用的资源时生成一次首稿；重开抽屉或切回接口保留草稿。
export function prepareInitialMapping(state) {
  const endpoint = mappingEndpoint(state);
  if (!endpoint || developmentStep(state, endpoint.name) !== 'mapping' || state.mappingStep || state.mappingGenerating ||
      Object.keys(state.fieldMappings).length || !mappingResourceReady(state)) return;
  const rules = state.isDemo ? portalNewsDemoForms.mappingRules[endpoint.id] || '' : '';
  state.mappingDescription = rules;
  applyMappingDraft(state, rules);
}

// 读取某个页面或接口当前的开发步骤；已完成的产物没有进行中的步骤。
export function developmentStep(state, name) {
  return state.completed.includes(name) ? '' : state.dev[name] || '';
}

// 把产物的开发步骤换算成五步进度：done 已完成、active 进行中（带状态文案）、pending 未开始。
export function developmentProgress(state, name, kind) {
  const noun = kind === 'page' ? '页面' : '接口';
  const orchestration = kind === 'api' && developmentEndpoints(state).some(endpoint => endpoint.name === name && endpoint.sources[0]?.kind === 'custom');
  const captions = [orchestration ? '补充规则和案例' : '检查开发条件', `拆解${noun}任务`, `编写${noun}代码`, orchestration ? '对照预期结果' : '验证实现正确', '汇总开发结果'];
  const step = developmentStep(state, name);
  // 已完成的产物五步全部记为完成，active 取步骤总数即可让每一步都落在 done。
  const active = state.completed.includes(name) ? captions.length : step ? activeSteps[step][0] : -1;
  return captions.map((caption, index) => {
    const phase = index < active ? 'done' : index === active ? 'active' : 'pending';
    const label = phase === 'done'
      ? (index === 3 && state.unitTests[name] === 'skipped' ? '已跳过' : '已完成')
      : phase === 'active' ? activeSteps[step][1] : index === 3 ? '待测试' : '未开始';
    const title = orchestration && index === 3 ? '案例验收' : progressNames[index];
    return { name:title, caption, state:phase, label };
  });
}

// 当前开发步骤的中文名称，用于“当前步骤”提示。
export function developmentStepName(state, name) {
  const step = developmentStep(state, name);
  const index = step && activeSteps[step][0];
  if (index === 3 && developmentEndpoints(state).some(endpoint => endpoint.name === name && endpoint.sources[0]?.kind === 'custom')) return '案例验收';
  return step ? progressNames[index] : '';
}

// 生成某个页面或接口的示例开发任务：页面按绑定的接口拆分，接口按契约和数据来源拆分。
export function developmentTasks(state, name, kind) {
  const step = developmentStep(state, name);
  const finished = state.completed.includes(name);
  if ((!step && !finished) || ['mapping','orchestration'].includes(step)) return [];
  const titles = kind === 'page'
    ? pageTasks(state, name)
    : apiTasks(state, developmentEndpoints(state).find(endpoint => endpoint.name === name));
  const status = finished || ['testing','tested','orchestration-results'].includes(step) ? '已完成' : step === 'running' ? '执行中' : '待执行';
  return titles.map(title => ({ title, status }));
}

// 页面任务：生成后端时逐个实现接口的前端访问模块，再实现页面本身。
function pageTasks(state, name) {
  if (!state.dataJourney.config.backend) return ['整理页面展示数据', `实现${name}页面和构建检查`];
  const endpoints = developmentEndpoints(state).filter(endpoint => endpoint.page === name);
  return [...endpoints.map(endpoint => `实现${endpoint.name} API 客户端模块`), `实现${name}页面`];
}

// 接口任务：定义契约、按来源实现数据操作、实现端点控制器。
function apiTasks(state, endpoint) {
  if (!endpoint) return [];
  const source = endpoint.sources[0];
  const orchestration = source.kind === 'custom' && orchestrationOf(state, endpoint);
  const sourceTask = source.kind === 'custom' ? '按用户提交的规则实现资源调用、处理流程与异常处理'
    : source.kind === 'feed' ? `调用 ${source.operation} 并适配字段`
    : `按已确认的映射实现「${source.label}」的数据操作`;
  return [`定义${endpoint.name}的请求和响应`, sourceTask, `实现 ${endpoint.method} ${endpoint.path} 端点控制器`,
    ...(orchestration ? [`为 ${orchestration.cases.length} 条用户案例准备测试`] : [])];
}

// 开发完成后列出的文件改动，页面与接口分别对应前端或后端文件。
export function developmentFiles(state, name, kind) {
  if (kind === 'page') {
    const page = state.dataJourney.pages.find(item => item.name === name);
    const files = [`frontend/pages/${page.id}.tsx`];
    if (developmentEndpoints(state).some(endpoint => endpoint.page === name)) files.push(state.isDemo ? 'frontend/services/newsApi.ts' : 'frontend/services/api.ts');
    return files;
  }
  const source = developmentEndpoints(state).find(endpoint => endpoint.name === name)?.sources[0];
  if (!state.isDemo) return ['backend/ApplicationController.java','backend/ApplicationService.java',
    source?.kind === 'feed' ? 'backend/ExternalApiClient.java' : ['table','new-table'].includes(source?.kind) ? 'backend/ApplicationMapper.xml' : ''].filter(Boolean);
  return ['backend/NewsController.java','backend/NewsApplicationService.java', backendFiles[source?.kind]].filter(Boolean);
}

// 开发阶段的交付范围说明：只生成前端或后端时只列对应的产物。
export function developmentScope(state) {
  const config = state.dataJourney?.config;
  const parts = [config?.frontend !== false && '页面', config?.backend !== false && '接口'].filter(Boolean);
  return parts.length ? `${parts.join('、')}产物` : '产物';
}

// 推荐开发顺序的说明：前后端都生成时接口先行只是建议，其余情况从任意产物开始。
export function developmentOrderHint(state) {
  const config = state.dataJourney?.config;
  return config?.frontend !== false && config?.backend !== false
    ? '接口先行只是推荐顺序，页面和其他产物都可以直接开始。'
    : '推荐顺序只是建议，可以从任意产物直接开始。';
}

// 根据交付范围决定需要构建和启动的服务。
export function serviceLayers(state) {
  const config = state.dataJourney?.config;
  return ['backend','frontend'].filter(layer => config?.[layer] !== false);
}

// 仅校验本轮实际交付的服务。
export function deliveryServicesReady(state) {
  return serviceLayers(state).every(layer => state[`${layer}ServiceRunning`]);
}
