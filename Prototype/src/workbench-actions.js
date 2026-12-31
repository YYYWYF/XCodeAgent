import { state } from './state.js';
import { handleRevisionAction, proposeRevision } from './artifact-revision.js';
import { canConfirmDebug } from './data/development-debug.js';
import { toast } from './components/feedback.js';
import { confirmDataPlan, handleDataAction } from './data-journey-actions.js';
import { applyApiInventoryFeedback, handleInventoryAction } from './api-inventory-actions.js';
import { handleContractAction, openRequirementChange, selectContract, submitContractMessage } from './contract-actions.js';
import { addChat, artifactByKey, artifactName, currentDesignPage, designReady, designState, stagePages } from './data/artifacts.js';
import { handleDesignAction } from './design-actions.js';
import { unresolvedCount } from './components/requirement-review.js';
import { reviseImportedRequirementDocument, reviseRequirementWithAgent } from './requirement-import.js';
import { applyMappingDraft, completedWorkSummary, deliveryServicesReady, developmentEndpoints, developmentTargets, mappingComplete, mappingDraftOf, mappingEndpoint, mappingResourceReady, pendingDevelopmentTargets, prepareInitialMapping, primaryPageName, selectMappingEndpoint } from './data/development-data.js';
import { autoStartService, copyServiceLog, markServiceReady, openDebug } from './service-runtime.js';
import { bindingStage } from './pages/data-journey.js';
import { handleOrchestrationAction, startOrchestration } from './orchestration-actions.js';

// 进入阶段：清理上一阶段的临时界面状态，并落到该阶段的起点视图。
export function enterPhase(phase) {
  if (state.acceptancePreflightStatus==='checking' && phase!==state.phase) {
    state.acceptancePreflightRun++;
    state.acceptancePreflightStatus='idle';
  }
  // 只在首次推进到新阶段时折叠上游产物，往返查看时保留手动展开状态。
  if (state.reached < 1 && phase >= 1) state.treeCollapsed.designs = true;
  if (state.reached < 2 && phase >= 2) {
    state.treeCollapsed.docs = true;
    state.treeCollapsed.contracts = true;
  }
  state.phase = phase;
  state.reached = Math.max(state.reached, phase);
  state.pane = ''; state.auxDetail = ''; state.modal = ''; state.drawer = null; state.paneView = ''; state.section = '';
  // 只有一份核心文档的阶段直接落在该文档上；开发阶段从概览开始，验收阶段直接进入应用预览。
  state.view = phase===5 && state.dataJourney?.config.frontend !== false ? 'preview' : 'artifacts';
  state.artifact = [state.reached >= 2 ? 'doc:requirement' : '', 'doc:technical', '', 'doc:test-report', 'doc:review-report', ''][phase];
}

// 回到当前阶段的概览。
export function goOverview() {
  if (state.reached >= 2 && state.phase < 2) return enterPhase(state.phase);
  state.view = 'artifacts'; state.artifact = ''; state.paneView = ''; state.drawer = null; state.section = '';
}

