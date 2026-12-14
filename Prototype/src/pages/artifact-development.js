import { state, safe } from '../state.js';
import { icon } from '../components/icons.js';
import { action, aiEditButton } from '../components/video-common.js';
import { artifactHeader, factList, nextBanner, progressSection, sectionHeading, stepBlock } from '../components/artifact-detail.js';
import { designProgressStrip, designStepActions } from '../components/design-guide.js';
import { designLabels, designState } from '../data/artifacts.js';
import { pageDesignPreview } from '../components/requirement-review.js';
import { developmentEndpoints, developmentFiles, developmentOrderHint, developmentProgress, developmentStep, developmentStepName, developmentTasks, endpointMappingFields, endpointSourceReady, mappingDraftOf, pendingDevelopmentTargets } from '../data/development-data.js';
import { sourceKindLabels, sourceLabel } from '../data/data-journey.js';
import { orchestrationOf } from '../data/orchestration.js';
import { orchestrationCases, orchestrationForm, orchestrationReview } from './business-orchestration.js';
import { pageDesignActions, pageSpecTable } from './video-design.js';
import { ddlPanel } from './data-plan-document.js';

const methodVerbs = { GET: '查询', POST: '新增', PUT: '修改', DELETE: '删除' };

// “开发”主操作：未完成的产物从标题区启动，进行中的显示为继续。
function startButton(name, kind, step) {
  return `<button type="button" class="primary" data-action="dev-start" data-name="${safe(name)}" data-kind="${kind}">${icon('play')}${step ? '继续开发' : '开发'}</button>`;
}

