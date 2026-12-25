import { state, safe } from '../state.js';
import { action, aiEditButton } from '../components/video-common.js';
import { artifactHeader, emptyState, sectionHeading } from '../components/artifact-detail.js';
import { designProgressStrip, designStepActions } from '../components/design-guide.js';
import { artifactPath, designProgress, progressLabels, designState, stagePages, pageDescription } from '../data/artifacts.js';
import { designInput, referenceFiles, selectedBasis, templates } from '../design-actions.js';
import { pageSpecTable } from './video-design.js';
import { branchProfile } from '../../showcase/branch-profile.js';
import { portalContent, portalDesignData } from '../../showcase/portal-preview.js';

// 版式缩略图只表达布局，不加载外部资源。
function thumbnail(key) {
  const tabs = '<span class="sketch-tabs"><i></i><i></i><i></i></span>';
  const table = '<span class="sketch-filter"><i></i><i></i><b></b></span><span class="sketch-table"></span>';
  const group = '<span class="sketch-group"><b></b><i></i><i></i><i></i><i></i></span>';
  const layouts = { commonTable:table, tabsTable:tabs + table, singleForm:group, multiForm:group + group };
  return `<span class="layout-sketch layout-${key}" aria-hidden="true">${layouts[key]}</span>`;
}

// 弹窗选项只在点击确定时回填到发起操作的页面。
export function templatePicker() {
  const page = stagePages(state).find(item => item.id === state.designPickerId);
  if (!page) return '';
  const selected = selectedBasis(designInput(page))?.key || templates[0].key;
  const options = templates.map(item => `<label class="layout-choice">
    ${thumbnail(item.key)}
    <span><input type="radio" name="template" value="${item.key}" ${selected === item.key ? 'checked' : ''}>${item.name}</span>
    <small>${item.hint}</small></label>`).join('');
  return `<div class="overlay"><section class="dialog design-picker" role="dialog" aria-modal="true" aria-labelledby="template-title">
    <div class="dialog-head"><h2 id="template-title">选择页面模板 · ${safe(page.name)}</h2>${action('×','close-modal','aria-label="关闭"')}</div>
    <div class="dialog-body">${options}</div>
    <div class="dialog-foot">${action('取消','close-modal')}${action('确定','design-row-apply','class="primary"')}</div>
  </section></div>`;
}

// 每个动作显式绑定页面，切换左侧选中项不改变操作对象。
function rowAction(page, label, verb, style = 'req-link', disabled = false) {
  return action(label, 'design-row-' + verb, `data-page="${safe(page.id)}" class="${style}" ${disabled ? 'disabled' : ''}`);
}

// 每行只显示所选路径对应的控件，文件名过长时保留完整悬浮提示。
function basisControl(page, input, basis) {
  if (input.mode === 'template') {
    return rowAction(page, basis ? basis.name : '选择模板', 'pick', 'design-pick');
  }
  const options = referenceFiles().map(file =>
    `<option value="${file.key}" ${file.key === input.key ? 'selected' : ''}>${safe(file.name)}</option>`).join('');
  return `<select data-design-page="${safe(page.id)}" data-field="file" aria-label="${safe(page.name)}的参考材料" title="${safe(basis?.name || '')}">
    <option value="" disabled ${basis ? '' : 'selected'}>选择参考材料</option>${options}
    <option value="upload">＋ 添加 UI 截图</option></select>`;
}

// 生成方式切换时，清单只展示当前路径可选的参考依据。
function modeControl(page,input) {
  const reference = input.mode === 'reference';
  return `<select data-design-page="${safe(page.id)}" data-field="mode" aria-label="${safe(page.name)}的生成方式">
    <option value="template" ${reference ? '' : 'selected'}>页面模板</option>
    ${state.requirementImport ? `<option value="reference" ${reference ? 'selected' : ''}>原型或 UI 截图</option>` : ''}</select>`;
}

// 生成前逐行选来源，生成后展示实际使用的依据。重新配置时可以取消，原稿仍可预览。
function designRow(page, current) {
  const status = designState(state,page);
  const result = state.designResults[page.id];
  const editing = state.designStep && (!result || (!result.skipped && state.designInputs[page.id]));
  const input = editing ? designInput(page) : result;
  const basis = editing ? selectedBasis(input) : result;
  const material = input?.mode === 'reference';
  const name = safe(page.name);
  const mode = editing ? modeControl(page,input)
    : !result || result.skipped ? '—' : material ? '原型或 UI 截图' : '页面模板';
  const resource = editing ? basisControl(page,input,basis) : safe(result?.name || '—');
  let actions = '';
  if (editing) {
    actions = rowAction(page,result ? '重新生成' : '生成设计稿','generate','primary',!basis)
      + (result ? rowAction(page,'取消','cancel') : rowAction(page,'跳过','skip'));
  } else if (result?.skipped) {
    if (state.designStep) actions = rowAction(page,'恢复','restore');
  } else if (result) {
    actions = rowAction(page,'查看设计稿','view') + (state.designStep ? rowAction(page,'重新配置','edit') : '');
  }
  return `<tr class="${current ? 'is-current' : ''}">
    <td>${state.phase === 0 ? `<button type="button" class="req-link" data-node="page:${safe(page.id)}">${name}</button>` : name}</td>
    <td>${mode}</td><td>${resource}</td><td>${status === 'skipped' ? '已跳过' : progressLabels[designProgress(state,page)]}</td><td><div class="artifact-table-ops">${actions}</div></td></tr>`;
}

