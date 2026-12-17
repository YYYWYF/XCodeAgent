import { state } from './state.js';
import { stagePages, addChat, designState } from './data/artifacts.js';
import { chooseMaterial } from './creation-materials.js';
import { toast } from './components/feedback.js';

// 与主工程 templates/*/manifest.json 对齐，说明只描述版式及控件。
export const templates = [
  { key:'commonTable', name:'通用列表查询', hint:'顶部筛选，下方显示分页表格' },
  { key:'tabsTable', name:'多标签页表格', hint:'通过标签页切换不同的查询表格' },
  { key:'singleForm', name:'单分组表单', hint:'单栏纵向排列，标签在输入框上方' },
  { key:'multiForm', name:'多分组表单', hint:'按组分区，组内双栏排列字段' }
];

// 同名截图也能独立选择，参考材料来自当前应用。
export function referenceFiles() {
  const materials = state.requirementImport?.materials || {};
  const files = (materials.screenshot || []).map((file,index) => ({ key:'screenshot:' + index, name:file.name }));
  if (materials.html) files.unshift({ key:'html:0', name:materials.html.name });
  return files;
}

// 每页只持有一种生成方式及其对应的选择，材料推荐不覆盖用户切换后的草稿。
export function designInput(page) {
  const draft = state.designInputs[page.id];
  if (draft) return draft;
  const ref = state.requirementImport?.references[page.id];
  if (ref) return { mode:'reference', key:ref.kind + ':0' };
  return { mode:'template', key:'' };
}

// 渲染与提交都从当前方式对应的清单取值，禁止将材料编号当成模板使用。
export function selectedBasis(input) {
  const items = input.mode === 'template' ? templates : referenceFiles();
  return items.find(item => item.key === input.key);
}

// 清单操作同时切换下方页面说明，避免继续修改上一个页面的对话。
function focusDesign(id) {
  if (state.artifact !== 'page:' + id) state.drawer = null;
  if (state.phase === 0) state.paneView = '';
  state.artifact = 'page:' + id;
}

// 切换生成方式时清掉另一条路径的选择，取消上传则保持原值。
export function changeDesignInput(field, render) {
  const id = field.dataset.designPage;
  if (!id) return false;
  const page = stagePages(state).find(item => item.id === id);
  if (!page) return true;
  const value = field.value;
  if (value === 'upload') {
    const review = state.requirementImport;
    field.value = designInput(page).key;
    chooseMaterial('screenshot', files => {
      if (!files.length || !review || state.requirementImport !== review) return;
      const screenshots = review.materials.screenshot ||= [];
      state.designInputs[id] = { mode:'reference', key:'screenshot:' + screenshots.length };
      screenshots.push(...files);
      focusDesign(id);
      render();
    });
    return true;
  }
  state.designInputs[id] = field.dataset.field === 'mode'
    ? { mode:value, key:'' } : { mode:'reference', key:value };
  focusDesign(id);
  render();
  return true;
}

// 模板弹窗只提交所选版式。生成、跳过和修改限定在当前行，旧稿保留到用户明确重新生成。
export function handleDesignAction(name, button, render) {
  if (!name.startsWith('design-row-')) return false;
  const id = button.dataset.page || state.designPickerId;
  const page = stagePages(state).find(item => item.id === id);
  if (!page || (!state.designStep && name !== 'design-row-view')) return true;
  const input = designInput(page);
  const previous = state.designResults[id];
  switch (name) {
    case 'design-row-view':
      focusDesign(id);
      render();
      document.querySelector('.design-preview-section')?.scrollIntoView({block:'start'});
      return true;
    case 'design-row-pick':
      state.designPickerId = id;
      state.modal = 'ui-template';
      break;
    case 'design-row-apply': {
      const key = document.querySelector('.design-picker input:checked')?.value;
      if (!key) return true;
      state.designInputs[id] = { mode:'template', key };
      focusDesign(id);
      state.modal = '';
      state.designPickerId = '';
      break;
    }
    case 'design-row-edit':
      focusDesign(id);
      state.designInputs[id] = { mode:previous.mode, key:previous.key };
      break;
    case 'design-row-cancel':
      delete state.designInputs[id];
      break;
    case 'design-row-skip':
      if (designState(state,page) === 'none') state.designResults[id] = { skipped:true };
      break;
    case 'design-row-restore':
      delete state.designResults[id];
      break;
    case 'design-row-generate': {
      const basis = selectedBasis(input);
      if (!basis) { toast('请先选择模板或参考材料。'); return true; }
      state.designResults[id] = { ...input, name:basis.name };
      delete state.designInputs[id];
      const key = 'page:' + id;
      if (state.phase === 0) state.paneView = '';
      state.artifact = key;
      state.drawer = null;
      addChat(state,key,
        { role:'user', text:`根据「${basis.name}」${previous ? '重新生成' : '生成'}${page.name}设计稿。` },
        { role:'agent', text:`${page.name}设计稿已生成，可以查看预览或继续调整。` });
      break;
    }
    default: return false;
  }
  render();
  return true;
}
