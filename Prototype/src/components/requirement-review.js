import { state, safe } from '../state.js?v=20261207f';
import { requirementSections, unresolvedQuestions } from '../data/requirement-import.js?v=20261207p';
import { action, agentHeader, message, portalContent, workflowCard } from './video-common.js?v=20261207f';
import { toast } from './feedback.js?v=20261207f';

const names = { document:'PRD文档', html:'HTML原型', screenshot:'UI截图' };

// 把已添加材料绘制成需求输入框内的可移除附件标签。
export function attachmentChips(materials = {}) {
  const attachments = Object.entries(names).flatMap(([kind, name]) => {
    const material = materials[kind];
    if (!material) return [];
    const files = Array.isArray(material) ? material : [material];
    return files.map((file,index) => ({kind,name,file,index}));
  });
  return attachments.map(({kind,name,file,index}) => {
    return `<span class="req-attachment-chip" title="${attribute(file.name)}">
      <span class="req-attachment-icon" aria-hidden="true">▤</span><span class="req-attachment-name">${safe(file.name)}</span>
      <button type="button" data-req="remove" data-kind="${kind}" data-index="${index}" aria-label="移除${name} ${safe(file.name)}">×</button></span>`;
  }).join('');
}

// 在一个需求编辑框中同时展示附件和可编辑的需求文字。
export function requirementEditor(materials = {}, description = '') {
  const attachments = attachmentChips(materials);
  return `<div class="req-composer" id="requirement-editor">
    <div class="req-composer-topline">
      <div class="req-composer-actions"><span class="muted">添加需求材料</span><button type="button" data-req="pick" data-kind="document">PRD文档</button><button type="button" data-req="pick" data-kind="html">HTML原型</button><button type="button" data-req="pick" data-kind="screenshot">UI截图</button></div>
      <div class="req-attachment-list${attachments ? '' : ' is-empty'}" id="requirement-attachments" aria-label="已添加的参考材料">${attachments || '<span class="req-attachment-empty">添加的材料将显示在这里</span>'}</div>
    </div>
    <textarea id="description" rows="5" placeholder="描述应用目标、用户、页面和业务规则；也可以添加 PRD 文档、HTML 原型或多张老系统 UI 截图，再在这里补充说明">${safe(description)}</textarea>
  </div>`;
}

// 转义来自文件或用户的 HTML 属性值。
function attribute(text) {
  return safe(text).replaceAll('"', '&quot;');
}

