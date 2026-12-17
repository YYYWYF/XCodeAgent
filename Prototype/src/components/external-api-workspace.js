import { state, safe } from '../state.js';
import { apiExchange, exchangeRows, exchangeStructure, exchangeTabs, methodOptions, requestTabs } from './api-exchange.js';
import { externalResourceId, externalWorkspace, operationPath } from '../data/external-api.js';
import { factList } from './artifact-detail.js';
import { icon } from './icons.js';
import { externalImportForm, externalImportFooter, importModel } from './external-api-import.js';
import { isNoContentStatus } from '../data/api-debug.js';

const operationTabs = [['basic','基本信息'],['edit','编辑接口'],['debug','调试接口']];
const createTabs = [['manual','手动填写'],['import','从文档导入']];
const configTabs = [...requestTabs.slice(0,3),['response','响应体']];

// 已加入当前规划的接口保留在列表中，避免删除后留下断开的数据来源。
export function operationInUse(operation) {
  const id = externalResourceId(state.domain,operation);
  return Boolean(state.dataJourney?.bindings.some(binding => binding.resourceId === id) ||
    state.dataJourney?.confirmed?.sources.some(source => source.id === id));
}

// 域与接口列表保留左侧导航，选中的接口在邻近抽屉中展开。
export function externalResources() {
  const origin = state.domainConfigs[state.domain]?.url;
  if (!state.domains.length) return '<div class="aux-empty"><p>暂无接口域</p><p>添加接口域后，即可新增外部 API。</p><button data-aux="domain-new">＋ 新增域</button></div>';
  const tabs = state.domains.map(name => `<button type="button" data-domain="${safe(name)}" class="${state.domain === name ? 'active' : ''}">${safe(name)}</button>`).join('');
  const rows = state.domainApis[state.domain].map((operation,index) => {
    const selected = state.auxDetail === `api:${index}`;
    const used = operationInUse(operation);
    return `<div class="aux-api-row ${selected ? 'selected' : ''}">
      <button type="button" class="aux-api-target" data-api="${index}" aria-pressed="${selected}"><span class="tag">${safe(operation.method)}</span><strong>${safe(operation.name)}</strong><small>${safe(operationPath(operation))}</small></button>
      <button type="button" class="ghost" data-external-action="delete" data-index="${index}" aria-label="删除 ${safe(operation.name)}" ${used ? 'disabled title="该接口已被技术规划引用"' : ''}>删除</button>
    </div>`;
  }).join('');
  return `<div class="aux-tabs">${tabs}<button data-aux="domain-new">＋ 新增域</button></div>
    <div class="aux-api-list-head"><p class="hint">${origin ? safe(origin) : '接口按出入参粒度参与应用 API 适配。'}</p><div class="aux-actions"><button type="button" data-aux="domain-settings">域设置</button><button type="button" class="primary" data-aux="api-new">新增接口</button></div></div>
    ${rows || '<p class="aux-empty">尚未添加接口。</p>'}`;
}

// 新增和基本信息编辑共用字段，普通项目新增时从空白开始。
function basicForm(operation, editing, base) {
  return `<form id="external-basic-form" class="external-basic-form" data-editing="${editing}">
    <label for="external-name">接口名称<input id="external-name" name="name" value="${safe(operation.name)}" required></label>
    <div class="external-basic-address"><label for="external-method">请求方式<select id="external-method" name="method">${methodOptions(operation.method)}</select></label>
      <div><label for="external-address">接口路径<input id="external-address" name="address" placeholder="${base ? '例如 /objects/{id}' : '请输入 HTTP(S) 请求地址'}" value="${safe(operation.address)}" ${base ? 'aria-describedby="external-base-address"' : ''} required></label>
        ${base ? `<p class="hint" id="external-base-address">域名地址 ${safe(base)}</p>` : ''}</div></div>
    <label for="external-description">接口描述<textarea id="external-description" name="description" rows="2">${safe(operation.description)}</textarea></label>
    <div class="aux-actions"><button type="button" data-external-action="${editing ? 'cancel-basic' : 'close'}">取消</button><button class="primary">${editing ? '保存基本信息' : '创建接口'}</button></div>
  </form>`;
}

// 基本信息以只读形式排列，明确点击编辑后才进入表单。
function basicContent(operation, workspace) {
  if (workspace.basic) return basicForm(workspace.basic,true,workspace.base);
  return `<div class="external-basic-summary">${factList([['接口名称',`<div class="external-basic-name"><strong>${safe(operation.name)}</strong><button type="button" data-external-action="edit-basic">编辑</button></div>`],['请求方式',`<span class="tag">${safe(operation.method)}</span>`],
      ['接口路径',`<span class="external-path"><code>${safe(operationPath(operation))}</code><button type="button" class="section-link" data-external-action="copy-path">复制路径</button></span>`],['接口描述',safe(operation.description || '—')]])}</div>`;
}