// 选中产物树节点：跳到对应产物详情，并按阶段自动打开需要处理的抽屉。
export function selectArtifact(key, resume = false) {
  const journey = state.dataJourney;
  if (key === 'doc:requirement' && (journey?.requirementChange || state.revisionReview)) return openRequirementChange();
  if (key.startsWith('contract:') && bindingStage(journey) && !journey.requirementChange) {
    if (state.phase === 0) enterPhase(1);
    return selectContract(key.slice('contract:'.length));
  }
  if (key === 'doc:technical' && state.phase === 0 && journey?.requirementChange) enterPhase(1);
  // 从目录继续当前设计步骤，显式查看原文和回退仍打开需求文档。
  const resumeDesign = state.reached < 2 && resume && key === 'doc:requirement' && state.phase === 0 && state.designStep;
  if (resumeDesign) {
    const page = currentDesignPage(state);
    if (page) key = 'page:' + page.id;
  }
  const kind = key.slice(0, key.indexOf(':'));
  const id = key.slice(kind.length + 1);
  if (state.artifact !== key || state.paneView || state.view !== 'artifacts') state.section = '';
  state.view = 'artifacts'; state.paneView = resumeDesign ? 'requirement-progress' : ''; state.drawer = null;
  if (kind === 'material' && state.requirementImport) {
    state.treeCollapsed.materials = false;
    if (!resume) state.treeQuery = '';
    state.requirementImport.sourceKind = id.slice(0, id.indexOf(':'));
    state.requirementImport.sourceScreenshotIndex = Number(id.slice(id.lastIndexOf(':') + 1)) || 0;
    state.artifact = key;
  } else {
    state.artifact = key;
    // 需求文档草稿还有待澄清的问题时，直接打开澄清对话。
    if (key === 'doc:requirement' && state.phase === 0 && state.designStep === 0 && unresolvedCount()) state.drawer = { type:'chat', key };
  }
}

// 打开右侧抽屉；字段映射先切换到对应接口的映射草稿，对话则跟随对应产物。
export function openDrawer(type, key) {
  if (type === 'chat') {
    if (key.startsWith('design:')) {
      selectArtifact(key.replace(/^design:/,'page:'));
      state.paneView = 'design';
    } else {
      if (state.reached >= 2 && state.phase < 2 && /^(page|api):/.test(key)) enterPhase(2);
      if (state.artifact !== key || state.paneView === 'design') selectArtifact(key);
    }
  }
  if (type === 'mapping') {
    const endpoint = developmentEndpoints(state).find(item => item.id === artifactByKey(state, key)?.id);
    if (!endpoint) return;
    selectMappingEndpoint(state, endpoint);
    prepareInitialMapping(state);
  }
  state.drawer = { type, key };
}

// 开发前按接口来源准备编排规则或字段映射，页面直接进入任务确认。
function startDevelopment(name, kind) {
  const target = developmentTargets(state).find(item => item.kind === kind && item.name === name);
  if (!target) return;
  selectArtifact(`${kind}:${target.id}`);
  if (state.completed.includes(name) || state.dev[name]) return;
  if (Object.values(state.dev).some(step => ['running','tested'].includes(step))) {
    toast('请等待当前执行中的任务完成，或先点击“停止执行”。');
    return;
  }
  const endpoint = kind === 'api' ? developmentEndpoints(state).find(item => item.id === target.id) : null;
  if (endpoint?.sources[0]?.kind === 'custom') {
    startOrchestration(endpoint);
    return;
  }
  if (endpoint) selectMappingEndpoint(state, endpoint);
  state.dev[name] = endpoint && !mappingDraftOf(state, endpoint).mappingConfirmed ? 'mapping' : 'task-ready';
  if (state.dev[name] === 'mapping') prepareInitialMapping(state);
}

// 只有完成或明确跳过最后一项验证，才计入已完成产物。
function finishDevelopment(name) {
  delete state.dev[name];
  if (!state.completed.includes(name)) state.completed.push(name);
}

// 单测执行和跳过走相同分支，接口多一步调试验收，页面直接结束。
function finishUnitTest(name, result) {
  state.unitTests[name] = result;
  if (developmentEndpoints(state).some(endpoint => endpoint.name === name)) state.dev[name] = 'debugging';
  else finishDevelopment(name);
}

// 异步完成只更新原项目的原任务，不受用户在等待期间切换产物的影响。
function runDevelopment(name, stage, render) {
  const tasks = state.dev;
  setTimeout(() => {
    if (state.dev !== tasks || tasks[name] !== stage) return;
    if (stage === 'running') tasks[name] = 'testing';
    else finishUnitTest(name, 'passed');
    render();
  }, stage === 'running' ? 1100 : 900);
}

// 当前详情区展示的页面或接口名称，开发步骤类操作都作用于它。
function activeName() {
  return developmentTargets(state).find(target => `${target.kind}:${target.id}` === state.artifact)?.name || '';
}

