// 计划阶段统一确认路由、数据库环境、认证与行内第三方资源。

import { serviceOrigin } from './frontend-domain.js';

export const integrationOptions = [
  { field:'approval', id:'integration:approval', label:'孺牛审批' },
  { field:'objectStorage', id:'integration:object-storage', label:'对象存储' },
  { field:'redis', id:'integration:redis', label:'Redis' }
];

export const yitongFields = ['clientId', 'privateKey', 'publicKey', 'centerPublicKey'];

// 页面根路由规范化：去掉首尾空白和结尾的 /，保证以 / 开头；空串表示尚未填写。
function normalizeRootPath(value) {
  const path = String(value || '').trim();
  return path.length > 1 ? path.replace(/\/+$/, '') : path;
}

// 首页路由挂在页面根路由下。
function homePathOf(rootPath) {
  return `${normalizeRootPath(rootPath) || ''}/home`;
}

// 新建应用后技术配置的初始值：默认生成前后端，参数取常见默认值，一事通认证的参数留空待技术同学填写。
export function createTechConfig() {
  const rootPath = '/page';
  return {
    frontend:true, backend:true, backendDomain:'', backendUrl:'', applicationAgent:false,
    rootPath, homePath:homePathOf(rootPath), target:'test',
    bankLogin:false, permissions:false,
    clientId:'', privateKey:'', publicKey:'', centerPublicKey:'',
    approval:false, objectStorage:false, redis:false
  };
}

// 写入技术配置，保持认证与权限的依赖，以及从根路由、数据库环境派生的配置。
export function applyTechConfig(journey, field, value) {
  if (journey.typeLocked) return;
  const config = journey.config;
  if (field === 'backend' || field === 'applicationAgent') {
    if (field === 'backend') {
      config.backend = value === 'true';
      if (!config.backend) config.applicationAgent = false;
    } else config.applicationAgent = config.backend && value === true;
    return;
  }
  if (field === 'backendDomain') {
    config.backendDomain = value;
    return;
  }
  if (field === 'bankLogin') {
    config.bankLogin = config.backend && value === 'true';
    if (!config.bankLogin) config.permissions = false;
    return;
  }
  if (field === 'permissions') {
    config.permissions = config.backend && config.bankLogin && value === true;
    return;
  }
  if (integrationOptions.some(option => option.field === field)) {
    config[field] = config.backend && value === true;
    return;
  }
  if (!['rootPath','target', ...yitongFields].includes(field)) return;
  config[field] = String(value || '').trim();
  // 开发环境对全部新建表生效：改选后已经声明的表跟着切换。
  if (field === 'target') journey.newTables.forEach(table => { table.target = config.target === 'managed' ? 'simulated' : 'self'; });
  if (field !== 'rootPath') return;
  config.homePath = homePathOf(config.rootPath);
  // 逐页保留路由末段，避免切换根路由后只有首页更新。
  const root = config.homePath.slice(0, -'/home'.length);
  journey.pages.forEach(page => { page.path = `${root}/${page.id}`; });
}

// 确认时规范化路由，并为已选资源准备使用说明，保留仍启用的资源原有说明。
export function settleTechConfig(journey) {
  const config = journey.config;
  if (config.backend) config.backendDomain = config.backendUrl = '';
  if (config.frontend) applyTechConfig(journey,'rootPath',config.rootPath);
  config.rootPath = normalizeRootPath(config.rootPath);
  config.homePath = homePathOf(config.rootPath);
  journey.typeLocked = true;
  const previous = new Map(journey.scopes.map(row => [row.resourceId, row]));
  journey.scopes = integrationOptions.filter(({ field }) => config.backend && config[field])
    .map(({ id }) => previous.get(id) ?? { resourceId:id, scope:'', usage:'' });
  // 设置只展示上次确认的值，回到第一步编辑时不提前显示草稿，也不保存认证密钥的副本。
  journey.settingsTechSummary = {
    rootPath:config.rootPath, bankLogin:config.bankLogin, permissions:config.permissions,
    resources:integrationOptions.filter(({ field }) => config[field]).map(({ label }) => label)
  };
}

// 确认技术配置前的校验：返回第一条不符合要求的提示，全部符合时返回空串。
export function techConfigIssue(state) {
  const config = state.dataJourney.config;
  if (!config.backend && !state.domains.includes(config.backendDomain)) return '请选择前端使用的接口域。';
  if (!config.backend && !serviceOrigin(state.domainConfigs[config.backendDomain]?.url || '')) return '所选接口域需配置 HTTP(S) 域名地址，可带端口。';
  if (config.frontend && !/^\/[A-Za-z0-9_\-/]*$/.test(normalizeRootPath(config.rootPath) || 'x')) return '页面根路由须以 / 开头，只能包含字母、数字、-、_ 和 /。';
  if (!config.backend || !config.bankLogin) return '';
  const missing = yitongFields.filter(field => !config[field].trim());
  return missing.length ? `请填写一事通认证的必填字段：${missing.join('、')}。` : '';
}
