import { portalContent } from '../../showcase/portal-preview.js';
import { state, safe } from '../state.js';
import { requirementSections, unresolvedQuestions } from '../data/requirement-import.js';
import { chatLog, designState, stagePages } from '../data/artifacts.js';
import { agentHeader, message } from './video-common.js';
import { toast } from './feedback.js';
import { materialNames as names } from './requirement-editor.js';

export const docKey = 'doc:requirement';

// 已导入材料的需求文档仍需逐项提交澄清，预填草稿不计作回答。
export function unresolvedCount() {
  const review = state.requirementImport;
  return review ? unresolvedQuestions(review).length : 0;
}

// 需求材料切换时保留当前表单中的选项和补充文字。
export function saveClarificationDraft(input) {
  const form = input.closest('#design-clarification-form');
  const review = state.requirementImport;
  if (!form || !review) return;
  const id = form.dataset.questionId;
  const draft = review.answerDrafts[id] ||= {};
  if (input.name === 'decision') {
    draft.decision = input.value;
    form.querySelector('textarea[name="custom"]').hidden = input.value !== 'custom';
  }
  if (input.name === 'custom') {
    draft.custom = input.value;
    if (input.value.trim()) {
      draft.decision = 'custom';
      form.querySelector('input[name="decision"][value="custom"]').checked = true;
      input.hidden = false;
    }
  }
}

// 提交当前一条澄清答案：写回需求条目，并把问题卡和回答记入需求文档的对话。
export function submitClarification(form, render) {
  const review = state.requirementImport;
  const question = review.questions.find(item => item.id === form.dataset.questionId);
  const values = new FormData(form);
  const decision = String(values.get('decision') || '');
  const option = question.options.find(item => item.value === decision);
  const answer = option?.body || String(values.get('custom') || '').trim();
  const error = form.querySelector('.req-form-error');
  if (!answer) {
    error.hidden = false;
    error.textContent = '请选择一项，或填写补充说明。';
    return;
  }
  const item = review.sections[question.section].find(entry => entry.id === question.item);
  Object.assign(item, {
    body:answer,
    source:option?.source,
    manual:!option?.source && option?.origin !== 'agent',
    aiRevised:option?.origin === 'agent'
  });
  review.answers[question.id] = decision;
  // 回答后的问题卡排在针对它的修改往返之前，保持“问题卡 → 修改往返 → 用户回答”的阅读顺序。
  const log = chatLog(state, docKey);
  const firstRevision = log.findIndex(entry => entry.questionId === question.id);
  log.splice(firstRevision < 0 ? log.length : firstRevision, 0, {
    role:'agent', questionId:question.id,
    question:{ label:question.label, questionTitle:question.title, context:question.context, evidence:questionEvidence(review,question) }
  });
  log.push({ role:'user', text:answer });
  delete review.answerDrafts[question.id];
  state.section = question.section;
  state.focusItem = item.id;
  review.focus = item.id;
  render();
  toast(unresolvedQuestions(review).length ? '已记录，继续核对下一项。' : '澄清已完成，请核对并确认需求文档。');
}

// 把一段产物对话渲染成消息列表：用户消息靠右，Agent 回执靠左，已回答的澄清问题保留为问题卡。
export function chatMessages(log = [], phase = state.phase) {
  return log.map(entry => entry.role === 'user' ? message(entry.text)
    : `${agentHeader(phase)}${entry.question ? answeredClarificationCard(entry.question) : `<p class="agent-reply">${safe(entry.text)}</p>`}`).join('');
}

// 需求文档的对话内容：已回答的问题卡与修改往返，后接当前待澄清的问题卡。
export function requirementChat() {
  const review = state.requirementImport;
  const current = unresolvedQuestions(review)[0];
  return `${chatMessages(chatLog(state, docKey), 0)}${current ? clarificationCard(review,current) : ''}`;
}

// 按回答时的原文快照保留历史问题卡，用户回复作为独立对话消息显示。
function answeredClarificationCard(turn) {
  const evidence = turn.evidence.map(excerpt =>
    `<div class="req-clarification-evidence"><small>${safe(excerpt.sourceName)} · ${safe(excerpt.location)}</small><p>${safe(excerpt.body)}</p></div>`
  ).join('');
  return `<article class="req-agent-question-card is-answered">
    <span class="tag">${safe(turn.label)}</span><h3>${safe(turn.questionTitle)}</h3>
    <p class="muted req-question-context">${safe(turn.context)}</p>${evidence}
  </article>`;
}

