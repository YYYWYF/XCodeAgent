import { state, safe } from '../state.js';
import { icon } from '../components/icons.js';
import { action, aiEditButton } from '../components/video-common.js';
import { artifactHeader, factList, nextBanner, progressSection, sectionHeading, stepBlock } from '../components/artifact-detail.js';
import { artifactPath, designState } from '../data/artifacts.js';
import { pageContracts, developmentEndpoints, developmentFiles, developmentOrderHint, developmentProgress, developmentStep, developmentStepName, developmentTasks, endpointMappingFields, endpointSourceReady, mappingDraftOf, pendingDevelopmentTargets } from '../data/development-data.js';
import { sourceKindLabels, sourceLabel } from '../data/data-journey.js';
import { orchestrationOf } from '../data/orchestration.js';
import { orchestrationForm, orchestrationReview } from './business-orchestration.js';
import { pageSpecTable } from './video-design.js';
import { ddlPanel } from './data-plan-document.js';

const methodVerbs = { GET: '查询', POST: '新增', PUT: '修改', DELETE: '删除' };

// 任务详情把主操作放在当前步骤内，标题区只留辅助工具。
function startButton(name, kind) {
  return `<button type="button" class="primary" data-action="dev-start" data-name="${safe(name)}" data-kind="${kind}">开始开发</button>`;
}

// 标题区右侧的刷新入口。
function refreshButton() {
  return `<button type="button" class="icon-button" data-action="refresh-artifacts" title="刷新" aria-label="刷新">${icon('refresh')}</button>`;
}

// 关联接口卡片：显示请求方式、路径、名称和开发状态，点击切换到对应的接口产物。
function relatedApis(endpoints) {
  return endpoints.map(endpoint => {
    const done = state.completed.includes(endpoint.name);
    return `<button type="button" class="related-api" data-node="api:${safe(endpoint.id)}"><span class="related-icon">${icon('api')}</span><span class="related-copy"><code>${safe(endpoint.method)} ${safe(endpoint.path)}</code><small>${safe(endpoint.name)}</small></span><span class="tag ${done ? 'tag-ok' : ''}">${done ? '已完成' : state.dev[endpoint.name] ? '进行中' : '未开发'}</span></button>`;
  }).join('');
}

// 所有接口共用开发步骤，仅在前置检查时按数据来源收集规则或核对字段。
function developmentBlock(name, kind, key, step) {
  const endpoint = kind === 'api' ? developmentEndpoints(state).find(item => item.name === name) : null;
  const source = endpoint?.sources?.[0];
  const orchestration = source?.kind === 'custom' ? orchestrationOf(state, endpoint) : null;
  const current = step ? developmentStepName(state, name) : '';
  if (step === 'orchestration') return stepBlock('定义业务编排', orchestrationForm(orchestration), '', current);
  if (!step && !state.completed.includes(name)) return stepBlock('尚未开始开发',
    `<p>${source?.kind === 'custom' ? '先填写业务编排规则，再生成开发任务。' : endpoint ? '先核对字段映射，再生成开发任务。' : '根据页面需求和关联接口生成开发任务。'}</p>`, startButton(name, kind));
  // 自备数据库的新表要先建表：DDL、复制和确认入口直接放在当前步骤里，不用跳到别的产物。
  if (step === 'mapping' && !endpointSourceReady(state, endpoint)) {
    const table = state.dataJourney.confirmed.newTables.find(item => item.id === source.id);
    return stepBlock('开发数据表未就绪', `<p>数据表「${safe(table.name)}」尚未在开发环境确认就绪，请先按下方 DDL 建表并核对结构。</p><div class="data-plan">${ddlPanel(table)}</div>`,
      action('确认已在开发环境建表', `data-check-table-${table.id}`, 'class="primary"'), current);
  }
  if (step === 'mapping') {
    const draft = mappingDraftOf(state, endpoint);
    const confirmed = Boolean(draft?.mappingConfirmed);
    // 首稿已覆盖全部字段但尚未保存确认时，提示改为“待确认”，与抽屉里的状态保持一致。
    const fields = endpointMappingFields(endpoint);
    const complete = fields.length > 0 && fields.every(field => draft?.fieldMappings?.[field.key]);
    const edit = `<button type="button" data-drawer="mapping" data-key="${safe(key)}" class="${confirmed ? '' : 'primary'}">${confirmed ? '查看映射' : complete ? '核对字段映射' : '配置字段映射'}</button>`;
    return stepBlock(confirmed ? '字段映射已保存' : complete ? '字段映射待确认' : '字段映射待配置',
      `<p>${confirmed ? '检测通过后将生成开发任务。' : complete ? '已根据接口契约和数据来源生成映射，请核对并保存。' : '请补全请求和返回字段的映射。'}</p>`,
      edit + (confirmed ? action('确认并检测', 'mapping-check', 'class="primary"') : ''), current);
  }
  if (step === 'task-ready' || step === 'running') {
    const rows = `<div class="task-live">${developmentTasks(state, name, kind).map(task => `<div class="flow-row"><span>${safe(task.title)}</span><small>${task.status}</small></div>`).join('')}</div>`;
    if (step === 'running') return stepBlock('正在执行开发任务', rows, action('停止执行', 'dev-stop'), current);
    return stepBlock('开发任务已生成', `${rows}${orchestration ? orchestrationReview(orchestration) : ''}`,
      (orchestration ? action('修改编排规则', 'orchestration-edit') : '') + action('放弃当前规划', 'task-discard') + action('重新生成', 'task-regenerate') + action('确认并执行任务', 'task-confirm', 'class="primary"'), current);
  }
  if (step === 'testing') return stepBlock('代码开发已完成', '<p>运行单元测试，检查代码逻辑是否符合预期。</p>',
    action('跳过单元测试', 'unit-test-skip') + action('执行单元测试', 'unit-test-run', 'class="primary"'), current);
  if (step === 'tested') return stepBlock('单元测试执行中', '<p>正在验证代码逻辑。</p>', action('停止执行', 'dev-stop'), current);
  if (step === 'debugging') return stepBlock('核对接口响应', '<p>在接口调试中发送请求，核对返回结果后确认验收。</p>',
    action('跳过调试验收', 'debug-skip') + action('进入接口调试', 'open-debug', 'class="primary"'), current);
  // 开发完成：列出文件改动，并指向代码与预览或调试入口。
  const files = developmentFiles(state, name, kind);
  return stepBlock('开发完成', `<div class="development-files"><p><strong>文件改动　${files.length} 个文件已变更</strong></p><ul class="development-changes">${files.map(file => `<li><code>${file}</code></li>`).join('')}</ul></div>${orchestration ? orchestrationReview(orchestration) : ''}`,
    action('查看代码', 'review-changes') + (kind === 'page' ? action('打开预览', 'open-preview') : action('打开调试', 'open-debug')));
}

