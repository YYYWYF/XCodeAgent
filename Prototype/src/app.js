import { changeFrontendDomain, domainInUse, serviceOrigin, syncServiceDomain } from './data/frontend-domain.js';
import { blankProjectState, projectMemory, state } from './state.js';
import { completedDemo, prefillShowcaseAnswers, showcaseProjectData } from '../showcase/demo-case.js';
import { portalNewsDemoForms } from '../showcase/portal-news.js';
import { toast } from './components/feedback.js';
import { showcaseProject } from './pages/home.js';
import { renderWelcome } from './pages/welcome.js';
import { bindThemePicker } from './pages/data-journey-create.js';
import { workbench } from './pages/workbench.js';
import { currentRoute, isShowcaseCreation } from './router.js';
import { updateAnnotations } from './components/annotations.js';
import { installMappingTips } from './components/mapping-tips.js';
import { filterArtifactTree } from './components/artifact-tree.js';
import { handleRequirementClick, saveInlineRequirementEdit } from './requirement-import.js';
import { changeDesignInput } from './design-actions.js';
import { handleCreationMaterial, prepareRequirementImport } from './creation-materials.js';
import { saveClarificationDraft, submitClarification } from './components/requirement-review.js';
import { createDataJourney, renameCatalogSource } from './data/data-journey.js';
import { changePlanInput, editPlanContext, editTechConfig, submitTableDeclaration } from './data-journey-actions.js';
import { submitContractClarification } from './contract-actions.js';
import { editInventoryField, saveInventoryEditor } from './api-inventory-actions.js';
import { applyMappingDraft, deliveryServicesReady, developmentEndpoints, mappingComplete, selectMappingEndpoint } from './data/development-data.js';
import { beginAcceptancePreflight, enterPhase, goOverview, handleAction, openDrawer, selectArtifact, submitChat } from './workbench-actions.js';
import { openDebug } from './service-runtime.js';
import { editOrchestrationField, submitOrchestration } from './orchestration-actions.js';
import { bindOrchestrationMentions } from './components/orchestration-mentions.js';

import { handleDebugChange, handleDebugClick, handleDebugInput } from './api-debug-actions.js';
import { handleExternalClick, handleExternalInput, submitExternalBasic } from './external-api-actions.js';
import { handleExternalCreateKeydown, handleOpenApiChange, handleOpenApiClick, openExternalCreate, submitOpenApi } from './external-api-import-actions.js';

const app = document.querySelector('#app');

// 重绘前记录带 data-keep-scroll 的滚动容器位置。
function captureScroll() {
  return new Map([...app.querySelectorAll('[data-keep-scroll]')].map(node => [node.dataset.keepScroll, [node.scrollTop, node.scrollLeft]]));
}

// 重绘后按标识恢复滚动位置；产物或视图变化时标识不同，自然回到顶部。
function restoreScroll(saved) {
  app.querySelectorAll('[data-keep-scroll]').forEach(node => {
    const position = saved.get(node.dataset.keepScroll);
    if (position) [node.scrollTop, node.scrollLeft] = position;
  });
}

// 重绘后让刚更新的需求条目滚动到可见位置并获得焦点。
function focusRequirementItem() {
  if (!state.focusItem) return;
  const target = document.querySelector(`[data-req-item="${state.focusItem}"]`);
  state.focusItem = '';
  target?.scrollIntoView({block:'nearest',inline:'nearest'});
  target?.focus({preventScroll:true});
}

// 跳转到工作台；地址已经是工作台时直接重绘（例如无项目时停留在该地址后打开了项目）。
function enterWorkbench() {
  if (location.hash === '#workbench') render();
  else location.hash = 'workbench';
}

