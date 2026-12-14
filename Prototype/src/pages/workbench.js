import { state, safe } from '../state.js';
import { phases } from '../data/mock-data.js';
import { auxiliaryDrawer } from '../components/auxiliary.js';
import { icon } from '../components/icons.js';
import { action } from '../components/video-common.js';
import { artifactTreePanel } from '../components/artifact-tree.js';
import { artifactByKey } from '../data/artifacts.js';
import { completedWorkSummary, developmentTargets } from '../data/development-data.js';
import { artifactDrawer } from './artifact-drawer.js';
import { stageOverview } from './stage-overview.js';
import { designView, materialDocument, productDocument, requirementDocument } from './video-design.js';
import { technicalDocument } from './data-journey.js';
import { apiDetail, pageDetail } from './artifact-development.js';
import { acceptanceBar, reviewReportDocument, testReportDocument } from './video-verification.js';
import { apiDebugCenter, applicationFilesPanel, pageDebugPanel, previewPanel } from './video-development.js';

// 文档类产物的详情渲染，键与产物树节点编号一致。
const documents = {
  'doc:requirement': requirementDocument, 'doc:product': productDocument, 'doc:technical': technicalDocument,
  'doc:test-report': testReportDocument, 'doc:review-report': reviewReportDocument
};

// 保留跨阶段的公共功能入口，图标按功能语义统一使用线框 SVG。
function rail() {
  const main = [['history','对话管理'],['data','数据源'],['external','外部 API'],['async','异步任务'],['tide','潮汐任务']];
  const bottom = [['files','文件'],['skills','技能'],['settings','设置']];
  const buttons = items => items.map(([id,title])=>`<button data-pane="${id}" class="${state.pane===id?'active':''}" title="${title}" aria-label="${title}">${icon(id)}</button>`).join('');
  return `<aside class="session-rail" aria-label="工作台功能导航"><div class="rail-primary">${buttons(main)}</div><span class="rail-spacer"></span><div class="rail-secondary">${buttons(bottom)}<span class="rail-user">S</span></div></aside>`;
}

// 产物树节点对应的详情；节点在当前阶段已不存在时回到阶段概览。
function artifactCenter() {
  const key = state.artifact;
  if (!key) return stageOverview();
  const kind = key.slice(0, key.indexOf(':'));
  if (kind === 'material') return materialDocument();
  if (documents[key]) return documents[key]();
  const artifact = artifactByKey(state, key);
  if (!artifact) return stageOverview();
  // 设计阶段的设计稿预览直接铺在页面详情里；计划及之后阶段从“查看设计稿”进入独立视图。
  if (state.paneView === 'design' && state.phase !== 0) return designView(artifact);
  if (state.paneView === 'debug') return apiDebugCenter();
  return kind === 'page' ? pageDetail(artifact) : apiDetail(artifact);
}

// 详情区外壳：调试、预览等自带滚动区域的视图占满高度，其余视图由详情区统一滚动。
function center() {
  const key = safe(`${state.view}|${state.artifact}|${state.paneView}`);
  if (state.view === 'preview') {
    return `<section class="work-center is-fill" data-keep-scroll="center:${key}">${state.phase === 5 ? previewPanel() : pageDebugPanel()}${state.phase === 5 && !state.accepted ? acceptanceBar() : ''}</section>`;
  }
  if (state.view === 'code') return `<section class="work-center is-fill" data-keep-scroll="center:${key}">${applicationFilesPanel()}</section>`;
  return `<section class="work-center ${state.paneView === 'debug' ? 'is-fill' : 'is-scroll'}" data-keep-scroll="center:${key}">${artifactCenter()}</section>`;
}

// 顶部：品牌、应用与版本、阶段导航和提交入口；开发阶段显示已完成产物数。
function topBar() {
  const version = state.versionMenu?'<div class="version-menu"><button data-action="version-menu">v1_0　当前版本</button></div>':'';
  const complete = state.completed.length;
  const total = developmentTargets(state).length;
  return `<header class="wb-top"><a href="#home" class="wb-home-link" title="返回欢迎页"><span class="wb-brand">D</span><strong>DevAgent Studio</strong></a><span class="wb-separator"></span><strong class="wb-app-name">${safe(state.name)}</strong><div class="version-wrap"><button class="version-select" data-action="version-menu">v1_0</button>${version}</div><nav class="phase-nav" aria-label="工作阶段">${phases.map((p,i)=>`<span class="phase-cell"><button data-phase="${i}" class="${state.phase===i?'active':''}" ${i>state.reached?'disabled':''} title="${state.phase===i?'查看阶段概览':`进入${p}阶段`}">● ${p}阶段${i===2&&state.reached>=2?` <small class="phase-count">${complete}/${total}</small>`:''}</button><span class="phase-arrow">→</span></span>`).join('')}<button class="release-action" data-action="release" ${state.accepted&&!state.released?'':'disabled'}>${state.released?'已提交并推送':'提交并推送'}</button></nav></header>`;
}