// 每次进入验收前读取当前服务状态，按后端、前端顺序补启动未运行的服务。
export function beginAcceptancePreflight(render) {
  if (state.acceptancePreflightStatus==='checking') return;
  const originPhase=state.phase;
  const layers=['backend','frontend'].filter(layer => state.dataJourney?.config[layer] !== false);
  const runId=++state.acceptancePreflightRun;
  const isCurrentRun=()=>runId===state.acceptancePreflightRun;
  state.acceptancePreflightOriginPhase=originPhase;
  state.acceptancePreflightStatus='checking';
  state.acceptancePreflightError='';
  state.acceptancePreflightServices={
    backend:state.backendServiceRunning?'ready':'checking',
    frontend:state.frontendServiceRunning?'ready':'checking'
  };
  render();

  const fail=(kind)=>{
    if (!isCurrentRun()) return;
    const label=kind==='backend'?'后端':'前端';
    state.acceptancePreflightServices[kind]='failed';
    state.acceptancePreflightStatus='failed';
    state.acceptancePreflightError=state.serviceFailure.startsWith(label)
      ? state.serviceFailure
      : `${label}服务未能启动，请查看服务日志后重试。`;
    render();
  };
  const startLayer=(kind,next)=>{
    if (!isCurrentRun()) return;
    const running=kind==='backend'?state.backendServiceRunning:state.frontendServiceRunning;
    if (running) {
      state.acceptancePreflightServices[kind]='ready';
      render();
      setTimeout(()=>{ if (isCurrentRun()) next(); },250);
      return;
    }
    state.acceptancePreflightServices[kind]='starting';
    render();
    setTimeout(()=>{
      if (!isCurrentRun()) return;
      const label=kind==='backend'?'后端':'前端';
      if (state.serviceFailure.startsWith(label)) { fail(kind); return; }
      markServiceReady(kind);
      state.acceptancePreflightServices[kind]='ready';
      render();
      setTimeout(()=>{ if (isCurrentRun()) next(); },250);
    },450);
  };
  const finish=()=>{
    if (!isCurrentRun()) return;
    state.acceptancePreflightServices={backend:'ready',frontend:'ready'};
    state.acceptancePreflightStatus='ready';
    toast('本轮服务已就绪，可以开始验收。');
    if (originPhase===4) enterPhase(5);
    render();
  };

  // 先展示状态读取，再依赖真实的当前运行布尔值决定是否补启动。
  setTimeout(()=>{
    if (!isCurrentRun()) return;
    state.acceptancePreflightServices={
      backend:state.backendServiceRunning?'ready':'checking',
      frontend:state.frontendServiceRunning?'ready':'checking'
    };
    render();
    layers.reduceRight((next, layer)=>()=>startLayer(layer,next),finish)();
  },300);
}