// 与技术规划的接口清单共用表格和列布局，行内生成不影响其他页面。
function designTable(pages, current) {
  return `<table class="video-table artifact-table design-table" aria-label="设计稿清单">
    <thead><tr>${['页面','生成方式','模板 / 参考材料','状态','操作'].map(text => `<th scope="col">${text}</th>`).join('')}</tr></thead>
    <tbody>${pages.map(page => designRow(page,page.id === current.id)).join('')}</tbody></table>`;
}

// 从当前页面取预览内容，普通项目只使用自己的需求，示例值留在 showcase。
function layoutPreview(page, layout, info) {
  const { columns, rows } = state.isDemo && page.id === 'home' ? portalDesignData(state.dataJourney?.hideNewsSource) : {
    columns:['分组','名称','说明'],
    rows:[[page.name,'页面用途',info.purpose], ...info.functions.map(item => [page.name,item.label || '主要功能',item.text])]
  };
  const groups = [...new Set(rows.map(row => row[0]))];
  const first = rows[0];
  if (layout === 'singleForm' || layout === 'multiForm') {
    const fields = columns.map((label,i) => `<div><span>${safe(label)}</span><div>${safe(first[i])}</div></div>`);
    const blocks = layout === 'singleForm' ? [[page.name,fields]] : [['基本信息',fields.slice(0,2)],['补充信息',fields.slice(2)]];
    return `<div class="layout-form">${blocks.map(([title,items]) => `<section><h3>${safe(title)}</h3>${items.join('')}</section>`).join('')}</div>`;
  }
  const tabbed = layout === 'tabsTable';
  const tabs = tabbed ? `<div class="layout-tabs">${groups.map(name => `<span>${safe(name)}</span>`).join('')}</div>` : '';
  const visible = tabbed ? rows.filter(row => row[0] === groups[0]) : rows;
  return `<div class="layout-query">${tabs}
    <div class="layout-search">${safe(columns[1])}<span>请输入</span><b>查询</b></div>
    <table class="video-table"><thead><tr>${columns.map(name => `<th>${safe(name)}</th>`).join('')}</tr></thead>
      <tbody>${visible.map(row => `<tr>${row.map(value => `<td>${safe(value)}</td>`).join('')}</tr>`).join('')}</tbody></table>
    <small>共 ${visible.length} 条　 ‹　1　›</small></div>`;
}

// 预览只读取已生成稿的依据，切换待选模板时不提前改变结果。
function designPreview(page) {
  const result = state.designResults[page.id];
  if (!result || result.skipped) return '';
  const layout = result.mode === 'template' ? result.key : result.key.split(':')[0];
  const info = pageDescription(state,page);
  const sections = info.functions.map(item => item.text);
  const body = result.mode === 'template' ? layoutPreview(page,layout,info)
    : state.isDemo && page.id === 'about' ? branchProfile()
    : state.isDemo && page.id === 'home' ? portalContent(state.dataJourney?.hideNewsSource)
    : `<div class="portal-content">${[info.purpose,...sections].map((text,index) =>
      `<section class="portal-section"><h3>${safe(info.functions[index-1]?.label || page.name)}</h3><article>${safe(text)}</article></section>`).join('')}</div>`;
  return `<section class="artifact-section" aria-label="设计稿预览">
    ${result.feedback ? `<p class="muted">本次调整 · ${safe(result.feedback)}</p>` : ''}
    <div class="design-preview layout-${layout}${result.boldTitle ? ' emphasize-title' : ''}">${body}</div></section>`;
}

// 需求确认后直接打开所有页面的设计清单，左侧导航和表格行共同控制下方详情。
export function designWorkspace(page) {
  const pages = stagePages(state);
  const header = artifactHeader({ crumbs:artifactPath(state,'designs'), glyph:'image', title:'UI 设计稿',
    actions:(state.designStep ? '<button type="button" data-node="doc:requirement">查看需求文档</button>' : '') + designStepActions() });
  const description = `<section class="artifact-section">${sectionHeading('page',safe(page.name) + ' · 页面说明')}${pageSpecTable(page)}</section>`;
  return `${header}${designProgressStrip()}<section class="artifact-section">
    ${sectionHeading('files','设计稿清单',`<span class="section-count">共 ${pages.length} 个页面</span>`)}
    ${designTable(pages,page)}</section>${description}`;
}

// 设计稿详情只展示预览和核对入口，生成配置及阶段推进留在清单。
export function designView(page) {
  const key = 'page:' + page.id;
  const parent = state.reached >= 2 ? {label:'页面',node:key}
    : state.phase === 0 ? {label:'设计稿清单',node:key}
    : state.dataJourney?.confirmed ? {label:'页面概览',node:key} : {label:'技术规划',node:'doc:technical'};
  const result = state.designResults[page.id];
  const generated = result && !result.skipped;
  const source = generated && result.mode === 'reference'
    ? referenceFiles().find(file => file.key === result.key) : null;
  const meta = source
    ? `参考材料 <button type="button" class="req-link design-source-link" data-node="material:${safe(source.key)}">${safe(source.name)}</button>` : '';
  const actions = generated && state.designStep ? aiEditButton('design:' + page.id) : '';
  const crumbs = state.reached >= 2 ? [...artifactPath(state,key,'pages'),'UI 设计稿']
    : artifactPath(state,key,'designs');
  const head = artifactHeader({crumbs,glyph:'image',title:safe(page.name),back:parent,meta,actions});
  return head + (generated ? designPreview(page) : emptyState(result?.skipped ? '此页面已跳过设计稿生成。' : '此页面尚无设计稿。'));
}
