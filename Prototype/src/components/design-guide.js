import { state } from '../state.js';
import { action, aiEditButton, chatButton } from './video-common.js';
import { progressCard, progressStrip, stepBlock } from './artifact-detail.js';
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

// 设计阶段当前步骤的说明和操作：需求文档待澄清或待确认时引导澄清和确认；UI 设计稿未就绪时把跳过和生成
// 并排给出，不必先生成才能跳过；就绪后引导进入计划阶段。
export function designStepBlock() {
  const { frontend, total, designed, skipped } = designCounts();
  const pending = unresolvedCount();
  if (!state.designStep) {
    if (pending) return stepBlock(`需求文档还有 ${pending} 个问题待澄清`, '<p>回答后产品 Agent 会更新需求文档，再进入文档确认。</p>', chatButton('去澄清 →', 'doc:requirement', 'class="primary"'), '需求澄清');
    return stepBlock('需求文档待确认', `<p>${frontend ? '确认后继续为页面准备设计稿' : '确认后进入计划阶段'}；也可以先提出修改意见。</p>`, aiEditButton('doc:requirement') + action('确认需求文档', 'requirement-confirm', 'class="primary"'), '需求确认');
  }
  if (frontend && !designReady(state)) {
    // 文案按是否已有页面生成设计稿区分：还没有时说明要做什么，已有部分时说明还剩几页。
    const body = designed
      ? `<p>还有 ${total - designed} 个页面的设计稿未生成；也可以跳过剩余页面的 UI 设计，直接进入计划阶段。</p>`
      : `<p>依据已确认的需求为${total > 1 ? '每个' : ''}页面生成设计稿；也可以跳过 UI 设计，直接进入计划阶段。</p>`;
    // “生成设计稿”直接为还没有设计稿的页面生成并打开预览，不再先跳到页面详情点第二次。
    return stepBlock(`UI 设计稿 ${designed} / ${total}`, body, action('跳过 UI 设计', 'ui-skip') + action('生成设计稿 →', 'design-generate', 'class="primary"'), 'UI 设计稿');
  }
  const title = !frontend ? '需求文档已确认' : skipped && !designed ? '已跳过 UI 设计' : '设计阶段产物已就绪';
  const body = !frontend
    ? '<p>可以进入计划阶段，由技术同学完成技术配置与规划。</p>'
    : skipped
      ? `<p>${designed ? `已生成 ${designed} 个页面的设计稿，其余页面已跳过` : '技术规划将依据已确认的页面需求生成'}，可以进入计划阶段。</p>`
      : '<p>需求文档与 UI 设计稿已完成，可以进入计划阶段。</p>';
  return stepBlock(title, body, action('进入计划阶段 →', 'design-next', 'class="primary"'), '进入计划阶段');
}

// 卡片形态的设计进度：步骤条加当前步骤，直接排在标题区下方，用于阶段概览、确认后的需求文档和产品规划。
export function designGuide() {
  return progressCard(designSteps(), designStepBlock(), 'design-guide');
}

// 只带步骤条的设计进度：页面详情是设计稿的工作区，生成和换一换已在标题区，这里给设计稿预览留出高度。
export function designProgressStrip() {
  return progressStrip(designSteps());
}

// 页面详情标题区里的步骤操作：UI 设计稿未就绪时提供跳过，本页已有设计稿而其他页面还没有时可以直接生成
// 其余页面；就绪后提供进入计划阶段。需求文档尚未确认时，确认操作在需求文档的标题区，这里不重复。
export function designStepActions() {
  if (!state.designStep) return '';
  if (state.dataJourney?.config.frontend === false || designReady(state)) return action('进入计划阶段 →', 'design-next', 'class="primary"');
  const current = stagePages(state).find(page => `page:${page.id}` === state.artifact);
  const { total, designed } = designCounts();
  const rest = current && ['done', 'adjusted'].includes(designState(state, current)) && designed < total
    ? action('生成其余设计稿 →', 'design-generate') : '';
  return rest + action('跳过 UI 设计', 'ui-skip');
}
