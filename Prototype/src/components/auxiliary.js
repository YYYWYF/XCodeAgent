import { state, safe } from '../state.js';
import { portalNewsTable } from '../../showcase/portal-news.js';
import { chatSessions } from '../data/artifacts.js';
import { icon } from './icons.js';
import { databaseTableColumns } from '../data/data-journey.js';

import { externalOperationDetail, externalResources } from './external-api-workspace.js';

const labels = {
  history: ['对话管理', '每个产物的修改对话单独保存，可随时回到对应产物继续'],
  async: ['异步任务', '常规算力队列，后台执行，消耗码豆。'],
  tide: ['潮汐任务', '闲时算力队列，低优先级执行，不消耗码豆。'],
  data: ['数据源', '已接入的数据库连接与数据表，按字段粒度绑定'],
  external: ['外部 API', '已登记的接口域与外部接口，按出入参粒度绑定'],
  files: ['文件', '管理 Agent 的角色与工作方式'],
  skills: ['技能', '查看用户和内置技能'],
  settings: ['应用设置', '应用基础能力与环境配置']
};
const taskNames = [];

// 环境变量行按保存顺序渲染；输入即时回写状态，删除按钮按行序号移除。
function environmentVariableRows() {
  return state.environmentVariables.map((variable, index) => `<div class="environment-variable-row"><input aria-label="变量名" placeholder="变量名，如 API_BASE_URL" data-env-index="${index}" data-env-field="name" value="${safe(variable.name)}"><input aria-label="变量值" placeholder="取值" data-env-index="${index}" data-env-field="value" value="${safe(variable.value)}"><button type="button" data-aux="environment-remove" data-index="${index}" aria-label="删除环境变量">×</button></div>`).join('');
}

