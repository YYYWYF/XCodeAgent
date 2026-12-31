import { state, safe } from '../state.js';
import { artifactPath } from '../data/artifacts.js';
import { action, aiEditButton } from '../components/video-common.js';
import { artifactHeader, progressStrip } from '../components/artifact-detail.js';
import { contractProgress, apiInventoryReady, missingPlanContext } from '../data/data-journey.js';
import { techConfigIssue } from '../data/tech-config.js';
import { apiInventoryDocument } from './data-api-inventory.js';
import { plannedDataDocument } from './data-plan-document.js';
import { techConfigForm } from './data-tech-config.js';

const technicalKey = 'doc:technical';

// 契约设计与规划文档共用阶段进度。
export function bindingStage(journey) {
  return Boolean(journey?.apiInventoryGenerated && !journey.draft && journey.stage === 'bindings');
}

// 展示技术规划步骤和当前步骤对应的内容。
export function technicalDocument() {
  const journey = state.dataJourney;
  const { stage } = journey;
  const total = journey.apiInventory.length;
  const completed = journey.apiInventory.filter(api => contractProgress(state,api) === 'done').length;
  const chat = aiEditButton(technicalKey);
  const inventoryIssue = journey.inventoryEditor?.changingType ? '请先确认或取消页面类型变更' : journey.inventoryEditor ? '请先保存或取消行内编辑' : '请为动态页面添加契约并填写功能描述，或将页面改为静态页面';
  const issue = techConfigIssue(state);
  const planIssue = journey.bindingEditor ? '请先重新生成契约或取消配置' : completed < total
    ? '请先完成所有 API 契约' : '请先填写行内第三方资源的使用位置和用途';
  const generate = label => action(label, 'data-generate', `class="primary" ${missingPlanContext(state) ? `disabled title="${planIssue}"` : ''}`);
  const maintainExternal = !journey.config.backend && total
    ? `<button type="button" data-pane="external" data-open-domain="${safe(journey.config.backendDomain)}">维护外部 API</button>` : '';
  const back = state.reached < 2 && state.phase === 1 && stage !== 'config' && !journey.requirementChange ? action('回到第一步', 'data-return-to-start') : '';
  const actions = back + {
    config: () => action(journey.typeLocked ? '核对 API 契约清单 →' : '确认技术配置', 'data-confirm-tech-config', `class="primary" ${issue ? `disabled title="${issue}"` : ''}`),
    'inventory-review': () => chat + action('确认清单', 'data-confirm-api-inventory', `class="primary" ${apiInventoryReady(journey) ? '' : `disabled title="${inventoryIssue}"`}`),
    bindings: () => journey.requirementChange ? '<button class="primary" data-node="doc:requirement">查看需求变更</button>' : maintainExternal + generate('生成技术规划'),
    review: () => chat + action('确认技术规划', 'plan-confirm', 'class="primary"'),
    // 已确认的规划只在计划阶段提供调整入口，进入开发后作为只读基线。
    confirmed: () => state.phase === 1 ? action('进入开发阶段 →', 'plan-next', 'class="primary"') : ''
  }[stage]();
  const definitions = [
    ['config', '技术配置', '确认工程类型与配置', journey.typeLocked ? '已确认' : '待确认'],
    ['inventory-review', 'API 契约清单', '核对页面与接口需求', '待确认'],
    ['bindings', 'API 契约设计', '选择来源，逐条生成契约', total ? `${completed} / ${total}` : '无需生成'],
    ['review', '确认规划', '审阅并确认技术规划', '待确认'],
    ['confirmed', '进入开发阶段', '按技术规划开始开发', '待进入']
  ];
  const current = definitions.findIndex(([id]) => id === stage);
  const steps = definitions.map(([id, name, caption, activeLabel], index) => {
    const complete = index < current;
    const active = index === current;
    return { name, caption, state:complete ? 'done' : active ? 'active' : 'pending',
      label:complete ? (id === 'review' ? '已确认' : '已完成') : active ? activeLabel : '未开始' };
  });
  // 核对与设计共用页头和步骤条，进入下一步时原位切换表格内容。
  const listed = stage === 'inventory-review' || stage === 'bindings';
  const body = stage === 'config' ? techConfigForm()
    : listed ? apiInventoryDocument({ binding: stage === 'bindings' })
      : plannedDataDocument();
  const progress = state.reached >= 2 && stage === 'confirmed' ? '' : progressStrip(steps);
  return `${artifactHeader({ crumbs:artifactPath(state,technicalKey), glyph:'plan', title:'技术规划', meta:'technical-plan.json', actions })}${progress}${body}`;
}