// 开发任务表：任务计划生成后出现，右侧显示已完成数量。
function tasksSection(name, kind) {
  const tasks = developmentTasks(state, name, kind);
  const done = tasks.filter(task => task.status === '已完成').length;
  const rows = tasks.length
    ? tasks.map(task => `<tr><td>${safe(task.title)}</td><td><span class="task-status ${task.status === '已完成' ? 'is-done' : task.status === '执行中' ? 'is-active' : ''}">${task.status}</span></td></tr>`).join('')
    : '<tr><td colspan="2" class="table-empty">开始开发后生成任务</td></tr>';
  return `<section class="artifact-section">${sectionHeading('list', '开发任务', tasks.length ? `<span class="section-count">${done} / ${tasks.length} 已完成或无需修改</span>` : '')}<table class="video-table"><thead><tr><th>任务</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table></section>`;
}

// 产物开发完成后的下一步提示条：紧贴标题区推荐尚未开发的下一个产物，全部完成时引导进入测试阶段。
function developmentHandoff() {
  const next = pendingDevelopmentTargets(state)[0];
  if (!next) {
    return nextBanner('全部产物开发完成，可以进入测试阶段。', state.isDemo && state.reached > 2
      ? '<button type="button" data-node="doc:test-report">查看测试报告 →</button>'
      : action('进入测试阶段 →', 'go-test', 'class="primary"'));
  }
  return nextBanner(`开发完成，下一步推荐：${safe(next.name)}。${developmentOrderHint(state)}`,
    `<button type="button" class="primary" data-action="dev-start" data-name="${safe(next.name)}" data-kind="${next.kind}">开发${safe(next.name)} →</button>`);
}

