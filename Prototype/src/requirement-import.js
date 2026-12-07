import { state } from './state.js?v=20261207f';
import { sampleMaterials, sampleRequirements, sampleConflict, sampleEmptyStateQuestion, sampleRoleQuestion, screenshotOrderQuestion, screenshotEmptyStateQuestion, screenshotAudienceQuestion, sampleOverview, requirementSections } from './data/requirement-import.js?v=20261207p';
import { attachmentChips, selectedReferencePage } from './components/requirement-review.js?v=20261207p';
import { toast } from './components/feedback.js?v=20261207f';

const drafts = new WeakMap();

// 将多张截图汇总为单页视觉参考，材料面板仍保留每张截图的独立来源。
function screenshotReference(screenshots) {
  return {
    kind:'screenshot',
    name:screenshots.length === 1 ? screenshots[0].name : `${screenshots.length} 张 UI 截图`,
    count:screenshots.length
  };
}

// 将材料选择暂存于当前创建表单，避免重绘其它已经填写的字段。
function creationDraft(form) {
  if (!drafts.has(form)) drafts.set(form, {});
  return drafts.get(form);
}

// 更新材料附件、描述提示和必填状态，不抢焦点或移动表单视口。
function refreshMaterials(form) {
  const materials = creationDraft(form);
  const hasMaterials = Object.keys(materials).length > 0;
  const text = form.querySelector('#description');
  text.required = !hasMaterials && !text.value.trim();
  text.placeholder = hasMaterials ? '可继续编辑需求描述，或补充材料未说明的规则、页面和操作' : '描述应用目标、用户、页面和业务规则';
  form.querySelector('#requirement-description-label').textContent = hasMaterials ? '需求描述与补充说明' : '应用需求描述 *';
  form.querySelector('.req-editor-hint').textContent = materials.screenshot?.length
    ? `已添加 ${materials.screenshot.length} 张 UI 截图；仅用于提取系统页面信息和视觉参考，请勿上传其他类型图片。`
    : '可添加 PRD 文档、HTML 原型或老系统 UI 截图；图片材料仅限系统界面截图，请勿上传其他图片。';
  const attachments = form.querySelector('#requirement-attachments');
  attachments.innerHTML = attachmentChips(materials) || '<span class="req-attachment-empty">添加的材料将显示在这里</span>';
  attachments.classList.toggle('is-empty', !hasMaterials);
  for (const button of form.querySelectorAll('.req-composer-actions [data-kind]')) {
    const kind = button.dataset.kind;
    button.textContent = kind === 'document' ? 'PRD文档' : kind === 'html' ? 'HTML原型' : 'UI截图';
  }
}