// 渲染跨阶段使用的侧边抽屉内容。
function drawerContent() {
  if (state.pane === 'history') {
    const sessions = chatSessions(state);
    const rows = sessions.map(session => `<button class="aux-row" data-chat="${safe(session.key)}"><strong>${safe(session.name)}</strong><span>${session.count} 轮</span></button>`).join('');
    return `<div class="aux-tabs"><button data-aux="session-regular" class="${state.sessionTab==='常规对话'?'active':''}">常规对话 ${sessions.length}</button><button data-aux="session-temporary" class="${state.sessionTab==='临时对话'?'active':''}">临时对话 0</button></div><p class="hint">每个产物的修改对话单独保存，点击可回到对应产物继续。</p>${state.sessionTab==='常规对话' ? rows || '<p class="aux-empty">还没有修改对话<br>在产物详情点击「修改」开始</p>' : '<p class="aux-empty">暂无临时对话</p>'}`;
  }
  if (state.pane === 'async') return `<div class="aux-tabs"><button data-aux="queue-active" class="${state.queueTab==='进行中'?'active':''}">进行中 0</button><button data-aux="queue-done" class="${state.queueTab==='已完成'?'active':''}">已完成 ${taskNames.length}</button></div><p class="aux-empty">当前没有${state.queueTab}的任务。</p>`;
  if (state.pane === 'tide') return '<p class="aux-empty">当前没有潮汐任务。</p>';
  if (state.pane === 'data') return state.databases.length ? `<div class="aux-tabs">${state.databases.map(n=>`<button data-database="${safe(n)}" class="${state.database===n?'active':''}">${safe(n)}</button>`).join('')}<button data-aux="database-new">＋ 新建数据库连接</button></div><div class="aux-api-list-head"><p class="hint">按字段粒度参与应用 API 绑定。</p><div class="aux-actions"><button data-aux="database-settings">连接设置</button><button data-aux="tables-add">添加数据表</button></div></div>${(state.databaseTables[state.database]||[]).map(t=>`<button class="aux-row" data-table="${safe(t)}"><span>${icon('data')}　${safe(t)}　›</span></button>`).join('') || '<p class="aux-empty">尚未添加数据表。</p>'}` : '<div class="aux-empty"><p>暂无数据库连接</p><p>创建连接后，可选择数据库表并添加用于字段绑定的数据表。</p><button data-aux="database-new">＋ 新增数据库连接</button></div>';
  if (state.pane === 'external') return externalResources();
  if (state.pane === 'files') return `<div class="aux-file-layout"><aside><strong>核心文件</strong><button class="aux-row">AGENTS.md</button></aside><div><div class="aux-actions"><strong>AGENTS.md</strong><button data-aux="save-file">保存</button></div><p class="hint">环境文件</p><label for="agent-file">内容</label><textarea id="agent-file" rows="16">${safe(state.agentFile)}</textarea></div></div>`;
  if (state.pane === 'skills') return `<div class="aux-tabs"><button data-aux="skills-user" class="${state.skillTab==='用户'?'active':''}">用户</button><button data-aux="skills-built-in" class="${state.skillTab==='内置'?'active':''}">内置</button></div><label for="skill-search">搜索技能</label><input id="skill-search" placeholder="搜索技能"><p class="aux-empty">${state.skillTab==='用户'?'暂无用户技能':'内置技能将在此展示'}</p>`;
  if (state.pane === 'settings') {
    const config = state.dataJourney?.confirmed?.configuration;
    const auth = config?.bankLogin ? '一事通认证' : '未启用';
    const authSummary = state.dataJourney?.config.backend ? `<h3>登录与权限</h3><p>登录认证 · ${auth}　权限管理 · ${config?.permissions ? '启用' : '未启用'}</p><p class="hint">在计划阶段的技术配置中调整。</p>` : '';
    return `<form id="settings-form"><div class="aux-settings-nav">基础信息　 /　导航模式　 /　认证　 /　页面埋点　 /　接口埋点　 /　环境变量</div><h3>基础信息</h3><label for="settings-name">应用名称</label><input id="settings-name" required value="${safe(state.name)}"><label for="settings-desc">应用场景</label><textarea id="settings-desc">${safe(state.description)}</textarea><h3>导航模式</h3><div class="inline-options"><label><input type="radio" name="layout" value="左侧导航" ${state.layout==='左侧导航'?'checked':''}>左侧导航</label><label><input type="radio" name="layout" value="顶部导航" ${state.layout==='顶部导航'?'checked':''}>顶部导航</label><label><input type="radio" name="layout" value="混合导航" ${state.layout==='混合导航'?'checked':''}>混合导航</label></div><label class="check"><input type="checkbox" name="header" ${state.useHeader?'checked':''}>开启头部</label><label class="check"><input type="checkbox" name="footer" ${state.useFooter?'checked':''}>开启底部</label>${authSummary}<h3>埋点</h3><label class="check"><input type="checkbox" name="pageTracking" ${state.pageTracking?'checked':''}>页面埋点</label><label class="check"><input type="checkbox" name="apiTracking" ${state.apiTracking?'checked':''}>接口埋点</label><h3>环境变量</h3><button type="button" data-aux="environment-add">＋ 新增环境变量</button>${environmentVariableRows()}<div class="aux-actions"><button class="primary">保存设置</button></div></form>`;
  }
  return '';
}

// 数据表和外部接口都在侧栏旁打开各自的详情。
function detail() {
  if (!state.auxDetail) return '';
  if (state.pane === 'external') return externalOperationDetail();
  const title = state.auxDetail.slice(6);
  const fields = databaseTableColumns(state,state.database,title).map(column => [column.name,column.type,column.purpose]);
  const tableBody = `<div class="table-source"><strong>${safe(state.database)}</strong>　<span class="tag">数据库直连</span><p class="hint">表结构只读，绑定映射按字段粒度引用。</p></div><h3>字段（${fields.length}）</h3><table class="video-table source-field-table"><thead><tr><th>字段名</th><th>类型</th><th>业务说明</th></tr></thead><tbody>${fields.map(row=>`<tr>${row.map(value=>`<td>${safe(value)}</td>`).join('')}</tr>`).join('')}</tbody></table><div class="aux-actions"><button type="button" data-aux="detail-close">返回</button></div>`;
  return `<section class="aux-detail" aria-label="数据来源详情"><header><div><strong>${safe(title)}</strong><small>查看和维护数据来源</small></div><button data-aux="detail-close" aria-label="关闭详情">×</button></header><div class="aux-body">${tableBody}</div></section>`;
}

