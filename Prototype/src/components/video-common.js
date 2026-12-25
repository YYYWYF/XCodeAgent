import { state, safe } from '../state.js';

export const roles = ['产品','规划','研发','测试','审查','验收'];

// 按产物对话所属阶段展示对应 Agent。
export function agentHeader(phase = state.phase) {
  const initials = ['P','PM','RD','QA','CR','验'];
  return `<div class="agent-label"><span class="agent-avatar" aria-hidden="true">${initials[phase]}</span><span>${roles[phase]} Agent</span></div>`;
}

// 带动作名称的按钮，extra 用于追加类名或禁用等属性。
export function action(label, name, extra = '') {
  return `<button type="button" data-action="${name}" ${extra}>${label}</button>`;
}

// 打开某个产物修改对话的按钮，key 与产物树节点编号一致。
export function chatButton(label, key, extra = '') {
  return `<button type="button" data-drawer="chat" data-key="${safe(key)}" ${extra}>${label}</button>`;
}

// 所有由 Agent 处理的产物修改使用同一个入口文案。
export function aiEditButton(key) {
  const labels = {page:'AI 修改页面',api:'AI 修改接口',design:'AI 修改设计稿',contract:'AI 修改契约'};
  return chatButton(labels[key.split(':')[0]] || 'AI 对话修改', key);
}

// 对用户输入做安全显示。
export function message(text) { return text ? `<div class="user-message">${safe(text)}</div>` : ''; }
