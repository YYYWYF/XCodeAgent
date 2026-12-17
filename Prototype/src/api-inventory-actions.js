import { state } from './state.js';
import { inventoryPageFor } from './data/data-journey.js';

// 清单只有在确认前可以编辑，进入数据来源后沿用已确认的清单。
function editableInventory() {
  const journey = state.dataJourney;
  return state.phase === 1 && journey?.stage === 'inventory-review' && !journey.draft ? journey : null;
}

// 暂存的契约名称也保留，防止恢复后出现重名任务。
function hasName(journey,name,except) {
  const paused = Object.values(journey.pausedApis || {}).flat().map(row => row.api);
  return [...journey.apiInventory,...paused,...journey.pages].some(item => item !== except && item.name === name);
}

// 行内新增和对话新增都为新接口创建一条待配置的来源记录。
function addApi(journey, name, purpose, pageId) {
  const api = { id:`custom-api-${journey.nextApi++}`, name, purpose, pageId };
  journey.apiInventory.push(api);
  journey.bindings.push({ apiId:api.id, sourceType:'', resourceId:'', configured:false });
  return api;
}

// 删除待确认的接口时一并清理它的来源绑定。
function removeApi(journey, api) {
  journey.apiInventory = journey.apiInventory.filter(item => item !== api);
  journey.bindings = journey.bindings.filter(item => item.apiId !== api.id);
}

// 静态页面的契约和来源暂存在规划之外，切回动态时一起恢复。
function togglePageType(journey, page) {
  journey.pausedApis ??= {};
  if (page.dynamic) {
    const rows = journey.apiInventory.filter(api => api.pageId === page.id);
    journey.pausedApis[page.id] = rows.map(api => ({api, binding:journey.bindings.find(row => row.apiId === api.id)}));
    for (const api of rows) removeApi(journey,api);
  } else {
    for (const {api,binding} of journey.pausedApis[page.id] || []) {
      journey.apiInventory.push(api);
      journey.bindings.push(binding);
    }
    delete journey.pausedApis[page.id];
    state.treeCollapsed['inventory-page:' + page.id] = false;
  }
  page.dynamic = !page.dynamic;
  journey.inventoryEditor = null;
}

// 开始或取消原地编辑，或者删除待确认的接口。保存前只允许同时打开一行编辑。
export function handleInventoryAction(command, render, button) {
  if (!command.startsWith('inventory-')) return false;
  const journey = editableInventory();
  if (!journey) return true;
  const editor = journey.inventoryEditor;
  const api = journey.apiInventory.find(item => item.id === button?.dataset.inventoryApi);
  const pageId = inventoryPageFor(journey, api)?.id || '';
  let focus;
  const page = journey.pages.find(item => item.id === button.dataset.inventoryPage);
  if (command === 'inventory-type' && page && !editor) {
    journey.inventoryEditor = {pageId:page.id,changingType:true};
  } else if (command === 'inventory-apply-type' && page && editor?.changingType && editor.pageId === page.id) {
    togglePageType(journey,page);
  } else if (command === 'inventory-cancel' && editor) {
    focus = editor.apiId ? `inventory-edit-${editor.apiId}` : `inventory-add-${editor.pageId}`;
    journey.inventoryEditor = null;
  } else if (!editor && command === 'inventory-add') {
    const targetPageId = button.dataset.inventoryPage;
    if (journey.pages.length && !journey.pages.some(page => page.id === targetPageId && page.dynamic)) return true;
    journey.inventoryEditor = { pageId:targetPageId, apiId:'', name:'', purpose:'' };
    state.treeCollapsed[`inventory-page:${targetPageId}`] = false;
    focus = 'inventory-api-name';
  } else if (!editor && command === 'inventory-edit' && api) {
    journey.inventoryEditor = { pageId, apiId:api.id, name:api.name, purpose:api.purpose };
    focus = 'inventory-api-purpose';
  } else if (!editor && command === 'inventory-delete' && api) {
    removeApi(journey, api);
    focus = `inventory-add-${pageId}`;
  } else return true;
  render();
  document.getElementById(focus)?.focus();
  return true;
}

// 输入保留在当前编辑行，折叠别的页面或打开对话时重绘也能保留。
export function editInventoryField(input) {
  const editor = editableInventory()?.inventoryEditor;
  const field = input.dataset.inventoryField;
  if (editor && ['name','purpose'].includes(field)) {
    editor[field] = input.value;
    input.setCustomValidity('');
  }
}

// 保存前核对必填内容；名称按接口区分，避免后续开发列表把同名接口当作同一任务。
export function saveInventoryEditor(form, render) {
  const journey = editableInventory();
  const editor = journey?.inventoryEditor;
  if (!editor) return;
  const fields = new FormData(form);
  const name = (fields.get('name') ?? editor.name).trim();
  const purpose = fields.get('purpose').trim();
  const api = journey.apiInventory.find(item => item.id === editor.apiId);
  const duplicate = !api && hasName(journey,name);
  if (!name || !purpose || duplicate) {
    const field = form.elements.namedItem(!name || duplicate ? 'name' : 'purpose');
    field.setCustomValidity(duplicate ? '已存在同名接口。' : !name ? '请填写 API 名称。' : '请填写功能描述。');
    field.reportValidity();
    return;
  }
  const saved = api ?? addApi(journey, name, purpose, editor.pageId);
  saved.purpose = purpose;
  journey.inventoryEditor = null;
  render();
  document.getElementById(`inventory-edit-${saved.id}`)?.focus();
}

