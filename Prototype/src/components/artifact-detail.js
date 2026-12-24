import { safe } from '../state.js';
import { icon } from './icons.js';

// 产物详情统一的标题区：面包屑、图标、名称、状态标记、路径与操作按钮；title 与 meta 可传入已转义的行内标记。
export function artifactHeader({ crumbs = [], glyph = 'file', title, tag = '', tone = '', meta = '', actions = '' }) {
  const trail = crumbs.map(crumb => typeof crumb === 'string' ? safe(crumb) : breadcrumbButton(crumb)).join('<span aria-hidden="true"> / </span>');
  return `<header class="artifact-header"><nav class="artifact-crumbs" aria-label="面包屑">${trail}</nav><div class="artifact-title-row"><span class="artifact-icon">${icon(glyph)}</span><div class="artifact-title"><h1>${title}${tag ? `<span class="tag ${tone}">${tag}</span>` : ''}</h1>${meta ? `<p class="artifact-meta">${meta}</p>` : ''}</div><div class="artifact-actions">${actions}</div></div></header>`;
}

// 返回操作沿用各产物的导航规则，面包屑只负责呈现。
function breadcrumbButton({ label, node, action, id }) {
  const target = node ? `data-node="${safe(node)}"` : `data-action="${safe(action)}" data-id="${safe(id)}"`;
  return `<button type="button" class="artifact-crumb-link" aria-label="返回${safe(label)}" ${target}><span aria-hidden="true">←</span>${safe(label)}</button>`;
}

// 带图标和说明文字的详情区块标题；extra 放在右侧，如计数或“停止执行”。
export function sectionHeading(glyph, title, extra = '') {
  return `<div class="section-heading">${icon(glyph)}<h2>${title}</h2>${extra}</div>`;
}

// 步骤条每行最多显示的步骤数，超出后换行。
const STEP_ROW = 6;

// 横向步骤条：设计、规划、开发、测试、审查的进度共用这一种样式，与产物驱动设计稿一致。
// 已完成显示圈选对勾，进行中显示实心圆点，未开始显示空心圆；名称右侧的短线指向下一步的标记，
// 说明文字和状态排在名称下方，读起来是一条有先后的流程，而不是一组并列的选项。
function progressSteps(steps) {
  return steps.map((step, index) => {
    // 换行后行末一步的短线没有指向，不再绘制。
    const rowEnd = (index + 1) % STEP_ROW === 0 && index < steps.length - 1;
    const marker = step.label === '已跳过' ? '–' : step.state === 'done' ? icon('check') : '';
    return `<li class="is-${step.state}${rowEnd ? ' is-row-end' : ''}" aria-current="${step.state === 'active' ? 'step' : 'false'}"><span class="progress-marker" aria-hidden="true">${marker}</span><strong>${safe(step.name)}</strong>${step.caption ? `<p class="progress-caption">${safe(step.caption)}</p>` : ''}${step.label ? `<p class="progress-state">${safe(step.label)}</p>` : ''}</li>`;
  }).join('');
}

// 步骤条列表：接口开发的六步在同一行展示。
function progressList(steps) {
  return `<ol class="progress-steps" style="--steps:${Math.min(steps.length, STEP_ROW)}">${progressSteps(steps)}</ol>`;
}

// 进度卡片：步骤条加可选的“当前步骤”说明；extra 追加类名，供直接排在标题区下方的页面调整外边距。
export function progressCard(steps, block = '', extra = '') {
  return `<div class="progress-card${extra ? ` ${extra}` : ''}">${progressList(steps)}${block}</div>`;
}

// 详情里的进度区块：标题、可选的右侧链接，以及带“当前步骤”说明的进度卡片。
export function progressSection(title, steps, { glyph = 'flow', link = '', block = '' } = {}) {
  return `<section class="artifact-section">${sectionHeading(glyph, title, link)}${progressCard(steps, block)}</section>`;
}

// 不带卡片的步骤条：直接排在标题区下方，当前步骤的操作放在标题区（技术规划、设计阶段的页面详情）。
export function progressStrip(steps) {
  return `<div class="progress-strip">${progressList(steps)}</div>`;
}

// 当前步骤说明：竖线标题配合提示与操作，承接继续、确认等动作。
export function stepBlock(title, body = '', actions = '', current = '') {
  return `<div class="step-block">${current ? `<p class="step-current"><i></i>当前步骤 · ${current}</p>` : ''}<h3>${title}</h3>${body}${actions ? `<div class="step-actions">${actions}</div>` : ''}</div>`;
}

// 两列说明表：左列为项目名（页面用途、主要功能等），右列为内容。
export function specTable(rows) {
  return `<table class="video-table spec-table"><tbody>${rows.map(([label, value]) => `<tr><th scope="row">${label}</th><td>${value}</td></tr>`).join('')}</tbody></table>`;
}

// 两列事实清单：接口契约、数据来源等“名称 - 值”信息。
export function factList(rows) {
  return `<dl class="data-plan-facts">${rows.map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join('')}</dl>`;
}

// 产物内二级视图（设计稿、调试）的顶栏：左侧返回链接，中间标题与状态，右侧操作。
export function subviewHead({ back, backLabel, title, note = '', tag = '', actions = '' }) {
  return `<div class="subview-head"><button type="button" class="back-link" data-node="${safe(back)}">← ${backLabel}</button><strong>${title}</strong>${note ? `<span class="muted">${note}</span>` : ''}${tag ? `<span class="tag">${tag}</span>` : ''}<div class="artifact-actions">${actions}</div></div>`;
}

// 空态提示：产物尚未生成或尚无内容时使用。
export function emptyState(text, actions = '') {
  return `<div class="panel-empty">${text}${actions ? `<div class="step-actions">${actions}</div>` : ''}</div>`;
}

// 标题区下方的下一步提示条（产物开发完成后推荐下一项）：对勾表示当前产物已完成，连接下一步的操作
// 固定在首屏顶部，不会被长内容推到页面底部。text 与 actions 可传入已转义的行内标记。
export function nextBanner(text, actions = '') {
  return `<div class="next-banner"><span>${icon('check')}${text}</span>${actions ? `<span class="actions">${actions}</span>` : ''}</div>`;
}
