import { state } from './state.js';
import { screenshotReference } from './data/requirement-import.js';
import { chooseMaterial } from './creation-materials.js';
import { docKey } from './components/requirement-review.js';
import { addChat, generatePageDesign } from './data/artifacts.js';
import { toast } from './components/feedback.js';

// 分派需求文档里的条目编辑、来源跳转、澄清和视觉参考操作。
export function handleRequirementClick(button, render) {
  const type = button.dataset.req;
  const { kind, id, index } = button.dataset;
  const review = state.requirementImport;
  if (!review) return;
  switch (type) {
    // 来源链接跳到对应的需求材料，方便核对提取内容的出处。
    case 'source': state.artifact = `material:${kind}:0`; state.drawer = null; break;
    case 'select-screenshot':
      review.sourceScreenshotIndex = Number(index) || 0;
      state.artifact = `material:screenshot:${review.sourceScreenshotIndex}`;
      break;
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
      break;
    // 针对当前问题发起修改：打开需求文档的对话抽屉，并把输入定位到这道问题。
    case 'revise-current':
      review.revisionTargetQuestion = id;
      review.revisionDraft = '';
      state.drawer = { type:'chat', key:docKey };
      render();
      document.querySelector('#message')?.focus();
      return;
    case 'cancel-revision':
      review.revisionTargetQuestion = '';
      review.revisionDraft = '';
      break;
    case 'page': state.artifact = `page:${id}`; state.paneView = ''; state.drawer = null; break;
    case 'bind-screenshot': {
      const targetPage = review.sections['页面'].find(item => item.id === id);
      if (targetPage) review.references[targetPage.id] = screenshotReference(review.materials.screenshot || []);
      break;
    }
    case 'screenshot': {
      chooseMaterial('screenshot', files => {
        if (state.requirementImport !== review) return;
        review.materials.screenshot = [...(review.materials.screenshot || []),...files];
        review.references[id] = screenshotReference(review.materials.screenshot);
        render();
      });
      return;
    }
    case 'generate-page': {
      // 设计阶段为导入需求的页面生成设计稿，生成记录与跳过状态的规则和其他入口共用。
      const targetPage = review.sections['页面'].find(item => item.id === id);
      if (!targetPage) return;
      generatePageDesign(state, { id: targetPage.id, name: targetPage.title });
      state.artifact = `page:${id}`; state.paneView = ''; state.drawer = null;
      break;
    }
    default: return;
  }
  render();
}

// 直接在需求条目原位保存编辑内容；条目还有待澄清的问题时，回到对话里确认。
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
    state.drawer = { type:'chat', key:docKey };
  }
  review.inlineEdit = null;
  state.section = section;
  state.focusItem = item.id;
  review.focus = item.id;
  render();
  toast(openQuestion ? '已修改，请在对话中确认' : '需求文档已更新');
}

// 让产品 Agent 按用户的补充说明调整当前澄清问题对应的需求，并生成待确认的候选选项。
export function reviseRequirementWithAgent(review, instruction) {
  const question = review.questions.find(item => item.id === review.revisionTargetQuestion);
  const item = question && review.sections[question.section].find(entry => entry.id === question.item);
  if (!question || !item) { toast('当前需求已变化，请重新发起修改。'); return false; }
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
  review.revisionTargetQuestion = '';
  state.section = question.section;
  state.focusItem = item.id;
  review.focus = item.id;
  addChat(state, docKey,
    { role:'user', text:instruction, questionId:question.id },
    { role:'agent', text:`我把你的意思整理成了：“${text}”请在问题卡中核对并选择是否采用。`, questionId:question.id });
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

// 按文档修改意见更新对应的需求条目，并把这次往返记入需求文档的对话。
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
  state.section = section;
  state.focusItem = item.id;
  review.focus = item.id;
  addChat(state, docKey,
    { role:'user', text:request },
    { role:'agent', text:`我已按意见更新“${item.title}”草稿，请在文档中核对后确认。` });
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
  if (state.isDemo && target?.id === 'ordering') {
    if (/录入|添加|原型顺序/u.test(request)) return '每个新闻板块内，新闻按录入顺序排列。';
    if (/发布日期|日期|时间|最新|从新到旧/u.test(request)) return '每个新闻板块内，新闻按发布日期从新到旧排列。';
  }
  if (state.isDemo && target?.id === 'empty') {
    if (/隐藏|不显示|不展示|移除/u.test(request)) return '新闻板块没有资讯时，首页隐藏该板块。';
    if (/保留|显示|暂无/u.test(request)) return '新闻板块没有资讯时，保留该板块，并显示「暂无资讯」。';
  }
  if (state.isDemo && target?.id === 'reader') {
    if (/仅.*员工|只有员工|员工才/u.test(request)) return '仅分行员工可浏览门户新闻。';
    if (/访客|公开|员工和访客/u.test(request)) return '分行员工和访客均可浏览门户新闻。';
  }
  const change = request.match(/(?:调整为|修改为|改为|改成|设为)\s*(.+)$/u)?.[1] || request;
  const text = change.replace(/^(请|麻烦|帮我|请帮我)\s*/u,'').trim();
  if (state.isDemo && target?.id === 'ordering') return `每个新闻板块内，新闻排序规则调整为：${/[。！？!?]$/u.test(text) ? text : `${text}。`}`;
  if (state.isDemo && target?.id === 'empty') return `新闻板块无资讯时，${/[。！？!?]$/u.test(text) ? text : `${text}。`}`;
  if (target?.id === 'home' && text && !target.body.includes(text)) return `${target.body}\n${text.endsWith('。') ? text : `${text}。`}`;
  return /[。！？!?]$/u.test(text) ? text : `${text}。`;
}
