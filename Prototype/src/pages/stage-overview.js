import { state, safe } from '../state.js';
import { phases } from '../data/mock-data.js';
import { action } from '../components/video-common.js';
import { icon } from '../components/icons.js';
import { artifactHeader, sectionHeading, stepBlock } from '../components/artifact-detail.js';
import { designHeaderActions, designProgressStrip } from '../components/design-guide.js';
import { progressLabels, designProgress, designState, pageDescription, pagesListed, stagePages } from '../data/artifacts.js';
import { deliveryServicesReady, developmentOrderHint, developmentScope, developmentStep, developmentStepName, developmentTargets, pageContracts, pendingDevelopmentTargets } from '../data/development-data.js';
import { unresolvedCount } from '../components/requirement-review.js';
import { preflightRows } from './video-verification.js';
import { contractProgress, sourceKindLabels } from '../data/data-journey.js';

// 各阶段交付的产物；开发阶段的范围随应用配置变化，由函数按当前应用生成。
const deliverables = ['需求文档与 UI 设计稿', 'API 契约与技术规划', developmentScope, '测试报告', '审查报告', '验收通过的应用版本'];
const stageGlyphs = ['design', 'plan', 'dev', 'test', 'review', 'accept'];
const artifactGlyphs = { 文档:'file', 'UI 设计稿':'image', 页面:'page', 'API 契约':'api', 接口:'api' };
const openButton = (key, label = '打开') => `<button type="button" data-node="${safe(key)}">${label}</button>`;

// 产物名称之前显示类型图标，鼠标提示和无障碍名称也包含产物类型。
function row(kind, name, key, status, control, details) {
  return `<tr><td><button type="button" class="overview-link" data-node="${safe(key)}" title="${kind}" aria-label="${safe(name)}（${kind}）">${icon(artifactGlyphs[kind])}${safe(name)}</button></td>${details ? `<td class="overview-description">${safe(details.description || '—')}</td><td>${safe(details.source || '—')}</td>` : ''}<td>${status}</td><td class="overview-action">${control}</td></tr>`;
}

// 纯前端动态页面同时展示已绑定的接口与待实现的契约。
function pageSource(page) {
  if (!page.dynamic) return '静态页面';
  if (state.dataJourney.config.backend) return '应用 API';
  return [...new Set(pageContracts(state,page.name).map(api => sourceKindLabels[api.sources[0]?.kind]).filter(Boolean))].join('、');
}

// 开发阶段的页面与接口：未开始的可以直接开始，进行中的继续，已完成的查看。
function developmentRows() {
  const pages = state.phase === 2 ? new Map(stagePages(state).map(page => [page.id, page])) : null;
  return developmentTargets(state).map(target => {
    const key = `${target.kind}:${target.id}`;
    const step = developmentStep(state, target.name);
    const done = state.completed.includes(target.name);
    const status = done ? '已完成' : step ? `进行中 · ${developmentStepName(state, target.name)}` : '未开始';
    const control = done || step
      ? openButton(key, done ? '查看' : '继续')
      : `<button type="button" data-action="dev-start" data-name="${safe(target.name)}" data-kind="${target.kind}">开始开发</button>`;
    const isPage = target.kind === 'page';
    const details = pages ? {
      description: isPage ? pageDescription(state, pages.get(target.id)).purpose : target.purpose,
      source: isPage ? pageSource(pages.get(target.id)) : sourceKindLabels[target.sourceKind]
    } : undefined;
    return row(isPage ? '页面' : '接口', target.name, key, status, control, details);
  }).join('');
}

