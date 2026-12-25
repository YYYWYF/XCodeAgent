import { state, safe } from './state.js';
import { addChat, artifactByKey, chatTitles } from './data/artifacts.js';
import { buildContract, contractContext } from './data/data-journey.js';
import { action } from './components/video-common.js';
import { toast } from './components/feedback.js';

// 示例只填入输入框，保留用户编辑和主动发送的机会。
export function examplePrompts(key) {
  if (!state.isDemo || state.reached < 2) return '';
  const examples = {
    'design:home':['加粗新闻标题','新闻列表支持置顶'],
    'api:news-list':['修复查询超时时的异常处理','每页默认返回 20 条'],
    'contract:news-list':['每页默认返回 20 条','新闻列表支持置顶']
  };
  return (examples[key] || []).map(text => action(text,'revision-example','class="req-link"')).join('');
}

// 只在开发后的详情中演示意图分流，正式业务规则交给产品 Agent 审阅。
export function proposeRevision(key,text) {
  if (key === 'doc:requirement' && state.revisionReview) {
    const review = state.revisionReview;
    review.after = review.before + text;
    state.section = '页面';
    state.focusItem = review.itemId;
    addChat(state,key,{role:'user',text},{role:'agent',text:'已替换拟补充的规则，请核对文档中的标记。'});
    return true;
  }
  const [kind] = key.split(':');
  if (!chatTitles[kind]) return false;
  if (state.revisionPrompts[key]) return true;
  const business = /置顶|业务规则|需求文档|新增功能|权限|排序规则|支持.{0,8}(搜索|筛选|导出|审批)|增加.{0,6}功能/.test(text);
  const upstream = business || /设计稿|契约|每页.*条|新增字段|增加返回字段|数据来源|修改需求|调整需求/.test(text);
  // 页面修改只处理前端实现，不创建跨产物的转交卡片。
  if (kind === 'page') {
    if (!upstream || /样式|字体|字号|颜色|间距|对齐|按钮位置|显示异常/.test(text)) return false;
    addChat(state,key,{role:'user',text},{role:'agent',text:'这里仅处理前端页面的样式、交互和显示问题。'});
    return true;
  }
  const artifact = artifactByKey(state,key);
  const pageId = artifact.pageId || artifact.id;
  let target = key;
  if (kind === 'api') {
    if (!upstream) return false;
    target = 'contract:' + artifact.id;
  } else if (business) target = 'doc:requirement';
  const product = target === 'doc:requirement';
  const label = chatTitles[target.split(':')[0]];
  const title = product ? '需要调整需求文档' : target !== key ? '需要调整' + label : '确认修改' + label;
  const reason = product ? '这项调整涉及业务规则。请在设计阶段审阅「' + artifactNameForPage(pageId) + '」的需求变更。'
    : target !== key ? '当前对话只修改' + chatTitles[kind] + '实现。可将原意见带到' + label + '继续处理。'
    : '修改后需核对' + (kind === 'design' ? '页面实现。' : '接口调用及字段映射。');
  const submit = product ? (kind === 'design' ? '审阅需求变更' : '转交产品 Agent')
    : target !== key ? '前往 ' + label : '确认修改';
  state.revisionPrompts[key] = {key,target,text,pageId,title,submit,phase:state.phase};
  addChat(state,key,{role:'user',text},{role:'agent',text:reason});
  return true;
}

// 通过规划页面定位需求条目，避免用接口名称匹配页面。
function artifactNameForPage(id) {
  return state.dataJourney.pages.find(page => page.id === id)?.name || '当前页面';
}

// 只给当前产物展示待处理操作，旧会话保留消息记录。
export function revisionCard(key) {
  const prompt = state.revisionPrompts[key];
  if (!prompt) return '';
  return `<article class="req-agent-question-card"><h3>${safe(prompt.title)}</h3>
    <div class="req-clarification-actions">${action('取消','revision-cancel')}${action(prompt.submit,'revision-confirm','class="primary"')}</div></article>`;
}