// 抽屉输入统一归到当前产物：需求、设计稿和规划由 Agent 更新对应产物，开发阶段给出模拟回执。
export function submitChat(render) {
  const key = state.drawer?.key;
  const value = document.querySelector('#message')?.value.trim();
  if (!key || !value) return;
  const kind = key.slice(0, key.indexOf(':'));
  const review = state.requirementImport;
  if (state.reached >= 2 && proposeRevision(key,value)) return render();
  if (kind === 'contract') return submitContractMessage(key,value,render);
  const reply = text => addChat(state, key, { role:'user', text:value }, { role:'agent', text });
  if (key === 'doc:requirement' && state.phase === 0) {
    // 已确认的文档再次修改后回到草稿，需要重新确认；步骤条随之回到“需求文档”。
    if (state.designStep) state.designStep = 0;
    if (review) {
      if (review.revisionTargetQuestion) reviseRequirementWithAgent(review, value);
      else reviseImportedRequirementDocument(review, value);
      toast('产品 Agent 已更新需求文档草稿。');
    } else {
      state.requirementFeedback = value;
      reply('已根据意见更新需求文档草稿，请在文档中核对后确认。');
    }
  } else if (key === 'doc:technical' && state.dataJourney) {
    const journey = state.dataJourney;
    let text;
    // 技术配置是表单，直接修改即可；清单确认阶段把常见意见落成清单调整；其余阶段按草稿或确认稿回复。
    if (journey.stage === 'config') text = '请直接在技术配置表单中修改，确认后生成 API 契约清单。';
    else if (journey.stage === 'inventory-review' && !journey.draft) text = applyApiInventoryFeedback(value);
    else if (journey.draft && journey.draft !== journey.confirmed) {
      journey.revisionFeedback = value;
      journey.draft = { ...journey.draft, revisionFeedback:value };
      state.planFeedback = value;
      text = '已根据修改意见更新技术规划草稿，请核对后确认。';
    } else text = '如需调整，请在计划阶段点击「回到第一步」，按顺序重新确认。';
    reply(text);
  } else if (kind === 'design' && state.designStep) {
    const page = artifactByKey(state, key);
    if (!page || !['done','adjusted'].includes(designState(state,page))) {
      toast('请先为该页面生成设计稿。');
      return;
    }
    state.designResults[page.id].feedback = value;
    reply(`产品 Agent 已根据意见更新${page.name}设计稿，预览已更新。`);
  } else if (state.phase >= 2) {
    const name = artifactName(state, key);
    reply(kind === 'page' ? `已按你的描述调整「${name}」的实现，可在「页面预览」查看效果。`
      : `已按你的描述调整「${name}」的实现，可在「调试」中验证。`);
  } else reply('已记录你的意见。');
  render();
}