// 公共表单弹框覆盖工作台，关闭后保留当前抽屉。
function auxModal() {
  if (!state.auxModal) return '';
  const database = state.auxModal === 'database-new' || state.auxModal === 'database-settings';
  const domain = state.auxModal === 'domain-new' || state.auxModal === 'domain-settings';
  const title = database ? (state.auxModal==='database-new'?'新建数据库连接':'连接设置') : domain ? (state.auxModal==='domain-new'?'新增域':'域设置') : '添加数据表';
  const content = database ? databaseConnectionForm()
    : domain ? externalDomainForm()
    : `<p>为「${safe(state.database)}」登记要引用的存量数据表。</p><label for="existing-table">表名 *</label><input id="existing-table" name="tableName" required maxlength="64"><label for="existing-fields">字段名 *</label><input id="existing-fields" name="fields" placeholder="多个字段请用逗号分隔" required>`;
  return `<div class="overlay aux-overlay"><form class="dialog small-dialog" id="aux-form"><div class="dialog-head"><h2>${title}</h2><button type="button" data-aux="modal-close" aria-label="关闭">×</button></div><div class="dialog-body">${content}</div><div class="dialog-foot"><button type="button" data-aux="modal-close">取消</button>${database?'<button type="button" data-aux="connection-test">检测连接</button>':''}<button class="primary">${database||domain?'保存':'添加数据表'}</button></div></form></div>`;
}

// 编辑域时回显该域的设置，新增域从空白开始。
function externalDomainForm() {
  const name = state.auxModal === 'domain-settings' ? state.domain : '';
  const config = state.domainConfigs[name] || {};
  return `<label for="domain-name">域名称</label><input id="domain-name" name="name" required value="${safe(name)}"><label for="domain-url">域名地址</label><input id="domain-url" name="url" placeholder="https://example.com" value="${safe(config.url)}"><label for="domain-description">说明</label><input id="domain-description" name="description" value="${safe(config.description)}">`;
}

// 新连接从空白开始，案例连接值只在演示中提供。
function databaseConnectionForm() {
  const editing = state.auxModal === 'database-settings';
  const config = editing ? state.databaseConfigs[state.database] || {} : state.isDemo ? portalNewsTable.connection : {};
  const dbid = config.mode === 'DBID';
  const inactive = dbid ? 'disabled' : '';
  return `<label for="connection-name">连接名称 *</label><input id="connection-name" name="name" required value="${safe(editing ? state.database : state.isDemo ? portalNewsTable.database : '')}">
    <label>连接方式</label><div class="inline-options"><label><input type="radio" name="mode" value="本地直连" ${dbid?'':'checked'}>数据库直连</label><label><input type="radio" name="mode" value="DBID" ${dbid?'checked':''}>DBID</label></div>
    <div data-connection="DBID" ${dbid?'':'hidden'}><label for="connection-dbid">DBID *</label><input id="connection-dbid" name="dbid" placeholder="请输入数据库标识" value="${safe(config.dbid)}" required ${dbid?'':'disabled'}></div>
    <div data-connection="本地直连" ${dbid?'hidden':''}>
      <label for="connection-host">数据库地址 *</label><input id="connection-host" name="host" placeholder="主机地址或 IP" value="${safe(config.host)}" required ${inactive}>
      <label for="connection-port">端口 *</label><input id="connection-port" name="port" placeholder="如 3306" value="${safe(config.port)}" required ${inactive}>
      <label for="connection-schema">Schema *</label><input id="connection-schema" name="schema" value="${safe(config.schema)}" required ${inactive}>
      <label for="connection-user">用户名 *</label><input id="connection-user" name="user" value="${safe(config.user)}" required ${inactive}>
      <label for="connection-password">密码 ${editing?'（留空表示不修改）':'*'}</label><input id="connection-password" name="password" type="password" autocomplete="new-password" value="${safe(!editing && state.isDemo ? portalNewsTable.password : '')}" ${editing?'':'required'} ${inactive}>
    </div>`;
}

// 抽屉与附属详情共用同一套打开和关闭状态。
export function auxiliaryDrawer() {
  if (!state.pane || !labels[state.pane]) return '';
  const [title, subtitle] = labels[state.pane];
  return `<section class="aux-drawer ${state.pane==='settings'?'aux-drawer-wide':''}" aria-label="${title}"><header><div><strong>${title}</strong><small>${subtitle}</small></div><button data-aux="close" aria-label="关闭辅助抽屉">×</button></header><div class="aux-body">${drawerContent()}</div></section>${detail()}${auxModal()}`;
}