// 本阶段交付的产物及其状态。
function overviewRows() {
  const journey = state.dataJourney;
  const phase = state.phase;
  const pending = unresolvedCount();
  const designed = page => ['done', 'adjusted'].includes(designState(state, page));
  if (phase === 0) {
    // UI 设计稿按页面生成；需求文档确认前页面还不是独立产物，这里只提示等待确认。
    const designs = pagesListed(state)
      ? stagePages(state).map(page => row('UI 设计稿', page.name, `page:${page.id}`, designState(state,page) === 'skipped' ? '已跳过' : progressLabels[designProgress(state,page)],
        designed(page) ? action('查看设计稿','design-row-view',`data-page="${safe(page.id)}"`)
          : designState(state, page) === 'skipped' ? openButton(`page:${page.id}`, '查看') : openButton(`page:${page.id}`, '去生成')))
      : [row('UI 设计稿', '各页面的设计稿', 'doc:requirement', '待需求文档确认', openButton('doc:requirement', '查看需求文档'))];
    return [
      row('文档', '需求文档', 'doc:requirement', state.designStep === 0 ? (pending ? `待澄清 ${pending}` : '草稿待确认') : '已确认',
        pending ? `<button type="button" data-drawer="chat" data-key="doc:requirement">去澄清</button>` : openButton('doc:requirement')),
      ...designs
    ].join('');
  }
  if (phase === 1) {
    const contracts = ['bindings','review','confirmed'].includes(journey.stage) ? journey.apiInventory : [];
    const status = {config:'技术配置', 'inventory-review':'核对清单', bindings:'API 契约设计', review:'待确认', confirmed:'已完成'};
    return [
      row('文档','技术规划','doc:technical',status[journey.stage],openButton('doc:technical')),
      ...contracts.map(api => row('API 契约',api.name,'contract:' + api.id,
        progressLabels[contractProgress(state,api)],openButton('contract:' + api.id)))
    ].join('');
  }
  return developmentRows();
  if (phase === 3) return row('文档', '测试报告', 'doc:test-report', state.testStep ? '已生成' : '测试中', openButton('doc:test-report'));
  if (phase === 4) return [row('文档', '审查报告', 'doc:review-report', state.reviewStep ? '已生成' : '未开始', openButton('doc:review-report')), row('文档', '测试报告', 'doc:test-report', '已生成', openButton('doc:test-report'))].join('');
  return [row('文档', '需求文档', 'doc:requirement', '验收基线', openButton('doc:requirement')), developmentRows()].join('');
}

// 验收阶段的下一步：按服务就绪与验收状态给出预览、验收和提交操作。
function acceptanceBlock() {
  const servicesReady = deliveryServicesReady(state);
  const running = state.acceptancePreflightOriginPhase === 5 && state.acceptancePreflightStatus === 'checking';
  const failed = state.acceptancePreflightOriginPhase === 5 && state.acceptancePreflightStatus === 'failed';
  const frontend = state.dataJourney?.config.frontend !== false;
  // 不生成前端的应用没有页面预览，服务检查的文案只说“服务”。
  const serviceNoun = frontend ? '预览服务' : '服务';
  if (state.accepted) {
    return stepBlock('验收已通过', `<p>${state.released ? '本次代码和业务变更说明已提交。' : '可以提交本次代码和业务变更说明。'}</p>`,
      (state.isDemo ? action('重新演示验收', 'replay-acceptance') : '') + action(state.released ? '已提交并推送' : '提交并推送', 'release', `class="primary" ${state.released ? 'disabled' : ''}`), '验收结论');
  }
  const reject = action('不通过，提出修改意见', 'accept-reject');
  if (running) return stepBlock(`正在检查并启动${serviceNoun}`, `<p>重新读取当前运行状态；已运行的服务会保留，未运行的服务将自动启动。</p>${preflightRows()}<div class="list-row"><span>健康检查就绪</span><span>等待服务</span></div>`, reject, '服务检查');
  if (failed) return stepBlock(`${serviceNoun}未就绪`, `<p>${safe(state.acceptancePreflightError)}</p>${preflightRows()}<p class="hint">处理失败服务后，可在此重新检查，不需要离开验收页面再找启动入口。</p>`,
    action(state.acceptancePreflightServices.backend === 'failed' ? '查看后端服务日志' : '查看前端服务日志', state.acceptancePreflightServices.backend === 'failed' ? 'service-open-backend' : 'service-open-frontend') + action('重新检查并启动', 'go-acceptance', 'class="primary"') + reject, '服务检查');
  if (!servicesReady) return stepBlock('服务待检查', `<p>进入验收前会检查服务状态，并自动启动未运行的服务。</p>${preflightRows()}<div class="list-row"><span>健康检查就绪</span><span>待检查</span></div>`, action('重新检查并启动', 'go-acceptance', 'class="primary"') + reject, '服务检查');
  return stepBlock('项目启动完成', '<p>本轮服务已就绪，请按需求文档基线验收当前应用。</p>' + preflightRows(),
    (frontend ? '<button type="button" data-view="preview">打开预览</button>' : '') + action('验收通过', 'accept', 'class="primary"') + reject, '版本验收');
}

