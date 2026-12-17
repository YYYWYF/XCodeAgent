import { state } from './state.js';
import { endpointDebugDraft } from './data/development-debug.js';
import { toast } from './components/feedback.js';
import { debugEndpoint, debugEndpoints, pageDataReady, primaryPageName } from './data/development-data.js';

// 把某一层服务更新为就绪；source 区分日志语境：dev 为调试/手动启动，preflight 为验收前检查。
export function markServiceReady(kind, source='preflight') {
  const layerName=kind==='backend'?'后端':'前端';
  if (kind==='backend') state.backendServiceRunning=true;
  else state.frontendServiceRunning=true;
  if (state.serviceStarting) state.serviceStarting[kind]=false;
  state.serviceLogs[kind]=source==='dev'
    ? (kind==='backend'
      ? ['[依赖检查 · stdout] 后端依赖检查完成','[维护 · stdout] 应用服务启动完成','[就绪检测 · info] API 服务已就绪']
      : ['[依赖检查 · stdout] 前端依赖检查完成','[维护 · stdout] Vite 服务启动完成','[就绪检测 · info] http://localhost:5173 已就绪'])
    : (kind==='backend'
      ? ['[验收前检查 · stdout] 后端构建完成','[启动 · stdout] API 服务已就绪','[就绪检测 · info] 后端服务健康检查通过']
      : ['[验收前检查 · stdout] 前端依赖检查完成','[启动 · stdout] Vite 服务已就绪','[就绪检测 · info] 前端预览地址可访问']);
  state.serviceRepairStep='';
  if (state.serviceFailure.startsWith(layerName)) state.serviceFailure='';
}

// 调试或预览首次进入时自动拉起对应服务；存在待修复故障时交给用户手动处理。
export function autoStartService(kind, render) {
  const running=kind==='frontend'?state.frontendServiceRunning:state.backendServiceRunning;
  const label=kind==='frontend'?'前端':'后端';
  if (running || state.serviceStarting[kind]) return;
  if (state.serviceRepairStep==='plan' && state.serviceFailure.startsWith(label)) return;
  state.serviceStarting[kind]=true;
  render();
  setTimeout(()=>{ state.serviceStarting[kind]=false; markServiceReady(kind,'dev'); render(); },700);
}

// 接口验收与完成后的调试共用同一视图，优先打开当前产物。
export function openDebug(kind, render, pageId) {
  const isPage = kind === 'page';
  const endpoint = !isPage && (debugEndpoints(state).find(item => `api:${item.id}` === state.artifact) || debugEndpoint(state));
  if (endpoint) {
    state.debugEndpointId = endpoint.id;
    state.debugDrafts[endpoint.id] ??= endpointDebugDraft(state, endpoint);
    state.apiDebug = state.debugDrafts[endpoint.id];
  }
  if (isPage) {
    state.previewPageId = pageId || (state.artifact.startsWith('page:') ? state.artifact.slice(5) : state.previewPageId);
    state.pageDebugUrl = '';
    state.view = 'preview';
  } else {
    state.view = 'artifacts';
    state.paneView = 'debug';
    if (endpoint) state.artifact = `api:${endpoint.id}`;
  }
  state.drawer = null;
  state.debugServiceMenuOpen = false;
  if (isPage) {
    if (state.completed.includes(primaryPageName(state))) autoStartService('frontend', render);
    // 页面预览需要接口数据，任一接口已完成时顺带拉起后端服务。
    if (pageDataReady(state)) autoStartService('backend', render);
  } else if (endpoint) autoStartService('backend', render);
}

// 复制当前服务的全部启动日志。
export async function copyServiceLog(kind) {
  const panel=document.querySelector(`[data-service-log-panel="${kind}"]`);
  const failureText=state.serviceRepairStep==='plan'&&state.serviceFailure.startsWith(kind==='frontend'?'前端':'后端')?state.serviceFailure:'';
  const content=[...(state.serviceLogs[kind]||[]),failureText].filter(Boolean).join('\n')||panel?.innerText||'';
  if (!content.trim()) { toast('当前没有可复制的日志。'); return; }
  try { await navigator.clipboard.writeText(content); toast('日志已复制。'); }
  catch { toast('复制失败，请重试。'); }
}
