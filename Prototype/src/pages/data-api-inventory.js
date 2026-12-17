import { state, safe } from '../state.js';
import { icon } from '../components/icons.js';
import { action } from '../components/video-common.js';
import { sectionHeading } from '../components/artifact-detail.js';
import { apiBindingReady, inventoryPageFor, planningCatalog, sourceInConfiguredDomain, sourceKindLabels, sourceVerification } from '../data/data-journey.js';
import { integrationOptions } from '../data/tech-config.js';

// 固定数据来源单选项的展示顺序，后续级联选择器只维护这一份定义。
const API_SOURCE_TYPES = Object.freeze([
  ['table',sourceKindLabels.table],['external-api',sourceKindLabels.feed],['new-table',sourceKindLabels['new-table']],['custom',sourceKindLabels.custom]
]);

// 清单里信息不完整的标记，提醒在确认前补充。
function apiIssue(api) {
  return !String(api.name || '').trim() ? '缺名称' : !String(api.purpose || '').trim() ? '缺功能描述' : '';
}

// 每项 API 契约 的来源配置：绑定记录、选中的来源资源，以及当前是否可作为已配置的来源。
function sourceOf(api) {
  const binding = state.dataJourney.bindings.find(item => item.apiId === api.id) || {};
  const reference = binding.sourceType === 'custom' ? null : planningCatalog(state).find(item => item.id === binding.resourceId);
  return { binding, reference, ready: apiBindingReady(state, binding) };
}

// 按来源类型列出可选资源；业务编排的资源在开发时按规则引用。
function sourceOptions(binding) {
  const catalog = planningCatalog(state);
  return binding.sourceType === 'table' ? catalog.filter(item => item.kind === 'table')
    : binding.sourceType === 'external-api' ? catalog.filter(item => item.kind === 'feed' && sourceInConfiguredDomain(state.dataJourney.config,item))
      : binding.sourceType === 'new-table' ? state.dataJourney.newTables.map(table => catalog.find(item => item.id === table.id)).filter(Boolean) : [];
}

// 来源类型下拉：选定类型后才能选择具体资源；占位文字在详情区变窄时也要放得下。
function sourceTypeControl(api, binding) {
  const types = state.dataJourney.config.backend ? API_SOURCE_TYPES
    : [['external-api',sourceKindLabels.feed],['planned',sourceKindLabels.planned]];
  const options = types.map(([value, label]) => `<option value="${value}" ${binding.sourceType === value ? 'selected' : ''}>${label}</option>`).join('');
  return `<select id="api-source-type-${safe(api.id)}" aria-label="${safe(api.name)} 的来源类型" data-api-id="${safe(api.id)}" data-api-field="sourceType"><option value="">选择类型</option>${options}</select>`;
}

// 在具体资源单元格原位录入新表表名；表单记下所在行的应用 API，已有声明的表时可以取消回到下拉。
function declarationForm(api, canCancel) {
  return `<form id="declare-planned-table" class="table-declare" data-api-id="${safe(api.id)}"><input id="planned-table-name" name="tableName" aria-label="新表表名" placeholder="输入表名，如 portal_news" maxlength="64" autocomplete="off" required><button type="submit" class="section-link">声明表名</button><span class="table-declare-help" tabindex="0" aria-label="建表说明"><span aria-hidden="true">!</span><span role="tooltip">建表语句由技术规划生成。</span></span>${canCancel ? action('取消', 'data-cancel-table-declaration', 'class="section-link"') : ''}</form>`;
}

