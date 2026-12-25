import { prepareShowcaseDomain, prepareShowcaseSources } from '../showcase/demo-case.js';
import { serviceOrigin } from './data/frontend-domain.js';
import { projectMemory, state } from './state.js';
import { toast } from './components/feedback.js';
import { apiBindingReady, apiInventoryReady, draftDataPlan, missingPlanContext, planningCatalog, resourceAtDetail, sourceInConfiguredDomain } from './data/data-journey.js';
import { applyTechConfig, settleTechConfig, techConfigIssue } from './data/tech-config.js';
import { prepareInitialMapping } from './data/development-data.js';
import { contractBindingInput } from './contract-actions.js';

let planGenerationId = 0;

// 演示中让“生成规划”停留 3 秒，再生成待确认草稿；切换项目时只更新发起生成的项目。
function generatePlan(render) {
  const journey = state.dataJourney;
  const runId = ++planGenerationId;
  Object.assign(journey, {stage:'generate', generationId:runId});
  Object.assign(state, {artifact:'doc:technical', section:'', drawer:null});
  render();
  setTimeout(() => {
    const project = state.dataJourney?.generationId === runId ? state : projectMemory.current;
    const current = project?.dataJourney;
    if (current?.generationId !== runId || current.stage !== 'generate') return;
    current.draft = missingPlanContext(project) ? null : draftDataPlan(project);
    current.stage = current.draft ? 'review' : 'bindings';
    if (current.draft) current.revisionFeedback = '';
    delete current.generationId;
    if (project === state) render();
  }, 3000);
}

// 审阅新草稿并正式交接配置；数据来源变化时重置受影响的开发记录。
export function confirmDataPlan() {
  const journey = state.dataJourney;
  if (!journey?.draft || missingPlanContext(state)) return false;
  const previous = journey.confirmed;
  if (previous === journey.draft) return true;
  const planChanged = !previous ||
    JSON.stringify(previous.configuration) !== JSON.stringify(journey.draft.configuration) ||
    JSON.stringify(previous.pages) !== JSON.stringify(journey.draft.pages) ||
    JSON.stringify(previous.bindings) !== JSON.stringify(journey.draft.bindings) ||
    JSON.stringify(previous.newTables) !== JSON.stringify(journey.draft.newTables) ||
    JSON.stringify(previous.integrations) !== JSON.stringify(journey.draft.integrations) ||
    JSON.stringify(previous.design) !== JSON.stringify(journey.draft.design);
  if (planChanged) {
    journey.development = { tables:{}, mappings:{}, mappingId:'', orchestrations:{} };
    Object.assign(state, { mappingConfirmed:false, mappingStep:'', mappingDescription:'', mappingGenerating:false, mappingPanel:'',
      fieldMappings:{}, mappingHints:{}, mappingManualFields:{}, dev:{}, unitTests:{}, debugChecks:{}, apiDebug:null, debugDrafts:{}, debugEndpointId:'' });
    state.completed = [];
  }
  if (previous && planChanged) {
    state.reached = Math.min(state.reached, 2);
    Object.assign(state, { testStep:0, reviewStep:0, accepted:false, released:false });
  }
  journey.confirmed = journey.draft;
  journey.config.target = journey.draft.target || 'test';
  journey.stage = 'confirmed';
  return true;
}

// 在清单表里更新应用 API 的来源类型或资源：选择即时生效，来源可用即视为已配置；
// 资源下拉里的“＋ 添加”快捷项转到对应的公共抽屉，“＋ 声明新表”在该行展开表名录入。
export function changePlanInput(input) {
  const journey = state.dataJourney;
  if (state.phase !== 1 || !journey || journey.draft) return false;
  if (input.matches('[data-api-field="sourceType"],[data-api-field="resourceId"]')) {
    if (journey.stage !== 'bindings') return false;
    const saved = journey.bindings.find(item => item.apiId === input.dataset.apiId);
    const row = contractBindingInput(journey,saved);
    if (!row) return false;
    if (journey.requirementChange) return true;
    if (input.dataset.apiField === 'sourceType') {
      row.sourceType = input.value;
      row.resourceId = '';
      // 换了来源类型后资源要重选；业务编排在开发阶段可引用多个资源。
      row.configured = apiBindingReady(state,row);
      journey.declaringTableFor = '';
    } else {
      if (input.value === '__reserve__' && row.sourceType === 'new-table') {
        journey.declaringTableFor = row.apiId;
        return true;
      }
      if (input.value === '__add__') {
        state.pane = row.sourceType === 'table' ? 'data' : 'external';
        state.auxDetail = '';
        state.auxModal = '';
        return true;
      }
      row.resourceId = input.value;
      row.configured = apiBindingReady(state,row);
    }
  } else return false;
  return true;
}