// 在完整需求文档内标记增补，确认之前不改动原始正文。
function reviewRequirement(prompt,nav) {
  if (state.revisionReview) return toast('请先处理需求文档中待确认的变更。');
  const item = state.requirementImport?.sections['页面']?.find(entry => entry.id === prompt.pageId);
  if (!item) return toast('未找到对应的页面需求。');
  const rule = /支持置顶|增加置顶/.test(prompt.text)
    ? '置顶新闻优先展示，同一优先级沿用原排序规则。' : prompt.text;
  state.revisionReview = {...prompt,itemId:item.id,before:item.body,after:item.body + rule,
    resource:artifactByKey(state,prompt.key).name,evidence:prompt.text};
  delete state.revisionPrompts[prompt.key];
  nav.enterPhase(0);
  nav.selectArtifact('doc:requirement');
  state.treeCollapsed.docs = false;
  state.section = '页面';
  state.focusItem = item.id;
  addChat(state,'doc:requirement',{role:'user',text:prompt.text},{role:'agent',text:'已在页面需求中标出拟补充的规则，请核对。'});
  state.drawer = {type:'chat',key:'doc:requirement'};
}

// 已确认的契约及其对应的配置结果保持一致，演示分页时复用生成逻辑。
function applyRevision(prompt) {
  const {key,text} = prompt;
  const artifact = artifactByKey(state,key);
  if (key.startsWith('design:')) {
    const result = state.designResults[artifact.id];
    result.feedback = text;
    if (/加粗.*标题|标题.*加粗/.test(text)) result.boldTitle = true;
  } else {
    const journey = state.dataJourney;
    const binding = journey.confirmed.bindings.find(entry => entry.id === artifact.id);
    const context = contractContext(state,artifact);
    const instruction = [binding.instruction,text].filter(Boolean).join('\n');
    const updated = buildContract(state,context,instruction);
    Object.assign(binding,updated);
    Object.assign(context.row.design,{instruction,result:structuredClone(binding),signature:context.signature});
  }
  addChat(state,key,{role:'agent',text:'已更新' + chatTitles[key.split(':')[0]] + '，请核对修改结果。'});
}

// 变更确认或取消后回到发起产物，避免阶段回看改变原来的返回目标。
function finishReview(approved,nav) {
  const review = state.revisionReview;
  if (!review) return;
  if (approved) {
    const item = state.requirementImport.sections['页面'].find(entry => entry.id === review.itemId);
    item.body = review.after;
    item.aiRevised = true;
  }
  const text = approved ? '需求文档已更新，请核对相关设计稿和 API 契约。' : '已取消需求变更。';
  addChat(state,'doc:requirement',{role:'agent',text});
  addChat(state,review.key,{role:'agent',text});
  state.revisionReview = null;
  nav.enterPhase(review.phase);
  nav.openDrawer('chat',review.key);
}

// 显式转交才把原意见送入目标会话，父子产物各自保留独立历史。
export function handleRevisionAction(name,button,nav) {
  if (name === 'revision-example') {
    const input = document.querySelector('#message');
    input.value = button.textContent;
    input.focus();
    return;
  }
  const key = state.drawer?.key;
  const prompt = state.revisionPrompts[key];
  if (name === 'revision-approve' || name === 'revision-discard') {
    finishReview(name === 'revision-approve',nav);
  } else if (prompt && name === 'revision-cancel') {
    delete state.revisionPrompts[key];
    addChat(state,key,{role:'agent',text:'已取消本次修改。'});
  } else if (prompt && name === 'revision-confirm') {
    if (prompt.target === 'doc:requirement') reviewRequirement(prompt,nav);
    else {
      delete state.revisionPrompts[key];
      if (prompt.target === key) applyRevision(prompt);
      else {
        nav.openDrawer('chat',prompt.target);
        proposeRevision(prompt.target,prompt.text);
      }
    }
  }
  nav.render();
}