// 根据地址显示欢迎页、项目弹窗或工作台。
function render() {
  const saved = captureScroll();
  const route = currentRoute();
  if (route === 'workbench') {
    document.body.classList.add('workbench-page');
    document.body.classList.remove('welcome-active');
    delete app.dataset.welcomeView;
    app.innerHTML = workbench();
    const settings = app.querySelector('#settings-form');
    if (settings) bindThemePicker(settings);
  } else {
    renderWelcome(app,route);
  }
  // “诊断并修复”面向未运行的服务：运行中或启动中无需诊断；已有待确认的修复计划时先走“确认并修复”。
  const diagnoseButton=app.querySelector('[data-action="service-diagnose"]');
  if (diagnoseButton) {
    const isBackend=state.paneView==='debug';
    const running=isBackend?state.backendServiceRunning:state.frontendServiceRunning;
    const starting=Boolean(state.serviceStarting?.[isBackend?'backend':'frontend']);
    const hasRepairPlan=state.serviceFailure.startsWith(isBackend?'后端':'前端');
    diagnoseButton.disabled=running||starting||hasRepairPlan;
    diagnoseButton.title=diagnoseButton.disabled?(running?'服务运行中，无需诊断':starting?'服务启动中':'已有修复计划，请先确认并修复'):'模拟诊断启动问题并给出修复计划';
  }
  restoreScroll(saved);
  bindOrchestrationMentions();
  // 对话抽屉始终停在最新一条消息；产物树沿用搜索关键词。
  const messages = app.querySelector('.drawer-messages');
  if (messages) messages.scrollTop = messages.scrollHeight;
  if (route === 'workbench' && state.view === 'artifacts') filterArtifactTree(state.treeQuery);
  focusRequirementItem();
  updateAnnotations(route);
}

// 公共抽屉使用独立的演示状态，不参与主旅程的异步执行选择。
function handleAuxAction(action) {
  if (action==='close') { state.pane=''; state.auxDetail=''; state.auxModal=''; }
  else if (action==='detail-close') { state.auxDetail=''; state.externalCreate=null; }
  else if (action==='modal-close') {
    state.auxModal='';
  }
  else if (['database-new','database-settings','domain-new','domain-settings','tables-add'].includes(action)) state.auxModal=action;
  else if (action==='connection-test') { if (!document.querySelector('#aux-form').reportValidity()) return; toast('示例连接检查通过。'); return; }
  else if (action==='api-new') { openExternalCreate(render); return; }
  else if (action==='session-regular') state.sessionTab='常规对话';
  else if (action==='session-temporary') state.sessionTab='临时对话';
  else if (action==='queue-active') state.queueTab='进行中';
  else if (action==='queue-done') state.queueTab='已完成';
  else if (action==='skills-user') state.skillTab='用户';
  else if (action==='skills-built-in') state.skillTab='内置';
  else if (action==='save-file') { state.agentFile=document.querySelector('#agent-file').value; toast('文件已保存。'); }
  render();
}