// 校验并登记表名，直接选为声明行的来源；返回这一行的应用 API 标识，供重绘后把焦点交回该行。
export function submitTableDeclaration(form) {
  const journey = state.dataJourney;
  if (state.phase !== 1 || journey?.stage !== 'bindings' || journey.draft) return false;
  // 表名录入框带着所在行的应用 API：没有已声明的表时它会自动出现，这时并没有“正在声明的行”可查。
  const saved = journey.bindings.find(item => item.apiId === (form.dataset.apiId || journey.declaringTableFor));
  const binding = contractBindingInput(journey,saved);
  if (binding?.sourceType !== 'new-table') return false;
  const input = form.elements.namedItem('tableName');
  const name = input.value.trim();
  const duplicate = journey.newTables.some(table => table.name.toLowerCase() === name.toLowerCase());
  const error = !/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(name)
    ? '表名须由字母、数字或下划线组成，并以字母或下划线开头。'
    : duplicate ? '表名已声明，可取消后选择这张表。' : '';
  if (error) {
    input.setCustomValidity(error);
    input.reportValidity();
    return false;
  }
  const table = {
    id:`planned-table-${journey.nextNewTable++}`, name,
    target:journey.config.target === 'managed' ? 'simulated' : 'self'
  };
  if (binding === journey.bindingEditor) binding.newTable = table;
  else journey.newTables.push(table);
  binding.resourceId = table.id;
  binding.configured = apiBindingReady(state,binding);
  journey.declaringTableFor = '';
  return binding.apiId;
}

// 技术配置表单输入即写入状态，不重绘以保持输入焦点；只把派生值、确认按钮和问题提示同步到页面上。
export function editTechConfig(input, render) {
  const journey = state.dataJourney;
  const field = input.dataset.configField;
  if (state.phase !== 1 || !journey || journey.typeLocked || journey.draft || journey.stage !== 'config' || !field) return false;
  if (field === 'backendDomain' && input.selectedOptions[0]?.hasAttribute('data-add-domain')) return true;
  // 单选按钮只在选中时写入，复选框保存选中状态。
  if (input.type !== 'radio' || input.checked) applyTechConfig(journey, field, input.type === 'checkbox' ? input.checked : input.value);
  const config = journey.config;
  // 工程范围决定步骤和表单分组，切换后保持键盘焦点。
  if (['frontend','backend','applicationAgent'].includes(field)) {
    if (field === 'backend') prepareShowcaseDomain(state);
    render();
    document.getElementById(input.id)?.focus({ preventScroll:true });
    return true;
  }
  // 输入框保留原文，首页路由预览随根路由即时更新。
  const home = document.querySelector('[data-config-derived="homePath"]');
  if (home) home.textContent = config.homePath;
  const auth = document.getElementById('tech-auth-details');
  if (auth && field === 'bankLogin') {
    const disabled = !config.bankLogin;
    auth.hidden = disabled;
    const permissions = document.getElementById('tech-permissions');
    permissions.checked = config.permissions;
    permissions.disabled = disabled;
    document.getElementById('tech-permissions-hint').hidden = !disabled;
  }
  const issue = techConfigIssue(state);
  const confirm = document.querySelector('[data-action="data-confirm-tech-config"]');
  if (confirm) { confirm.disabled = Boolean(issue); confirm.title = issue; }
  const status = document.querySelector('.tech-config-issue');
  if (status) {
    status.textContent = config.backend || config.backendDomain ? issue : '';
    status.hidden = !status.textContent;
  }
  return true;
}

// 清理表名校验提示或实时保存行内资源说明，不重绘输入区。
export function editPlanContext(input) {
  const journey = state.dataJourney;
  if (state.phase !== 1 || !journey || journey.draft) return false;
  if (input.id === 'planned-table-name') {
    input.setCustomValidity('');
    return true;
  }
  if (['scope','usage'].includes(input.dataset.scopeField)) {
    if (journey.stage !== 'bindings') return false;
    const row = journey.scopes.find(item => item.resourceId === input.dataset.scopeId);
    if (!row) return false;
    row[input.dataset.scopeField] = input.value;
  } else return false;
  // 行内资源的说明只写入状态、不重绘：同步标题区的生成按钮。
  const generate = document.querySelector('[data-action="data-generate"]');
  if (generate) generate.disabled = Boolean(missingPlanContext(state));
  return true;
}

// 在公共外部 API 详情中保存示例验证结果。
export function verifyPlanResource(result) {
  const journey = state.dataJourney;
  const reference = resourceAtDetail(state);
  if (!journey || journey.draft || !reference) return;
  journey.verification[reference.id] = result;
  // 调试结果决定外部 API 能否作为来源，清单表里引用它的行随之更新配置状态。
  journey.bindings.forEach(row => { if (row.resourceId === reference.id) row.configured = apiBindingReady(state,row); });
}

