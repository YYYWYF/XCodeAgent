import { state, safe } from '../state.js';
import { action, aiEditButton } from '../components/video-common.js';
import { artifactHeader, factList, sectionHeading, specTable, subviewHead } from '../components/artifact-detail.js';
import { designGuide, designProgressStrip } from '../components/design-guide.js';
import { importedRequirementPanel, importedSourcePanel, legacyRequirementPanel, pageDesignPreview, unresolvedCount } from '../components/requirement-review.js';
import { designLabels, designState, pageDescription, pagesListed, stagePages } from '../data/artifacts.js';

const requirementKey = 'doc:requirement';

// 需求文档详情：草稿阶段在抽屉里澄清、在标题区确认；确认后由进度卡片引导生成或跳过设计稿。
export function requirementDocument() {
  const imported = Boolean(state.requirementImport);
  const draft = state.designStep === 0;
  const pending = draft ? unresolvedCount() : 0;
  const tag = draft ? (pending ? `待澄清 ${pending}` : '草稿待确认') : '已确认';
  // 澄清未答完时禁用确认按钮并提示原因：此刻工作流的主导权在右侧澄清对话，答完后再开放确认。
  const confirmExtra = pending ? `class="primary" disabled title="还有 ${pending} 项澄清未完成，请在右侧对话确认"` : 'class="primary"';
  const actions = state.phase !== 0 ? '<span class="tag">只读</span>'
    : aiEditButton(requirementKey)
      + (pending ? `<button type="button" data-drawer="chat" data-key="${requirementKey}">继续澄清（${pending}）</button>` : '')
      + (draft ? action('确认需求文档', 'requirement-confirm', confirmExtra) : '');
  // 设计阶段的进度紧跟标题区：确认前这里就是需求确认的工作区，澄清和确认已在标题区，只放步骤条；
  // 确认后换成带当前步骤的卡片，生成和跳过设计稿的操作都在卡片里。
  const guide = state.phase === 0 ? (draft ? designProgressStrip() : designGuide()) : '';
  const hasMaterials = imported && Object.keys(state.requirementImport.materials).length > 0;
  return `${artifactHeader({ crumbs: ['文档', '需求文档'], glyph: 'file', title: '需求文档', tag, meta: hasMaterials ? 'requirement-spec.md · 含需求材料' : 'requirement-spec.md', actions })}${guide}${imported ? importedRequirementPanel() : legacyRequirementPanel()}`;
}

// 产品规划由需求文档派生：应用目标、交付范围和页面清单，随需求文档一起确认。
export function productDocument() {
  const review = state.requirementImport;
  const config = state.dataJourney?.config || {};
  const imported = Boolean(review);
  const draft = state.designStep === 0 && state.phase === 0;
  const goal = imported
    ? (review.sections['概览'].find(item => !item.manual)?.body || state.description)
    : state.description;
  const access = imported
    ? (review.sections['角色与权限'].find(item => !item.manual)?.body || '待补充')
    : '分行员工、访客：浏览门户新闻；本示例无需登录即可查看。';
  const delivery = [config.frontend !== false && 'PC 端页面', config.backend !== false && '应用后端', config.applicationAgent && '智能体工程'].filter(Boolean).join('、');
  // 页面成为独立产物后才提供入口：设计阶段进入该页面的设计稿（预览就在页面详情里），后续阶段进入页面详情。
  const pageLink = page => !pagesListed(state) ? ''
    : `<button type="button" class="req-link" data-node="page:${safe(page.id)}">${state.phase === 0 ? '打开设计稿' : '打开页面'}</button>`;
  const pages = stagePages(state).map(page => {
    const { purpose, functions } = pageDescription(state, page);
    return `<section class="simple-card product-page"><div class="row between"><strong>${safe(page.name)}</strong><code>${safe(page.path)}</code></div><p>${safe(purpose)}</p><ul class="spec-functions">${functions.map(item => `<li>${item.label ? `<strong>${safe(item.label)}</strong>　` : ''}${safe(item.text)}</li>`).join('')}</ul>${pageLink(page)}</section>`;
  }).join('');
  // 设计阶段把进度卡片放在标题区下方：产品规划没有自己的操作，当前步骤的入口都在卡片里。
  return `${artifactHeader({ crumbs: ['文档', '产品规划'], glyph: 'plan', title: '产品规划', tag: draft ? '草稿' : '已确认', tone: draft ? '' : 'tag-ok', meta: 'product-plan.md · 随需求文档更新' })}
    ${state.phase === 0 ? designGuide() : ''}
    <section class="artifact-section">${sectionHeading('grid', '应用概览')}<div class="simple-card product-overview">${factList([['应用名称', safe(state.name)], ['应用目标', safe(goal)], ['交付范围', safe(delivery || '未选择工程')], ['访问范围', safe(access)]])}</div></section>
    <section class="artifact-section">${sectionHeading('page', '页面规划')}${pages || '<p class="muted">需求文档中还没有页面。</p>'}</section>`;
}

