import { state, safe } from '../state.js';
import { action } from '../components/video-common.js';
import { sourceKindLabels } from '../data/data-journey.js';

// 展示技术规划生成的 DDL、目标环境和引用该表的 API；接口详情的“开发数据表”步骤复用同一份展示。
// 环境与关联 API 并排一行，配合紧凑的等宽 DDL，保证接口详情里建表语句和确认按钮能同屏出现。
export function ddlPanel(table) {
  const target = table.target === 'simulated' ? '模拟数据库' : '自备数据库';
  return `<details class="data-resource" open><summary>${safe(table.name)}</summary>
    <p class="hint ddl-meta"><span>开发环境 · ${target}</span><span>关联 API · ${safe(table.usage)}</span></p>
    <pre class="data-sql"><code>${safe(table.sql)}</code></pre>
    ${action('复制建表语句', `data-copy-table-${table.id}`)}
  </details>`;
}

// 以生成 DDL 的同一份字段定义展示每张新建表的字段。
function tablePanel(table) {
  const rows = table.columns.map(column =>
    `<tr><td><code>${safe(column.name)}</code></td><td>${safe(column.type)}</td><td>${safe(column.name === 'id' ? '主键、自增' : column.constraints === 'NOT NULL' ? '必填' : '选填')}</td><td>${safe(column.purpose)}</td></tr>`
  ).join('');
  return `<section class="data-section"><h3>${safe(table.name)}</h3>
    <p>关联 API · ${safe(table.usage)}</p>
    <table class="video-table"><thead><tr><th scope="col">字段</th><th scope="col">类型</th><th scope="col">约束</th><th scope="col">用途</th></tr></thead><tbody>${rows}</tbody></table>
  </section>`;
}

const sourceKinds = { ...sourceKindLabels, table:'存量数据表' };

// 用一致的两列样式展示供开发核对的字段和值。
function planFacts(rows) {
  return `<dl class="data-plan-facts">${rows.map(([label,value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join('')}</dl>`;
}

// 应用接口使用自己的请求与响应契约，来源只标明实现需要引用的对象。
function apiContractPanel(binding, index) {
  const sources = binding.sources.map(source => source.kind === 'custom'
    ? `${sourceKindLabels.custom} · 开发时补充编排规则`
    : source.kind === 'planned'
      ? `${sourceKindLabels.planned} · 实现后登记到「${safe(source.domain)}」并联调`
    : `${sourceKinds[source.kind]} · ${safe(source.label)}`).join('<br>');
  return `<details class="data-resource" ${index === 0 ? 'open' : ''}>
    <summary><strong>${safe(binding.name)}</strong><code>${safe(binding.method)} ${safe(binding.path)}</code></summary>
    <p>${safe(binding.purpose)}</p>
    ${planFacts([['请求参数',`<code>${safe(binding.input)}</code>`],['响应字段',`<code>${safe(binding.output)}</code>`],['数据来源',sources]])}
  </details>`;
}

// 按资源归并引用，展开展示原始字段和使用该资源的应用 API。
function resourceReferencesPanel(sources, bindings, integrations) {
  const groups = ['table','feed','new-table'].map(kind => {
    const entries = sources.filter(source => source.kind === kind).map(source => {
      const fields = safe(source.fields?.join('、') || '未登记');
      const endpoints = bindings.filter(binding => binding.sources.some(item => item.id === source.id));
      const usage = endpoints.map(binding => safe(binding.name)).join('、');
      const schema = source.schema ? [['Schema',`<code>${safe(source.schema)}</code>`]] : [];
      const rows = kind === 'table' ? [...schema,['表字段',`<code>${fields}</code>`]]
        : kind === 'feed' ? [['外部接口',`<code>${safe(source.operation)}</code>`],
          ['请求参数',safe(source.requestFields?.join('、') || source.requestDefinition || '无')],['响应字段',safe(source.responseDefinition || '未登记')]]
        : [['开发环境',source.target === 'simulated' ? '模拟数据库' : '自备数据库']];
      return `<details class="data-resource" open><summary><strong>${safe(source.label)}</strong></summary>
        ${planFacts([...rows,['关联契约',usage]])}</details>`;
    }).join('');
    return entries ? `<section class="data-section"><h3>${sourceKinds[kind]}</h3>${entries}</section>` : '';
  }).join('');
  const labels = { approval:'孺牛审批', objectStorage:'对象存储', redis:'Redis' };
  const internal = Object.entries(integrations).filter(([,item]) => item).map(([key,item]) =>
    `<section class="data-resource"><strong>${labels[key]}</strong>${planFacts([['使用位置',safe(item.scope)],['用途',safe(item.usage)]])}</section>`
  ).join('');
  return `${groups}${internal ? `<section class="data-section"><h3>行内第三方资源</h3>${internal}</section>` : ''}`;
}