// 复制当前审阅稿或已确认规划中的建表语句。
async function copySql(tableId) {
  const plan = state.dataJourney?.draft || state.dataJourney?.confirmed;
  const sql = plan?.newTables?.find(item => item.id === tableId)?.sql;
  if (!sql) return;
  try {
    await navigator.clipboard.writeText(sql);
    toast('建表语句已复制。');
  } catch {
    toast('请选中建表语句手动复制。');
  }
}

// 回到技术配置，保留填写内容与正式稿，重新依次确认规划步骤。
function returnToPlanStart(render) {
  const journey = state.dataJourney;
  if (state.phase !== 1 || journey.stage === 'config') return;
  if (journey.inventoryEditor || journey.bindingEditor || document.getElementById('planned-table-name')?.value.trim()) {
    toast('请先保存或取消正在编辑的内容。');
    return;
  }
  Object.assign(journey, { stage:'config', draft:null, declaringTableFor:'', revisionFeedback:'' });
  Object.assign(state, { artifact:'doc:technical', section:'', drawer:null, planFeedback:'' });
  render();
  const confirm = document.querySelector('[data-action="data-confirm-tech-config"]');
  confirm?.closest('.work-center')?.scrollTo(0, 0);
  confirm?.focus({ preventScroll:true });
  toast('已回到技术配置，可继续核对 API 契约清单。');
}

// 维护来源绑定与技术规划状态，并响应技术规划详情里的交互。
export function handleDataAction(command, render) {
  const journey = state.dataJourney;
  if (!journey || !command.startsWith('data-')) return false;
  const plan = journey.confirmed;
  const dev = journey.development;

  if (command.startsWith('data-copy-table-')) {
    void copySql(command.slice('data-copy-table-'.length));
    return true;
  } else if (command === 'data-return-to-start') {
    returnToPlanStart(render);
    return true;
  } else if (command === 'data-confirm-tech-config' && !journey.draft && journey.stage === 'config') {
    if (techConfigIssue(state)) return true;
    if (!journey.config.backend) {
      journey.config.backendUrl = serviceOrigin(state.domainConfigs[journey.config.backendDomain].url);
      journey.appliedBackendDomain = journey.config.backendDomain;
      state.pane = state.auxDetail = state.auxModal = '';
    }
    if (!journey.typeLocked) settleTechConfig(journey);
    journey.apiInventoryGenerated = true;
    journey.stage = 'inventory-review';
    toast('请核对 API 契约清单。');
  } else if (command === 'data-confirm-api-inventory' && !journey.draft && journey.stage === 'inventory-review') {
    if (!apiInventoryReady(journey)) return true;
    prepareShowcaseSources(state);
    if (!journey.config.backend) {
      const resources = new Set(planningCatalog(state).filter(resource => sourceInConfiguredDomain(journey.config,resource)).map(resource => resource.id));
      for (const row of journey.bindings) {
        row.sourceType ||= 'external-api';
        if (!resources.has(row.resourceId)) row.resourceId = '';
        row.configured = apiBindingReady(state,row);
      }
    }
    journey.stage = 'bindings';
    toast(journey.apiInventory.length ? '清单已确认，请逐条生成契约。' : '无 API 契约，可直接生成技术规划。');
  } else if (command === 'data-cancel-table-declaration' && !journey.draft && journey.stage === 'bindings') {
    // 取消后回到这一行的资源下拉；还没有已声明的表时不提供取消。
    const apiId = journey.declaringTableFor;
    journey.declaringTableFor = '';
    render();
    document.getElementById(`api-resource-${apiId}`)?.focus();
    return true;
  } else if (command.startsWith('data-open-binding-') && journey.stage === 'bindings') {
    const apiId = command.slice('data-open-binding-'.length);
    const binding = contractBindingInput(journey,journey.bindings.find(item => item.apiId === apiId));
    const reference = planningCatalog(state).find(resource => resource.id === binding?.resourceId);
    state.pane = reference?.pane || 'external';
    state.auxDetail = reference?.detail || '';
    if (reference?.domain) state.domain = reference.domain;
    state.auxModal = '';
  } else if (command === 'data-generate') {
    if (state.phase !== 1 || journey.draft || journey.stage !== 'bindings') return true;
    if (missingPlanContext(state)) return true;
    generatePlan(render);
    return true;
  } else if (command.startsWith('data-check-table-')) {
    const tableId = command.slice('data-check-table-'.length);
    if (plan?.newTables.some(table => table.id === tableId && table.target === 'self')) {
      dev.tables[tableId] = 'ready';
      prepareInitialMapping(state);
    }
  } else return false;
  render();
  return true;
}