// 具体资源：从已登记的资源里选择，下拉里可以直接去添加存量表、外部 API 或声明新表。
function sourceResourceControl(api, binding, options) {
  if (binding.sourceType === 'planned') return '<span class="muted">实现后登记接口</span>';
  const noSource = !binding.sourceType;
  const isCustom = binding.sourceType === 'custom';
  const isNewTable = binding.sourceType === 'new-table';
  // 没有已声明的表，或者刚从下拉里选了“声明新表”时，直接在单元格里录入表名。
  if (isNewTable && (!options.length || state.dataJourney.declaringTableFor === api.id)) return declarationForm(api, options.length > 0);
  const placeholder = noSource ? '先选类型'
    : isCustom ? '开发时按需引用资源'
      : isNewTable ? '选择待新建数据表'
        : options.length ? '选择数据资源' : binding.sourceType === 'table' ? '尚未添加存量表' : '尚未添加外部 API';
  const addOption = ['table','external-api'].includes(binding.sourceType)
    ? `<option value="__add__">＋ 添加${binding.sourceType === 'table' ? '数据库表' : '外部 API'}</option>` : '';
  const reserveOption = isNewTable ? '<option value="__reserve__">＋ 声明待新建数据表</option>' : '';
  const items = options.map(item => `<option value="${safe(item.id)}" ${item.id === binding.resourceId ? 'selected' : ''}>${safe(isNewTable ? item.tableName : item.apiName || item.label)}${item.operation ? ` · ${safe(item.operation)}` : ''}</option>`).join('');
  return `<select id="api-resource-${safe(api.id)}" aria-label="${isNewTable ? '待新建数据表' : '具体资源'}" data-api-id="${safe(api.id)}" data-api-field="resourceId" ${noSource || isCustom ? 'disabled' : ''}><option value="">${placeholder}</option>${items}${addOption}${reserveOption}</select>`;
}

// 配置状态：来源可用即已配置；选了外部 API 但还没调试通过时，在状态列给出调试入口。
function bindingStatus(api, { binding, reference, ready }) {
  const needsDebug = reference?.kind === 'feed' && sourceVerification(state, reference) !== 'passed';
  const status = state.dataJourney.declaringTableFor === api.id ? '待声明'
    : ready ? (binding.sourceType === 'planned' ? '已占位' : '已配置') : needsDebug ? '需先调试' : '待配置';
  return `<div class="api-state-cell"><span class="task-status ${ready ? 'is-done' : ''}">${status}</span>${needsDebug && !ready ? action('查看并调试', `data-open-binding-${api.id}`, 'class="section-link"') : ''}</div>`;
}

// 行尾的轻量文本按钮与表单的保存、取消共用位置。
function rowActions(content) {
  return `<td class="api-actions"><div>${content}</div></td>`;
}

// 根据是否有父页面绘制树线，名称和功能描述仍以表格列对齐。
function branchCell(page) {
  return `<td class="api-branch-cell${page ? ' is-child' : ''}" aria-hidden="true"></td>`;
}

// 编辑时只替换当前行的功能描述，新增时在同一列结构中填写名称和描述。
function editorRow(editor, page) {
  const form = 'api-inventory-edit';
  const name = editor.apiId
    ? `<span class="api-name">${icon('api')}<strong>${safe(editor.name)}</strong></span>`
    : `<input id="inventory-api-name" form="${form}" name="name" data-inventory-field="name" aria-label="API 名称" placeholder="输入 API 名称" value="${safe(editor.name)}" required>`;
  return `<tr class="api-row is-editing">${branchCell(page)}<td>${name}</td><td><textarea id="inventory-api-purpose" form="${form}" name="purpose" data-inventory-field="purpose" aria-label="功能描述" placeholder="输入功能描述" rows="2" required>${safe(editor.purpose)}</textarea></td>${rowActions(`<form id="${form}"><button type="submit" class="section-link api-save">保存</button>${action('取消', 'inventory-cancel', 'class="section-link"')}</form>`)}</tr>`;
}

// 接口表格行。核对时提供行内操作，绑定时显示来源控件和状态。
function apiRow(api, page, bindingStep) {
  const editor = state.dataJourney.inventoryEditor;
  if (!bindingStep && editor?.apiId === api.id) return editorRow(editor, page);
  const issue = apiIssue(api);
  const name = `<th scope="row"><span class="api-name">${icon('api')}<strong>${safe(api.name || '未命名 API')}</strong>${issue ? `<span class="tag">${issue}</span>` : ''}</span></th>`;
  const purpose = `<td class="api-purpose">${api.purpose ? safe(api.purpose) : '未填写'}</td>`;
  const cells = `${branchCell(page)}${name}${purpose}`;
  if (!bindingStep) {
    const attrs = `class="section-link" data-inventory-api="${safe(api.id)}" ${editor ? 'disabled' : ''}`;
    const edit = action('编辑', 'inventory-edit', `${attrs} id="inventory-edit-${safe(api.id)}" aria-label="编辑 ${safe(api.name)} 的功能描述"`);
    const remove = action('删除', 'inventory-delete', `${attrs} aria-label="删除 ${safe(api.name)}"`);
    return `<tr class="api-row">${cells}${rowActions(edit + remove)}</tr>`;
  }
  const source = sourceOf(api);
  const selected = state.dataJourney.selectedApiId === api.id ? ' is-selected' : '';
  return `<tr class="api-row${selected}">${cells}<td>${sourceTypeControl(api, source.binding)}</td><td>${sourceResourceControl(api, source.binding, sourceOptions(source.binding))}</td><td>${bindingStatus(api, source)}</td></tr>`;
}

