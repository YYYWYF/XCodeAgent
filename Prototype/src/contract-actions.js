import { state } from './state.js';
import { addChat } from './data/artifacts.js';
import { apiBindingReady, buildContract, contractContext, contractProgress } from './data/data-journey.js';
import { newsRequirementConflict } from '../showcase/portal-news.js';
import { toast } from './components/feedback.js';

// 已生成契约的配置先保存在草稿中，原契约在取消或切换查看时仍可用。
export function contractBindingInput(journey, row) {
  const editor = journey.bindingEditor;
  return editor && editor.apiId === row?.apiId ? editor : row;
}

// 从清单和目录进入同一条契约，定位到对应页面下的行。
export function selectContract(id, chat = false) {
  const journey = state.dataJourney;
  const api = journey.apiInventory.find(item => item.id === id);
  if (!api) return;
  const key = 'contract:' + id;
  state.artifact = key;
  state.view = 'artifacts';
  state.paneView = '';
  state.section = '';
  const pending = state.phase === 1 && journey.stage === 'bindings' && !journey.requirementChange
    && pendingContractQuestion(contractContext(state,api));
  state.drawer = chat || pending ? {type:'chat', key} : null;
  state.treeCollapsed['inventory-page:' + api.pageId] = false;
  state.treeCollapsed.contracts = state.treeCollapsed['contracts-' + api.pageId] = false;
  requestAnimationFrame(() => {
    document.querySelector('.artifact-node.is-selected')?.scrollIntoView({block:'nearest'});
  });
}

// 只延续当前需求和来源对应的澄清。
export function pendingContractQuestion({row,signature}) {
  if (row?.design?.signature !== signature) return '';
  return row.design.conflict ? 'conflict' : row.design.needsContext ? 'context' : '';
}

// 从当前契约之后继续，回到清单前仍可补做前面遗漏的条目。
export function nextContract(api) {
  const {apiInventory} = state.dataJourney;
  const index = apiInventory.findIndex(item => item.id === api.id);
  return [...apiInventory.slice(index + 1), ...apiInventory.slice(0,index)].find(item =>
    contractProgress(state,item) !== 'done' && apiBindingReady(state,contractContext(state,item).row));
}

// 打开完整需求文档，并把审阅焦点定位到受影响的页面条目。
export function openRequirementChange() {
  Object.assign(state, {phase:0, artifact:'doc:requirement', section:'页面', view:'artifacts', paneView:'', drawer:null, pane:''});
  state.treeCollapsed.docs = false;
  requestAnimationFrame(() => {
    const item = document.querySelector('.req-item.is-revision');
    item?.scrollIntoView({block:'nearest'});
    item?.focus({preventScroll:true});
  });
}

// 原型同步生成当前契约，核对完成后一次性更新界面。
function generateContract(context, instruction, render, initial = false) {
  const journey = state.dataJourney;
  const {row, api, signature} = context;
  if (journey.requirementChange || !apiBindingReady(state,row)) return;
  const key = 'contract:' + api.id;
  const completingContext = pendingContractQuestion(context) === 'context' && state.drawer?.key === key;
  const previous = row.design?.result;
  // “无需补充”保留在对话里，契约沿用现有信息。
  const noSupplement = /^无需补充[。！.!]?$/.test(instruction);
  const design = {signature, instruction: noSupplement ? previous?.instruction || '' : instruction};
  row.design = design;
  row.prompt = '';
  design.conflict = state.isDemo && newsRequirementConflict(context);
  design.needsContext = state.isDemo && api.id === 'news-delete' && !design.instruction;
  if (!initial) addChat(state,key,{role:'user',text:instruction});
  if (design.conflict || design.needsContext) {
    selectContract(api.id,true);
  } else {
    design.result = buildContract(state,context,design.instruction);
    delete row.awaitingReplacement;
    if (previous?.contract.pageSize && !design.result.contract.pageSize) {
      design.result.contract.pageSize = previous.contract.pageSize;
    }
    const size = design.result.contract.pageSize;
    const text = noSupplement ? '已根据现有信息生成契约。'
      : size ? `契约已更新，每页默认返回 ${size} 条。`
      : instruction ? '已将补充说明写入契约。' : '契约已生成。';
    if (!initial) addChat(state,key,{role:'agent',text});
    if (completingContext) {
      const allDone = journey.apiInventory.every(item => contractProgress(state,item) === 'done');
      if (!allDone) state.drawer = null;
    }
  }
  render();
  if (completingContext) {
    const continuation = document.querySelector('.artifact-drawer [data-action="data-generate"]')
      || document.querySelector('.artifact-drawer #message');
    (continuation || document.querySelector('.artifact-header [data-action="contract-open"]'))?.focus();
  }
}