// 将问题原文快照成紧凑摘录，供当前卡和历史卡共用。
function questionEvidence(review, question) {
  const excerpts = question.evidence
    ? [question.evidence]
    : question.options.filter(option => option.source).map(option => ({source:option.source,location:option.location,body:option.body}));
  return excerpts.map(excerpt => ({
    sourceName:materialSourceName(review,excerpt.source,excerpt.index || 0),
    location:excerpt.location,
    body:excerpt.body
  }));
}

// 将单份或多份需求材料统一解析为对话中可读的来源名称。
function materialSourceName(review, kind, index = 0) {
  const material = review.materials[kind];
  const file = Array.isArray(material) ? material[Math.min(index,material.length - 1)] : material;
  return file?.name || names[kind] || kind;
}

// 每轮只显示产品 Agent 的当前一条问题卡，回答后由下一题接替。
function clarificationCard(review, question) {
  const excerpts = questionEvidence(review, question);
  const evidence = excerpts.map(excerpt =>
    `<div class="req-clarification-evidence"><small>${safe(excerpt.sourceName)} · ${safe(excerpt.location)}</small><p>${safe(excerpt.body)}</p></div>`
  ).join('');
  const draft = review.answerDrafts?.[question.id];
  const options = question.options.map(option =>
    `<label class="req-clarification-choice"><input type="radio" name="decision" value="${option.value}" ${draft?.decision === option.value ? 'checked' : ''} required><span>${safe(option.label)}</span></label>`
  ).join('');
  const response = `<p class="muted req-question-context">${safe(question.context)}</p>
    ${evidence ? `<div class="req-question-evidence">${evidence}</div>` : ''}
    <form id="design-clarification-form" data-question-id="${question.id}">
      <div class="req-clarification-options">${options}<label class="req-clarification-choice"><input type="radio" name="decision" value="custom" ${draft?.decision === 'custom' ? 'checked' : ''}><span>补充其他说明</span></label></div>
      <textarea name="custom" rows="2" placeholder="补充确认后的规则或说明" ${draft?.decision === 'custom' ? '' : 'hidden'}>${safe(draft?.custom || '')}</textarea>
      <p class="req-form-error" role="alert" hidden></p>
      <div class="req-clarification-actions"><button type="button" class="req-link" data-req="revise-current" data-id="${question.id}">让产品 Agent 修改需求</button><button type="submit" class="primary">确认并继续</button></div>
    </form>`;
  return `<article class="req-agent-question-card is-current">
    <span class="req-question-kind">${safe(question.label)}</span><h3>${safe(question.title)}</h3>${response}
  </article>`;
}

// 将导入的 HTML 原型呈现为首页区块线框，供需求材料查看。
function htmlPrototypeWireframe(material) {
  const sections = ['行情聚焦','战略推动','一线扫描','文化故事'];
  return `<div class="req-html-prototype" aria-label="苏州分行门户首页原型预览">
    <div class="req-html-prototype-head"><div><strong>门户首页</strong><span class="muted">${safe(material.name)} · HTML 原型</span></div></div>
    <div class="req-html-frame">
      <header class="req-html-frame-header"><strong>苏州分行门户</strong><span>首页</span></header>
      <div class="req-html-frame-body">
        <aside class="req-html-menu"><strong>应用菜单</strong><span>首页</span></aside>
        <main class="req-html-main"><div class="req-html-page-title"><h3>门户首页</h3><span class="muted">新闻资讯</span></div>
          <div class="req-html-section-grid">${sections.map((title,index)=>`<section class="req-html-section"><div class="req-html-section-title"><strong>${title}</strong><span>查看全部　›</span></div>${[0,1].map(row=>`<div class="req-html-news-row"><b>0${row+1}</b><div><i class="req-html-skeleton is-title"></i><i class="req-html-skeleton"></i><i class="req-html-skeleton is-short"></i></div></div>`).join('')}</section>`).join('')}</div>
        </main>
      </div>
    </div>
  </div>`;
}

