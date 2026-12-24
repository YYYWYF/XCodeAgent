import { branchProfile } from '../../showcase/branch-profile.js';
import { previewPage } from '../data/development-data.js';
import { portalContent } from '../../showcase/portal-preview.js';
import { state, safe } from '../state.js';
import { action } from '../components/video-common.js';
import { icon } from '../components/icons.js';
import { factList, subviewHead } from '../components/artifact-detail.js';
import { debugEndpoint, debugEndpoints, developmentEndpoints, mappingComplete, mappingEndpoint, mappingFields, mappingResourceReady, mappingValues, pageDataReady, primaryPageName } from '../data/development-data.js';
import { canConfirmDebug } from '../data/development-debug.js';
import { sourceKindLabels, sourceLabel } from '../data/data-journey.js';
import { apiExchange } from '../components/api-exchange.js';
import { mappingTableCheck } from './data-plan-document.js';


// 读取指定服务当前的状态、端口和日志行。
function serviceInfo(kind) {
  const frontend=kind==='frontend';
  const title=frontend?'前端服务':'后端服务';
  const running=frontend?state.frontendServiceRunning:state.backendServiceRunning;
  const starting=Boolean(state.serviceStarting?.[kind]);
  const failed=state.serviceRepairStep==='plan'&&state.serviceFailure.startsWith(frontend?'前端':'后端');
  const fallbackLogs=frontend
    ? ['[安装 · stdout] frontend-install.stdout.log\n依赖安装完成','[启动 · stdout] frontend.stdout.log\nVite 服务已就绪']
    : ['[构建 · stdout] backend-build.stdout.log\n后端构建完成','[启动 · stdout] backend.stdout.log\nAPI 服务已就绪'];
  const storedLogs=state.serviceLogs?.[kind]||[];
  return {frontend,title,running,starting,failed,status:failed?'启动失败':starting?'启动中':running?'运行中':'未启动',port:frontend?'5173':'8000',logs:failed?[state.serviceFailure]:(storedLogs.length?storedLogs:running?fallbackLogs:[]),following:state.serviceLogFollowing?.[kind]!==false};
}

// 在地址栏状态区显示运行状态，并从浮层管理对应服务。
function debugServiceToolbar(kind) {
  const info=serviceInfo(kind);
  return `<div class="debug-address-services"><div class="debug-service-wrap"><button class="debug-service-status-trigger" data-action="toggle-debug-service-menu" aria-label="${info.title}状态" title="${info.title}维护与日志" aria-expanded="${state.debugServiceMenuOpen}"><span class="debug-service-name">${info.title}</span><span class="tag">${info.status}</span><span class="dd-chevron" aria-hidden="true"></span></button>${state.debugServiceMenuOpen?serviceManagementPanel(kind):''}</div><button class="debug-log-toggle ${state.debugLogOpen?'selected':''}" data-action="toggle-debug-log" aria-pressed="${state.debugLogOpen}">日志</button></div>`;
}

// 在地址栏日志按钮对应的底部面板中显示当前服务的完整日志。
function serviceLogPanel(kind) {
  const info=serviceInfo(kind);
  const logRows=info.logs.map(line=>`<span data-service-log-line>${safe(line)}</span>`).join('\n');
  return `<section class="debug-log-dock"><div class="debug-log-dock-head"><strong>${info.title}日志</strong><div class="service-log-toolbar-actions"><button data-action="service-copy-all-${kind}" ${info.logs.length?'':'disabled'}>复制日志</button><button data-action="service-follow-${kind}">${info.following?'暂停跟随':'恢复跟随'}</button><button data-action="close-debug-log" aria-label="关闭日志面板">×</button></div></div><pre class="service-log-content" data-service-log-panel="${kind}" aria-label="${info.title}日志">${logRows || '本次服务暂无日志'}</pre></section>`;
}