// 按材料组合初始化各自的需求条目、澄清问题和视觉参考。
export function prepareRequirementImport(form) {
  const materials = creationDraft(form);
  const intro = form.querySelector('#description').value.trim();
  const { document: documentSource, html, screenshot = [] } = materials;
  const hasScreenshots = screenshot.length > 0;
  if (!intro && !documentSource && !html && !hasScreenshots) {
    toast('请填写应用需求描述。');
    form.querySelector('#description').focus();
    return null;
  }
  if (!documentSource && !html && !hasScreenshots) return { review:null, description:intro };
  const sections = structuredClone(sampleRequirements);
  const questions = [];

  // 截图单独导入时，只从可见界面整理一页草稿，并把规则缺口留给澄清。
  if (hasScreenshots && !documentSource && !html) {
    questions.push(
      structuredClone(screenshotOrderQuestion),
      structuredClone(screenshotEmptyStateQuestion),
      structuredClone(screenshotAudienceQuestion)
    );
    sections['概览'][0] = {
      id:'scope',title:'老系统门户迁移',
      body:`根据 ${screenshot.length} 张老系统首页截图梳理门户新闻浏览页面，保留截图中可见的新闻分区和内容信息。`,source:'screenshot'
    };
    sections['页面'][0] = {
      id:'home',title:'门户首页',
      body:'首页展示行情聚焦、战略推动、一线扫描、文化故事四个新闻板块；新闻条目展示标题、摘要、发布日期和来源。',
      source:'screenshot',operations:[]
    };
    sections['业务流程与规则'][0] = {
      id:'ordering',title:'新闻排序',body:'截图展示了新闻列表，排序规则待澄清。',source:'screenshot'
    };
    sections['业务流程与规则'].push({
      id:'empty',title:'新闻板块无资讯时的处理',body:'截图未展示无资讯状态，处理规则待澄清。',source:'screenshot'
    });
    sections['角色与权限'][0] = {
      id:'reader',title:'门户访问范围',body:'截图无法确定门户面向的用户范围，待澄清。',source:'screenshot'
    };
    for (const item of Object.values(sections).flat()) item.source = 'screenshot';
    if (intro) sections['概览'].push({id:'supplement',title:'补充说明',body:intro,manual:true});
    return {
      description:intro || '基于苏州分行老系统门户首页截图，迁移现有新闻浏览页面。',
      review:{
        materials:{...materials},sections,questions,answers:{},answerDrafts:{},sourceKind:'screenshot',sourceScreenshotIndex:0,
        references:{home:screenshotReference(screenshot)},documentRevisionMessages:[],conversationMessages:[],uiDesignMessages:[],
        generated:{},focus:'',nextId:1,modal:null
      }
    };
  }

  if (documentSource && html) {
    questions.push(sampleConflict);
    sections['业务流程与规则'][0].body = '两份材料对排序的说明不同，待确认采用的规则。';
  }
  if (documentSource) {
    const emptyQuestion = structuredClone(sampleEmptyStateQuestion);
    if (hasScreenshots && !html) {
      emptyQuestion.context = 'PRD 文档没有说明无资讯时的展示规则；截图只展示了有内容的板块。';
      emptyQuestion.evidence = {source:'screenshot',index:Math.min(1,screenshot.length - 1),location:'门户首页截图 · 新闻板块',body:'截图展示的是有新闻条目的状态，未体现无资讯时的处理方式。'};
    } else if (!html) {
      emptyQuestion.context = '需求文件没有说明无资讯时的展示规则。';
    }
    questions.push(emptyQuestion);
    sections['业务流程与规则'].push({id:'empty',title:'新闻板块无资讯时的处理',body:'无资讯时的展示规则待补充。'});
  }
  if (!html) sections['页面'][0].source = hasScreenshots ? 'screenshot' : 'document';
  if (!documentSource) {
    questions.push(hasScreenshots ? structuredClone(screenshotAudienceQuestion) : sampleRoleQuestion);
    for (const item of Object.values(sections).flat()) item.source = 'html';
    if (hasScreenshots) sections['页面'][0].source = 'screenshot';
    sections['概览'][0].body = '首页按四个新闻板块展示新闻资讯。';
    sections['业务流程与规则'][0].body = sampleConflict.options[1].body;
    sections['角色与权限'][0] = {id:'reader',title:'门户访问范围',body:hasScreenshots ? '截图无法确定门户面向的用户范围，待澄清。' : 'HTML 原型未提供角色和访问范围。'};
  }
  if (hasScreenshots) {
    for (const item of Object.values(sections).flat()) {
      if (item.id === 'home' || item.id === 'reader') item.source = 'screenshot';
    }
  }
  if (intro) sections['概览'].push({id:'supplement',title:'补充说明',body:intro,manual:true});
  return {
    description:intro || (documentSource ? sampleOverview : '首页按四个新闻板块展示新闻资讯。'),
    review:{
      materials:{...materials}, sections, questions, answers:{}, answerDrafts:{}, sourceKind:documentSource ? 'document' : hasScreenshots ? 'screenshot' : 'html',sourceScreenshotIndex:0,
      references:hasScreenshots ? {home:screenshotReference(screenshot)} : html ? {home:{kind:'html',name:html.name}} : {}, documentRevisionMessages:[], conversationMessages:[], uiDesignMessages:[],
      generated:{}, focus:'', nextId:1, modal:null
    }
  };
}

// 渲染后保持原有滚动位置，跳转到对应的需求条目或打开当前弹层。
function refreshReview(render, itemId, returnFocus) {
  const previousConversation = document.querySelector('.assistant-scroll');
  const left = previousConversation?.scrollTop || 0;
  const followLatest = Boolean(state.forceConversationBottom || (previousConversation &&
    previousConversation.scrollHeight - previousConversation.clientHeight - previousConversation.scrollTop <= 36));
  const right = document.querySelector('.req-doc')?.scrollTop || 0;
  render();
  const conversation = document.querySelector('.assistant-scroll');
  const documentPanel = document.querySelector('.req-doc');
  if (conversation) conversation.scrollTop = followLatest ? conversation.scrollHeight : left;
  if (documentPanel && !itemId) documentPanel.scrollTop = right;
  if (itemId) {
    const item = document.querySelector(`[data-req-item="${itemId}"]`);
    item?.scrollIntoView({block:'nearest',inline:'nearest'});
    item?.focus({preventScroll:true});
  }
  if (state.requirementImport.modal) {
    const form = document.querySelector('#requirement-review-form');
    const first = form?.querySelector('input, textarea') || form?.querySelector('.close');
    first?.focus();
  } else if (!itemId && returnFocus) {
    document.querySelector(returnFocus)?.focus();
  }
}

