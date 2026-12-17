import { state } from '../state.js';
import { action, aiEditButton } from '../components/video-common.js';
import { artifactHeader, emptyState, progressStrip } from '../components/artifact-detail.js';
import { apiBindingReady, apiInventoryReady, missingPlanContext } from '../data/data-journey.js';
import { techConfigIssue } from '../data/tech-config.js';
import { apiInventoryDocument } from './data-api-inventory.js';
import { plannedDataDocument } from './data-plan-document.js';
import { techConfigForm } from './data-tech-config.js';

const technicalKey = 'doc:technical';

// 判断当前是否处于“为API 契约 绑定数据来源”的步骤。
export function bindingStage(journey) {
  return Boolean(journey?.apiInventoryGenerated && !journey.draft && journey.stage === 'bindings');
}

// 是否还有API 契约 没有完成数据来源配置，包括声明表名进行中的情况。
function apiBindingsPending(journey) {
  return Boolean(journey.declaringTableFor) || journey.apiInventory.some(api => {
    const binding = journey.bindings.find(item => item.apiId === api.id);
    return !binding?.configured || !apiBindingReady(state, binding);
  });
}

// 技术规划详情：技术配置、API契约清单、数据来源绑定、规划审阅与确认共用同一份文档。
export function technicalDocument() {
  const journey = state.dataJourney;
  const { stage } = journey;
  const total = journey.apiInventory.length;
  const configured = journey.bindings.filter(binding => binding.configured && apiBindingReady(state, binding)).length;
  const tag = { config:journey.typeLocked ? '技术配置已确认' : '技术配置待确认', 'inventory-review':'清单待确认', bindings: total && configured < total ? `待配置数据来源 ${configured} / ${total}` : '待生成技术规划', review:'待确认', confirmed:'已确认', generate:'待生成' }[stage];
  const chat = aiEditButton(technicalKey);
  const inventoryIssue = journey.inventoryEditor?.changingType ? '请先确认或取消页面类型变更' : journey.inventoryEditor ? '请先保存或取消行内编辑' : '请为动态页面添加契约并填写功能描述，或将页面改为静态页面';
  const issue = techConfigIssue(state);
  const generate = label => action(label, 'data-generate', `class="primary" ${missingPlanContext(state) ? `disabled title="${apiBindingsPending(journey) ? '请先为每项 API 契约配置数据来源' : '请先填写行内第三方资源的使用位置和用途'}"` : ''}`);
  const back = state.phase === 1 && stage !== 'config' ? action('回到第一步', 'data-return-to-start') : '';
  const actions = back + {
    config: () => action(journey.typeLocked ? '核对 API契约清单 →' : '确认技术配置', 'data-confirm-tech-config', `class="primary" ${issue ? `disabled title="${issue}"` : ''}`),
    'inventory-review': () => chat + action('确认清单', 'data-confirm-api-inventory', `class="primary" ${apiInventoryReady(journey) ? '' : `disabled title="${inventoryIssue}"`}`),
    bindings: () => generate('检查配置并生成技术规划'),
    generate: () => generate('生成技术规划'),
    review: () => chat + action('确认技术规划', 'plan-confirm', 'class="primary"'),
    // 已确认的规划只在计划阶段提供调整入口，进入开发后作为只读基线。
    confirmed: () => state.phase === 1 ? action('进入开发阶段', 'plan-confirm', 'class="primary"') : ''
  }[stage]();
  // 步骤条展示进度，回退与确认统一经标题区按钮操作。
  const hasPlan = stage === 'review' || stage === 'confirmed';
  const definitions = [
    ['config', '技术配置', '确认工程类型与配置', journey.typeLocked ? '已确认' : '待确认'],
    ['inventory-review', 'API契约清单', '核对页面与接口需求', '待确认'],
    ['bindings', '数据来源', '为契约关联数据来源', total ? `${configured} / ${total}` : '无需关联'],
    ['generate', '生成规划', '汇总配置、清单与来源', '待生成'],
    ['review', '确认规划', '审阅后进入开发阶段', '待确认']
  ];
  const current = definitions.findIndex(([id]) => id === stage);
  const steps = definitions.map(([, name, caption, activeLabel], index) => {
    const complete = stage === 'confirmed' || index < current;
    const active = index === current;
    return { name, caption, state:complete ? 'done' : active ? 'active' : 'pending',
      label:complete ? '已完成' : active ? activeLabel : '未开始' };
  });
  // 清单确认和数据来源两步共用树形表格：先核对与编辑清单，再为每个API 契约 选择来源。
  const listed = stage === 'inventory-review' || stage === 'bindings';
  const body = stage === 'config' ? techConfigForm()
    : listed ? apiInventoryDocument({ binding: stage === 'bindings' })
      : hasPlan ? plannedDataDocument()
        : emptyState('技术规划将根据已确认的页面需求和技术配置整理前端实现内容。');
  return `${artifactHeader({ crumbs:['文档','技术规划'], glyph:'plan', title:'技术规划', tag, tone: stage === 'confirmed' ? 'tag-ok' : '', meta:'technical-plan.json', actions })}${progressStrip(steps)}${body}`;
}
