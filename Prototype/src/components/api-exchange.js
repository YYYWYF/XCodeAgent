import { safe } from '../state.js';
import { debugBody } from './debug-body.js';
import { presetControls, presetEditor } from './debug-presets.js';
import { addressPreview, httpMethods, jsonTree, jsonTypes, parseBody } from '../data/api-debug.js';

export const requestTabs = [['params','请求参数'],['headers','请求头'],['body','请求体'],['auth','鉴权'],['settings','设置']];
const responseTabs = [['body','响应体'],['headers','响应头'],['history','调用记录']];
const responseViews = [['formatted','格式化'],['raw','原始'],['structure','结构']];

// 为上下两层栏目统一使用可键盘操作的选项卡按钮。
export function exchangeTabs(items, active, control, label, className = 'subtabs') {
  return `<div class="${className}" role="tablist" aria-label="${label}">${items.map(([value,title]) =>
    `<button type="button" role="tab" aria-selected="${value === active}" class="${value === active ? 'selected' : ''}" data-${control}="${value}">${title}</button>`).join('')}</div>`;
}

// 渲染两处调试共用的请求方法下拉。
export function methodOptions(selected) {
  return httpMethods.map(method => `<option ${method === selected ? 'selected' : ''}>${method}</option>`).join('');
}

// 路径参数由地址派生，Query 和 Header 可添加、移除和编辑。
export function exchangeRows(kind, title, rows, editing = false) {
  const fixed = kind === 'path';
  const columns = `<colgroup>${editing || fixed ? '' : '<col class="api-col-enabled">'}<col class="api-col-key">${editing ? '<col class="api-col-type">' : ''}<col>${editing ? '<col>' : ''}${fixed ? '' : '<col class="api-col-remove">'}</colgroup>`;
  const options = ['string','integer','number','boolean'];
  const entries = rows.map((row,index) => {
    const label = `${title} ${index + 1}`;
    const attrs = `data-api-row="${kind}" data-index="${index}"`;
    return `<tr>
      ${editing || fixed ? '' : `<td><input type="checkbox" ${attrs} data-api-row-field="enabled" aria-label="启用 ${label}" ${row.enabled ? 'checked' : ''}></td>`}
      <td>${fixed ? `<code>${safe(row.name)}</code>` : `<input ${attrs} data-api-row-field="name" aria-label="${label} 键" placeholder="键" value="${safe(row.name)}">`}</td>
      ${editing ? `<td><select ${attrs} data-api-row-field="type" aria-label="${label} 类型">${options.map(type => `<option ${(row.type || 'string') === type ? 'selected' : ''}>${type}</option>`).join('')}</select></td>` : ''}
      <td><input ${attrs} data-api-row-field="value" aria-label="${fixed ? safe(row.name) + ' 路径参数' : label + ' 值'}" placeholder="${editing ? '样例值' : '值'}" value="${safe(row.value)}"></td>
      ${editing ? `<td><input ${attrs} data-api-row-field="description" aria-label="${label} 说明" placeholder="字段说明" value="${safe(row.description)}"></td>` : ''}
      ${fixed ? '' : `<td class="api-exchange-remove"><button type="button" class="ghost" data-api-row-remove="${kind}" data-index="${index}" aria-label="移除 ${label}">×</button></td>`}
    </tr>`;
  }).join('');
  return `<section class="api-exchange-fields" data-exchange-fields="${kind}">
    <div class="api-exchange-label"><strong>${title}</strong>${fixed ? '' : `<button type="button" class="section-link" data-api-row-add="${kind}">＋ 添加${kind === 'headers' ? '请求头' : '查询参数'}</button>`}</div>
    ${rows.length ? `<table class="video-table api-exchange-table">${columns}<thead><tr>${editing || fixed ? '' : '<th>启用</th>'}<th>键</th>${editing ? '<th>类型</th>' : ''}<th>${editing ? '样例值' : '值'}</th>${editing ? '<th>字段说明</th>' : ''}${fixed ? '' : '<th aria-label="操作"></th>'}</tr></thead><tbody>${entries}</tbody></table>` : `<p class="muted">暂无${title}。</p>`}
  </section>`;
}

// 响应和契约编辑共享 JSON 结构表，只有契约编辑提供字段类型和说明输入。
export function exchangeStructure(raw, descriptions = null) {
  let rows;
  try { rows = jsonTree(parseBody(raw)); }
  catch { return '<p class="muted">JSON 样例格式有误，请检查后再查看结构。</p>'; }
  if (!rows.length) return '<p class="muted">填写 JSON 样例后可查看结构。</p>';
  return `<table class="video-table api-structure">${descriptions ? '<colgroup><col class="api-col-key"><col class="api-col-type"><col></colgroup>' : ''}<thead><tr><th>字段</th><th>类型</th>${descriptions ? '<th>字段说明</th>' : ''}</tr></thead><tbody>${rows.map(row =>
    `<tr><td><code style="padding-inline-start:${row.depth * 14}px">${safe(row.name)}</code></td>${descriptions
      ? `<td><select data-json-type="${safe(row.key)}" aria-label="${safe(row.name)} 类型">${jsonTypes.map(type => `<option ${row.type === type ? 'selected' : ''}>${type}</option>`).join('')}</select></td><td><input data-json-description="${safe(row.key)}" aria-label="${safe(row.name)} 字段说明" placeholder="填写字段含义" value="${safe(descriptions[row.key])}"></td>`
      : `<td>${row.type}</td>`}</tr>`).join('')}</tbody></table>`;
}