// 计划与开发阶段的页面详情，设计稿通过独立视图查看。
export function pageDetail(page) {
  const key = `page:${page.id}`;
  const design = designState(state, page);
  const designed = ['done', 'adjusted'].includes(design);
  const step = developmentStep(state, page.name);
  const done = state.completed.includes(page.name);
  const endpoints = pageContracts(state,page.name);
  const direct = !state.dataJourney.config.backend;
  const contracts = direct ? endpoints.map(api => {
    if (state.reached >= 2) return `<button class="related-api" data-node="contract:${safe(api.id)}">${icon('api')}<strong>${safe(api.name)}</strong><span>查看 API 契约 →</span></button>`;
    const planned = api.sources[0]?.kind === 'planned';
    return `<details class="data-resource"><summary>${safe(api.name)}　<code>${safe(api.method)} ${safe(api.path)}</code>${planned ? ` <span class="tag">${sourceKindLabels.planned}</span>` : ''}</summary><p>请求参数　${safe(api.input)}</p><p>响应字段　${safe(api.output)}</p>${planned ? `<p class="hint">${safe(api.logic)}</p>` : ''}</details>`;
  }).join('') : relatedApis(endpoints);
  const related = !endpoints.length ? '' : `<section class="artifact-section">${sectionHeading('api', `${direct ? 'API 契约' : '关联接口'} · ${endpoints.length}`)}<div class="related-list data-plan">${contracts}</div></section>`;
  const spec = `<section class="artifact-section">${sectionHeading('page', '页面说明')}${pageSpecTable(page)}</section>`;
  let actions = '';
  let body = '';
  const viewDesign = designed ? '<button type="button" data-pane-view="design">查看 UI 设计稿</button>' : '';
  if (state.phase < 2) {
    actions = viewDesign;
    body = spec + related;
  } else {
    actions = `${viewDesign}${aiEditButton(key)}${refreshButton()}`;
    // 开发完成后的下一步提示只在开发阶段出现；测试及之后的阶段不再引导开发或返回测试。
    body = `${done && state.phase === 2 ? developmentHandoff() : ''}`
      + progressSection('开发进度', developmentProgress(state, page.name, 'page'), { block: developmentBlock(page.name, 'page', key, step) })
      + (done || ['testing','tested'].includes(step) ? tasksSection(page.name, 'page') : '') + spec + related;
  }
  return artifactHeader({ crumbs: artifactPath(state,key,'pages'), glyph: 'page', title: safe(page.name), meta: safe(page.path) + (page.dynamic ? ' · 动态页面' : ' · 静态页面'), actions }) + body;
}

// 接口产物详情：开发阶段先展示开发进度、当前步骤和开发任务，API 功能作为参考信息排在后面。
export function apiDetail(api) {
  const key = `api:${api.id}`;
  const planned = Boolean(api.method);
  const done = state.completed.includes(api.name);
  const step = developmentStep(state, api.name);
  const endpoint = developmentEndpoints(state).find(item => item.id === api.id);
  const source = endpoint?.sources?.[0];
  const custom = source?.kind === 'custom';
  const draft = mappingDraftOf(state, endpoint);
  const fields = endpointMappingFields(endpoint);
  const mapped = side => fields.filter(field => field.side === side && draft?.fieldMappings?.[field.key]).length;
  const developing = state.phase >= 2 && planned;
  const operation = source?.kind === 'feed' ? '调用外部 API' : `${methodVerbs[api.method] || '数据操作'} · ${sourceKindLabels[source?.kind] || '待确定'}`;
  const viewContract = `<button type="button" data-node="contract:${safe(api.id)}">查看 API 契约</button>`;
  const actions = developing
    ? `${viewContract}${aiEditButton(key)}${custom || !step && !done || step === 'mapping' ? '' : action('打开字段映射', 'open-mapping')}${refreshButton()}`
    : viewContract;
  let body = `<section class="artifact-section">${sectionHeading('api', 'API 功能')}<div class="simple-card fact-card"><p>${safe(api.purpose || '暂无功能描述')}</p>${factList([
    ['所属页面', safe(api.page || '—')],
    ...(planned ? [['接口', `<code>${safe(api.method)} ${safe(api.path)}</code>`], ['请求参数', `<code>${safe(api.input)}</code>`], ['响应字段', `<code>${safe(api.output)}</code>`]] : [['接口', '契约随技术规划生成']]),
    ['数据来源', safe(planned ? sourceLabel(source) || '无' : '待配置')],
    ...(custom ? [] : [['数据库操作', operation], ['映射数量', `请求 ${mapped('请求字段')} 项 · 返回 ${mapped('返回字段')} 项`]])
  ])}</div></section>`;
  if (developing) {
    // 开发完成后的下一步提示只在开发阶段出现；测试及之后的阶段不再引导开发或返回测试。
    body = `${done && state.phase === 2 ? developmentHandoff() : ''}`
      + progressSection('开发进度', developmentProgress(state, api.name, 'api'), { block: developmentBlock(api.name, 'api', key, step) })
      + (done || ['testing','tested','debugging'].includes(step) ? tasksSection(api.name, 'api') : '') + body;
  }
  return artifactHeader({ crumbs: artifactPath(state,key), glyph: 'api', title: safe(api.name), meta: planned ? `<code>${safe(api.method)} ${safe(api.path)}</code>` : '', actions }) + body;
}