// 阶段的下一步：多产物阶段直接给出可执行的操作，单一文档的阶段引导到对应文档。
// 设计阶段的说明在 design-guide 里，和步骤条一起放进进度卡片。
function nextBlock() {
  const phase = state.phase;
  const start = (target, label) => `<button type="button" class="primary" data-action="dev-start" data-name="${safe(target.name)}" data-kind="${target.kind}">${label}</button>`;
  if (phase === 1) {
    const journey = state.dataJourney;
    if (journey.requirementChange) return stepBlock('确认需求变更','',openButton('doc:requirement','查看变更'));
    const pending = journey.stage === 'bindings' && journey.apiInventory.find(api => contractProgress(state,api) !== 'done');
    return pending ? stepBlock('继续设计契约','',openButton('contract:' + pending.id,safe(pending.name) + ' →'))
      : stepBlock('技术规划','',openButton('doc:technical','打开技术规划 →'));
  }
  if (phase === 2) {
    const next = pendingDevelopmentTargets(state)[0];
    return next
      ? stepBlock(`推荐下一项：${safe(next.name)}`, `<p>${developmentOrderHint(state)}</p>`, start(next, `开发${safe(next.name)} →`), '应用开发')
      : stepBlock('全部产物开发完成', '<p>本阶段产物已就绪，可以进入测试阶段。</p>', state.isDemo && state.reached > 2 ? openButton('doc:test-report', '查看测试报告 →') : action('进入测试阶段 →', 'go-test', 'class="primary"'), '应用开发');
  }
  if (phase === 3) return stepBlock(state.testStep ? '测试已完成，可以进入审查阶段' : '测试尚未开始', `<p>${state.testStep ? '审查阶段会对本轮工程代码做全量审查。' : '打开测试报告，完成构建检查并选择是否执行性能测试。'}</p>`, state.testStep ? action('进入审查阶段 →', 'go-review', 'class="primary"') : `<button type="button" class="primary" data-node="doc:test-report">打开测试报告 →</button>`, '测试');
  if (phase === 4) return stepBlock(state.reviewStep ? '审查已完成，可以进入验收阶段' : '审查尚未开始', `<p>${state.reviewStep ? '进入验收前会重新检查应用服务，未运行的服务将自动启动。' : '打开审查报告，开始对本轮代码的全量审查。'}</p>`, state.reviewStep ? action('进入验收阶段 →', 'go-acceptance', 'class="primary"') : `<button type="button" class="primary" data-node="doc:review-report">打开审查报告 →</button>`, '代码审查');
  return acceptanceBlock();
}

// 阶段概览：下一步放在最前面，保证连接下一步的操作始终在首屏；其后汇总本阶段的交付产物与状态。从顶部阶段名可以回到这里。
// 设计阶段的下一步带步骤条，需求文档、UI 设计稿和进入计划阶段先后的位置一眼可见。
export function stageOverview() {
  const name = phases[state.phase];
  const developing = state.phase === 2;
  const change = state.dataJourney?.requirementChange;
  const finished = !change && (state.phase < state.reached || (state.phase === 5 && state.accepted));
  if (change && state.phase === 0) {
    return artifactHeader({crumbs:['工作台','设计阶段'],glyph:'design',title:'设计阶段',tag:'进行中',
      actions:openButton('doc:requirement','查看需求变更')})
      + stepBlock('新闻资讯 · 列表展示',`<p>${safe(change.before)} → ${safe(change.after)}</p>`);
  }
  const deliverable = deliverables[state.phase];
  const next = state.phase === 0 ? designProgressStrip() : nextBlock();
  return `${artifactHeader({ crumbs: ['工作台', `${name}阶段`], glyph: stageGlyphs[state.phase], actions:state.phase === 0 ? designHeaderActions() : '', title: `${name}阶段`, tag: finished ? '已完成' : '进行中', tone: finished ? 'tag-ok' : '', meta: `本阶段交付：${typeof deliverable === 'function' ? deliverable(state) : deliverable}` })}
    <section class="artifact-section">${sectionHeading('flow', '下一步')}${next}</section>
    <section class="artifact-section">${sectionHeading('files', '本阶段产物')}<table class="video-table overview-table${developing ? ' development-overview-table' : ''}"><thead><tr><th>产物</th>${developing ? '<th class="overview-description">功能描述</th><th>数据来源</th>' : ''}<th>状态</th><th>下一步</th></tr></thead><tbody>${overviewRows()}</tbody></table></section>`;
}
