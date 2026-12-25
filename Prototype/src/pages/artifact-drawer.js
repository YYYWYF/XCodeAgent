import { state, safe } from '../state.js';
import { icon } from '../components/icons.js';
import { artifactName, chatTitles } from '../data/artifacts.js';
import { roles } from '../components/video-common.js';
import { revisionCard, examplePrompts } from '../artifact-revision.js';
import { chatMessages, requirementChat, requirementNextStep, unresolvedCount } from '../components/requirement-review.js';
import { mappingDrawerContent } from './video-development.js';
import { contractChat } from './contract-design.js';


// 对话抽屉在不同产物与阶段下的 Agent 角色与输入提示。
function chatContext(key) {
  const kind = key.slice(0, key.indexOf(':'));
  if (kind === 'contract') return {agent:1, placeholder:state.reached >= 2 ? '描述契约参数、返回字段或业务规则的调整…' : '输入消息…'};
  if (key === 'doc:requirement') return { agent: 0, placeholder: state.revisionReview ? '输入新的业务规则，替换文档中标出的补充内容…' : '描述你想调整的需求，例如修改规则、补充页面或权限…' };
  if (key === 'doc:technical' && state.dataJourney?.stage === 'inventory-review') return { agent: 1, placeholder: '描述要调整的页面和接口，多项修改可分行填写。' };
  if (key === 'doc:technical') return { agent: 1, placeholder: '描述要调整的架构、页面绑定或数据表设计…' };
  if (kind === 'design') return {agent:0, placeholder:'描述设计稿布局、视觉效果或业务需求的调整…'};
  if (kind === 'page') return {agent:2, placeholder:'描述前端页面的样式、交互或显示问题…'};
  return {agent:2, placeholder:'描述接口实现、数据处理或异常处理问题…'};
}

// 修改对话抽屉的内容：当前产物标识、消息列表和输入框；需求文档草稿期间显示澄清问题卡。
function chatDrawer(key) {
  const context = chatContext(key);
  const review = state.requirementImport;
  const clarifying = key === 'doc:requirement' && Boolean(review) && state.phase === 0 && state.reached < 2;
  const question = clarifying && review.revisionTargetQuestion ? review.questions.find(item => item.id === review.revisionTargetQuestion) : null;
  const contract = key.startsWith('contract:') && state.reached < 2 ? contractChat(key) : null;
  const messages = clarifying ? requirementChat() : chatMessages(state.chats[key] || [], context.agent) + (contract?.card || '') + revisionCard(key);
  const summary = clarifying ? requirementNextStep() : contract?.summary || '';
  const empty = messages ? '' : `<div class="drawer-empty">${examplePrompts(key)}</div>`;
  const contextBar = `<div class="drawer-context">${icon('history')}<div><strong>${safe(artifactName(state, key))}</strong><small>${roles[context.agent]} Agent${clarifying && unresolvedCount() ? ` · ${unresolvedCount()} 项待澄清` : ''}</small></div></div>`;
  const revision = question ? `<div class="req-revision-context"><span>正在调整：${safe(question.title)}</span><button type="button" class="req-link" data-req="cancel-revision">取消</button></div>` : '';
  const toggle = context.agent === 2 && state.phase >= 2 ? '<label class="switch" title="开启后会先整理澄清后的需求和修改范围，确认后才开始改代码"><input type="checkbox" id="clarify-first"' + (state.clarifyFirst ? ' checked' : '') + '><i></i>先澄清后开发</label>' : '';
  const disabled = contract?.disabled || state.revisionPrompts[key] ? ' disabled' : '';
  const draft = question ? review.revisionDraft || '' : contract?.draft || '';
  const composer = `<form id="chat-form" class="drawer-composer">${revision}<textarea id="message" rows="3" aria-label="消息" placeholder="${safe(context.placeholder)}"${disabled}>${safe(draft)}</textarea><div class="composer-row"><span class="composer-add" aria-hidden="true">＋</span>${toggle}<button aria-label="${question ? '发送修改意见' : '发送'}"${disabled}>➤</button></div></form>`;
  const historyOnly = key.startsWith('doc:') && state.reached >= 2 && !clarifying && !(key === 'doc:requirement' && state.revisionReview);
  return `${contextBar}${messages ? `<div class="drawer-messages">${messages}</div>` : ''}${empty}${historyOnly ? '' : summary + composer}`;
}

// 右侧抽屉跟随当前产物：修改对话，或开发阶段的字段映射。
export function artifactDrawer() {
  const drawer = state.drawer;
  if (!drawer) return '';
  const close = '<button type="button" class="drawer-close" data-close-drawer aria-label="关闭抽屉">×</button>';
  if (drawer.type === 'chat') {
    const title = chatTitles[drawer.key.split(':')[0]] || artifactName(state, drawer.key);
    return `<aside class="artifact-drawer" aria-label="修改对话"><div class="drawer-head"><strong>修改：${safe(title)}</strong>${close}</div><div class="chat-body">${chatDrawer(drawer.key)}</div></aside>`;
  }
  return `<aside class="artifact-drawer" aria-label="字段映射"><div class="drawer-head"><strong>字段映射</strong>${close}</div><div class="drawer-body" data-keep-scroll="drawer:mapping:${safe(drawer.key)}">${mappingDrawerContent()}</div></aside>`;
}