// 地址栏列出可调试的产物，包括尚待验收的接口。
function debugArtifactPicker(kind) {
  const pageTarget=kind==='page';
  const pageName = primaryPageName(state);
  const current = debugEndpoint(state);
  const label = pageTarget ? (state.completed.includes(pageName) ? pageName : '') : current && `${current.name} · ${current.method} ${current.path}`;
  const endpoints = debugEndpoints(state);
  const items = pageTarget ? state.dataJourney.pages.filter(page => state.completed.includes(page.name)).map(page =>
    `<button class="debug-target-item ${page.name === pageName ? 'selected' : ''}" data-select-debug-artifact="page" data-preview-page="${safe(page.id)}" role="treeitem">${safe(page.name)}</button>`).join('')
    : endpoints.map(endpoint => `<button class="debug-target-item ${endpoint.id===current?.id?'selected':''}" data-select-debug-artifact="api" data-endpoint="${safe(endpoint.id)}" role="treeitem"><span>${safe(endpoint.name)}</span><code>${safe(endpoint.method)}</code><code>${safe(endpoint.path)}</code></button>`).join('');
  const empty = `暂无可调试${pageTarget?'页面':'接口'}`;
  return `<details class="debug-target-picker"><summary>${safe(label || empty)}<span class="dd-chevron" aria-hidden="true"></span></summary><div class="debug-target-tree" role="tree">${label ? items : `<button type="button" class="debug-target-item" disabled>${empty}</button>`}</div></details>`;
}

// 页面预览保留自己的地址栏与前端服务控件。
function debugShell(kind, content) {
  if (kind === 'api') {
    return `<div class="api-debugger">
      <div class="debug-address-row">${debugArtifactPicker('api')}${debugServiceToolbar('backend')}</div>
      <div class="api-debug-content" data-keep-scroll="debug:${safe(state.debugEndpointId)}">${content}</div>${state.debugLogOpen ? serviceLogPanel('backend') : ''}</div>`;
  }
  const address = state.frontendServiceRunning ? state.pageDebugUrl || 'http://localhost:5173' + (previewPage(state)?.path || '') : 'about:blank';
  return `<div class="page-debugger"><div class="debug-header-stack"><div class="api-request-row debug-address-row">
    <span class="debug-preview-nav">‹　›　↻</span><div class="debug-address-field-group">${debugArtifactPicker('page')}
    <input id="page-debug-url" aria-label="预览地址" value="${safe(address)}"></div><button data-action="preview-visit">访问</button>
    ${debugServiceToolbar('frontend')}</div></div>
    <div class="page-debug-content">${content}</div>${state.debugLogOpen ? serviceLogPanel('frontend') : ''}</div>`;
}

// 未完成的产物显示相应空态，保留服务控制入口。
function debugEmptyPanel(kind) {
  const isPage = kind === 'page';
  return debugShell(kind, `<div class="panel-empty">完成${isPage ? '「' + safe(primaryPageName(state)) + '」' : '接口'}开发后即可在此${isPage ? '选择页面并预览调试' : '选择接口并发送调试请求'}。</div>`);
}

// 开发接口复用外部接口的请求与响应区域，保留接口切换和服务日志。
function apiDebugPanel() {
  return debugEndpoint(state) && state.apiDebug ? debugShell('api',apiExchange(state.apiDebug,{ starting:state.serviceStarting.backend })) : debugEmptyPanel('api');
}

// 固定操作区独立于响应和日志的滚动，返回概览不会自动完成任务。
export function apiDebugCenter() {
  const endpoint = debugEndpoint(state);
  const pending = endpoint && state.dev[endpoint.name] === 'debugging';
  const header = subviewHead({ back:state.artifact, backLabel:'返回接口概览', title:pending ? '调试验收' : '接口调试' });
  const draft = state.apiDebug;
  const ready = canConfirmDebug(draft);
  const hint = ready ? '请核对响应内容，符合预期后确认验收。'
    : draft?.changed ? '请求已修改，请重新发送。'
    : draft?.error || draft?.result ? '请求未成功，请检查后重新发送。' : '发送请求后，核对接口响应。';
  const footer = pending ? `<footer class="debug-check-actions">
    <span role="status">${hint}</span>${action('跳过调试验收','debug-skip')}
    ${action('确认验收通过','debug-confirm',`class="primary" ${ready ? '' : 'disabled'}`)}
  </footer>` : '';
  return `${header}<div class="subview">${apiDebugPanel()}</div>${footer}`;
}