// 折叠只收起接口行，页面、路由和新增入口保持可见；纯后端应用用独立接口分组。
function inventoryGroup(page, apis, bindingStep) {
  const pageId = page?.id || '';
  const editor = bindingStep ? null : state.dataJourney.inventoryEditor;
  const editingGroup = editor?.pageId === pageId;
  const key = `inventory-page:${pageId}`;
  const collapsed = page && !editingGroup && state.treeCollapsed[key];
  const branch = page && apis.length ? `<button type="button" class="api-tree-toggle" data-tree-toggle="${safe(key)}" aria-expanded="${!collapsed}" aria-controls="inventory-rows-${safe(pageId)}" aria-label="${collapsed ? '展开' : '折叠'} ${safe(page.name)} 的接口" ${editingGroup ? 'disabled' : ''}><i class="caret${collapsed ? ' is-collapsed' : ''}" aria-hidden="true"></i></button>` : '';
  const add = action('＋ 新增接口', 'inventory-add', `id="inventory-add-${safe(pageId)}" class="section-link" data-inventory-page="${safe(pageId)}" ${editor ? 'disabled' : ''}`);
  const route = page?.path ? `<small class="api-route">${safe(page.path)}</small>` : '';
  const title = `<span class="api-name">${icon(page ? 'page' : 'api')}<strong>${safe(page?.name || '独立接口')}</strong>${route}</span>`;
  const changing = editingGroup && editor.changingType;
  const paused = state.dataJourney.pausedApis?.[pageId]?.length || 0;
  const type = page.dynamic ? '动态页面' : '静态页面';
  const note = page.dynamic ? (apis.length ? `${apis.length} 项契约` : '请添加至少一项契约') : '无需调用接口';
  const impact = page.dynamic
    ? `改为静态页面后，${apis.length ? apis.length + ' 项契约及绑定将暂存，不参与本次规划。切回动态可恢复。' : '无需调用接口。'}`
    : `改为动态页面后，${paused ? '将恢复 ' + paused + ' 项契约及绑定。' : '需添加契约并配置数据来源。'}`;
  const attrs = `class="section-link" data-inventory-page="${safe(pageId)}"`;
  const ops = changing ? action('取消','inventory-cancel',attrs) + action(page.dynamic ? '确认改为静态' : '确认改为动态','inventory-apply-type',attrs)
    : action('修改类型','inventory-type',attrs + (editor ? ' disabled' : '')) + (page.dynamic ? add : '');
  const label = `<tr class="api-page-row"><td class="api-branch-cell">${branch}</td><th scope="row">${title}</th><td>${changing ? impact : `<span class="tag">${type}</span>　${note}`}</td>${bindingStep ? '<td colspan="3"></td>' : rowActions(ops)}</tr>`;
  const rows = apis.map(api => apiRow(api, page, bindingStep)).join('');
  const pending = editingGroup && !changing && !editor.apiId ? editorRow(editor, page) : '';
  return `${page || !bindingStep ? `<tbody>${label}</tbody>` : ''}<tbody id="inventory-rows-${safe(pageId)}" ${collapsed ? 'hidden' : ''}>${rows}${pending}</tbody>`;
}