// 请求体与响应体各有独立的结构、样例和说明草稿。
function bodyConfig(workspace) {
  const response = workspace.configTab === 'response';
  const section = response ? 'response' : 'request';
  const title = response ? '响应体' : '请求体';
  const {config} = workspace;
  const body = config[`${section}Body`];
  const view = workspace[`${section}View`];
  const status = response && config.responseStatus ? `<span class="tag">HTTP ${safe(config.responseStatus)}</span>` : '';
  if (response && isNoContentStatus(config.responseStatus)) {
    return `<div class="api-exchange-label"><strong>${title}</strong>${status}</div><p class="muted">此响应无正文。</p>`;
  }
  const parameterTypes = !response ? [[config.path,'路径参数'],[config.query,'查询参数']].filter(([rows]) => rows.length).map(([,label]) => label) : [];
  const empty = `未配置${title}。${parameterTypes.length ? `可在「请求参数」中查看${parameterTypes.join('和')}。` : ''}`;
  const structure = body.trim() ? exchangeStructure(body,config[`${section}Descriptions`]) : `<p class="muted">${empty}</p>`;
  return `<div class="api-exchange-label"><strong>${title}</strong><div class="api-response-tools">${status}
    ${exchangeTabs([['structure','结构'],['sample','样例']],view,'api-config-view',title + '视图','api-view-switch')}
    ${body ? '<button type="button" class="ghost" data-external-action="clear-body">清空</button>' : ''}</div></div>
    ${view === 'structure' ? structure
      : `<textarea class="api-json" data-config-body aria-label="${title}样例" placeholder="输入 JSON 样例" rows="9">${safe(body)}</textarea>`}`;
}

// 接口配置按请求参数、请求头、请求体和响应体排列。
function configContent(workspace) {
  const {configTab,config} = workspace;
  const content = configTab === 'params' ? exchangeRows('path','路径参数',config.path,true) + exchangeRows('query','查询参数',config.query,true)
    : configTab === 'headers' ? exchangeRows('headers','请求头',config.headers,true) : bodyConfig(workspace);
  return `<div data-api-config>${exchangeTabs(configTabs,configTab,'api-config-tab','接口配置栏目','api-exchange-tabs external-config-tabs')}<div class="external-operation-content">${content}</div></div>`;
}

// 编辑和调试之间显式同步，只有保存操作写入已登记接口。
function workspaceFooter(workspace) {
  if (workspace.tab === 'edit') return '<footer><button type="button" data-external-action="sync-debug">同步至调试接口</button><button type="button" class="primary" data-external-action="save-config">保存配置</button></footer>';
  if (workspace.tab === 'debug') return `<footer><button type="button" data-external-action="sync-edit" ${workspace.debug.result?.status >= 200 && workspace.debug.result.status < 300 ? '' : 'disabled'}>同步至编辑接口</button></footer>`;
  return '';
}

// 外部接口详情沿用公共抽屉外壳，并补齐三个一级页签。
export function externalOperationDetail() {
  const current = externalWorkspace(state);
  const creating = state.auxDetail === 'api-new' ? state.externalCreate : null;
  if (!current && !creating) return '';
  const {operation,workspace} = current || {};
  const title = creating ? '新增外部 API' : operation.name;
  const tab = creating?.method || workspace.tab;
  const importState = tab === 'import' ? importModel(creating.document) : null;
  const content = importState ? externalImportForm(creating.document,importState)
    : creating ? basicForm(creating.manual,false,state.domainConfigs[state.domain]?.url)
    : tab === 'edit' ? configContent(workspace)
    : tab === 'debug' ? apiExchange(workspace.debug,{base:workspace.base, addressLabel:'调试路径'})
    : basicContent(operation,workspace);
  return `<section class="aux-detail external-operation" aria-label="${creating ? '新增外部 API' : '外部 API 详情'}">
    <header><div class="external-operation-title"><span class="external-operation-icon">${icon('external')}</span><h2>${safe(title)}</h2></div><button type="button" data-aux="detail-close" aria-label="关闭详情">×</button></header>
    ${creating ? exchangeTabs(createTabs,tab,'external-create','新建方式','api-exchange-tabs external-operation-tabs')
      : exchangeTabs(operationTabs,tab,'external-tab','外部接口','api-exchange-tabs external-operation-tabs')}
    <div class="external-operation-body" data-view="${tab}" data-keep-scroll="external-${current?.index ?? 'new'}-${tab}">
      ${workspace?.confirmSync ? `<div class="notice external-sync-notice" role="status"><span>${workspace.confirmSync === 'sync-debug' ? '同步会替换调试中的试填参数和请求体。' : '同步会更新当前编辑草稿中的请求与响应样例。'}</span><div class="actions"><button type="button" data-external-action="cancel-sync">取消</button><button type="button" class="primary" data-external-action="confirm-sync">确认同步</button></div></div>` : ''}
      ${workspace?.error ? `<p class="notice" role="alert">${safe(workspace.error)}</p>` : ''}${content}</div>
    ${importState ? externalImportFooter(importState) : workspace ? workspaceFooter(workspace) : ''}
  </section>`;
}