// 分派创建页控件及需求核对、修订和视觉参考操作。
export function handleRequirementClick(button, render) {
  const type = button.dataset.req;
  const { kind, id, index } = button.dataset;
  if (type === 'pick' || type === 'remove') {
    const form = button.closest('#create-form');
    const materials = creationDraft(form);
    if (type === 'pick') {
      if (kind === 'screenshot') {
        const screenshots = materials.screenshot || [];
        const sample = sampleMaterials.screenshot.find(file => !screenshots.some(attached => attached.name === file.name));
        if (!sample) { toast('演示中的截图样例已添加完。'); return; }
        materials.screenshot = [...screenshots,structuredClone(sample)];
      } else {
        materials[kind] = structuredClone(sampleMaterials[kind]);
      }
    } else if (kind === 'screenshot') {
      const screenshots = materials.screenshot || [];
      const index = Number(button.dataset.index);
      const remaining = screenshots.filter((_,fileIndex) => fileIndex !== index);
      if (remaining.length) materials.screenshot = remaining;
      else delete materials.screenshot;
    } else {
      delete materials[kind];
    }
    refreshMaterials(form);
    return;
  }
  const review = state.requirementImport;
  const page = selectedReferencePage(review);
  const question = review.questions.find(entry => entry.id === id);
  switch (type) {
    case 'locate':
      state.tab = '需求文档';
      state.section = question.section;
      if (state.panelLayout === 'hidden') state.panelLayout = 'split';
      review.focus = question.item;
      refreshReview(render, review.focus);
      return;
    case 'close': {
      const returnFocus = review.modal?.returnFocus;
      review.modal = null;
      refreshReview(render, null, returnFocus);
      return;
    }
    case 'question':
      state.tab = '需求文档';
      state.section = question.section;
      review.focus = question.item;
      if (state.panelLayout === 'hidden') state.panelLayout = 'split';
      refreshReview(render, question.item);
      return;
    case 'source':
      state.tab = '需求材料';
      review.sourceKind = kind;
      refreshReview(render);
      return;
    case 'select-screenshot':
      review.sourceKind = 'screenshot';
      review.sourceScreenshotIndex = Number(index) || 0;
      refreshReview(render);
      return;
    case 'edit':
      review.inlineEdit = {type:'item',section:state.section,id};
      break;
    case 'edit-operation':
      review.inlineEdit = {type:'operation',section:state.section,id,index:Number(index)};
      break;
    case 'add-operation':
      review.inlineEdit = {type:'operation-add',section:state.section,id};
      break;
    case 'inline-add':
      review.inlineEdit = {type:'add',section:state.section};
      break;
    case 'cancel-inline-edit':
      review.inlineEdit = null;
      refreshReview(render);
      return;
    case 'revise-current':
      review.revisionTargetQuestion = id;
      review.revisionDraft = '';
      state.forceConversationBottom = true;
      refreshReview(render);
      document.querySelector('#message')?.focus();
      return;
    case 'cancel-revision':
      review.revisionTargetQuestion = '';
      review.revisionDraft = '';
      refreshReview(render);
      return;
    case 'add':
    case 'preview-reference':
      review.modal = {
        type:type === 'preview-reference' ? 'reference' : type, kind, id, index,
        section:requirementSections.find(section => section.id === state.section)?.id || '概览',
        returnFocus:`[data-req="${type}"]${id ? `[data-id="${id}"]` : ''}${kind ? `[data-kind="${kind}"]` : ''}`
      };
      break;
    case 'page': review.pageId = id; break;
    case 'bind-html': review.references[page.id] = {kind:'html',name:review.materials.html.name}; break;
    case 'bind-screenshot': review.references[page.id] = screenshotReference(review.materials.screenshot || []); break;
    case 'remove-reference': delete review.references[page.id]; break;
    case 'screenshot': {
      const targetPage = id ? review.sections['页面'].find(item => item.id === id) : page;
      const screenshots = review.materials.screenshot || [];
      if (targetPage) review.references[targetPage.id] = screenshots.length
        ? screenshotReference(screenshots)
        : {kind:'screenshot',name:`${targetPage.title}参考截图.png`,count:1};
      break;
    }
    case 'generate':
    case 'generate-page': {
      const targetPage = type === 'generate-page'
        ? review.sections['页面'].find(item => item.id === id)
        : page;
      if (!targetPage) return;
      review.uiDesignMessages ||= [];
      review.uiDesignMessages.push({
        request:review.generated[targetPage.id] ? `重新生成${targetPage.title} UI 设计稿` : `生成${targetPage.title} UI 设计稿`,
        reply:`产品 Agent 已生成${targetPage.title}高保真设计稿，可在右侧查看。`
      });
      review.generated[targetPage.id] = true;
      state.uiGenerated = Object.values(review.generated).some(Boolean);
      state.uiSkipped = false;
      state.uiVariant++;
      state.forceConversationBottom = true;
      break;
    }
    default: return;
  }
  refreshReview(render);
}