// 每个页面和接口都使用同一张表的列，只有树线位于单独的窄列。
function inventoryTable(bindingStep) {
  const journey = state.dataJourney;
  const groups = new Map((journey.pages.length ? journey.pages : [null]).map(page => [page, []]));
  journey.apiInventory.forEach(api => groups.get(inventoryPageFor(journey, api)).push(api));
  const columns = bindingStep
    ? [['type','来源类型'], ['resource','具体资源'], ['status','状态']]
    : [['actions','操作']];
  columns.unshift(['name','页面 / API 契约'], ['purpose','功能描述']);
  const widths = columns.map(([key]) => `<col class="api-col-${key}">`).join('');
  const headings = columns.map(([key, label]) => `<th scope="col"${key === 'actions' ? ' class="api-actions"' : ''}>${label}</th>`).join('');
  const rows = [...groups].map(([page, apis]) => inventoryGroup(page, apis, bindingStep)).join('');
  return `<table class="video-table api-inventory${bindingStep ? ' is-binding' : ''}" aria-label="API契约清单"><colgroup><col class="api-col-tree">${widths}</colgroup><thead><tr><th class="api-branch-cell" aria-hidden="true"></th>${headings}</tr></thead>${rows}</table>`;
}

// 来源汇总：按来源归并已配置的应用 API，用来查看哪些应用 API 共用同一个来源。
function sourceSummary() {
  const groups = new Map();
  state.dataJourney.apiInventory.forEach(api => {
    const { binding, reference, ready } = sourceOf(api);
    if (!ready) return;
    const custom = binding.sourceType === 'custom';
    const key = custom ? `custom:${api.id}` : binding.resourceId;
    if (!groups.has(key)) {
      const label = custom ? sourceKindLabels.custom : `${reference.kind === 'new-table' ? reference.tableName : reference.label}（${sourceKindLabels[reference.kind]}）`;
      groups.set(key, { label, apis: [] });
    }
    groups.get(key).apis.push(api.name);
  });
  const items = [...groups.values()].map(group => `${safe(group.label)}：${group.apis.map(name => safe(name)).join('、')}`).join('；');
  return items ? `<p class="api-source-summary"><strong>来源汇总</strong>${items}</p>` : '';
}

// 为技术配置中启用的行内第三方资源补充使用位置和用途。
function integrationUsageSection() {
  const journey = state.dataJourney;
  const fields = integrationOptions.map(({ id, field, label }) => {
    const row = journey.scopes.find(item => item.resourceId === id);
    if (!row) return '';
    return `<div><strong>${label}</strong><label for="scope-${field}">使用位置</label><input id="scope-${field}" data-scope-id="${id}" data-scope-field="scope" value="${safe(row.scope)}" placeholder="填写页面、接口或业务流程"><label for="usage-${field}">用途</label><textarea id="usage-${field}" data-scope-id="${id}" data-scope-field="usage" rows="2" placeholder="说明该资源用于什么操作">${safe(row.usage)}</textarea></div>`;
  }).join('');
  return fields ? `<section class="artifact-section">${sectionHeading('grid', '行内第三方资源', '<span class="section-count">生成规划前填写</span>')}<div class="simple-card integration-usage-fields">${fields}</div></section>` : '';
}

// API契约清单：核对和绑定来源共用树形表格，按当前阶段显示操作。
export function apiInventoryDocument({ binding = false } = {}) {
  const journey = state.dataJourney;
  const total = journey.apiInventory.length;
  const sources = binding ? journey.apiInventory.map(sourceOf) : [];
  const configured = sources.filter(({ ready, binding: row }) => ready && row.sourceType !== 'planned').length;
  const placeholders = sources.filter(({ ready, binding: row }) => ready && row.sourceType === 'planned').length;
  const count = binding && !total ? '无需关联' : binding
    ? `${configured} / ${total} 已配置${placeholders ? ` · ${placeholders} 已占位` : ''}`
    : `${total} 项 API 契约${journey.apiInventory.some(apiIssue) ? ` · ${journey.apiInventory.filter(apiIssue).length} 条信息不完整` : ''}`;
  const direct = binding && !journey.config.backend && total;
  const toolbar = direct ? `<button type="button" data-pane="external" data-open-domain="${safe(journey.config.backendDomain)}">维护外部 API</button>` : '';
  const bindingContext = binding ? `${direct ? '' : sourceSummary()}${integrationUsageSection()}` : '';
  const plannedHint = placeholders ? '<p class="hint">待实现 API 可先按契约开发前端。后端实现并调试后，回到数据来源，将契约绑定到已登记的外部 API。</p>' : '';
  return `<section class="artifact-section">${sectionHeading('api', 'API契约清单', `<span class="section-count">${count}</span>${toolbar}`)}${inventoryTable(binding)}${plannedHint}${bindingContext}</section>`;
}