// 将真实老系统 UI 截图呈现为图片，并提示截图提取边界。
function screenshotMaterialPreview(material, index, total) {
  return `<div class="req-screenshot-preview">
    <div class="req-screenshot-window"><div class="req-screenshot-window-bar"><span></span><span></span><span></span><small>${safe(material.name)} · 截图 ${index + 1} / ${total}</small></div>
      <img class="req-screenshot-image" src="${safe(material.imagePath || '')}" alt="${safe(material.name)}">
    </div>
    <div class="req-screenshot-extraction"><div><strong>截图文字提取结果</strong><span class="muted">可见内容整理为需求草稿，业务规则仍需确认</span></div><pre class="req-excerpt">${safe(material.excerpt || '')}</pre></div>
    <p class="req-screenshot-guidance">仅添加老系统界面截图。系统无法自动识别并拦截其他图片，请勿上传非 UI 截图。</p>
  </div>`;
}

// 展示需求材料来源：PRD 显示正文，HTML 和截图显示页面及提取结果，顶部标签可切换材料类型。
export function importedSourcePanel() {
  const review = state.requirementImport;
  const kinds = Object.keys(review.materials);
  const selected = kinds.includes(review.sourceKind) ? review.sourceKind : kinds[0];
  const screenshots = Array.isArray(review.materials.screenshot) ? review.materials.screenshot : [];
  const screenshotIndex = Math.min(review.sourceScreenshotIndex || 0,Math.max(0,screenshots.length - 1));
  const material = selected === 'screenshot' ? screenshots[screenshotIndex] : review.materials[selected];
  const tabs = kinds.map(kind =>
    `<button type="button" data-req-source="${kind}" class="${kind === selected ? 'selected' : ''}">${names[kind]}</button>`
  ).join('');
  const screenshotTabs = selected === 'screenshot' && screenshots.length > 1
    ? `<div class="req-screenshot-tabs" aria-label="选择要查看的截图">${screenshots.map((file,index) => `<button type="button" data-req="select-screenshot" data-index="${index}" class="${index === screenshotIndex ? 'selected' : ''}">${safe(file.name)}</button>`).join('')}</div>`
    : '';
  const content = selected === 'html' && material.showcase
    ? htmlPrototypeWireframe(material)
    : selected === 'screenshot'
      ? screenshotMaterialPreview(material,screenshotIndex,screenshots.length)
      : `<div class="req-document-preview"><h3>原文摘录</h3><pre class="req-excerpt">${safe(material.excerpt || '已登记材料，当前原型不解析此文件格式。')}</pre></div>`;
  const materialType = selected === 'html' ? 'HTML 原型 · 首页预览' : selected === 'screenshot' ? 'UI 截图 · 页面与文字提取' : 'PRD 文档 · 正文预览';
  return `<div class="req-source-panel doc-body">
    <div class="subtabs">${tabs}</div>
    ${screenshotTabs}<section class="req-source-preview"><div class="req-source-preview-title"><strong>${safe(material.name)}</strong><span class="muted">${materialType}</span></div>${content}</section>
  </div>`;
}

// 需求面板沿用四个栏目，修改动作始终定位到所属条目。
export function importedRequirementPanel() {
  const review = state.requirementImport;
  const section = requirementSections.find(group => group.id === state.section) || requirementSections[0];
  const editable = state.designStep === 0;
  const tabs = requirementSections.map(group => `<button data-section="${group.id}" class="${section.id === group.id ? 'selected' : ''}">${group.id}</button>`).join('');
  const items = review.sections[section.id];
  return `<div class="req-doc doc-body">
    <div class="subtabs">${tabs}</div>
    <div class="req-section-head"><h3>${section.title}</h3>${editable && !review.inlineEdit ? `<button type="button" data-req="inline-add">${section.add}</button>` : ''}</div>
    ${review.inlineEdit?.type === 'add' && review.inlineEdit.section === section.id ? inlineRequirementEditor({type:'add',section:section.id}) : ''}
    ${items.length ? items.map(item => requirementItem(item, review, editable)).join('') : '<p class="muted">此栏目暂无条目。</p>'}
  </div>`;
}