// 将材料取舍或人工编辑就地应用到待确认需求，保存不会推进阶段。
export function handleRequirementSubmit(form, render) {
  const review = state.requirementImport;
  const modal = review.modal;
  const values = new FormData(form);
  const error = form.querySelector('.req-form-error');
  // 将缺失字段提示留在当前表单里。
  function reject(message) {
    error.textContent = message;
    error.hidden = false;
  }
  let focused;
  if (modal.type === 'question') {
    const question = review.questions.find(entry => entry.id === modal.id);
    const decision = values.get('decision');
    const choice = question.options.find(option => option.value === decision);
    const text = choice?.body || String(values.get('custom') || '').trim();
    if (!text) return reject('请填写确认后的需求。');
    state.section = question.section;
    const item = review.sections[state.section].find(entry => entry.id === question.item);
    Object.assign(item, {body:text,source:choice?.source,manual:!choice?.source});
    review.answers[question.id] = decision;
    focused = item.id;
  } else {
    const title = String(values.get('title') || '').trim();
    const body = String(values.get('body') || '').trim();
    if (!title || !body) return reject('请填写名称和说明。');
    const items = review.sections[modal.section];
    state.section = modal.section;
    const item = items.find(entry => entry.id === modal.id);
    if (modal.type === 'add') {
      focused = `manual-${review.nextId++}`;
      const fields = modal.section === '页面' ? {operations:[]} : {};
      items.push({id:focused,title,body,manual:true,...fields});
    } else {
      focused = item.id;
      if (modal.type === 'edit') {
        const question = review.questions.find(entry => entry.item === item.id);
        if (question && body !== item.body) {
          review.answers[question.id] = 'custom';
        }
        Object.assign(item, {title,body,manual:true});
      } else {
        const operation = {title,body};
        if (modal.type === 'edit-operation') item.operations[Number(modal.index)] = operation;
        else item.operations.push(operation);
        item.manual = true;
      }
    }
  }
  state.tab = '需求文档';
  if (state.panelLayout === 'hidden') state.panelLayout = 'split';
  review.modal = null;
  review.focus = focused;
  refreshReview(render, focused);
  toast(modal.type === 'question' ? '已应用到需求文档' : '需求已保存');
}

// 直接在需求条目原位保存编辑内容，并把待澄清的答案带回左侧对话。
export function saveInlineRequirementEdit(form, render) {
  const review = state.requirementImport;
  const edit = review.inlineEdit;
  const values = new FormData(form);
  const title = String(values.get('title') || '').trim();
  const body = String(values.get('body') || '').trim();
  const error = form.querySelector('.req-form-error');
  if (!title || !body) {
    error.textContent = '请填写名称和需求说明。';
    error.hidden = false;
    return;
  }
  const section = edit.section;
  const items = review.sections[section];
  let item;
  if (edit.type === 'operation' || edit.type === 'operation-add') {
    item = items.find(entry => entry.id === edit.id);
    if (!item) return;
    item.operations ||= [];
    if (edit.type === 'operation-add') item.operations.push({title,body});
    else item.operations[Number(edit.index)] = {title,body};
    item.manual = true;
  } else if (edit.type === 'add') {
    const id = `manual-${review.nextId++}`;
    item = {id,title,body,manual:true,...(section === '页面' ? {operations:[]} : {})};
    items.push(item);
  } else {
    item = items.find(entry => entry.id === edit.id);
    if (!item) return;
    Object.assign(item,{title,body,manual:true,aiRevised:false});
  }
  const openQuestion = review.questions.find(question =>
    question.section === section && question.item === item.id && !review.answers[question.id]
  );
  if (openQuestion) {
    review.answerDrafts[openQuestion.id] = {decision:'custom',custom:body};
  }
  review.inlineEdit = null;
  state.tab = '需求文档';
  state.section = section;
  if (state.panelLayout === 'hidden') state.panelLayout = 'split';
  review.focus = item.id;
  refreshReview(render,item.id);
  toast(openQuestion ? '已修改，请在对话中确认' : '需求文档已更新');
}