// 发送消息后立即用它生成契约或修改已有契约。
export function submitContractMessage(key,value,render) {
  const journey = state.dataJourney;
  const api = journey.apiInventory.find(item => 'contract:' + item.id === key);
  if (!api || state.phase !== 1 || journey.stage !== 'bindings' || journey.requirementChange) return;
  const context = contractContext(state,api);
  const pending = pendingContractQuestion(context);
  if (!apiBindingReady(state,context.row) || pending === 'conflict' ||
    (pending !== 'context' && contractProgress(state,api) !== 'done')) return;
  if (pending === 'context' && /^无需补充[。！.!]?$/.test(value)) {
    addChat(state,key,{role:'user',text:value},{role:'agent',text:'请确认新闻已不存在时应返回什么结果。'});
    render();
    return;
  }
  generateContract(context,value,render);
}

// 用户确认后回到清单继续生成，取消时恢复原澄清卡。
function resolveChange(context, accept, render) {
  const journey = state.dataJourney;
  const {row,api,requirement,signature} = context;
  const change = journey.requirementChange;
  if (change?.id !== api.id) return;
  journey.requirementChange = null;
  state.phase = 1;
  if (!accept || signature !== change.signature || !apiBindingReady(state,row)) {
    selectContract(api.id,true);
    if (!accept) addChat(state,state.artifact,{role:'agent',text:'已取消变更，需求文档保留原文。'});
    if (accept) toast('需求或资源已变化，请重新核对。');
    render();
    return;
  }
  requirement.body = requirement.body.replace(change.before,change.after);
  requirement.aiRevised = true;
  journey.hideNewsSource = true;
  addChat(state,'doc:requirement',{role:'agent',text:`已确认「${requirement.title}」变更：${change.after}。`});
  addChat(state,'contract:' + api.id,{role:'agent',text:'需求变更已确认，继续生成契约。'});
  state.artifact = 'doc:technical';
  state.drawer = null;
  generateContract(contractContext(state,api),row.design.instruction,render,true);
}

// 两种处理路径分别回到资源选择和设计阶段，保留其余契约的结果与对话。
export function handleContractAction(name,button,render) {
  if (!name.startsWith('contract-')) return false;
  const journey = state.dataJourney;
  const api = journey.apiInventory.find(item => item.id === button.dataset.id);
  if (!api || journey.stage !== 'bindings') return true;
  const context = contractContext(state,api);
  const {row} = context;
  if (name === 'contract-accept' || name === 'contract-cancel') {
    resolveChange(context,name === 'contract-accept',render);
    return true;
  }
  if (state.phase !== 1 || journey.requirementChange) return true;
  if (name === 'contract-list') {
    returnToContractList(api.id,render);
    return true;
  }
  if (name === 'contract-reconfigure' || name === 'contract-cancel-config' || name === 'contract-regenerate') {
    configureContract(name,context,render);
    return true;
  }
  if (name === 'contract-generate') {
    if (!apiBindingReady(state,row) || contractProgress(state,api) === 'done') return true;
    if (pendingContractQuestion(context)) {
      selectContract(api.id,true);
      render();
      return true;
    }
    if (state.artifact.startsWith('contract:')) selectContract(api.id);
    generateContract(context,row.prompt || row.design?.instruction || '',render,true);
    return true;
  }
  if (name === 'contract-open') {
    const progress = contractProgress(state,api);
    if (progress !== 'done' && !pendingContractQuestion(context)) return true;
    selectContract(api.id,true);
    render();
    const input = document.querySelector('#contract-clarification-form input[type="radio"]') || document.getElementById('message');
    input?.focus();
    return true;
  }
  return true;
}