// 纯文字创建的应用没有导入条目，按固定栏目展示需求文档。
export function legacyRequirementPanel() {
  const section = ['概览','页面','业务流程','页面概览','角色与权限'].includes(state.section) ? state.section : '概览';
  const views = {
    '概览':`<h3>应用概览</h3><div class="simple-card"><strong>${safe(state.name)}</strong><p>${safe(state.description)}</p></div><h3>功能模块</h3><div class="simple-card"><strong>新闻资讯展示</strong><p>按行情聚焦、战略推动、一线扫描、文化故事四个区块展示新闻资讯。</p></div>`,
    '页面':'<h3>门户首页　/page/home</h3><div class="simple-card"><strong>页面目标</strong><p>面向分行员工与访客，按四个区块浏览门户新闻。</p><strong>业务信息</strong><p>序号、标题、摘要、维度、发布日期、来源与内容。</p></div>',
    '业务流程':`<h3>业务流程　1</h3><div class="simple-card"><strong>按维度浏览门户新闻</strong><p>1. 用户打开苏州分行门户首页。</p><p>2. 首页按四个区块展示新闻列表。</p><p>3. 用户浏览新闻的标题、摘要、发布日期和来源。${state.requirementFeedback?'新闻内容在首页直接呈现。':'可查看新闻完整内容。'}</p></div>`,
    '页面概览':'<h3>页面概览</h3><div class="simple-card"><strong>门户首页</strong><p>行情聚焦　｜　战略推动　｜　一线扫描　｜　文化故事</p><p>数据来自查询新闻列表接口。</p></div>',
    '角色与权限':'<h3>角色与权限</h3><div class="simple-card"><p>分行员工、访客：浏览门户新闻。</p><p>本示例无需登录即可查看。</p></div>'
  };
  const tabs = ['概览','页面','业务流程','页面概览','角色与权限'].map(name => `<button data-section="${name}" class="${name === section ? 'selected' : ''}">${name}</button>`).join('');
  return `<div class="doc-body"><div class="subtabs">${tabs}</div>${views[section]}</div>`;
}

// 在对应需求条目中就地编辑名称和说明。
function inlineRequirementEditor(config) {
  const {type,section,id,title,body} = config;
  const operation = type === 'operation' || type === 'operation-add';
  return '<form id="inline-requirement-edit-form" class="req-inline-edit" data-type="' + type +
    '" data-section="' + section + '" data-id="' + (id || '') + '" data-index="' + (config.index ?? '') + '">' +
    '<label>' + (operation ? '操作名称' : '名称') + '<input name="title" required value="' + safe(title || '') + '" placeholder="' + (operation ? '填写操作名称' : '填写需求名称') + '"></label>' +
    '<label>' + (operation ? '操作说明' : '需求说明') + '<textarea name="body" rows="3" required placeholder="' + (operation ? '填写操作结果或规则' : '填写需求内容或规则') + '">' +
    safe(body || '') + '</textarea></label>' +
    '<div class="req-inline-edit-actions"><button type="button" data-req="cancel-inline-edit">取消</button>' +
    '<button type="submit" class="primary">保存</button></div>' +
    '<p class="req-form-error" role="alert" hidden></p></form>';
}

