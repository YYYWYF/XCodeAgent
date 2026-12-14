import { state } from './state.js';
import { toast } from './components/feedback.js';
import { externalImportForm, importAddressNote, importModel, importPreview } from './components/external-api-import.js';
import { readOpenApi } from './data/openapi-import.js';
import { portalNewsExample, portalNewsOpenApiDocument } from '../showcase/portal-news.js';

const formId = 'openapi-import-form';

// 仅在同一个新增流程仍开启时接收解析结果，切换方式时保留结果供返回查看。
function active(draft) {
  return draft && state.pane === 'external' && state.auxDetail === 'api-new' && state.externalCreate?.document === draft;
}

// 选中数量与提交状态局部更新，保持当前键盘焦点和预览滚动位置。
function updateSelection(form, {rows,eligible,selected}) {
  const count = selected.length;
  const all = form.querySelector('#openapi-select-all');
  if (all) {
    all.checked = count > 0 && count === eligible.length;
    all.indeterminate = count > 0 && count < eligible.length;
    all.disabled = !eligible.length;
  }
  const drawer = form.closest('.external-operation');
  drawer.querySelector('[data-openapi-count]').textContent = rows.length ? `已选择 ${count} 条` : '';
  const submit = drawer.querySelector('[data-openapi-submit]');
  submit.textContent = count ? `导入 ${count} 条接口` : '导入';
  submit.disabled = !count;
}

// 解析期间只更新导入表单，避免重绘用户同时打开的域设置表单。
function refreshImportForm(draft, focusTarget) {
  const form = document.getElementById(formId);
  if (!form) return;
  const restoreFocus = form.contains(document.activeElement) && !state.auxModal;
  const model = importModel(draft);
  form.outerHTML = externalImportForm(draft,model);
  const updated = document.getElementById(formId);
  updateSelection(updated,model);
  if (restoreFocus) updated.querySelector(focusTarget)?.focus();
}

// 用户选择的文件和演示文档共用解析流程，生成可核对的导入草稿。
async function loadDocument(draft, source, fileName) {
  Object.assign(draft,{fileName,loading:true,error:'',spec:null,selected:[]});
  refreshImportForm(draft,'#openapi-domain');
  try {
    const file = await source;
    const spec = await readOpenApi(file);
    if (!active(draft)) return;
    draft.spec = spec;
    draft.selected = spec.rows.flatMap((row,index) => row.error ? [] : [index]);
  } catch (error) {
    if (active(draft)) draft.error = error.message || '读取文件失败，请重试。';
  } finally {
    if (active(draft)) {
      draft.loading = false;
      refreshImportForm(draft,'[data-openapi-action="choose"]');
    }
  }
}

// 新增抽屉默认显示手动表单，两个方式维护各自的草稿。
export function openExternalCreate(render) {
  if (!state.domains.includes(state.domain)) return;
  state.auxDetail = 'api-new';
  state.externalCreate = {
    method:'manual',manual:state.isDemo ? {...portalNewsExample,address:portalNewsExample.url} : {},
    document:{domain:state.domain,fileName:'',loading:false,error:'',spec:null,selected:[]}
  };
  render();
  document.getElementById('external-name')?.focus();
}

// 在同一抽屉切换新建方式，选择文件时保留正常与演示各自的来源。
export function handleOpenApiClick(button, render) {
  const {externalCreate:method,openapiAction} = button.dataset;
  if (!method && !openapiAction) return false;
  const creation = state.externalCreate;
  if (!creation || !active(creation.document)) return true;
  if (method) {
    if (method === creation.method) return true;
    creation.method = method;
    render();
    document.querySelector(`[data-external-create="${method}"]`)?.focus();
    if (method === 'import') updateSelection(document.getElementById(formId),importModel(creation.document));
  } else if (!creation.document.loading && openapiAction === 'choose') {
    // 演示保留文件选择这一步，点击后直接使用案例文件。
    if (state.isDemo) void loadDocument(creation.document,portalNewsOpenApiDocument.read(),portalNewsOpenApiDocument.name);
    else document.getElementById('openapi-file').click();
  }
  return true;
}

// Esc 关闭当前新增抽屉，焦点回到入口，非模态抽屉保留工作台的 Tab 导航。
export function handleExternalCreateKeydown(event) {
  if (event.key !== 'Escape' || state.auxModal || !active(state.externalCreate?.document)) return;
  const close = event.target.closest('.external-operation')?.querySelector('header [data-aux="detail-close"]');
  if (!close) return;
  event.preventDefault();
  close.click();
  document.querySelector('[data-aux="api-new"]')?.focus();
}

// 响应文件选择和预览勾选，单行选择不重绘表格。
export function handleOpenApiChange(input) {
  const form = input.closest(`#${formId}`);
  if (!form) return false;
  const draft = state.externalCreate.document;
  if (input.id === 'openapi-file') {
    const file = input.files[0];
    if (file && !draft.loading) void loadDocument(draft,Promise.resolve(file),file.name);
    return true;
  }
  if (input.id === 'openapi-domain') {
    draft.domain = input.value;
    const model = importModel(draft);
    form.querySelector('#openapi-address-note').innerHTML = importAddressNote(draft,model);
    form.querySelector('[data-openapi-preview]').innerHTML = importPreview(draft,model);
    form.querySelector('[data-openapi-error]').hidden = true;
    updateSelection(form,model);
    return true;
  }
  if (input.id === 'openapi-select-all') {
    const selected = new Set(draft.selected);
    for (const index of importModel(draft).eligible) {
      if (input.checked) selected.add(index);
      else selected.delete(index);
    }
    draft.selected = [...selected];
    form.querySelectorAll('[data-openapi-row]:enabled').forEach(row => { row.checked = input.checked; });
  } else if (input.dataset.openapiRow !== undefined) {
    const index = Number(input.dataset.openapiRow);
    draft.selected = input.checked ? [...new Set([...draft.selected,index])] : draft.selected.filter(item => item !== index);
  } else return true;
  updateSelection(form,importModel(draft));
  return true;
}

// 只向选定的已有接口域登记用户确认的接口，并打开首条新接口。
export function submitOpenApi(form, render) {
  const draft = state.externalCreate?.document;
  if (!draft?.spec || draft.loading || !active(draft)) return;
  const {domain,rows,selected} = importModel(draft);
  const message = !domain ? '请选择现有接口域。' : !selected.length ? '请选择至少一个可导入接口。' : '';
  if (message) {
    const error = form.querySelector('[data-openapi-error]');
    error.textContent = message;
    error.hidden = false;
    return;
  }
  const operations = selected.map(index => {
    const {name,description,method,url,config} = rows[index];
    return {name,description,method,url,config};
  });
  const previous = state.domainApis[domain];
  state.domainApis = {...state.domainApis,[domain]:[...previous,...operations]};
  state.domain = domain;
  state.auxDetail = `api:${previous.length}`;
  state.externalCreate = null;
  render();
  toast(`已导入 ${operations.length} 条外部 API。`);
}