// 重新生成时才提交来源并重跑澄清，保留契约先前补充的业务规则。
function configureContract(name, context, render) {
  const {row, api} = context;
  const journey = state.dataJourney;
  const editor = journey.bindingEditor;
  if (name === 'contract-reconfigure') {
    if (editor || contractProgress(state,api) !== 'done') return;
    journey.bindingEditor = {apiId:api.id, sourceType:row.sourceType, resourceId:row.resourceId};
    render();
    document.getElementById('api-source-type-' + api.id)?.focus();
    return;
  }
  if (editor?.apiId !== api.id) return;
  if (name === 'contract-regenerate') {
    const table = editor.newTable;
    if (table && editor.sourceType === 'new-table' && editor.resourceId === table.id) {
      if (journey.newTables.some(item => item.name.toLowerCase() === table.name.toLowerCase())) {
        toast('表名已声明，请选择已有数据表。');
        return;
      }
      journey.newTables.push(table);
    } else if (!apiBindingReady(state,editor)) return;
    Object.assign(row, {sourceType:editor.sourceType, resourceId:editor.resourceId, configured:true});
  }
  journey.bindingEditor = null;
  journey.declaringTableFor = '';
  if (name === 'contract-regenerate') {
    generateContract(contractContext(state,api),row.design?.instruction || '',render,true);
  } else {
    render();
  }
  document.getElementById('contract-config-' + api.id)?.focus();
}

// 提交澄清选项。以需求为准时回到原行换资源，以资源为准时先登记待确认变更。
export function submitContractClarification(form, render) {
  const journey = state.dataJourney;
  if (state.phase !== 1 || journey.stage !== 'bindings' || journey.requirementChange) return;
  const api = journey.apiInventory.find(item => item.id === form.dataset.id);
  const decision = new FormData(form).get('decision');
  if (!api || !['replace','change'].includes(decision)) return;
  const context = contractContext(state,api);
  if (pendingContractQuestion(context) !== 'conflict') return;
  const {row,signature} = context;
  const {conflict} = row.design;
  const key = 'contract:' + api.id;
  addChat(state,key,
    {role:'agent',text:`需求与数据来源冲突。${conflict.resource}：${conflict.evidence}`},
    {role:'user',text:decision === 'replace' ? '以需求文档为准，更换数据来源。' : '以数据来源为准，修改需求文档。'});
  if (decision === 'replace') {
    row.prompt = row.design.instruction;
    row.awaitingReplacement = true;
    row.resourceId = '';
    row.configured = false;
    row.design = {};
    returnToContractList(api.id,render);
  } else {
    journey.requirementChange = {...conflict,id:api.id,itemId:context.requirement.id,signature};
    state.drawer = null;
    state.treeCollapsed.docs = false;
    render();
    document.querySelector('.work-center [data-node="doc:requirement"]')?.focus();
  }
}

// 返回契约设计时，恢复到刚查看的契约所在行。
function returnToContractList(id,render) {
  const api = state.dataJourney.apiInventory.find(item => item.id === id);
  if (api) state.treeCollapsed['inventory-page:' + api.pageId] = false;
  state.artifact = 'doc:technical';
  state.drawer = null;
  render();
  const source = document.getElementById('api-resource-' + id);
  const rowLink = [...document.querySelectorAll('.api-inventory [data-node]')]
    .find(link => link.dataset.node === 'contract:' + id);
  (source && !source.disabled ? source : rowLink)?.focus();
}
