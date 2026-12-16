// 原型仅在当前浏览器页面内保存演示进度。

// 新建应用、进入演示案例和首次加载共用的项目内状态；工作区里随项目变化的字段集中在这里，各处不再手写重置清单。
export function blankProjectState() {
  return {
    name: '', description: '', projectPath: '', hasProject: false, isDemo: false,
    phase: 0, reached: 0, pendingPhase: 0, requirementImport: null, dataJourney: null,
    // 工作台的选中项：view 是工作区页签，artifact 是产物树节点（空串表示阶段概览），paneView 是产物内的设计稿或调试视图，drawer 是右侧抽屉。
    view: 'artifacts', artifact: '', paneView: '', drawer: null, section: '概览', treeCollapsed: { materials:true }, treeQuery: '', focusItem: '',
    designStep: 0, designInputs: {}, designResults: {}, designPickerId: '',
    requirementFeedback: '', planFeedback: '',
    // dev 记录每个进行中产物的开发步骤，completed 是已完成产物，unitTests 和 debugChecks 分别记录单测与调试验收结果，chats 按产物保存修改对话。
    dev: {}, completed: [], unitTests: {}, debugChecks: {}, chats: {}, clarifyFirst: true,
    mappingStep: '', mappingConfirmed: false, mappingDescription: '', mappingPanel: '', mappingGenerating: false,
    mappingManualFields: {}, fieldMappings: {}, mappingHints: {},
    testStep: 0, performanceSkipped: false, reviewStep: 0, accepted: false, released: false, releaseNote: '', acceptanceReminderDismissed: false,
    productivityMethod: '', previousEffort: '', studioEffort: '',
    layout: '左侧导航', useHeader: true, useFooter: false, pageTracking: false, apiTracking: false,
    databases: [], database: '', databaseTables: {}, databaseConfigs: {}, databaseTableFields: {},
    domains: [], domain: '', domainApis: {}, domainConfigs: {}, externalCreate: null,
    frontendServiceRunning: false, backendServiceRunning: false, serviceStarting: { frontend:false, backend:false },
    pageDebugUrl: 'http://localhost:5173', debugServiceMenuOpen: false, debugLogOpen: false,
    serviceLogs: {frontend:[],backend:[]}, serviceLogFollowing: {frontend:true,backend:true}, serviceRepairStep: '', serviceFailure: '',
    apiDebug: null, debugDrafts: {},
    selectedFilePath: 'docs/requirement-spec.md', debugEndpointId: '',
    acceptancePreflightStatus: 'idle', acceptancePreflightOriginPhase: null, acceptancePreflightServices: {frontend:'idle',backend:'idle'},
    acceptancePreflightError: '', acceptancePreflightRun: 0,
    pane: '', auxModal: '', auxDetail: '', modal: '', versionMenu: false,
    sessionTab: '常规对话', queueTab: '进行中',
    environmentVariables: []
  };
}

// 跨应用保留的工作区偏好不随项目重置：技能页签和 Agent 文件内容。
export const state = {
  ...blankProjectState(),
  skillTab: '用户',
  agentFile: '# AGENTS.md\n\n描述 Agent 的角色与工作方式。'
};

// 临时保存本次从头创建的项目，切换演示案例时不丢失进度。
export const projectMemory = { current: null };
// 转义用户输入；同时转义引号，保证同一个结果可以安全放进 HTML 属性值。
export function safe(value) { const el = document.createElement('div'); el.textContent = value || ''; return el.innerHTML.replaceAll('"','&quot;'); }