// 导入项目的工作流卡片显示当前确认动作与剩余差异。
export function importConversation() {
  const review = state.requirementImport;
  const pending = unresolvedQuestions(review);
  const turns = review.clarificationTurns || [];
  const historyCards = turns.map(turn =>
    agentHeader(0) + answeredClarificationCard(turn) + renderRevisionMessages(turn.revisions) + message(turn.answer)
  ).join('');
  const documentRevisions = renderRevisionMessages(review.documentRevisionMessages || []);
  const conversationMessages = renderRevisionMessages(review.conversationMessages || []);
  if (state.designStep > 0) {
    const confirmedDocument = agentHeader(0) + workflowCard(
      '<strong>需求文档已确认</strong><p>需求澄清和文档核对已完成，继续为页面准备视觉设计稿。</p>',
      '', '已完成'
    );
    const uiDesignMessages = renderRevisionMessages(review.uiDesignMessages || []);
    return historyCards + documentRevisions + conversationMessages + confirmedDocument + uiDesignMessages + designReferenceConversation(review);
  }
  if (pending.length) {
    const current = pending[0];
    const revisions = (review.revisionMessages || []).filter(item => item.questionId === current.id);
    return historyCards + agentHeader(0) + clarificationCard(review, current) + renderRevisionMessages(revisions) + conversationMessages;
  }
  const documentRevisionHistory = renderRevisionMessages(review.documentRevisionMessages || []);
  const editing = state.revisionEditing === 'requirement';
  const updated = documentRevisions.length > 0;
  const body = `<strong>${updated ? '需求文档已根据修改意见更新' : '需求文档已根据材料整理完成'}</strong>
    <p>请在右侧核对整理结果。可以直接编辑需求、添加页面或补充规则，再确认文档。</p>
    ${editing ? `<div class="req-document-revision"><label for="revision-text">修改意见</label><textarea id="revision-text" rows="2" placeholder="告诉产品 Agent 你希望调整的内容">${safe(state.requirementFeedback)}</textarea></div>` : ''}`;
  const buttons = editing
    ? action('取消','revision-cancel') + action('提交修改意见','requirement-revise','class="primary"')
    : action('修改','requirement-edit') + action('确认需求文档','requirement-confirm','class="primary"');
  return historyCards + documentRevisionHistory + conversationMessages + agentHeader(0) + workflowCard(body,buttons,'待确认');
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

// 提交当前一条澄清答案，保存到对应的需求条目后显示下一题。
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
  review.lastAnswered = question.title;
  review.clarificationTurns ||= [];
  review.clarificationTurns.push({
    label:question.label,
    questionTitle:question.title,
    context:question.context,
    evidence:questionEvidence(review,question),
    answer,
    revisions:(review.revisionMessages || []).filter(revision => revision.questionId === question.id)
  });
  review.revisionMessages = (review.revisionMessages || []).filter(revision => revision.questionId !== question.id);
  delete review.answerDrafts[question.id];
  state.section = question.section;
  state.tab = '需求文档';
  state.forceConversationBottom = true;
  review.focus = item.id;
  render();
  const target = document.querySelector(`[data-req-item="${item.id}"]`);
  target?.scrollIntoView({block:'nearest',inline:'nearest'});
  target?.focus({preventScroll:true});
  toast('已记录，继续核对下一项。');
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

// 将用户的 Agent 修改请求和 Agent 回执作为独立对话消息追加在当前轮次后。
function renderRevisionMessages(revisions = []) {
  return revisions.map(revision =>
    `${message(revision.request)}${agentHeader(0)}<div class="req-agent-revision-reply">${safe(revision.reply)}</div>`
  ).join('');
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

// 汇总当前页面关联的截图名称与数量，供 UI 设计稿和页面行复用。
function screenshotReference(review) {
  const screenshots = review.materials.screenshot || [];
  return {
    kind:'screenshot',
    name:screenshots.length === 1 ? screenshots[0].name : `${screenshots.length} 张 UI 截图`,
    count:screenshots.length
  };
}

// 每轮先显示产品 Agent 的单题卡片，下一轮再追加新的 Agent 发言。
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

// 将导入的 HTML 原型呈现为首页区块线框，供需求材料和 UI 设计共用。
function htmlPrototypeWireframe(material, showSourceLink = false) {
  const sections = ['行情聚焦','战略推动','一线扫描','文化故事'];
  const previewAction = showSourceLink
    ? '<button type="button" class="req-link" data-req-source="html">查看需求材料</button>'
    : '<span class="muted">页面预览</span>';
  return `<div class="req-html-prototype" aria-label="苏州分行门户首页原型预览">
    <div class="req-html-prototype-head"><div><strong>门户首页</strong><span class="muted">${safe(material.name)} · HTML 原型</span></div>${previewAction}</div>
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
      <img class="req-screenshot-image" src="${attribute(material.imagePath || '')}" alt="${attribute(material.name)}">
    </div>
    <div class="req-screenshot-extraction"><div><strong>截图文字提取结果</strong><span class="muted">可见内容整理为需求草稿，业务规则仍需确认</span></div><pre class="req-excerpt">${safe(material.excerpt || '')}</pre></div>
    <p class="req-screenshot-guidance">仅添加老系统界面截图。系统无法自动识别并拦截其他图片，请勿上传非 UI 截图。</p>
  </div>`;
}

// 展示需求材料来源；PRD 显示正文，HTML 和截图显示页面及提取结果。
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
  const content = selected === 'html'
    ? htmlPrototypeWireframe(material)
    : selected === 'screenshot'
      ? screenshotMaterialPreview(material,screenshotIndex,screenshots.length)
      : `<div class="req-document-preview"><h3>原文摘录</h3><pre class="req-excerpt">${safe(material.excerpt || '当前原型未填充材料正文')}</pre></div>`;
  const materialType = selected === 'html' ? 'HTML 原型 · 首页预览' : selected === 'screenshot' ? 'UI 截图 · 页面与文字提取' : 'PRD 文档 · 正文预览';
  return `<div class="document-content req-source-panel">
    <div class="artifact-heading"><div><strong>需求材料</strong><small>核对提取内容的来源</small></div><span class="tag">只读</span></div>
    <div class="subtabs">${tabs}</div>
    ${screenshotTabs}<section class="req-source-preview"><div class="req-source-preview-title"><strong>${safe(material.name)}</strong><span class="muted">${materialType}</span></div>${content}</section>
  </div>`;
}

// 确认需求后按当前页面使用导入的视觉材料。
function designReferenceConversation(review) {
  const pages = review.sections['页面'] || [];
  const generatedCount = pages.filter(page => review.generated?.[page.id]).length;
  const allPagesGenerated = pages.length > 0 && generatedCount === pages.length;
  const pageRows = pages.map(page => {
    const generated = Boolean(review.generated?.[page.id]);
    const status = generated ? '已生成' : state.uiSkipped ? '已跳过' : '未生成';
    const route = page.route || (page.id === 'home' ? '/page/home' : '页面设计');
    const reference = review.references?.[page.id];
    return `<div class="req-ui-page-row"><div><strong>${safe(page.title)}</strong><small>${safe(route)} · ${status}${reference?.name ? ` · 参考 ${safe(reference.name)}` : ''}</small></div><button type="button" data-req="generate-page" data-id="${page.id}">${generated ? '重新生成' : '生成 UI 设计稿'}</button></div>`;
  }).join('');
  const body = `<strong>UI 设计稿</strong><p>逐页生成设计稿。已导入的 HTML 原型或 UI 截图仅作视觉参考。</p><div class="req-ui-page-list">${pageRows || '<p class="muted">需求文档中还没有页面。</p>'}</div>`;
  const buttons = state.uiSkipped
    ? action('进入计划阶段','design-next','class="primary"')
    : allPagesGenerated
      ? action('进入计划阶段','design-next','class="primary"')
      : action('跳过 UI 设计','ui-skip') + action('进入计划阶段','design-next','class="primary" disabled');
  return agentHeader(0) + workflowCard(body,buttons,'UI 设计');
}

// 需求面板沿用四个栏目，修改动作始终定位到所属条目。
export function importedRequirementPanel() {
  const review = state.requirementImport;
  const section = requirementSections.find(group => group.id === state.section) || requirementSections[0];
  const editable = state.designStep === 0;
  const pending = editable ? unresolvedQuestions(review) : [];
  const tabs = requirementSections.map(group => `<button data-section="${group.id}" class="${section.id === group.id ? 'selected' : ''}">${group.id}</button>`).join('');
  const items = review.sections[section.id];
  return `<div class="document-content req-doc">
    <div class="artifact-heading"><div><strong>需求文档</strong><small>${editable ? '根据导入材料整理' : 'requirement-spec.md'}</small></div><span class="tag">${pending.length ? '待澄清' : editable ? '草稿待确认' : '已确认'}</span></div>
    <div class="subtabs">${tabs}</div>
    <div class="req-section-head"><h3>${section.title}</h3>${editable && !review.inlineEdit ? `<button type="button" data-req="inline-add">${section.add}</button>` : ''}</div>
    ${review.inlineEdit?.type === 'add' && review.inlineEdit.section === section.id ? inlineRequirementEditor({type:'add',section:section.id}) : ''}
    ${items.length ? items.map(item => requirementItem(item, review, editable)).join('') : '<p class="muted">此栏目暂无条目。</p>'}
  </div>`;
}

// 在对应需求条目中就地编辑名称和说明。
function inlineRequirementEditor(config) {
  const {type,section,id,title,body} = config;
  const operation = type === 'operation' || type === 'operation-add';
  return '<form id="inline-requirement-edit-form" class="req-inline-edit" data-type="' + type +
    '" data-section="' + section + '" data-id="' + (id || '') + '" data-index="' + (config.index ?? '') + '">' +
    '<label>' + (operation ? '操作名称' : '名称') + '<input name="title" required value="' + attribute(title || '') + '" placeholder="' + (operation ? '填写操作名称' : '填写需求名称') + '"></label>' +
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

// 视觉参考默认关联示例首页，也允许给其它页面手动关联。
export function importedDesignPanel() {
  const review = state.requirementImport;
  if (!state.designStep) return '<div class="panel-empty">确认需求文档后，可按页面关联视觉参考。</div>';
  const page = selectedReferencePage(review);
  if (!page) return '<div class="panel-empty">需求文档暂无页面。</div>';
  const html = review.materials.html;
  const pages = review.sections['页面'] || [];
  const generated = Boolean(review.generated?.[page.id]);
  const status = generated ? '已生成' : state.uiSkipped ? '已跳过' : '未生成';
  const pageTabs = pages.length > 1
    ? `<div class="subtabs">${pages.map(item => `<button type="button" data-req="page" data-id="${item.id}" class="${item.id === page.id ? 'selected' : ''}">${safe(item.title)}</button>`).join('')}</div>`
    : '';
  const reference = review.references?.[page.id];
  const referencePanel = reference?.kind === 'html' && html
    ? `<div class="req-design-reference"><div><strong>原型参考</strong><span class="muted">${safe(reference.name || html.name)} · 仅作视觉参考</span></div><button type="button" class="req-link" data-req-source="html">查看需求材料</button></div>`
    : reference?.kind === 'screenshot'
      ? `<div class="req-design-reference"><div><strong>视觉参考截图</strong><span class="muted">${safe(reference.name)} · 仅作视觉参考</span></div>${review.materials.screenshot?.length ? '<button type="button" class="req-link" data-req-source="screenshot">查看需求材料</button>' : ''}</div>`
      : `<div class="req-design-reference"><div><strong>视觉参考</strong><span class="muted">${html ? '未关联 HTML 原型' : review.materials.screenshot?.length ? `未关联 ${review.materials.screenshot.length} 张 UI 截图` : '尚未导入视觉参考'}</span></div>${review.materials.screenshot?.length ? `<button type="button" class="req-link" data-req="bind-screenshot" data-id="${page.id}">关联 UI 截图</button>` : `<button type="button" class="req-link" data-req="screenshot" data-id="${page.id}">添加截图</button>`}</div>`;
  const body = generated
    ? (page.id === 'home' ? portalContent() : `<div class="simple-card"><strong>${safe(page.title)}</strong><p>${safe(page.body)}</p></div>`)
    : `<div class="req-design-empty"><strong>当前页面暂无内容</strong><p>${state.uiSkipped ? 'UI 设计已跳过。' : '点击左侧该页面行的生成按钮后，此处会显示预览。'}</p></div>`;
  return `<div class="document-content req-design">
    ${pageTabs}
    <div class="req-design-page-head"><div><strong>${safe(page.title)}</strong><small>${safe(page.route || (page.id === 'home' ? '/page/home' : '页面设计'))} · ${status}</small></div></div>
    ${referencePanel}
    ${typeof review.generated[page.id] === 'string' ? `<p class="muted">本次调整：${safe(review.generated[page.id])}</p>` : ''}
    <div class="req-design-preview">${body}</div>
  </div>`;
}

// 在同一个弹层位置查看依据、解决冲突或编辑条目。
export function requirementOverlay() {
  const review = state.requirementImport;
  const modal = !state.isDemo && review?.modal;
  if (!modal) return '';
  let title, content, primary = '';
  if (modal.type === 'question') {
    const question = review.questions.find(entry => entry.id === modal.id);
    const current = review.answers[question.id];
    const item = review.sections[question.section].find(entry => entry.id === question.item);
    title = question.label === '材料冲突' ? '核对材料差异' : '补充需求';
    content = `<p class="req-conflict-question">${safe(question.title)}</p>
      ${question.evidence ? `<div class="req-evidence"><small>${safe(materialSourceName(review,question.evidence.source,question.evidence.index || 0))} · ${safe(question.evidence.location)}</small><p>${safe(question.evidence.body)}</p></div>` : ''}
      <div class="req-choices">
      ${question.options.map(option => `<label class="req-choice"><input type="radio" name="decision" value="${option.value}" ${current === option.value ? 'checked' : ''} required>
        <span><strong>${safe(option.label)}</strong>${option.source ? `<small>${safe(review.materials[option.source].name)} · ${safe(option.location)}</small><span>${safe(option.body)}</span>` : ''}</span></label>`).join('')}
      <label class="req-choice"><input type="radio" name="decision" value="custom" ${current === 'custom' ? 'checked' : ''}><span><strong>填写其他说明</strong>
        <textarea name="custom" rows="2" aria-label="其他说明" placeholder="填写本次要采用的需求规则">${current === 'custom' ? safe(item.body) : ''}</textarea></span></label></div>`;
    primary = '应用到需求';
  } else if (modal.type === 'source') {
    const file = review.materials[modal.kind];
    title = names[modal.kind];
    content = `<strong>${safe(file.name)}</strong><div class="req-excerpt">${safe(file.excerpt || '此文件尚无可预览的文字。')}</div>`;
  } else if (modal.type === 'reference') {
    const reference = review.references[selectedReferencePage(review)?.id];
    title = '视觉参考';
    content = `<strong>${safe(reference.name)}</strong>${portalContent()}`;
  } else {
    const group = requirementSections.find(section => section.id === modal.section);
    const operation = modal.type.endsWith('operation');
    const item = review.sections[modal.section].find(entry => entry.id === modal.id);
    const current = operation ? item?.operations?.[modal.index] : item;
    title = modal.type === 'edit' ? '编辑需求' : modal.type === 'edit-operation' ? '编辑操作' : operation ? '添加操作' : group.add;
    content = `<div class="req-edit-fields"><div><label for="req-edit-title">名称</label><input id="req-edit-title" name="title" required value="${attribute(current?.title)}"></div>
      <div><label for="req-edit-body">${operation ? '操作及结果' : '需求说明'}</label><textarea id="req-edit-body" name="body" required rows="4">${safe(current?.body)}</textarea></div></div>`;
    primary = '保存';
  }
  return `<div class="overlay req-overlay"><form id="requirement-review-form" class="dialog req-dialog" role="dialog" aria-modal="true" aria-labelledby="req-dialog-title">
    <div class="dialog-head"><h2 id="req-dialog-title">${title}</h2><button type="button" class="close" data-req="close" aria-label="关闭">×</button></div>
    <div class="dialog-body">${content}<p class="req-form-error" role="alert" hidden></p></div>
    <div class="dialog-foot"><button type="button" data-req="close">${primary ? '取消' : '关闭'}</button>${primary ? `<button class="primary">${primary}</button>` : ''}</div></form></div>`;
}

// 在当前页面不存在时选择需求文档中的第一项。
export function selectedReferencePage(review) {
  const pages = review.sections['页面'];
  return pages.find(page => page.id === review.pageId) || pages[0];
}