// 处理工作台内的确认、切换和模拟结果；button 提供触发元素上的附加数据。
export function handleAction(name, render, button) {
  if (name.startsWith('revision-')) {
    handleRevisionAction(name,button,{enterPhase,selectArtifact,openDrawer,render});
    return;
  }
  if (handleContractAction(name,button,render)) return;
  if (state.dataJourney?.requirementChange && ['requirement-confirm','design-return-to-start','design-next','data-return-to-start'].includes(name)) {
    openRequirementChange();
    render();
    return;
  }
  if (handleDesignAction(name, button, render)) return;
  if (handleInventoryAction(name, render, button)) return;
  if (handleDataAction(name, render)) return;
  if (handleOrchestrationAction(name, render)) return;
  const target = activeName();
  const step = target ? state.dev[target] : '';
  switch (name) {
    case 'choose-folder': toast('请在项目目录中填写本地路径。'); return;
    case 'refresh-artifacts': toast('产物已刷新。'); return;
    case 'design-return-to-start':
      if (state.phase !== 0 || !state.designStep) return;
      // 只撤回需求确认，保留澄清记录、逐页设计稿和待选材料。
      state.designStep = 0;
      selectArtifact('doc:requirement');
      render();
      document.querySelector('.work-center')?.scrollTo(0,0);
      document.querySelector('[data-action="requirement-confirm"]')?.focus({preventScroll:true});
      return;
    case 'requirement-confirm':
      // 兜底提示：正常情况下按钮在待澄清时已禁用，这里防止其他入口触发静默失败。
      if (unresolvedCount()) { toast(`还有 ${unresolvedCount()} 项澄清未完成，请在右侧对话确认。`); return; }
      state.designStep = 1;
      // 澄清对话随需求确认完成使命，自动收起右侧抽屉，把空间让给后续的设计稿工作区。
      if (state.drawer?.key === 'doc:requirement') state.drawer = null;
      if (state.dataJourney?.config.frontend === false) { enterPhase(1); break; }
      // 确认需求后进入清单，优先定位仍待设计的页面，不自动生成。
      {
        const pages = stagePages(state);
        const first = pages.find(page => designState(state,page) === 'none') || pages[0];
        if (first) selectArtifact(`page:${first.id}`);
      }
      break;
    case 'ui-skip':
      for (const page of stagePages(state)) {
        if (designState(state,page) === 'none') state.designResults[page.id] = { skipped:true };
      }
      break;
    case 'design-next':
      if (!designReady(state)) { toast('请先生成 UI 设计稿，或跳过 UI 设计。'); return; }
      if (state.dataJourney && !state.dataJourney.apiInventoryGenerated) {
        // 将设计阶段已确认的页面交给技术规划，保留用户填写的名称和路由。
        const journey = state.dataJourney;
        journey.pages = stagePages(state).map(({id,name,path}) => ({
          id,name,path,dynamic:journey.apiInventory.some(api => api.pageId === id)
        }));
        // 设计阶段移除页面时，同步撤下该页的预置契约。
        journey.apiInventory = journey.apiInventory.filter(api => journey.pages.some(page => page.id === api.pageId));
        journey.bindings = journey.bindings.filter(row => journey.apiInventory.some(api => api.id === row.apiId));
      }
      enterPhase(1);
      break;
    case 'plan-confirm':
      if (state.phase !== 1 || state.dataJourney?.stage !== 'review' || !confirmDataPlan()) return;
      state.drawer = null;
      break;
    case 'plan-next':
      if (state.phase !== 1 || state.dataJourney?.stage !== 'confirmed' || !state.dataJourney.confirmed) return;
      enterPhase(2);
      break;
    case 'mapping-source': toast('数据来源由技术规划确定；如需更换，请在计划阶段调整数据来源。'); return;
    case 'mapping-generate': {
      if (!mappingResourceReady(state)) { toast('请先核对数据来源是否就绪。'); return; }
      if (state.mappingGenerating) return;
      const rules=state.mappingDescription||'';
      state.mappingGenerating=true; render();
      const journey = state.dataJourney;
      const endpoint = mappingEndpoint(state);
      const fields = state.fieldMappings;
      setTimeout(()=>{
        if (state.dataJourney !== journey || state.fieldMappings !== fields || !state.mappingGenerating) return;
        state.mappingGenerating=false;
        if (mappingEndpoint(state) === endpoint && mappingResourceReady(state)) applyMappingDraft(state,rules);
        // 生成后切到字段表，便于核对后再采纳。
        state.mappingPanel='manual';
        render();
      },600);
      return;
    }
    case 'mapping-draft': toast('映射草稿已暂存。'); return;
    case 'mapping-save':
      if (!mappingResourceReady(state) || !mappingComplete(state)) { toast('请先完成字段映射。'); return; }
      if (state.mappingConfirmed) return;
      state.mappingConfirmed=true; state.mappingStep='confirmed';
      // 保存后收起抽屉，回到接口详情确认并检测。
      state.drawer=null;
      toast('字段映射已保存，请确认并检测。');
      break;
    case 'mapping-check': {
      const endpoint = developmentEndpoints(state).find(item => `api:${item.id}` === state.artifact);
      if (!endpoint || !mappingDraftOf(state, endpoint)?.mappingConfirmed) { toast('请先保存并确认映射。'); return; }
      if (state.dev[endpoint.name] === 'mapping') state.dev[endpoint.name] = 'task-ready';
      break;
    }
    case 'task-regenerate': toast('任务计划已重新生成，请审阅。'); return;
    case 'task-discard': delete state.dev[target]; break;
    case 'task-confirm':
      if (step !== 'task-ready') return;
      state.dev[target] = 'running'; runDevelopment(target, 'running', render); break;
    case 'unit-test-run':
    case 'unit-test-skip':
      if (step !== 'testing') return;
      if (name === 'unit-test-run') {
        state.dev[target] = 'tested';
        runDevelopment(target, 'tested', render);
      } else finishUnitTest(target, 'skipped');
      break;
    case 'debug-skip':
    case 'debug-confirm': {
      if (step !== 'debugging' || !state.artifact.startsWith('api:')) return;
      const confirm = name === 'debug-confirm';
      if (confirm && (state.paneView !== 'debug' || state.artifact !== `api:${state.debugEndpointId}` || !canConfirmDebug(state.apiDebug))) return;
      state.debugChecks[target] = confirm ? 'passed' : 'skipped';
      finishDevelopment(target);
      selectArtifact(state.artifact);
      state.debugLogOpen = false;
      break;
    }
    case 'dev-stop':
      if (!['running','tested'].includes(step)) return;
      state.dev[target] = step === 'tested' ? 'testing' : 'task-ready';
      toast(step === 'tested' ? '已停止单元测试。' : '已停止执行，可重新确认任务。');
      break;
    case 'dev-start': startDevelopment(button?.dataset.name, button?.dataset.kind); break;
    case 'review-changes':
      state.view = 'code';
      state.selectedFilePath = state.artifact.startsWith('page:') ? `frontend/pages/${state.artifact.slice(5)}.tsx` : 'backend/NewsController.java';
      break;
    case 'open-preview': if (state.phase===5) { state.view = 'preview'; state.pane = ''; } else openDebug('page', render); break;
    case 'open-debug': openDebug('api', render); break;
    case 'open-mapping': openDrawer('mapping', state.artifact); break;
    case 'preview-visit':
      // 页面名称跟随清单，避免改名后入口被硬编码名称卡死。
      if (!state.completed.includes(primaryPageName(state))) { toast(`完成「${primaryPageName(state)}」开发后即可访问页面。`); return; }
      if (!state.frontendServiceRunning) { autoStartService('frontend', render); toast('前端服务正在启动，请稍候。'); }
      else if (!state.backendServiceRunning && state.dataJourney?.config.backend !== false) { toast('页面已打开，后端服务未启动，数据暂不可用。'); }
      else { toast('已访问当前应用预览。'); }
      return;
    case 'toggle-debug-service-menu': state.debugServiceMenuOpen=!state.debugServiceMenuOpen; break;
    case 'toggle-debug-log': state.debugLogOpen=!state.debugLogOpen; break;
    case 'close-debug-log': state.debugLogOpen=false; break;
    case 'service-start-frontend':
    case 'service-restart-frontend': markServiceReady('frontend','dev'); toast(name==='service-start-frontend'?'前端服务已启动。':'前端服务已重启。'); break;
    case 'service-start-backend':
    case 'service-restart-backend': markServiceReady('backend','dev'); toast(name==='service-start-backend'?'后端服务已启动。':'后端服务已重启。'); break;
    case 'service-stop-frontend': state.frontendServiceRunning=false; state.serviceLogs.frontend=[...state.serviceLogs.frontend,'[维护 · info] 前端服务已停止']; toast('前端服务已停止。'); break;
    case 'service-stop-backend': state.backendServiceRunning=false; state.serviceLogs.backend=[...state.serviceLogs.backend,'[维护 · info] 后端服务已停止']; toast('后端服务已停止。'); break;
    case 'service-diagnose': {
      const selectedService=state.view==='preview'?'service-frontend':'service-backend';
      const isFrontend=selectedService==='service-frontend';
      state.serviceRepairStep='plan';
      state.serviceFailure=isFrontend?'前端服务启动失败：开发服务未就绪。':'后端服务启动失败：检测到端口占用。';
      state.serviceLogs[isFrontend?'frontend':'backend']=[...(state.serviceLogs[isFrontend?'frontend':'backend']||[]),state.serviceFailure];
      break;
    }
    case 'service-repair-confirm': {
      const isFrontend=state.serviceFailure.startsWith('前端');
      if (isFrontend) { state.frontendServiceRunning=true; state.serviceLogs.frontend=['[修复 · stdout] 前端服务启动完成','[就绪检测 · info] http://localhost:5173 已就绪']; }
      else { state.backendServiceRunning=true; state.serviceLogs.backend=['[修复 · stdout] 后端服务启动完成','[就绪检测 · info] API 服务已就绪']; }
      state.serviceRepairStep=''; state.serviceFailure=''; toast('当前服务已修复并重新启动。'); break;
    }
    case 'service-copy-all-frontend': void copyServiceLog('frontend'); return;
    case 'service-copy-all-backend': void copyServiceLog('backend'); return;
    case 'service-follow-frontend': state.serviceLogFollowing.frontend=!state.serviceLogFollowing.frontend; break;
    case 'service-follow-backend': state.serviceLogFollowing.backend=!state.serviceLogFollowing.backend; break;
    case 'service-open-frontend': openDebug('page', render); state.debugServiceMenuOpen=true; state.debugLogOpen=true; break;
    case 'service-open-backend': openDebug('api', render); state.debugServiceMenuOpen=true; state.debugLogOpen=true; break;
    case 'go-test':
      if (pendingDevelopmentTargets(state).length) { toast('请先完成本轮开发目标。'); return; }
      state.testStep=0; enterPhase(3); break;
    case 'test-perform': state.testStep=1; state.performanceSkipped=false; break;
    case 'test-skip': state.testStep=1; state.performanceSkipped=true; break;
    case 'go-review': if (!state.testStep) { toast('请先完成测试。'); return; } enterPhase(4); break;
    case 'run-review': state.reviewStep=1; break;
    case 'go-acceptance': if (!state.reviewStep) { toast('请先完成审查。'); return; } beginAcceptancePreflight(render); return;
    case 'replay-acceptance': state.accepted=false; state.released=false; state.view='preview'; state.acceptanceReminderDismissed=false; break;
    case 'checkpoint-later': state.acceptanceReminderDismissed=true; break;
    case 'checkpoint-review': state.modal='checkpoint'; break;
    case 'checkpoint-confirm': if (!document.querySelector('#checkpoint-note')?.value.trim()) { toast('请填写变更说明。'); return; } state.acceptanceReminderDismissed=true; state.modal=''; toast('已完成版本保存演示。'); break;
    case 'accept':
      if (!deliveryServicesReady(state)) { beginAcceptancePreflight(render); return; }
      state.accepted=true;
      // 验收通过后自动弹出生成版本弹框，衔接提交并推送。
      state.releaseNote=state.isDemo ? completedWorkSummary(state) : state.releaseNote; state.modal='release'; break;
    case 'accept-reject': state.modal='accept-reject'; break;
    case 'accept-feedback': {
      const value=document.querySelector('#accept-feedback')?.value.trim();
      if (!value) { toast('请填写验收意见。'); return; }
      // 验收意见回到开发阶段，作为页面产物的修改对话继续处理。
      const page = developmentTargets(state).find(item => item.kind === 'page' && item.name === primaryPageName(state));
      state.accepted=false;
      enterPhase(2);
      if (page) {
        addChat(state, `page:${page.id}`, { role:'user', text:`验收反馈：${value}` }, { role:'agent', text:'已收到验收反馈，我会按描述调整页面实现，完成后请重新验收。' });
        selectArtifact(`page:${page.id}`);
        state.drawer = { type:'chat', key:`page:${page.id}` };
      }
      break;
    }
    case 'release':
      if (state.accepted && !state.released) {
        if (state.isDemo) state.releaseNote ||= completedWorkSummary(state);
        state.modal='release';
      }
      break;
    case 'release-confirm': {
      const value=document.querySelector('#release-note')?.value.trim();
      if (!value) { toast('请填写变更说明。'); return; }
      // 开发耗时三项在输入时已写入状态，这里只落变更说明并标记版本已提交。
      state.releaseNote=value; state.released=true; state.modal=''; toast('已提交并推送到 v1_0（演示）。'); break;
    }
    case 'version-menu': state.versionMenu=!state.versionMenu; break;
    case 'confirm-phase': enterPhase(state.pendingPhase); break;
    case 'close-modal': state.modal=''; break;
    default: return;
  }
  render();
}