// 执行过程中提供“停止执行”，停止后回到任务确认。
function stopLink(name, step) {
  return ['running', 'tested'].includes(step) ? `<button type="button" class="section-link" data-action="dev-stop" data-name="${safe(name)}">停止执行</button>` : '';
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

// “当前步骤”说明：按产物所处的开发步骤给出待处理事项和对应操作；尚未开始时入口只在标题区，这里不重复放按钮。
function developmentBlock(name, kind, key, step) {
  const endpoint = kind === 'api' ? developmentEndpoints(state).find(item => item.name === name) : null;
  const source = endpoint?.sources?.[0];
  const orchestration = source?.kind === 'custom' ? orchestrationOf(state, endpoint) : null;
  const current = step ? developmentStepName(state, name) : '';
  if (step === 'orchestration') return stepBlock('定义业务编排', orchestrationForm(orchestration, endpoint), '', current);
  if (!step && !state.completed.includes(name)) return stepBlock('尚未开始开发', '<p>点击右上角的「开发」开始，系统会依次完成前置检查、任务拆解、编码和单元测试。</p>');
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
    const stage = confirmed ? '待检测' : complete ? '待确认' : '待配置';
    const related = `<div class="related-list"><div class="related-api is-static"><span class="related-icon">${icon('api')}</span><span class="related-copy"><code>${safe(endpoint.method)} ${safe(endpoint.path)}</code></span><span class="tag">${stage}</span><button type="button" data-drawer="mapping" data-key="${key}">${confirmed ? '查看映射' : complete ? '去确认' : '去绑定'}</button></div></div>`;
    return stepBlock(confirmed ? '字段映射已保存' : complete ? '字段映射待确认' : '前置条件需要处理',
      `<div class="notice">${confirmed ? '字段映射已保存并确认，检测通过后将生成开发任务。' : complete ? '字段映射已生成，请核对后保存并确认；检测通过后生成开发任务。' : '存在未完成或已失效的 API 字段映射。<br>可逐项保存字段映射，全部配置完后点击确认统一检测。'}</div>${related}`,
      action('确认并检测', 'mapping-check', `class="primary" ${confirmed ? '' : 'disabled'}`), current);
  }
  const rows = `<div class="task-live">${developmentTasks(state, name, kind).map(task => `<div class="flow-row"><span>${safe(task.title)}</span><small>${task.status}</small></div>`).join('')}</div>`;
  if (step === 'task-ready') {
    return stepBlock('开发任务已生成', `<p>${orchestration ? '请核对任务是否覆盖提交的业务规则与验收案例。' : '请核对本次开发目标、修改范围和验收标准，确认后执行任务。'}</p>${rows}${orchestration ? orchestrationReview(orchestration, endpoint) : ''}`,
      (orchestration ? action('修改编排', 'orchestration-edit') : action('放弃当前规划', 'task-discard') + action('重新生成', 'task-regenerate')) + action('确认并执行任务', 'task-confirm', 'class="primary"'), current);
  }
  if (step === 'running') return stepBlock('正在执行开发任务', rows, '', current);
  if (step === 'testing') {
    if (orchestration) return stepBlock('运行验收案例', '<p>按案例输入调用接口，逐项对照实际响应与预期结果。</p>',
      action('修改编排', 'orchestration-edit') + action('运行验收案例', 'orchestration-run', 'class="primary"'), current);
    return stepBlock('代码开发已完成', '<p>是否执行单元测试，验证实现是否正确？</p>',
      action('不执行单元测试', 'unit-test-skip') + action('执行单元测试', 'unit-test-run', 'class="primary"'), current);
  }
  if (step === 'orchestration-results') {
    const passed = orchestration.results.every(result => result.passed);
    return stepBlock('验收结果', `<p>${passed ? '演示响应与预期一致。' : '部分演示响应与预期不一致，请核对差异。'}</p>${orchestrationCases(orchestration, endpoint)}`,
      action('修改编排', 'orchestration-edit') + action('确认开发完成', 'orchestration-finish', `class="primary" ${passed ? '' : 'disabled'}`), current);
  }
  if (step === 'tested') return stepBlock('单元测试执行中', '<p>正在验证实现是否正确，完成后汇总开发结果。</p>', '', current);
  // 开发完成：列出文件改动，并指向代码与预览或调试入口。
  const files = developmentFiles(state, name, kind);
  return stepBlock('开发完成', `<div class="development-files"><p><strong>文件改动　${files.length} 个文件已变更</strong></p><ul class="development-changes">${files.map(file => `<li><code>${file}</code></li>`).join('')}</ul></div>${orchestration ? orchestrationReview(orchestration, endpoint) : ''}`,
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

// 设计阶段的设计稿区块：视觉参考与设计稿预览直接铺在页面说明下方，不再另设预览层。
function designDraftSection(page) {
  const design = designState(state, page);
  const designed = ['done', 'adjusted'].includes(design);
  return `<section class="artifact-section">${sectionHeading('image', '设计稿', `<span class="tag ${designed ? 'tag-ok' : ''}">${designLabels[design]}</span>`)}${pageDesignPreview(page)}</section>`;
}

// 页面产物详情：设计阶段在标题区下方给出设计阶段的步骤条，跳过和进入计划阶段的操作并入标题区，
// 给设计稿预览留出高度；开发阶段把开发进度和当前步骤放在最前面，保证待处理操作在首屏，
// 开发任务、页面说明和关联接口依次排在后面。
export function pageDetail(page) {
  const key = `page:${page.id}`;
  const design = designState(state, page);
  const designed = ['done', 'adjusted'].includes(design);
  const step = developmentStep(state, page.name);
  const done = state.completed.includes(page.name);
  const endpoints = developmentEndpoints(state);
  const related = `<section class="artifact-section">${sectionHeading('api', `关联接口 · ${endpoints.length}`)}<div class="related-list">${relatedApis(endpoints) || '<p class="muted">本页未绑定应用 API。</p>'}</div></section>`;
  const spec = `<section class="artifact-section">${sectionHeading('page', '页面说明')}${pageSpecTable(page)}</section>`;
  let actions = '';
  let body = '';
  if (state.phase === 0) {
    actions = pageDesignActions(page) + designStepActions();
    body = `${designProgressStrip()}${spec}${designDraftSection(page)}`;
  } else if (state.phase === 1) {
    actions = designed ? '<button type="button" data-pane-view="design">查看设计稿</button>' : '';
    body = spec + related;
  } else {
    actions = `${done ? '<span class="tag tag-ok">已完成</span>' : startButton(page.name, 'page', step)}${aiEditButton(key)}${designed ? '<button type="button" data-pane-view="design">查看设计稿</button>' : ''}${action('打开预览', 'open-preview', done ? '' : 'disabled title="完成页面开发后可预览"')}${refreshButton()}`;
    // 开发完成后的下一步提示只在开发阶段出现；测试及之后的阶段不再引导开发或返回测试。
    body = `${done && state.phase === 2 ? developmentHandoff() : ''}`
      + progressSection('开发进度', developmentProgress(state, page.name, 'page'), { link: stopLink(page.name, step), block: developmentBlock(page.name, 'page', key, step) })
      + tasksSection(page.name, 'page') + spec + related;
  }
  return artifactHeader({ crumbs: [state.phase === 0 ? 'UI设计稿' : '页面', page.name], glyph: 'page', title: safe(page.name), tag: state.phase >= 1 ? '新增' : `设计稿 ${designLabels[design]}`, meta: safe(page.path), actions }) + body;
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
  const actions = developing
    ? `${done ? '<span class="tag tag-ok">已完成</span>' : startButton(api.name, 'api', step)}${custom ? '' : aiEditButton(key)}${action('打开调试', 'open-debug', done ? '' : 'disabled title="完成接口开发后可调试"')}${custom ? '' : action('打开字段映射', 'open-mapping')}${refreshButton()}`
    : '<button type="button" data-node="doc:technical">查看技术规划</button>';
  let body = `<section class="artifact-section">${sectionHeading('api', 'API 功能')}<div class="simple-card fact-card"><p>${safe(api.purpose || '暂无功能描述')}</p>${factList([
    ['所属页面', safe(api.page || '—')],
    ...(planned ? [['接口', `<code>${safe(api.method)} ${safe(api.path)}</code>`], ['请求参数', `<code>${safe(api.input)}</code>`], ['响应字段', `<code>${safe(api.output)}</code>`]] : [['接口', '契约随技术规划生成']]),
    ['数据来源', safe(planned ? sourceLabel(source) || '无' : '待配置')],
    ...(custom ? [] : [['数据库操作', operation], ['映射数量', `请求 ${mapped('请求字段')} 项 · 返回 ${mapped('返回字段')} 项`]])
  ])}</div></section>`;
  if (developing) {
    // 开发完成后的下一步提示只在开发阶段出现；测试及之后的阶段不再引导开发或返回测试。
    body = `${done && state.phase === 2 ? developmentHandoff() : ''}`
      + progressSection('开发进度', developmentProgress(state, api.name, 'api'), { link: stopLink(api.name, step), block: developmentBlock(api.name, 'api', key, step) })
      + (custom && (!step && !done || step === 'orchestration') ? '' : tasksSection(api.name, 'api')) + body;
  }
  return artifactHeader({ crumbs: ['接口', ...([api.page].filter(Boolean)), api.name], glyph: 'api', title: safe(api.name), tag: '新增', meta: planned ? `<code>${safe(api.method)} ${safe(api.path)}</code>` : '', actions }) + body;
}
