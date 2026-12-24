import { state, safe } from '../state.js';
import { action, aiEditButton } from '../components/video-common.js';
import { artifactHeader, emptyState, progressStrip } from '../components/artifact-detail.js';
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

// 逐条契约完成后，下一步独立生成规划，仍可回看和修改契约。
export function technicalDocument() {
  const journey = state.dataJourney;
  const { stage } = journey;
  const total = journey.apiInventory.length;
  const completed = journey.apiInventory.filter(api => contractProgress(state,api) === 'done').length;
  const tag = { config:journey.typeLocked ? '技术配置已确认' : '技术配置待确认', 'inventory-review':'清单待确认', bindings: completed < total ? '契约设计中' : '待生成技术规划', review:'待确认', confirmed:'已确认', generate:'待生成' }[stage];
  const chat = aiEditButton(technicalKey);
  const inventoryIssue = journey.inventoryEditor?.changingType ? '请先确认或取消页面类型变更' : journey.inventoryEditor ? '请先保存或取消行内编辑' : '请为动态页面添加契约并填写功能描述，或将页面改为静态页面';
  const issue = techConfigIssue(state);
  const planIssue = journey.bindingEditor ? '请先重新生成契约或取消配置' : completed < total
    ? '请先完成所有 API 契约' : '请先填写行内第三方资源的使用位置和用途';
  const generate = label => action(label, 'data-generate', `class="primary" ${missingPlanContext(state) ? `disabled title="${planIssue}"` : ''}`);
  const maintainExternal = !journey.config.backend && total
    ? `<button type="button" data-pane="external" data-open-domain="${safe(journey.config.backendDomain)}">维护外部 API</button>` : '';
  const back = state.phase === 1 && stage !== 'config' && !journey.requirementChange ? action('回到第一步', 'data-return-to-start') : '';
  const actions = back + {
    config: () => action(journey.typeLocked ? '核对 API 契约清单 →' : '确认技术配置', 'data-confirm-tech-config', `class="primary" ${issue ? `disabled title="${issue}"` : ''}`),
    'inventory-review': () => chat + action('确认清单', 'data-confirm-api-inventory', `class="primary" ${apiInventoryReady(journey) ? '' : `disabled title="${inventoryIssue}"`}`),
    bindings: () => journey.requirementChange ? '<button class="primary" data-node="doc:requirement">查看需求变更</button>' : maintainExternal + generate('生成技术规划'),
    generate: () => generate('生成技术规划'),
    review: () => chat + action('确认技术规划', 'plan-confirm', 'class="primary"'),
    // 已确认的规划只在计划阶段提供调整入口，进入开发后作为只读基线。
    confirmed: () => state.phase === 1 ? action('进入开发阶段', 'plan-confirm', 'class="primary"') : ''
  }[stage]();
  // 步骤条只展示确认前的进度，回退与确认统一经标题区按钮操作。
  const hasPlan = stage === 'review' || stage === 'confirmed';
  const definitions = [
    ['config', '技术配置', '确认工程类型与配置', journey.typeLocked ? '已确认' : '待确认'],
    ['inventory-review', 'API 契约清单', '核对页面与接口需求', '待确认'],
    ['bindings', 'API 契约设计', '选择来源，逐条生成契约', total ? `${completed} / ${total}` : '无需生成'],
    ['generate', '生成规划', '汇总配置、清单与来源', '待生成'],
    ['review', '确认规划', '审阅后进入开发阶段', '待确认']
  ];
  const currentStep = stage === 'bindings' && !missingPlanContext(state) ? 'generate' : stage;
  const current = definitions.findIndex(([id]) => id === currentStep);
  const steps = definitions.map(([, name, caption, activeLabel], index) => {
    const complete = index < current;
    const active = index === current;
    return { name, caption, state:complete ? 'done' : active ? 'active' : 'pending',
      label:complete ? '已完成' : active ? activeLabel : '未开始' };
  });
  // 核对与设计共用页头和步骤条，进入下一步时原位切换表格内容。
  const listed = stage === 'inventory-review' || stage === 'bindings';
  const body = stage === 'config' ? techConfigForm()
    : listed ? apiInventoryDocument({ binding: stage === 'bindings' })
      : hasPlan ? plannedDataDocument()
        : emptyState('技术规划将根据已确认的页面需求和技术配置整理前端实现内容。');
  const progress = stage === 'confirmed' ? '' : progressStrip(steps);
  return `${artifactHeader({ crumbs:['文档','技术规划'], glyph:'plan', title:'技术规划', tag, tone: stage === 'confirmed' ? 'tag-ok' : '', meta:'technical-plan.json', actions })}${progress}${body}`;
}