// 处理工作台内的导航、产物选择、抽屉开关与公共操作。
document.addEventListener('click', event => {
  const target=event.target instanceof Element?event.target:null;
  const el=target?.closest('button');
  const clickedAuxiliary=Boolean(target?.closest('.aux-drawer,.aux-detail,.aux-overlay'));
  const dismissedAuxiliary=Boolean(state.pane&&!clickedAuxiliary);
  // 保留侧栏入口的互斥切换与再次点击关闭行为。
  if (el?.dataset.pane) {
    const domain = el.dataset.openDomain;
    if (domain && state.domains.includes(domain)) state.domain = domain;
    state.pane=state.pane===el.dataset.pane?'':el.dataset.pane; state.auxDetail=''; state.auxModal=''; state.versionMenu=false; render(); return;
  }
  if (dismissedAuxiliary) { state.pane=''; state.auxDetail=''; state.auxModal=''; }
  if (!el) { if (dismissedAuxiliary && !target?.closest('a[href]')) render(); return; }
  if (el.dataset.req) { if (!handleCreationMaterial(el)) handleRequirementClick(el, render); return; }
  if (el.dataset.reqSource) { selectArtifact(`material:${el.dataset.reqSource}:0`); render(); return; }
  if (el.id==='help') { toast('帮助入口'); if (dismissedAuxiliary) render(); return; }
  if (el.dataset.openDemo) {
    if (state.hasProject && !state.isDemo) projectMemory.current=structuredClone(state);
    // 最近项目仍然打开已完成的案例，欢迎页的演示入口则进入新建表单。
    Object.assign(state, blankProjectState(), completedDemo(showcaseProject));
    for (const endpoint of developmentEndpoints(state).filter(item => item.sources[0]?.kind !== 'custom')) {
      selectMappingEndpoint(state,endpoint);
      applyMappingDraft(state,portalNewsDemoForms.mappingRules[endpoint.id] || '');
      state.mappingConfirmed=mappingComplete(state);
      if (state.mappingConfirmed) state.mappingStep='confirmed';
    }
    enterWorkbench(); return;
  }
  if (el.dataset.openCurrent) {
    if (state.isDemo && projectMemory.current) Object.assign(state, structuredClone(projectMemory.current));
    enterWorkbench(); return;
  }
  if (el.dataset.go) { location.hash=el.dataset.go; return; }
  if (el.dataset.view === 'preview') { state.pane=''; openDebug('page',render); render(); return; }
  if (el.dataset.view) { state.view=el.dataset.view; state.paneView=''; state.pane=''; render(); return; }
  if (el.dataset.phase!==undefined) {
    const phase=Number(el.dataset.phase);
    // 点击当前阶段回到阶段概览。
    if (phase===state.phase) { goOverview(); render(); return; }
    if (phase>=2 && state.dataJourney && (!state.dataJourney.confirmed || state.dataJourney.draft !== state.dataJourney.confirmed)) { toast('请先确认当前技术规划。'); return; }
    if (phase===5 && state.reviewStep && (phase!==state.phase || !deliveryServicesReady(state))) {
      // 从审查之前的阶段跳转验收时，先回到审查阶段，让验收前检查在那里展示进度，就绪后再进入验收。
      if (state.phase<4) enterPhase(4);
      beginAcceptancePreflight(render);
      return;
    }
    if (state.isDemo && phase!==state.phase && phase<=state.reached) enterPhase(phase);
    else if (phase<state.phase) { state.pendingPhase=phase; state.modal='switch-phase'; }
    else if (phase<=state.reached && phase!==state.phase) enterPhase(phase);
    else { if (dismissedAuxiliary) render(); return; }
    render(); return;
  }
  if (el.dataset.database) { state.database=el.dataset.database; state.auxDetail=''; render(); return; }
  if (el.dataset.domain) { state.domain=el.dataset.domain; state.auxDetail=''; render(); return; }
  if (el.dataset.table) { state.auxDetail=`table:${el.dataset.table}`; render(); return; }
  if (el.dataset.api) { state.auxDetail=`api:${el.dataset.api}`; render(); return; }
  if (handleOpenApiClick(el, render) || handleExternalClick(el, render) || handleDebugClick(el, render)) return;
  if (el.dataset.selectDebugArtifact) {
    if (el.dataset.endpoint) selectArtifact(`api:${el.dataset.endpoint}`);
    openDebug(el.dataset.selectDebugArtifact === 'page' ? 'page' : 'api', render, el.dataset.previewPage);
    render(); return;
  }
  if (el.dataset.chat) { state.pane=''; selectArtifact(el.dataset.chat); state.drawer = { type:'chat', key:el.dataset.chat }; render(); return; }
  if (el.dataset.aux) { handleAuxAction(el.dataset.aux); return; }
  if (el.dataset.section) { state.section=el.dataset.section; render(); return; }
  if (el.dataset.file) { state.selectedFilePath=el.dataset.file; render(); return; }
  // 产物树节点与抽屉入口：选中即跳到对应产物，按需直接进入设计稿视图或打开抽屉。
  if (el.dataset.node) { selectArtifact(el.dataset.node, el.classList.contains('artifact-node')); if (el.dataset.paneView) state.paneView=el.dataset.paneView; state.pane=''; render(); return; }
  if (el.dataset.paneView) { state.paneView=el.dataset.paneView; render(); return; }
  if (el.dataset.drawer) { openDrawer(el.dataset.drawer, el.dataset.key); render(); document.querySelector('#message')?.focus(); return; }
  if (el.dataset.closeDrawer!==undefined) { state.drawer=null; render(); return; }
  if (el.dataset.treeToggle) {
    const key = el.dataset.treeToggle;
    state.treeCollapsed[key] = !state.treeCollapsed[key];
    render();
    app.querySelector(`[data-tree-toggle="${CSS.escape(key)}"]`)?.focus();
    return;
  }
  if (el.dataset.mappingPanel!==undefined) { state.mappingPanel=el.dataset.mappingPanel; render(); return; }
  if (el.dataset.action) { handleAction(el.dataset.action, render, el); if (dismissedAuxiliary && !state.pane) render(); }
});