// 让工作台现有输入框也能补充导入需求，或记录当前页面的设计调整。
export function addImportedConversationNote(text, render) {
  const review = state.requirementImport;
  if (!state.designStep && review.revisionTargetQuestion) {
    reviseRequirementWithAgent(review, text, render);
    return;
  }
  if (state.designStep) {
    const page = selectedReferencePage(review);
    if (!page) { toast('请先在需求文档中添加页面。'); return; }
    review.generated[page.id] = text;
    review.uiDesignMessages ||= [];
    review.uiDesignMessages.push({request:text,reply:'我已根据你的修改意见更新门户首页设计稿，右侧已显示本次调整。'});
    state.uiGenerated = true;
    state.uiSkipped = false;
    state.tab = 'UI设计稿';
    state.forceConversationBottom = true;
    refreshReview(render);
    return;
  }
  const id = `manual-${review.nextId++}`;
  review.sections['概览'].push({id,title:'补充说明',body:text,manual:true});
  review.conversationMessages ||= [];
  review.conversationMessages.push({request:text,reply:'我已把这条补充放入需求文档草稿，请在右侧核对。'});
  state.tab = '需求文档';
  state.section = '概览';
  if (state.panelLayout === 'hidden') state.panelLayout = 'split';
  review.focus = id;
  state.forceConversationBottom = true;
  refreshReview(render, id);
  toast('已补充到需求文档');
}

// 演示 Agent 按卡片内的修改请求更新当前需求，并生成待确认建议。
function reviseRequirementWithAgent(review, request, render) {
  const question = review.questions.find(item => item.id === review.revisionTargetQuestion);
  const item = question && review.sections[question.section].find(entry => entry.id === question.item);
  if (!question || !item) { toast('当前需求已变化，请重新发起修改。'); return; }
  const instruction = request.trim();
  if (!instruction) { toast('请描述要调整的需求。'); return; }
  const text = agentRequirementSuggestion(question, instruction);
  question.options = question.options.filter(option => option.value !== 'agent-revision');
  question.options.push({
    value:'agent-revision',
    label:'采用产品 Agent 的修改建议',
    body:text,
    origin:'agent'
  });
  question.context = '产品 Agent 已结合你的补充说明整理出一条候选需求，请选择是否采用。';
  Object.assign(item,{body:text,manual:false,aiRevised:true});
  review.answerDrafts[question.id] = {decision:'agent-revision'};
  review.revisionMessages ||= [];
  review.revisionMessages.push({
    questionId:question.id,
    request:instruction,
    reply:`我把你的意思整理成了：“${text}”请在问题卡中核对并选择是否采用。`
  });
  review.revisionTargetQuestion = '';
  state.section = question.section;
  state.tab = '需求文档';
  if (state.panelLayout === 'hidden') state.panelLayout = 'split';
  review.focus = item.id;
  state.forceConversationBottom = true;
  refreshReview(render,item.id);
  toast('产品 Agent 已调整需求草稿。');
}

// 将示例修改意见整理成与当前澄清问题对应的候选需求表述。
function agentRequirementSuggestion(question, instruction) {
  const text = instruction.replace(/[。.!！?？\s]+$/u,'');
  if (question.id === 'empty-list') {
    if (/隐藏|不展示|不显示|移除/u.test(text)) return '新闻板块没有资讯时，首页隐藏该板块。';
    if (/暂|保留|显示/u.test(text)) return '新闻板块没有资讯时，保留该板块，并显示「暂无资讯」。';
  }
  if (question.id === 'order-conflict') {
    if (/录入|原型顺序|添加顺序/u.test(text)) return '每个新闻板块内，新闻按录入顺序排列。';
    if (/发布|日期|时间|最新|新到旧/u.test(text)) return '每个新闻板块内，新闻按发布日期从新到旧排列。';
  }
  return text.endsWith('。') ? text : `${text}。`;
}

