import { state, safe } from '../state.js';
import { icon } from '../components/icons.js';
import { artifactName } from '../data/artifacts.js';
import { chatMessages, requirementChat, unresolvedCount } from '../components/requirement-review.js';
import { mappingDrawerContent } from './video-development.js';
import { contractChat } from './contract-design.js';

const roles = ['产品', '规划', '研发', '测试', '审查', '验收'];

// 对话抽屉在不同产物与阶段下的 Agent 角色与输入提示。
function chatContext(key) {
  const kind = key.slice(0, key.indexOf(':'));
  if (kind === 'contract') return {agent:1, placeholder:'输入消息…'};
  if (key === 'doc:requirement') return { agent: 0, placeholder: '描述你想调整的需求，例如修改规则、补充页面或权限…' };
  if (key === 'doc:technical' && state.dataJourney?.stage === 'inventory-review') return { agent: 1, placeholder: '描述要调整的页面和接口，多项修改可分行填写。' };
  if (key === 'doc:technical') return { agent: 1, placeholder: '描述要调整的架构、页面绑定或数据表设计…' };
  if (kind === 'page') return state.phase === 0 || state.paneView === 'design'
    ? { agent: 0, placeholder: '描述要调整的设计稿，例如：概览页改成卡片布局' }
    : { agent: 2, placeholder: '描述你想微调的页面，例如修改文案、样式或交互逻辑…' };
  return { agent: 2, placeholder: '描述你想微调的接口，例如调整参数、返回字段或处理逻辑…' };
}

// 修改对话抽屉的内容：当前产物标识、消息列表和输入框；需求文档草稿期间显示澄清问题卡。
function chatDrawer(key) {
  const context = chatContext(key);
  const review = state.requirementImport;
  const clarifying = key === 'doc:requirement' && Boolean(review) && state.phase === 0;
  const question = clarifying && review.revisionTargetQuestion ? review.questions.find(item => item.id === review.revisionTargetQuestion) : null;
  const contract = key.startsWith('contract:') ? contractChat(key) : null;
  const messages = clarifying ? requirementChat() : chatMessages(state.chats[key] || [], context.agent) + (contract?.card || '');
  const empty = messages ? '' : `<div class="drawer-empty">${icon('history')}<h2>描述这个产物的需求</h2><p>可以说要实现什么，<br>或者哪里需要调整。</p></div>`;
  const contextBar = `<div class="drawer-context">${icon('history')}<div><strong>${safe(artifactName(state, key))}</strong><small>${roles[context.agent]} Agent${clarifying && unresolvedCount() ? ` · ${unresolvedCount()} 项待澄清` : ''}</small></div></div>`;
  const revision = question ? `<div class="req-revision-context"><span>正在调整：${safe(question.title)}</span><button type="button" class="req-link" data-req="cancel-revision">取消</button></div>` : '';
  const toggle = !contract && state.phase >= 2 && state.paneView !== 'design' ? '<label class="switch" title="开启后会先整理澄清后的需求和修改范围，确认后才开始改代码"><input type="checkbox" id="clarify-first"' + (state.clarifyFirst ? ' checked' : '') + '><i></i>先澄清后开发</label>' : '';
  const disabled = contract?.disabled ? ' disabled' : '';
  const draft = question ? review.revisionDraft || '' : contract?.draft || '';
  const composer = `<form id="chat-form" class="drawer-composer">${revision}<textarea id="message" rows="3" aria-label="消息" placeholder="${safe(context.placeholder)}"${disabled}>${safe(draft)}</textarea><div class="composer-row"><span class="composer-add" aria-hidden="true">＋</span>${toggle}<button aria-label="${question ? '发送修改意见' : '发送'}"${disabled}>➤</button></div></form>`;
  return `${contextBar}${messages ? `<div class="drawer-messages">${messages}</div>` : ''}${empty}${composer}`;
}

// 右侧抽屉跟随当前产物：修改对话，或开发阶段的字段映射。
export function artifactDrawer() {
  const drawer = state.drawer;
  if (!drawer) return '';
  const close = '<button type="button" class="drawer-close" data-close-drawer aria-label="关闭抽屉">×</button>';
  if (drawer.type === 'chat') {
    const title = drawer.key.startsWith('contract:') ? 'API 契约' : artifactName(state, drawer.key);
    return `<aside class="artifact-drawer" aria-label="修改对话"><div class="drawer-head"><strong>修改：${safe(title)}</strong>${close}</div><div class="chat-body">${chatDrawer(drawer.key)}</div></aside>`;
  }
  return `<aside class="artifact-drawer" aria-label="字段映射"><div class="drawer-head"><strong>字段映射</strong>${close}</div><div class="drawer-body" data-keep-scroll="drawer:mapping:${safe(drawer.key)}">${mappingDrawerContent()}</div></aside>`;
}