// 表单提交只更新当前原型中的示例数据。
document.addEventListener('submit', event => {
  event.preventDefault();
  if (event.target.id === 'openapi-import-form') { submitOpenApi(event.target,render); return; }
  if (event.target.id === 'orchestration-form') {
    submitOrchestration(event.target, render);
    return;
  }
  if (event.target.id === 'api-inventory-edit') {
    saveInventoryEditor(event.target, render);
    return;
  }
  if (event.target.id === 'declare-planned-table') {
    // 声明表名后回到这一行的资源下拉，接着配置下一项。
    const apiId = submitTableDeclaration(event.target);
    if (apiId) {
      render();
      document.getElementById(`api-resource-${apiId}`)?.focus();
    }
    return;
  }
  if (event.target.id==='design-clarification-form') {
    submitClarification(event.target, render);
    return;
  }
  if (event.target.id === 'contract-clarification-form') {
    submitContractClarification(event.target,render);
    return;
  }
  if (event.target.id==='inline-requirement-edit-form') {
    saveInlineRequirementEdit(event.target, render);
    return;
  }
  if (event.target.id==='create-form') {
    const showcase = isShowcaseCreation();
    const prepared = prepareRequirementImport(event.target, showcase);
    if (!prepared) return;
    const values=new FormData(event.target);
    const dataJourney = createDataJourney(values.get('primaryColor'));
    if (showcase) {
      if (state.hasProject && !state.isDemo) projectMemory.current = structuredClone(state);
      prefillShowcaseAnswers(prepared.review);
    } else projectMemory.current = null;
    // 新应用从空白项目状态起步，直接落在需求文档；导入了材料时同时打开澄清对话。
    Object.assign(state, blankProjectState(), {
      ...(showcase ? showcaseProjectData(dataJourney) : {}),
      dataJourney, requirementImport:prepared.review,
      name:document.querySelector('#name').value.trim(), description:prepared.description,
      projectPath:document.querySelector('#project-path').value.trim(),
      repoUrl:values.get('repoUrl').trim(), appIcon:values.get('app-icon'),
      hasProject:true
    });
    state.artifact='doc:requirement';
    if (prepared.review.questions.length) state.drawer={ type:'chat', key:'doc:requirement' };
    enterWorkbench();
  } else if (event.target.id==='chat-form') {
    submitChat(render);
  } else if (event.target.id==='settings-form') {
    const values=new FormData(event.target);
    if (values.has('backendDomain') && !changeFrontendDomain(state, values.get('backendDomain'))) {
      toast('请选择已配置有效域名地址的接口域。');
      return;
    }
    state.appIcon=values.get('app-icon');
    state.dataJourney.config.primaryColor=values.get('primaryColor').toLowerCase();
    render(); toast('设置已保存。');
  } else if (event.target.id==='external-basic-form') {
    submitExternalBasic(event.target,render);
  } else if (event.target.id==='aux-form') {
    const fields=new FormData(event.target); const name=String(fields.get('name')||'').trim();
    if (state.auxModal==='database-new' && name) {
      if (Object.hasOwn(state.databaseTables,name)) { toast('数据库名称已存在。'); return; }
      state.databases.push(name);
      state.databaseTables={...state.databaseTables,[name]:[]};
      state.databaseTableFields={...state.databaseTableFields,[name]:{}};
      state.database=name;
    }
    // 连接或域改名后，同步迁移计划阶段已配置的来源绑定，避免绑定因名称变化而失配。
    if (state.auxModal==='database-settings' && name && name!==state.database) {
      if (Object.hasOwn(state.databaseTables,name)) { toast('数据库名称已存在。'); return; }
      renameCatalogSource(state,'table',state.database,name);
      state.databaseTableFields={...state.databaseTableFields,[name]:state.databaseTableFields[state.database]};
      state.databaseTables={...state.databaseTables,[name]:state.databaseTables[state.database]};
      delete state.databaseTableFields[state.database];
      delete state.databaseTables[state.database];
      delete state.databaseConfigs[state.database];
      state.databases[state.databases.indexOf(state.database)]=name; state.database=name;
    }
    if (['database-new','database-settings'].includes(state.auxModal)) state.databaseConfigs={...state.databaseConfigs,[state.database]:{mode:fields.get('mode'),dbid:fields.get('dbid'),host:fields.get('host'),port:fields.get('port'),schema:fields.get('schema'),user:fields.get('user')}};
    const editingDomain = state.auxModal === 'domain-settings';
    const domainUrl = String(fields.get('url') || '').trim();
    const previousOrigin = editingDomain ? serviceOrigin(state.domainConfigs[state.domain]?.url || '') : '';
    const nextOrigin = serviceOrigin(domainUrl);
    if (editingDomain && domainInUse(state,state.domain) && !nextOrigin) {
      toast('该接口域已被应用引用，请保留有效的 HTTP(S) 域名地址。');
      return;
    }
    if (state.auxModal==='domain-new' && name) {
      if (Object.hasOwn(state.domainApis,name)) { toast('域名称已存在。'); return; }
      state.domains.push(name);
      state.domainApis={...state.domainApis,[name]:[]};
      state.domain=name;
    }
    if (state.auxModal==='domain-settings' && name && name!==state.domain) {
      if (Object.hasOwn(state.domainApis,name)) { toast('域名称已存在。'); return; }
      renameCatalogSource(state,'api',state.domain,name);
      const journey = state.dataJourney;
      if (journey?.config.backendDomain === state.domain) journey.config.backendDomain = name;
      if (journey?.appliedBackendDomain === state.domain) journey.appliedBackendDomain = name;
      if (journey?.showcaseDomain === state.domain) journey.showcaseDomain = name;
      state.domainApis={...state.domainApis,[name]:state.domainApis[state.domain]};
      delete state.domainApis[state.domain];
      delete state.domainConfigs[state.domain];
      if (state.externalCreate?.document.domain===state.domain) state.externalCreate.document.domain=name;
      state.domains[state.domains.indexOf(state.domain)]=name; state.domain=name;
    }
    if (state.auxModal.startsWith('domain-')) {
      state.domainConfigs[state.domain] = {url:domainUrl,description:fields.get('description')};
      const journey = state.dataJourney;
      if (editingDomain && nextOrigin && previousOrigin !== nextOrigin && journey?.appliedBackendDomain === state.domain) {
        syncServiceDomain(state,state.domain,domainUrl,previousOrigin);
      }
    }
    if (state.auxModal==='tables-add') {
      const table = String(fields.get('tableName')).trim();
      const columns = [...new Set(String(fields.get('fields')).split(/[\s,，、;；]+/).filter(Boolean))];
      const identifier = /^[A-Za-z_][A-Za-z0-9_]*$/;
      if (!identifier.test(table) || !columns.length || columns.some(column => !identifier.test(column))) {
        toast('表名和字段名须以字母或下划线开头，可包含数字。');
        return;
      }
      if (!state.databaseTables[state.database].includes(table)) state.databaseTables[state.database].push(table);
      state.databaseTableFields[state.database] = {...state.databaseTableFields[state.database],[table]:columns.map(name => ({ name, type:'未指定', purpose:'' }))};
    }
    state.auxModal=''; render();
    toast('已保存。');
  }
});

