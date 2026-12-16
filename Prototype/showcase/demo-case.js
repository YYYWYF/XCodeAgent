import { createDataJourney, draftDataPlan } from '../src/data/data-journey.js';
import { portalNewsApis, portalNewsColumns, portalNewsDemoForms, portalNewsExternal, portalNewsTable } from './portal-news.js';
import { orchestrationSample, resolveOrchestrationResources } from '../src/data/orchestration.js';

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

// 装载可编辑的资源与绑定值，保留创建表单产生的工程配置和各阶段确认状态。
export function showcaseProjectData(journey) {
  const { database, name:table, connection } = portalNewsTable;
  const { domain, operations } = portalNewsExternal;
  const resourceIds = Object.fromEntries(Object.entries(operations).map(([key, api]) => [key, `api:${domain}/${api.method} ${api.url}`]));
  journey.verification = Object.fromEntries(Object.values(resourceIds).map(id => [id, 'passed']));
  if (journey.pages[0]) journey.pages[0].name = '门户首页';
  if (journey.config.backend) {
    journey.apiInventory = portalNewsApis.map(({ source, ...api }) => structuredClone(api));
    journey.bindings = portalNewsApis.map(({ id, source }) => ({
      apiId:id, sourceType:source.type, configured:true,
      resourceId:source.operation ? resourceIds[source.operation] : source.type === 'table' ? `table:${database}/${table}` : ''
    }));
  }
  return {
    ...portalNewsDemoForms.release, isDemo:true,
    databases:[database], database, databaseTables:{ [database]:[table] },
    databaseTableFields:{ [database]:{ [table]:structuredClone(portalNewsColumns) } },
    databaseConfigs:{ [database]:{ ...connection } },
    domains:[domain], domain, domainApis:{ [domain]:structuredClone(Object.values(operations)) }
  };
}

// 已完成版本的各阶段产物与状态保持一致。
export function completedDemo(project) {
  const journey = createDataJourney(new URLSearchParams('generate-frontend=on&generate-backend=on'));
  const demo = {
    ...project, ...showcaseProjectData(journey), dataJourney:journey, hasProject:true,
    layout: '左侧导航', useHeader: true,
    phase: 5, reached: 5, designStep: 1,
    designResults: { home:{ mode:'template', key:'tabsTable', name:'多标签页表格' } },
    requirementFeedback: '不需要点击某条新闻查看完整内容', planFeedback: '维度字段改为文本类型',
    section: '概览', selectedFilePath: 'docs/requirement-spec.md',
    mappingConfirmed: false, mappingGenerating: false,
    mappingStep: '', mappingDescription: '', mappingPanel: '', mappingManualFields: {}, fieldMappings: {}, mappingHints: {},
    testStep: 1, performanceSkipped: true, reviewStep: 1, accepted: true, released: false, releaseNote: '',
    frontendServiceRunning: true, backendServiceRunning: true, serviceStarting: { frontend:false, backend:false }, pageDebugUrl: 'http://localhost:5173', debugServiceMenuOpen: false, debugLogOpen: false, serviceLogs: {frontend:['[安装 · stdout] frontend-install.stdout.log\n依赖安装完成','[启动 · stdout] frontend.stdout.log\nVite 服务已就绪'],backend:['[构建 · stdout] backend-build.stdout.log\n后端构建完成','[启动 · stdout] backend.stdout.log\nAPI 服务已就绪']}, serviceLogFollowing: {frontend:true,backend:true}, serviceRepairStep: '', serviceFailure: '',
    acceptancePreflightStatus: 'ready', acceptancePreflightOriginPhase: 5, acceptancePreflightServices: {frontend:'ready',backend:'ready'}, acceptancePreflightError: '', acceptancePreflightRun: 0,
    pane: '', auxModal: '', auxDetail: '', modal: '', versionMenu: false,
    sessionTab: '常规对话',
    // 已完成案例保留两段修改对话，对应需求文档与技术规划的修改记录。
    chats: {
      'doc:requirement': [{ role:'user', text:'不需要点击某条新闻查看完整内容' }, { role:'agent', text:'已按意见更新需求文档，并重新确认。' }],
      'doc:technical': [{ role:'user', text:'维度字段改为文本类型' }, { role:'agent', text:'已按修改意见更新技术规划草稿，并重新确认。' }]
    }
  };
  Object.assign(journey, { stage:'bindings', apiInventoryGenerated:true });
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