// 需求材料详情：只读查看导入的 PRD、HTML 原型或截图及其提取结果。
export function materialDocument() {
  const review = state.requirementImport;
  if (!review) return '';
  const labels = { document: 'PRD文档', html: 'HTML原型', screenshot: 'UI截图' };
  const kind = labels[review.sourceKind] ? review.sourceKind : Object.keys(review.materials)[0];
  const files = Array.isArray(review.materials[kind]) ? review.materials[kind] : [review.materials[kind]];
  const file = files[0] || {};
  const glyph = kind === 'screenshot' ? 'image' : kind === 'html' ? 'page' : 'file';
  const actions = '<button type="button" data-node="doc:requirement">返回需求文档</button>';
  return `${artifactHeader({ crumbs: ['需求材料', labels[kind]], glyph, title: safe(file.name || labels[kind]), tag: '只读', meta: '核对提取内容的来源', actions })}${importedSourcePanel()}`;
}

// 页面说明表：页面用途与主要功能，数据来自需求文档中的页面条目。
export function pageSpecTable(page) {
  const { purpose, functions } = pageDescription(state, page);
  return specTable([
    ['页面用途', safe(purpose)],
    ['主要功能', functions.length ? `<ul class="spec-functions">${functions.map(item => `<li>${item.label ? `<strong>${safe(item.label)}</strong>　` : ''}${safe(item.text)}</li>`).join('')}</ul>` : '<span class="muted">暂无功能说明</span>']
  ]);
}

// 设计阶段页面详情与设计稿视图共用的操作：选模板、生成或换一换、修改设计稿。
export function pageDesignActions(page) {
  const design = designState(state, page);
  const designed = ['done', 'adjusted'].includes(design);
  const label = designed ? '换一换' : '生成设计稿';
  const generate = state.requirementImport
    ? `<button type="button" data-req="generate-page" data-id="${safe(page.id)}">${label}</button>`
    : action(label, 'ui-generate');
  return `${action('选模板', 'ui-template')}${generate}${designed ? aiEditButton(`page:${page.id}`) : ''}`;
}

// 计划及之后阶段的 UI 设计稿视图：顶部可返回页面概览，正文是页面用途、视觉参考和设计稿预览。
// 设计阶段不经过这里，设计稿预览直接铺在页面详情里。
export function designView(page) {
  const design = designState(state, page);
  const planned = Boolean(state.dataJourney?.confirmed);
  const head = subviewHead({ back: planned ? `page:${page.id}` : 'doc:technical', backLabel: planned ? '返回页面概览' : '返回技术规划', title: safe(page.name), note: '设计稿', tag: designLabels[design], actions: pageDesignActions(page) });
  return `${head}<div class="design-summary"><strong>${safe(page.name)}</strong><p>${safe(pageDescription(state, page).purpose)}</p></div>${pageDesignPreview(page)}`;
}