// 将规划 Agent 的演示意见逐条应用，每行或每个分号可提交一项修改。
export function applyApiInventoryFeedback(value) {
  const journey = editableInventory();
  if (!journey) return '';
  if (journey.inventoryEditor) return '请先保存或取消正在编辑的接口，再提交清单调整。';
  const requests = String(value || '').split(/[\r\n；;]+/).map(text => text.trim()).filter(Boolean);
  return [...new Set(requests.map(text => applyInventoryRequest(journey, text)))].join('\n');
}

// 解析一条演示指令，并复用行内操作的新增、删除逻辑。
function applyInventoryRequest(journey, feedback) {
  const clean = text => String(text || '').trim().replace(/^[\s“”"「」'：:，。]+|[\s“”"「」'：:，。]+$/g,'');
  const mentionedApi = text => journey.apiInventory.find(api => api.name && text.includes(api.name));
  const mentionedPage = journey.pages.find(page => feedback.includes(page.name));
  if (mentionedPage && /改为静态|改为动态|改成静态|改成动态/.test(feedback)) {
    return '请在该页面行点击「修改类型」，核对关联契约后确认。';
  }
  const pageRename = feedback.match(/(?:页面|分行简介|新闻资讯)(?:名称)?\s*(?:重命名为|改名为|改成|改为|更名为)\s*([^，,。]+)/);
  const rename = feedback.match(/(?:重命名为|改名为|改成|改为|更名为)\s*([^，,。]+)/);
  const purposeEdit = feedback.match(/(?:功能描述|语义说明|用途)(?:调整为|修改为|改为|改成|设为|为|是|[:：])\s*(.+)$/);

  // 去掉已有接口名后再判断操作，避免把“新增新闻”误作新增指令。
  const bare = journey.apiInventory.reduce((text, api) => api.name ? text.replaceAll(api.name, ' '.repeat(api.name.length)) : text, feedback);
  const intent = purposeEdit ? bare.slice(0, purposeEdit.index) : bare;
  const adding = /新增|添加|增加|新建/.test(intent);
  const removing = /删除|移除|去掉/.test(bare) || /^(删除|移除|去掉)/.test(feedback);

  if (pageRename && (mentionedPage || journey.pages[0])) {
    const page = mentionedPage || journey.pages[0];
    const name = clean(pageRename[1]);
    if (!name || hasName(journey,name,page)) return '请提供不与其他页面或接口重复的页面名称。';
    page.name = name;
    return '已调整页面名称，请核对清单。';
  }
  if (purposeEdit && !adding) {
    const api = mentionedApi(feedback);
    if (!api) return '请写明要调整功能描述的 API 名称。';
    api.purpose = clean(purposeEdit[1]);
    return '已更新 API 功能描述，请核对清单。';
  }
  if (rename) {
    const api = mentionedApi(feedback.slice(0, rename.index));
    const name = clean(rename[1]);
    if (api && name) {
      if (hasName(journey,name,api)) return '已有同名接口，请提供其他名称。';
      api.name = name;
      return '已调整 API 名称，请核对清单。';
    }
  }
  if (removing) {
    const api = mentionedApi(feedback);
    if (!api) return '请写明要删除的 API 名称。';
    removeApi(journey, api);
    return '已删除指定 API，请核对清单。';
  }
  if (adding && /API|接口/i.test(feedback)) {
    const request = feedback.slice(intent.search(/新增|添加|增加|新建/)).replace(/^(新增|添加|增加|新建)\s*(一个|一条)?\s*/,'');
    const afterType = request.match(/^(?:应用\s*)?(?:API|接口)\s*[:：]?\s*(.+)$/i);
    const beforeType = request.match(/^(.+?)\s*(?:应用\s*)?(?:API|接口)(?:$|[，,。\s])/i);
    const name = clean((afterType?.[1] || beforeType?.[1] || '').replace(/^(?:页面|接口名称)\s*[:：]?\s*/,'').split(/[，,。]/)[0]);
    if (!name) return '请写明要新增的 API 名称。';
    if (hasName(journey,name)) return '已有同名接口，请提供其他名称。';
    const purpose = clean(feedback.match(/(?:功能描述|语义说明|用途|用于|负责)\s*(?:为|是|[:：])?\s*(.+)$/)?.[1]);
    const pages = journey.pages.filter(page => page.dynamic);
    const target = mentionedPage || (pages.length === 1 ? pages[0] : null);
    if (!target?.dynamic) return '请指定动态页面。静态页面需先修改类型。';
    addApi(journey, name, purpose, target.id);
    return purpose ? '已新增 API，请核对清单。' : '已新增 API，请补充功能描述。';
  }
  return '请写明想调整的页面或 API。';
}