// 标注来源和人工修订，同一页可直接补充操作。
function requirementItem(item, review, editable) {
  const question = editable && unresolvedQuestions(review).find(entry => entry.item === item.id);
  const source = review.materials[item.source];
  if (editable && review.inlineEdit?.type === 'item' &&
      review.inlineEdit.id === item.id && review.inlineEdit.section === state.section) {
    return `<article class="req-item is-editing" data-req-item="${item.id}">${inlineRequirementEditor({
      type:'item', section:state.section, id:item.id, title:item.title, body:item.body
    })}</article>`;
  }
  const operations = item.operations?.map((operation,index) => {
    const editing = editable && review.inlineEdit?.type === 'operation' &&
      review.inlineEdit.id === item.id && Number(review.inlineEdit.index) === index;
    return editing
      ? `<li class="req-operation-editing">${inlineRequirementEditor({type:'operation',section:state.section,id:item.id,index,title:operation.title,body:operation.body})}</li>`
      : `<li><span><strong>${safe(operation.title)}</strong> · ${safe(operation.body)}</span>${editable ? `<button type="button" class="req-link" data-req="edit-operation" data-id="${item.id}" data-index="${index}">编辑</button>` : ''}</li>`;
  }).join('') || '';
  const addingOperation = editable && review.inlineEdit?.type === 'operation-add' && review.inlineEdit.id === item.id
    ? `<li class="req-operation-editing">${inlineRequirementEditor({type:'operation-add',section:state.section,id:item.id})}</li>`
    : '';
  return `<article class="req-item ${review.focus === item.id ? 'is-target' : ''}" data-req-item="${item.id}" tabindex="-1">
    <div class="req-item-heading"><strong>${safe(item.title)}</strong>
      <div class="req-actions">${question ? `<span class="tag">${question.label}</span>` : ''}
      ${editable ? `<button type="button" class="req-link" data-req="edit" data-id="${item.id}">编辑</button>` : ''}</div></div>
    <p>${safe(item.body)}</p>
    ${item.operations?.length || addingOperation ? `<ul class="req-operations">${operations}${addingOperation}</ul>` : ''}
    <div class="req-item-footer">
      ${item.manual ? '<small>人工修订</small>' : ''}${item.aiRevised ? '<small>AI已调整</small>' : ''}
      ${source ? `<button class="req-link" data-req="source" data-kind="${item.source}">${names[item.source]}来源</button>` : ''}
      ${editable && item.operations && !(review.inlineEdit?.id === item.id && review.inlineEdit?.type === 'operation-add') ? `<button type="button" class="req-link" data-req="add-operation" data-id="${item.id}">添加操作</button>` : ''}
    </div></article>`;
}

// 设计稿的视觉参考说明：导入的 HTML 原型或 UI 截图只作参考，可跳回需求材料核对。
function designReference(page) {
  const review = state.requirementImport;
  if (!review) return '';
  const html = review.materials.html;
  const reference = review.references[page.id];
  const screenshots = review.materials.screenshot || [];
  const link = kind => `<button type="button" class="req-link" data-node="material:${kind}:0">查看需求材料</button>`;
  if (reference?.kind === 'html' && html) {
    return `<div class="req-design-reference"><div><strong>原型参考</strong><span class="muted">${safe(reference.name || html.name)} · 仅作视觉参考</span></div>${link('html')}</div>`;
  }
  if (reference?.kind === 'screenshot') {
    return `<div class="req-design-reference"><div><strong>视觉参考截图</strong><span class="muted">${safe(reference.name)} · 仅作视觉参考</span></div>${link('screenshot')}</div>`;
  }
  const text = html ? '未关联 HTML 原型' : screenshots.length ? `未关联 ${screenshots.length} 张 UI 截图` : '尚未导入视觉参考';
  const action = screenshots.length
    ? `<button type="button" class="req-link" data-req="bind-screenshot" data-id="${safe(page.id)}">关联 UI 截图</button>`
    : `<button type="button" class="req-link" data-req="screenshot" data-id="${safe(page.id)}">添加截图</button>`;
  return `<div class="req-design-reference"><div><strong>视觉参考</strong><span class="muted">${text}</span></div>${action}</div>`;
}

// UI 设计稿正文：多页时可在页面间切换，展示视觉参考与设计稿预览。
export function pageDesignPreview(page) {
  const review = state.requirementImport;
  const pages = stagePages(state);
  const design = designState(state, page);
  const pageTabs = pages.length > 1
    ? `<div class="subtabs">${pages.map(item => `<button type="button" data-node="page:${safe(item.id)}" class="${item.id === page.id ? 'selected' : ''}">${safe(item.name)}</button>`).join('')}</div>`
    : '';
  const body = ['done','adjusted'].includes(design)
    ? (state.isDemo && page.id === 'home' ? portalContent() : `<div class="simple-card"><strong>${safe(page.name)}</strong><p>${safe(page.item?.body || state.description)}</p></div>`)
    : `<div class="req-design-empty"><strong>当前页面暂无内容</strong><p>${design === 'skipped' ? 'UI 设计已跳过。' : '生成设计稿后，此处会显示预览。'}</p></div>`;
  const note = typeof review?.generated[page.id] === 'string' ? `<p class="muted">本次调整：${safe(review.generated[page.id])}</p>` : '';
  return `<div class="req-design doc-body">${pageTabs}${designReference(page)}${note}<div class="req-design-preview">${body}</div></div>`;
}
