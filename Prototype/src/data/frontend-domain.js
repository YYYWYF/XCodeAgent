import { externalResourceId, operationPath } from './external-api.js';

// 已确认的技术配置和已确认规划均可能引用接口域。
export function domainInUse(state, domain) {
  const journey = state.dataJourney;
  return Boolean(domain && (journey?.appliedBackendDomain === domain
    || journey?.confirmed?.configuration.backendDomain === domain));
}

// 统一校验域名地址，接口路径在外部 API 中单独维护。
export function serviceOrigin(value) {
  try {
    const url = new URL(value);
    if (!/^https?:\/\//i.test(value) || url.username || url.password || url.pathname !== '/' || url.search || url.hash) return '';
    return url.origin;
  } catch { return ''; }
}

// 切换应用直连域，保留已确认的规划与契约。下轮规划在新域重新核对外部 API 绑定。
export function changeFrontendDomain(state, domain) {
  const journey = state.dataJourney;
  if (!journey?.typeLocked || journey.config.backend || !state.domains.includes(domain)) return false;
  const origin = serviceOrigin(state.domainConfigs[domain]?.url || '');
  if (!origin) return false;
  if (domain === journey.appliedBackendDomain) return true;
  journey.appliedBackendDomain = domain;
  Object.assign(journey.config, { backendDomain:domain, backendUrl:origin });
  const paused = Object.values(journey.pausedApis || {}).flat().map(item => item.binding);
  for (const row of [...journey.bindings,...paused]) {
    if (row.sourceType === 'external-api') Object.assign(row, { resourceId:'', configured:false });
  }
  if (journey.draft && journey.draft !== journey.confirmed) {
    journey.draft = null;
    journey.stage = 'bindings';
    state.drawer = null;
  }
  return true;
}

// 地址改变后保留接口路径、参数、绑定和调试记录，重建以接口对象为键的调试工作区。
export function syncServiceDomain(state, domain, value, previousOrigin) {
  const journey = state.dataJourney;
  const origin = serviceOrigin(value);
  // 草稿依赖旧地址时回到来源核对，避免用新地址确认旧草稿。
  if (journey.draft && journey.draft !== journey.confirmed && origin !== journey.config.backendUrl) {
    journey.draft = null;
    journey.stage = 'bindings';
  }
  journey.config.backendUrl = origin;
  const operations = state.domainApis[domain] || [];
  state.domainApis[domain] = operations.map(api => {
    if (!previousOrigin || new URL(api.url).origin !== previousOrigin) return api;
    const next = {...api, url:origin + operationPath(api)};
    const oldId = externalResourceId(domain,api);
    const newId = externalResourceId(domain,next);
    if (oldId === newId) return api;
    const paused = Object.values(journey.pausedApis || {}).flat().map(item => item.binding);
    for (const row of [...journey.bindings,...paused]) if (row.resourceId === oldId) row.resourceId = newId;
    if (journey.verification[oldId]) {
      journey.verification[newId] = journey.verification[oldId];
      delete journey.verification[oldId];
    }
    return next;
  });
}