// 在地址栏服务状态下拉区展示对应服务的启停、维护和修复操作。
function serviceManagementPanel(kind) {
  const info=serviceInfo(kind);
  const mainAction=info.running?action('停止服务',`service-stop-${kind}`):info.starting?'<button type="button" disabled>启动中…</button>':action('启动服务',`service-start-${kind}`,'class="primary"');
  const restartAction=info.running?action('重启服务',`service-restart-${kind}`):'';
  return `<section class="debug-service-menu"><div class="row between"><strong>${info.title}维护</strong><span class="tag">${info.status} · 端口 ${info.port}</span></div><div class="service-actions">${mainAction}${restartAction}${action('诊断并修复','service-diagnose')}</div>${info.failed?`<div class="service-failure">${safe(state.serviceFailure)}</div><section class="simple-card service-repair-plan"><div class="row between"><strong>启动失败修复计划</strong><span class="tag">待确认</span></div><p>检查${info.title}启动配置，修复后重新启动当前服务。</p>${action('确认并修复','service-repair-confirm','class="primary"')}</section>`:''}</section>`;
}

// 字段映射抽屉：数据来源、配置方式（AI 生成 / 手动配置）与字段映射表，从接口产物详情打开。
export function mappingDrawerContent() {
  const endpoint = mappingEndpoint(state);
  if (!endpoint) return '<div class="panel-empty">请选择需要配置字段映射的接口。</div>';
  const source = endpoint.sources?.[0];
  const sourceReady = mappingResourceReady(state);
  const plannedTable = state.dataJourney.confirmed?.newTables.find(table => table.id === source?.id);
  const hints = state.mappingHints||{};
  const options = mappingValues(state);
  const fields = mappingFields(state);
  const external = source?.kind === 'feed';
  const fieldGroups = ['请求字段','返回字段'].map(side => {
    const items = fields.filter(field => field.side === side);
    if (!items.length) return '';
    const rows = items.map(({ key,name }) => {
      const selected = state.fieldMappings[key] || '';
      const hint = hints[key];
      const assistance = hint ? `<span class="mapping-assistance-marker ${hint.level==='warn'?'warn':'info'}" tabindex="0" role="img" data-mapping-tip="${safe(hint.text)}" aria-label="${safe(name)} 的 AI 辅助说明">AI</span>` : '';
      const origin = !selected ? '待配置' : selected === '业务处理' ? '业务处理' : ['current','pageSize'].includes(selected) ? '接口参数' : '来源字段';
      return `<tr><td>${safe(name)}</td><td>${origin}</td><td><div class="mapping-value-cell"><select name="mapping-field" data-field="${safe(key)}" aria-label="${side} ${safe(name)} 的映射">${options.map(value => `<option value="${safe(value)}" ${value===selected?'selected':''}>${safe(value||'请选择')}</option>`).join('')}</select>${assistance}</div></td></tr>`;
    }).join('');
    return `<div class="mapping-return-fields"><strong>${side}</strong><table class="video-table"><thead><tr><th>${side}</th><th>值来源</th><th>映射</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }).join('');
  // 未指定展开方式时，已有映射草稿直接展示字段表，便于核对后采纳。
  const panel = state.mappingPanel || (state.mappingStep ? 'manual' : '');
  const modeCard = (mode, title, text, glyph) => `<button type="button" class="mapping-mode${panel === mode ? ' is-open' : ''}" data-mapping-panel="${panel === mode ? '' : mode}" ${sourceReady ? '' : 'disabled'}>${icon(glyph)}<span><strong>${title}</strong><small>${text}</small></span></button>`;
  const evidence = factList([
    ['请求参数', safe(endpoint.id === 'news-list' ? 'dimension、current、pageSize' : endpoint.input)],
    ['返回字段', fields.filter(field => field.side === '返回字段').map(field => safe(field.name)).join('　') || '无'],
    [external ? '外部接口' : '数据表', safe(source?.label || '未确定')],
    ['来源字段', safe((source?.fields || []).join('　') || '未登记')]
  ]);
  const aiPanel = panel === 'ai' ? `<section class="mapping-ai"><div class="drawer-section-head"><strong>AI 生成映射</strong><button type="button" class="section-link" data-mapping-panel="">收起</button></div><details class="mapping-evidence" open><summary>判断依据</summary>${evidence}</details><label for="mapping-description">补充映射规则（选填）</label><textarea id="mapping-description" rows="2" placeholder="${endpoint.id === 'news-list' ? '例如：序号使用新闻记录的 id' : '输入需要调整的映射规则'}">${safe(state.mappingDescription||'')}</textarea><div class="step-actions"><button type="button" class="primary" data-action="mapping-generate" ${state.mappingGenerating?'disabled':''}>${state.mappingGenerating?'生成中…':state.mappingStep?'重新生成映射':'生成映射'}</button></div></section>` : '';
  const query = sourceReady && endpoint.id === 'news-list' && (plannedTable || source?.sample)
    ? `<div class="mapping-query-summary"><strong>${external ? '请求参数适配' : '查询条件'}</strong><span>${external ? 'category ← dimension　·　page ← current　·　size ← pageSize' : 'dimension 等于 接口参数 dimension；发布日期倒序分页'}</span></div>` : '';
  const sourceBlock = `<div class="drawer-section-head"><strong>数据来源</strong><span class="tag">${sourceKindLabels[source?.kind] || '未确定'}</span></div>
    <div class="mapping-source-summary"><div><span>${safe(sourceLabel(source) || '未确定')}</span></div><button type="button" class="section-link" data-action="mapping-source" title="数据来源由技术规划确定">更换数据源</button></div>
    <div class="data-plan">${plannedTable ? mappingTableCheck(plannedTable) : ''}</div>${query}`;
  return `<div class="drawer-context">${icon('api')}<div><small>${safe(endpoint.page || '应用 API')}</small><strong>${safe(endpoint.name)}</strong></div></div>
    <div class="drawer-title-row"><code>${safe(endpoint.method)} ${safe(endpoint.path)}</code><div class="actions">${action('暂存','mapping-draft')}${action('保存并确认','mapping-save',`class="primary" ${sourceReady && mappingComplete(state) && !state.mappingConfirmed ? '' : 'disabled'}`)}</div></div>
    <section class="drawer-section">${sourceBlock}</section>
    <section class="drawer-section"><div class="drawer-section-head"><strong>配置映射</strong><span class="tag ${state.mappingConfirmed ? 'tag-ok' : ''}">${state.mappingConfirmed ? '已确认' : state.mappingStep ? '待确认' : '待配置'}</span></div>
      ${sourceReady ? '' : '<p class="hint">数据来源就绪后可以配置字段映射。</p>'}
      <div class="mapping-modes">${modeCard('ai','AI 生成','根据接口契约和数据来源生成映射，预览后采纳。','ai')}${modeCard('manual','手动配置','自行设置字段映射和取值规则。','design')}</div>
      ${aiPanel}${panel === 'manual' || state.mappingStep ? fieldGroups : ''}
    </section>`;
}

// 展示应用文档与主要源码文件。
export function applicationFilesPanel() {
  const plan = state.dataJourney?.confirmed;
  const endpoints = developmentEndpoints(state);
  const files = [
    ['docs/requirement-spec.md','需求规格说明书',state.description],
    ['docs/ui-designs.json','UI 设计稿','记录本轮确认的页面设计。'],
    ['docs/technical-plan.json','技术规划','工程配置、页面绑定与建表规划。'],
    ...(plan?.bindings || []).map(api => [`docs/contracts/${api.id}.json`,api.name + ' · API 契约',`${api.method} ${api.path}　请求：${api.input}　响应：${api.output}`]),
    ['docs/project-plan.md','项目计划','完成本轮规划中的开发任务和构建检查。'],
    ['README.md','项目说明',`${state.name}的应用说明与本地开发入口。`]
  ];
  // 源码文件跟随产物完成情况进入文件树：对应产物未开发时不展示，避免“文件已存在”与旅程状态矛盾。
  const finished = (plan?.pages || []).filter(page => state.completed.includes(page.name));
  for (const page of finished) files.push([`frontend/pages/${page.id}.tsx`,`${page.name}源码`,page.dynamic ? '按 API 契约加载页面数据。' : '页面内容随工程发布，无需调用接口。']);
  const modules = plan?.bindings.filter(api => finished.some(page => page.id === api.pageId)) || [];
  if (modules.length) {
    files.push([state.isDemo ? 'frontend/services/newsApi.ts' : 'frontend/services/api.ts','API 请求模块',`${plan.configuration.backend ? '调用应用后端' : '直连 ' + state.dataJourney.config.backendUrl}，按契约调用 ${modules.map(api => api.method + ' ' + api.path).join('、')}。`]);
  }
  const developed = endpoints.filter(endpoint => state.completed.includes(endpoint.name));
  if (developed.length) files.push([state.isDemo ? 'backend/NewsController.java' : 'backend/ApplicationController.java','接口源码',`已实现：${developed.map(endpoint => `${endpoint.method} ${endpoint.path}`).join('、')}。`]);
  const selectedPath = state.selectedFilePath || files[0][0];
  const selected = files.find(([path])=>path===selectedPath) || files[0];
  const fileButton = ([path,label])=>`<button data-file="${path}" class="${path===selected[0]?'selected':''}">${safe(label)} <small>${path}</small></button>`;
  const docs = files.filter(([path])=>path.startsWith('docs/')||path==='README.md').map(fileButton).join('');
  const frontend = files.filter(([path])=>path.startsWith('frontend/')).map(fileButton).join('');
  const backend = files.filter(([path])=>path.startsWith('backend/')).map(fileButton).join('');
  // 分组标题仅在组内有文件时展示，避免出现空的 frontend/backend 分组。
  return `<div class="artifact-layout"><aside class="artifact-tree"><strong>项目文件</strong><p>⌄　文档</p>${docs}${frontend?`<p>⌄　frontend</p>${frontend}`:''}${backend?`<p>⌄　backend</p>${backend}`:''}</aside><div class="artifact-detail"><div class="artifact-heading"><div><strong>${safe(selected[1])}</strong><small>${safe(selected[0])}</small></div><span>只读</span></div><section class="simple-card"><strong>文件内容摘要</strong><p>${safe(selected[2])}</p></section></div></div>`;
}

// 渲染应用页面；后端联调入口只在任一接口完成后开放，服务启动中给出过渡提示。
function pagePreviewContent(showServiceLinks) {
  const frontReady = state.frontendServiceRunning;
  const frontStarting = Boolean(state.serviceStarting?.frontend);
  const page = previewPage(state);
  const backReady = !page?.dynamic || state.backendServiceRunning || state.dataJourney?.config.backend === false;
  const backStarting = Boolean(state.serviceStarting?.backend);
  const dataReady = pageDataReady(state);
  if (!frontReady) return `<div class="panel-empty">${frontStarting?'前端服务启动中，页面预览即将就绪。':'页面预览需要前端服务。'}${!frontStarting&&showServiceLinks?action('前往前端服务','service-open-frontend'):''}</div>`;
  const backendNotice = backReady ? (state.isDemo && page?.id === 'about' ? branchProfile() : state.isDemo && page?.id === 'home' ? portalContent(state.dataJourney?.hideNewsSource) : `<div class="simple-card"><strong>${safe(primaryPageName(state))}</strong><p>${safe(state.description)}</p></div>`) : `<div class="notice">${backStarting?'后端服务启动中，数据接口即将可用。':'前端页面可预览；后端服务未启动，数据接口不可用。'}${dataReady?action('前往后端服务','service-open-backend'):'<p class="hint">完成接口开发后即可联调数据。</p>'}</div>`;
  return `<div class="portal-shell"><aside><strong>${safe(state.name)}</strong>${state.dataJourney.pages.filter(item => state.completed.includes(item.name)).map(item => `<button type="button" data-select-debug-artifact="page" data-preview-page="${safe(item.id)}" aria-pressed="${item.id === page?.id}">${safe(item.name)}</button>`).join('')}</aside><div class="preview-page-content">${backendNotice}</div></div>`;
}

// 验收阶段的页面预览：与页面调试共用同一套地址栏和服务工具，验收失败时可在本视图恢复服务。
export function previewPanel() {
  return debugShell('page', pagePreviewContent(true));
}

// “页面预览”页签：地址栏、页面内容和服务日志；页面产物未完成时给出空目标下拉。
export function pageDebugPanel() {
  if (!state.completed.includes(primaryPageName(state))) return debugEmptyPanel('page');
  return debugShell('page', pagePreviewContent(false));
}
