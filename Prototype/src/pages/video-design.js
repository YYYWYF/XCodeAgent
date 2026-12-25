import { state, safe } from '../state.js';
import { action, aiEditButton } from '../components/video-common.js';
import { artifactHeader, backButton, specTable } from '../components/artifact-detail.js';
import { designHeaderActions, designProgressStrip } from '../components/design-guide.js';
import { importedRequirementPanel, importedSourcePanel, legacyRequirementPanel, unresolvedCount } from '../components/requirement-review.js';
import { artifactPath, pageDescription } from '../data/artifacts.js';

const requirementKey = 'doc:requirement';

// 需求文档详情：澄清和文档确认共用一个操作区；确认后由进度卡片引导生成或跳过设计稿。
export function requirementDocument() {
  const change = state.revisionReview || state.dataJourney?.requirementChange;
  const imported = Boolean(state.requirementImport);
  const draft = state.designStep === 0;
  const pending = draft ? unresolvedCount() : 0;
  // 标题区的推进操作只随文档进度变化，抽屉内提供同一确认动作的快捷入口。
  const changeAttrs = change ? `data-id="${safe(change.id)}"` : '';
  const actions = state.revisionReview ? aiEditButton(requirementKey) + action('取消变更','revision-discard') + action('确认需求变更','revision-approve','class="primary"')
    : change ? action('取消变更','contract-cancel',changeAttrs)
    + action('确认需求变更','contract-accept',changeAttrs + ' class="primary"')
    : state.phase !== 0 || state.reached >= 2 ? ''
    : !draft ? designHeaderActions()
    : pending ? `<button type="button" class="primary" data-drawer="chat" data-key="${requirementKey}">继续澄清（${pending}）</button>`
    : aiEditButton(requirementKey) + action('确认需求文档', 'requirement-confirm', 'class="primary"');
  // 步骤条只展示进度，所有阶段按钮集中在标题区。
  const guide = state.phase === 0 && state.reached < 2 && !change ? designProgressStrip() : '';
  const hasMaterials = imported && Object.keys(state.requirementImport.materials).length > 0;
  return `${artifactHeader({ crumbs: artifactPath(state,requirementKey), glyph: 'file', title: '需求文档', meta: hasMaterials ? 'requirement-spec.md · 含需求材料' : 'requirement-spec.md', actions })}${guide}${imported ? importedRequirementPanel() : legacyRequirementPanel()}`;
}

// 需求材料详情：只读查看导入的 PRD、HTML 原型或截图及其提取结果。
export function materialDocument() {
  const review = state.requirementImport;
  if (!review) return '';
  const labels = { document: 'PRD文档', html: 'HTML原型', screenshot: 'UI截图' };
  const kind = labels[review.sourceKind] ? review.sourceKind : Object.keys(review.materials)[0];
  const files = Array.isArray(review.materials[kind]) ? review.materials[kind] : [review.materials[kind]];
  const file = files[kind === 'screenshot' ? review.sourceScreenshotIndex : 0] || {};
  const glyph = kind === 'screenshot' ? 'image' : kind === 'html' ? 'page' : 'file';
  const actions = backButton({label:'需求文档',node:'doc:requirement'});
  return `${artifactHeader({ crumbs: artifactPath(state,state.artifact), glyph, title: safe(file.name || labels[kind]), meta: '核对提取内容的来源', actions })}${importedSourcePanel()}`;
}

// 页面说明表：页面用途与主要功能，数据来自需求文档中的页面条目。
export function pageSpecTable(page) {
  const { purpose, functions } = pageDescription(state, page);
  return specTable([
    ['页面用途', safe(purpose)],
    ['主要功能', functions.length ? `<ul class="spec-functions">${functions.map(item => `<li>${item.label ? `<strong>${safe(item.label)}</strong>　` : ''}${safe(item.text)}</li>`).join('')}</ul>` : '<span class="muted">暂无功能说明</span>']
  ]);
}