// 以已确认清单中的页面为入口，区分页面加载的读取依赖与业务操作。
function pageBindingsPanel(pages, plan) {
  return pages.map(page => {
    const bindings = plan.bindings.filter(binding => binding.pagePath === page.path);
    const interfaces = bindings.map(binding => {
      const trigger = binding.id === 'news-list' ? '页面加载及切换板块、翻页时读取' : '对应业务操作时调用';
      return `<li><strong>${safe(binding.name)}</strong><code>${safe(binding.method)} ${safe(binding.path)}</code><small>${trigger}</small></li>`;
    }).join('');
    return `<section class="data-section"><h3>${safe(page.name)} <code>${safe(page.path)}</code> <span class="tag">${page.dynamic ? '动态页面' : '静态页面'}</span></h3>
      <p>${safe(plan.design.visuals[page.id])}。</p>
      ${interfaces ? `<ul class="data-page-apis">${interfaces}</ul>` : '<p>静态页面，无需调用接口。</p>'}</section>`;
  }).join('');
}

// 依据确认后的需求、资源和应用配置展示可审阅的技术规划；标题区由技术规划产物详情统一提供。
export function plannedDataDocument() {
  const journey = state.dataJourney;
  const plan = journey.draft;
  if (!plan) return '';
  const { frontend, backend, bankLogin, permissions, applicationAgent, rootPath, homePath, clientId } = plan.configuration;
  const { bindings, sources } = plan;
  const resourceReferences = resourceReferencesPanel(sources, bindings, plan.integrations);
  const tabs = ['架构', ...(plan.hasDDL ? [sourceKindLabels['new-table']] : []), 'API 契约',
    ...(frontend ? ['页面绑定'] : []), ...(resourceReferences ? ['资源引用'] : []), ...(backend ? ['建表 DDL'] : [])];
  const section = tabs.includes(state.section) ? state.section : tabs[0];
  const delivery = [frontend && 'PC 端页面',backend && '应用后端',applicationAgent && '智能体工程'].filter(Boolean).join('、');
  const database = plan.target === 'managed' ? '模拟数据库' : '自备数据库';
  // 技术配置里确认的路由、环境和认证参数进入架构页；应用密钥不写入规划。
  const architecture = [['工程类型',backend ? '前后端工程' : '纯前端工程'],
    ...(!backend && plan.configuration.backendDomain ? [['后端接口域',`${safe(plan.configuration.backendDomain)} · ${safe(plan.configuration.backendUrl)}`]] : []),['交付范围',delivery || '未选择工程'],
    ...(frontend ? [['应用主题色',safe(plan.configuration.primaryColor)],['页面路由',`根路由 <code>${safe(rootPath)}</code>，首页 <code>${safe(homePath)}</code>`]] : []),
    ...(backend ? [['数据库环境',database],['登录认证',bankLogin ? '一事通认证' : '未启用'],['权限管理',permissions ? '启用' : '未启用']] : [])];
  if (plan.authTemplate) architecture.push(['工程模板','一事通认证'], ['clientId',`<code>${safe(clientId)}</code>`]);
  const views = {
    '架构': `<section class="data-section"><h3>应用范围</h3>${planFacts(architecture)}</section>
      <section class="data-section"><h3>设计依据</h3><p>${safe(plan.design.pageGoal)}</p>${plan.design.rules.map(rule => `<p><strong>${safe(rule.title)}　</strong>${safe(rule.body)}</p>`).join('')}</section>`,
    [sourceKindLabels['new-table']]: plan.newTables.map(tablePanel).join(''),
    'API 契约': bindings.map(apiContractPanel).join('') || '<p>本次规划无需调用接口。</p>',
    '页面绑定': pageBindingsPanel(plan.pages, plan),
    '资源引用': resourceReferences,
    '建表 DDL': plan.newTables.map(ddlPanel).join('') || '<div class="panel-empty">本次规划无需新建数据表。</div>'
  };
  return `<div class="data-plan doc-body">
    <div class="subtabs">${tabs.map(tab => `<button data-section="${tab}" class="${tab === section ? 'selected' : ''}">${tab}</button>`).join('')}</div>
    ${plan.revisionFeedback ? `<p class="data-revision-note">修改意见 · ${safe(plan.revisionFeedback)}</p>` : ''}
    ${views[section]}</div>`;
}

// 自备数据库需要先按已确认 DDL 建表；模拟数据库直接提供规划表结构。
export function mappingTableCheck(table) {
  const journey = state.dataJourney;
  if (table.target === 'simulated' || journey.development.tables[table.id] === 'ready') {
    return '<p class="hint" role="status">开发环境数据表已就绪。</p>';
  }
  return `<section class="simple-card"><h3>准备开发数据表</h3><p>请在自备数据库按已确认的 DDL 建表，再核对表结构。</p>${ddlPanel(table)}
    ${action('确认已在开发环境建表',`data-check-table-${table.id}`,'class="primary"')}</section>`;
}