document.addEventListener('keydown', handleExternalCreateKeydown);

// 联动接口域地址预览和计划阶段的数据来源关系。
document.addEventListener('change', event => {
  if (event.target.id === 'settings-backend-domain') {
    const address = document.getElementById('settings-backend-address');
    address.textContent = serviceOrigin(state.domainConfigs[event.target.value]?.url || '');
    return;
  }
  if (event.target.id === 'tech-backendDomain' && event.target.selectedOptions[0]?.hasAttribute('data-add-domain')) {
    Object.assign(state, { pane:'external', auxDetail:'', auxModal:'' });
    render();
    app.querySelector('.aux-drawer [data-aux="domain-new"]')?.focus();
    return;
  }
  if (changeDesignInput(event.target, render)) return;
  if (handleOpenApiChange(event.target)) return;
  if (changePlanInput(event.target)) {
    render();
    // 清单表重绘后焦点回到同一行的控件（展开声明时是表名输入框），键盘可以接着配置下一项。
    (document.getElementById('planned-table-name') || document.getElementById(event.target.id))?.focus();
    return;
  }
  if (event.target.closest('#design-clarification-form')) { saveClarificationDraft(event.target); return; }
  if (event.target.id==='clarify-first') { state.clarifyFirst=event.target.checked; return; }
  if (handleExternalInput(event.target,render,true) || handleDebugChange(event.target,render)) return;
  if (event.target.id==='productivity-method') { state.productivityMethod=event.target.value; return; }
  // 手动调整字段映射后需要重新确认。
  if (event.target.name==='mapping-field') { const field=event.target.dataset.field; state.fieldMappings[field]=event.target.value; state.mappingManualFields={...state.mappingManualFields,[field]:true}; state.mappingConfirmed=false; render(); return; }
  if (event.target.name!=='mode' || !event.target.closest('#aux-form')) return;
  document.querySelectorAll('[data-connection]').forEach(section=>{ const inactive=section.dataset.connection!==event.target.value; section.hidden=inactive; section.querySelectorAll('input').forEach(input=>{ input.disabled=inactive; }); });
});
// 调试地址等输入实时记录，切换标签后继续沿用；技术配置和行内资源说明同样只写入状态、不重绘。
document.addEventListener('input', event => {
  if (editOrchestrationField(event.target)) return;
  if (event.target.dataset.inventoryField) { editInventoryField(event.target); return; }
  if (editTechConfig(event.target, render)) return;
  if (editPlanContext(event.target)) return;
  if (event.target.id==='artifact-search') {
    const value = event.target.value;
    const hadQuery = Boolean(state.treeQuery.trim());
    state.treeQuery = value;
    // 搜索词在“有/无”之间切换且有折叠分组时重绘一次：搜索时展开显示命中节点，清空后恢复折叠；其余按键只做过滤。
    if (hadQuery !== Boolean(value.trim()) && Object.values(state.treeCollapsed).some(Boolean)) {
      render();
      const input = app.querySelector('#artifact-search');
      input?.focus();
      input?.setSelectionRange(value.length, value.length);
      return;
    }
    filterArtifactTree(state.treeQuery);
    return;
  }
  if (event.target.closest('#design-clarification-form')) { saveClarificationDraft(event.target); return; }
  // 环境变量行按序号回写名称或取值，不在输入过程中重绘。
  if (event.target.id==='message' && state.requirementImport?.revisionTargetQuestion) {
    state.requirementImport.revisionDraft=event.target.value;
    return;
  }
  if (event.target.id==='mapping-description') state.mappingDescription=event.target.value;
  if (event.target.id==='page-debug-url') state.pageDebugUrl=event.target.value;
  if (handleExternalInput(event.target,render) || handleDebugInput(event.target)) return;
  if (event.target.id==='release-note') {
    state.releaseNote=event.target.value;
    const counter=document.querySelector('#release-note-count');
    if (counter) counter.textContent=String([...event.target.value].length);
  }
  if (event.target.id==='previous-effort') state.previousEffort=event.target.value;
  if (event.target.id==='studio-effort') state.studioEffort=event.target.value;
});
window.addEventListener('hashchange',()=>{ const canvas=document.querySelector('.prototype-canvas'); canvas.scrollLeft=0; canvas.scrollTop=0; render(); });
window.addEventListener('resize',()=>updateAnnotations(currentRoute()));
document.addEventListener('scroll',()=>updateAnnotations(currentRoute()),true);
installMappingTips();
render();
