import { state, safe } from '../state.js';
import { action, aiEditButton, chatButton } from './video-common.js';
import { progressStrip } from './artifact-detail.js';
import { designReady, designState, stagePages } from '../data/artifacts.js';
import { unresolvedCount } from './requirement-review.js';

// 设计阶段各步共用的读数：是否交付前端、页面总数、已生成和已跳过设计稿的页面数。
function designCounts() {
  const pages = stagePages(state);
  const stateOf = page => designState(state, page);
  return {
    frontend: state.dataJourney?.config.frontend !== false,
    total: pages.length,
    designed: pages.filter(page => ['done', 'adjusted'].includes(stateOf(page))).length,
    skipped: pages.filter(page => stateOf(page) === 'skipped').length
  };
}

// 设计阶段的步骤：需求文档、UI 设计稿、进入计划阶段；不生成前端的应用没有 UI 设计这一步。
// 业务同学在这里完成需求和设计，再交给技术同学，所以最后一步是交接而不是新的产物。
export function designSteps() {
  const { frontend, total, designed } = designCounts();
  const confirmed = Boolean(state.designStep);
  const ready = designReady(state);
  const pending = unresolvedCount();
  return [
    { name: '需求文档', caption: '澄清并确认需求', state: confirmed ? 'done' : 'active', label: confirmed ? '已确认' : pending ? `待澄清 ${pending}` : '待确认' },
    ...(frontend ? [{
      name: 'UI 设计稿', caption: '为页面生成设计稿，可跳过',
      state: !confirmed ? 'pending' : ready ? 'done' : 'active',
      // 需求文档回到草稿时已生成的设计稿保留，这里照实显示已生成几页，与产物表一致。
      label: !confirmed ? (designed ? `已生成 ${designed} / ${total}` : '未开始') : ready && !designed ? '已跳过' : `已生成 ${designed} / ${total}`
    }] : []),
    {
      name: '进入计划阶段', caption: frontend ? '需求文档与设计稿交给技术同学' : '需求文档交给技术同学',
      state: ready && confirmed ? (state.reached > 0 ? 'done' : 'active') : 'pending',
      label: !confirmed || !ready ? '未开始' : state.reached > 0 ? '已进入' : '待进入'
    }
  ];
}

// 阶段概览和需求文档共用顶部操作，清单内的对话只针对当前设计稿。
export function designHeaderActions() {
  if (!state.designStep) return unresolvedCount()
    ? chatButton('去澄清 →','doc:requirement','class="primary"')
    : aiEditButton('doc:requirement') + action('确认需求文档','requirement-confirm','class="primary"');
  const pending = stagePages(state).find(page => designState(state,page) === 'none');
  const open = pending ? `<button type="button" class="primary" data-node="page:${safe(pending.id)}">配置设计稿 →</button>` : '';
  return designStepActions() + open;
}

// 设计稿清单与需求文档复用相同的进度条。
export function designProgressStrip() {
  return progressStrip(designSteps());
}

// 回退、当前设计稿对话和下一步操作按固定顺序排列。
export function designStepActions(edit = '') {
  if (!state.designStep) return '<button type="button" data-node="doc:requirement">返回需求文档</button>';
  const tools = action('回到第一步','design-return-to-start') + edit;
  if (designReady(state)) return tools + action('进入计划阶段 →', 'design-next', 'class="primary"');
  const { designed, skipped } = designCounts();
  return tools + action(designed || skipped ? '跳过剩余页面' : '跳过 UI 设计', 'ui-skip');
}