// 请求区复用参数、请求头、正文、鉴权和设置的命名及顺序。
function requestContent(draft) {
  if (draft.requestTab === 'params') return exchangeRows('path','路径参数',draft.path) + exchangeRows('query','查询参数',draft.query);
  if (draft.requestTab === 'headers') return exchangeRows('headers','请求头',draft.headers);
  if (draft.requestTab === 'body') return debugBody(draft,exchangeTabs);
  if (draft.requestTab === 'auth') return `<div class="api-exchange-options">
    <label>鉴权类型<select data-debug-field="auth"><option value="none" ${draft.auth === 'none' ? 'selected' : ''}>无鉴权</option><option value="bearer" ${draft.auth === 'bearer' ? 'selected' : ''}>Bearer Token</option><option value="basic" ${draft.auth === 'basic' ? 'selected' : ''}>Basic Auth</option></select></label>
    ${draft.auth === 'bearer' ? `<label>Token<input type="password" autocomplete="off" data-debug-field="token" value="${safe(draft.token)}"></label>`
    : draft.auth === 'basic' ? `<label>用户名<input data-debug-field="username" value="${safe(draft.username)}"></label><label>密码<input type="password" autocomplete="off" data-debug-field="password" value="${safe(draft.password)}"></label>` : ''}
    </div>`;
  return `<div class="api-exchange-options"><label>请求超时（ms）<input data-debug-field="timeout" type="number" min="1" value="${safe(draft.timeout)}"></label><label class="check"><input data-debug-field="redirects" type="checkbox" ${draft.redirects ? 'checked' : ''}>自动跟随重定向</label></div>`;
}

// 响应头和调用记录在无结果时提供各自的空状态。
function responseContent(draft) {
  const {result} = draft;
  if (draft.responseTab === 'history') return draft.history.length ? `<ul class="api-call-history">${draft.history.map((entry,index) => `<li><code>${safe(entry.method)} ${safe(entry.address)}</code><span>${entry.status ? 'HTTP ' + entry.status : '请求失败'}</span><span>${entry.elapsed} ms</span><button type="button" data-api-load-call="${index}">载入参数</button></li>`).join('')}</ul>` : '<p class="muted">暂无调用记录。</p>';
  if (draft.responseTab === 'headers') return result && Object.keys(result.headers).length
    ? `<dl class="api-response-headers">${Object.entries(result.headers).map(([name,value]) => `<dt>${safe(name)}</dt><dd>${safe(value)}</dd>`).join('')}</dl>` : '<p class="muted">暂无响应头。</p>';
  if (!result) return draft.error ? '' : '<p class="muted">发送请求后在此查看响应体。</p>';
  if (!result.raw) return '<p class="muted">响应体为空。</p>';
  const {responseView} = draft;
  const body = responseView === 'raw' ? result.raw : JSON.stringify(JSON.parse(result.raw),null,2);
  return `<div class="api-response-tools">${exchangeTabs(responseViews,responseView,'api-response-view','响应体视图','api-view-switch')}
    ${responseView === 'structure' ? '' : '<button type="button" data-api-copy="body">复制</button>'}</div>
    ${responseView === 'structure' ? exchangeStructure(result.raw) : `<pre class="api-json">${safe(body)}</pre>`}`;
}

// 外部与开发接口共用请求和响应区，统一地址栏、次级页签和内容间距。
export function apiExchange(draft, { base = '', addressLabel = '请求地址', starting = false } = {}) {
  const {result} = draft;
  return `<section class="api-exchange" data-api-debug>
    <section class="request-panel" aria-label="请求">
    <div class="request-toolbar">
    <div class="exchange-heading"><strong>请求</strong>${presetControls(draft)}</div>
    ${presetEditor(draft)}
    <div class="api-exchange-request"><div class="api-exchange-address"><select data-debug-field="method" aria-label="请求方式">${methodOptions(draft.method)}</select>
      <input data-debug-field="address" aria-label="${addressLabel}" value="${safe(draft.address)}" placeholder="${base ? '输入接口路径' : '输入请求地址'}">
      <button type="button" class="primary" data-api-send ${starting ? 'disabled' : ''}>发送</button></div>
    ${base ? `<code class="api-exchange-url" data-api-url-preview>${safe(addressPreview(draft,base))}</code>` : ''}</div>
    ${exchangeTabs(requestTabs,draft.requestTab,'api-request-tab','请求栏目','api-exchange-tabs')}
    </div>
    <div class="api-exchange-content">${requestContent(draft)}${draft.bodyIssue ? `<p role="alert">${safe(draft.bodyIssue)}</p>` : ''}</div></section>
    <section class="api-exchange-response" aria-label="响应">
      <div class="api-exchange-status exchange-heading" role="status"><strong>响应</strong>
        ${result ? `<span class="tag">${result.status ? 'HTTP ' + result.status : '请求失败'}</span><span>${result.elapsed} ms</span><span>${result.bytes} B</span>` : ''}<span class="muted">模拟调试</span></div>
      ${draft.error || result?.error ? `<p class="notice" role="alert">${safe(draft.error || result.error)}</p>` : ''}
      ${exchangeTabs(responseTabs,draft.responseTab,'api-response-tab','响应栏目','api-exchange-tabs')}
      <div class="api-exchange-content">${responseContent(draft)}</div>
    </section>
  </section>`;
}