// 按文档修改意见生成候选条目，供右侧需求文档核对。
export function reviseImportedRequirementDocument(review, instruction) {
  const request = instruction.trim();
  if (!request) return;
  const section = documentRevisionSection(request);
  const items = review.sections[section];
  const target = documentRevisionTarget(items, request);
  const body = documentRevisionBody(target, request);
  let item = target;
  if (item) {
    Object.assign(item,{body,manual:false,aiRevised:true});
  } else {
    item = {id:`manual-${review.nextId++}`,title:'补充需求',body,aiRevised:true};
    items.push(item);
  }
  review.documentRevisionMessages ||= [];
  review.documentRevisionMessages.push({
    request,
    reply:`我已按意见更新“${item.title}”草稿，请在右侧核对后确认需求文档。`
  });
  state.revisionEditing = '';
  state.requirementFeedback = '';
  state.section = section;
  state.tab = '需求文档';
  if (state.panelLayout === 'hidden') state.panelLayout = 'split';
  review.focus = item.id;
  state.forceConversationBottom = true;
  toast('产品 Agent 已更新需求文档草稿。');
}

// 根据修改意见中的业务主题选择需求文档栏目。
function documentRevisionSection(request) {
  if (/排序|顺序|规则|新闻|资讯|空板块/u.test(request)) return '业务流程与规则';
  if (/权限|角色|访客|员工|登录|访问/u.test(request)) return '角色与权限';
  if (/页面|首页|标题|摘要|按钮|列表|导航|显示|布局/u.test(request)) return '页面';
  return '概览';
}

// 优先把常见的规则修改意见对应到已有需求条目。
function documentRevisionTarget(items, request) {
  if (/排序|顺序/u.test(request)) return items.find(item => item.id === 'ordering');
  if (/无新闻|没有新闻|无资讯|没有资讯|空板块/u.test(request)) return items.find(item => item.id === 'empty');
  if (/权限|角色|访客|员工|登录|访问/u.test(request)) return items.find(item => item.id === 'reader');
  if (/页面|首页|标题|摘要|按钮|列表|导航|布局/u.test(request)) return items.find(item => item.id === 'home');
  return undefined;
}

// 为演示案例生成简短的需求表述，普通反馈保留为待审阅补充内容。
function documentRevisionBody(target, request) {
  if (target?.id === 'ordering') {
    if (/录入|添加|原型顺序/u.test(request)) return '每个新闻板块内，新闻按录入顺序排列。';
    if (/发布日期|日期|时间|最新|从新到旧/u.test(request)) return '每个新闻板块内，新闻按发布日期从新到旧排列。';
  }
  if (target?.id === 'empty') {
    if (/隐藏|不显示|不展示|移除/u.test(request)) return '新闻板块没有资讯时，首页隐藏该板块。';
    if (/保留|显示|暂无/u.test(request)) return '新闻板块没有资讯时，保留该板块，并显示「暂无资讯」。';
  }
  if (target?.id === 'reader') {
    if (/仅.*员工|只有员工|员工才/u.test(request)) return '仅分行员工可浏览门户新闻。';
    if (/访客|公开|员工和访客/u.test(request)) return '分行员工和访客均可浏览门户新闻。';
  }
  const change = request.match(/(?:调整为|修改为|改为|改成|设为)\s*(.+)$/u)?.[1] || request;
  const text = change.replace(/^(请|麻烦|帮我|请帮我)\s*/u,'').trim();
  if (target?.id === 'ordering') return `每个新闻板块内，新闻排序规则调整为：${/[。！？!?]$/u.test(text) ? text : `${text}。`}`;
  if (target?.id === 'empty') return `新闻板块无资讯时，${/[。！？!?]$/u.test(text) ? text : `${text}。`}`;
  if (target?.id === 'home' && text && !target.body.includes(text)) return `${target.body}\n${text.endsWith('。') ? text : `${text}。`}`;
  return /[。！？!?]$/u.test(text) ? text : `${text}。`;
}