// 工作区页签：应用产物为默认视图，交付了前端的应用提供页面预览，代码页签查看工程文件。
function workTabs() {
  const tabs = [['artifacts','应用产物','files'], ...(state.dataJourney?.config.frontend === false ? [] : [['preview','页面预览','monitor']]), ['code','代码','dev']];
  return `<div class="work-tabs" role="tablist" aria-label="工作区视图">${tabs.map(([view,label,glyph]) => `<button type="button" role="tab" data-view="${view}" aria-selected="${state.view === view}" class="${state.view === view ? 'selected' : ''}">${icon(glyph)}${label}</button>`).join('')}</div>`;
}

// 需要确认的操作使用页面内弹窗呈现。
function modal() {
  if (!state.modal) return '';
  let title='', titleDescription='', body='', buttons='';
  const pageName = artifactByKey(state, state.artifact)?.name || '门户首页';
  if (state.modal==='ui-template') {
    title='选择页面模板'; body=`<p>为${safe(pageName)}选择版式模板。</p><label class="check"><input type="radio" name="template" value="资讯列表" checked>资讯列表</label><label class="check"><input type="radio" name="template" value="分区门户">分区门户</label><label class="check"><input type="radio" name="template" value="卡片列表">卡片列表</label>`; buttons=action('取消','close-modal')+action('使用此模板并生成','ui-template-use','class="primary"');
  } else if (state.modal==='switch-phase') {
    title=`切换到${phases[state.pendingPhase]}阶段？`; body=`<p>这将返回上游继续调整。确认后进入${phases[state.pendingPhase]}阶段。</p>`; buttons=action('取消','close-modal')+action('确认切换','confirm-phase','class="primary"');
  } else if (state.modal==='accept-reject') {
    title='验收未通过'; body='<p>请输入需要修改的问题，提交后回到开发阶段，在页面的修改对话中继续处理。</p><textarea id="accept-feedback" placeholder="描述需要修改的问题"></textarea>'; buttons=action('取消','close-modal')+action('提交意见','accept-feedback','class="primary"');
  } else if (state.modal==='checkpoint') {
    title='审阅并提交'; body=`<p>为本次验收前的代码创建版本。</p><label for="checkpoint-note">变更说明 *</label><textarea id="checkpoint-note">${safe(completedWorkSummary(state))}</textarea>`; buttons=action('取消','close-modal')+action('确认提交','checkpoint-confirm','class="primary"');
  } else if (state.modal==='release') {
    title='提交并推送';
    titleDescription='基于本次改动生成版本 · 推送到 v1_0';
    const releaseNote = state.releaseNote;
    const instructions = ['打包本次全部改动（页面 / 接口 / 数据源 / 配置）','提交到本地仓库并推送到版本 v1_0','版本号对应远端仓库中的一个分支名，每个版本各自占一个分支','推送后该版本仍可继续开发，再次提交','下方填写的变更说明会作为本次的业务变更记录写入提交历史，后续可在该版本内追溯'];
    body=`<div class="notice"><strong>提交并推送将执行以下操作：</strong><ul>${instructions.map(item=>`<li>${safe(item)}</li>`).join('')}</ul></div><label for="release-note">变更说明 *</label><textarea id="release-note" rows="3" maxlength="200" placeholder="请简要描述本次的主要变更内容">${safe(releaseNote)}</textarea><p class="hint"><span id="release-note-count">${[...releaseNote].length}</span> / 200</p><div class="grid"><div class="row"><strong>开发耗时（人天）：</strong></div><input id="studio-effort" type="number" min="0" step="0.5" aria-label="开发耗时（人天）" placeholder="人天" value="${safe(state.studioEffort)}"></div><div class="grid"><div class="row"><strong>以往开发耗时（人天）：</strong></div><div class="row productivity-effort-row"><select id="productivity-method" aria-label="以往开发方式"><option value="">请选择开发方式</option><option value="传统编程" ${state.productivityMethod==='传统编程'?'selected':''}>传统编程</option><option value="低代码" ${state.productivityMethod==='低代码'?'selected':''}>低代码</option></select><input id="previous-effort" type="number" min="0" step="0.5" aria-label="以往开发耗时（人天）" placeholder="人天" value="${safe(state.previousEffort)}"></div></div>`;
    buttons=action('取消','close-modal')+action('提交并推送','release-confirm','class="primary"');
  }
  return `<div class="overlay"><div class="dialog small-dialog"><div class="dialog-head"><div><h2>${title}</h2>${titleDescription?`<p class="muted">${safe(titleDescription)}</p>`:''}</div><button data-action="close-modal" aria-label="关闭">×</button></div><div class="dialog-body">${body}</div><div class="dialog-foot">${buttons}</div></div></div>`;
}

// 工作台主体：图标栏、产物树与详情区（或预览、代码视图）、右侧抽屉和公共抽屉共享同一外壳。
export function workbench() {
  const artifacts = state.view === 'artifacts';
  return `<div class="wb-shell">${topBar()}<div class="wb-body${state.drawer ? ' has-drawer' : ''}">${rail()}<div class="work-area">${workTabs()}<div class="work-main${artifacts ? '' : ' is-single'}">${artifacts ? artifactTreePanel() : ''}${center()}</div></div>${artifactDrawer()}</div>${auxiliaryDrawer()}${modal()}</div>`;
}
