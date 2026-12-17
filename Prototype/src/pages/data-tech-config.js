import { serviceOrigin } from '../data/frontend-domain.js';
import { engineeringSummary } from '../components/application-settings.js';
import { state, safe } from '../state.js';
import { integrationOptions, techConfigIssue, yitongFields } from '../data/tech-config.js';

// 统一技术字段的标签层级；密钥用多行输入保留粘贴时的换行。
function configField(field, label, value, { note = '', required = false, multiline = false } = {}) {
  const id = `tech-${field}`;
  const attrs = `id="${id}" data-config-field="${field}" autocomplete="off" spellcheck="false"${required ? ' required' : ''}`;
  const control = multiline
    ? `<textarea ${attrs} rows="1">${safe(value)}</textarea>`
    : `<input ${attrs} type="text" value="${safe(value)}">`;
  return `<div class="tech-config-field"><label for="${id}">${label}${required ? ' <span aria-hidden="true">*</span>' : ''}</label>${control}${note ? `<p class="hint">${note}</p>` : ''}</div>`;
}

// 互斥选项统一用单选，并把组名提供给辅助技术。
function configRadios(field, label, selected, options, details = '') {
  const radios = options.map(([value, text]) => `<label class="check"><input type="radio" name="tech-${field}" value="${value}" data-config-field="${field}" ${String(selected) === value ? 'checked' : ''}>${text}</label>`).join('');
  return `<fieldset class="tech-config-choice"><legend>${label}</legend><div class="tech-config-options">${radios}</div>${details}</fieldset>`;
}

// 可独立启用的能力使用复选框，与单选项共用文字和间距。
function configCheckbox(field, label, checked, disabled = false) {
  return `<label class="check"><input id="tech-${field}" type="checkbox" data-config-field="${field}" ${checked ? 'checked' : ''} ${disabled ? 'disabled' : ''}>${label}</label>`;
}

// 认证参数随登录方式展开。权限管理单独展示，由认证状态决定是否可选。
function backendConfig(config) {
  const authDetails = `<div id="tech-auth-details" class="tech-auth-details" ${config.bankLogin ? '' : 'hidden'}>
    <div class="tech-config-fields">${yitongFields.map(field => configField(field, field, config[field], { required:true, multiline:field !== 'clientId' })).join('')}</div>
  </div>`;
  return `<div class="tech-backend-options">
      ${configRadios('target', '待新建数据表的数据库环境', config.target, [['test','自备数据库'],['managed','模拟数据库']])}
      <fieldset class="tech-config-choice"><legend>行内第三方资源</legend><div class="tech-config-options">${integrationOptions.map(({ field, label }) => configCheckbox(field, label, config[field])).join('')}</div></fieldset>
    </div>
    <div class="tech-backend-section">
      ${configRadios('bankLogin', '登录认证', config.bankLogin, [['false','不启用登录认证'],['true','一事通认证']], authDetails)}
    </div>
    <section class="tech-backend-section tech-permissions" aria-labelledby="tech-permissions-title">
      <h4 id="tech-permissions-title">权限管理</h4>
      ${configCheckbox('permissions', '启用权限管理', config.permissions, !config.bankLogin)}
      <p id="tech-permissions-hint" class="hint" ${config.bankLogin ? 'hidden' : ''}>启用一事通认证后可配置。</p>
    </section>`;
}

// 工程类型只在模板初始化前可选。
function projectTypes(config) {
  const types = [
    ['true','前后端工程','生成前端与后端，页面通过应用后端访问数据。'],
    ['false','纯前端工程','只生成前端，页面直接调用所选接口域的外部 API。']
  ];
  const choices = types.map(([value,title,hint]) => {
    const checked = String(config.backend) === value;
    return `<label class="tech-type"><input type="radio" name="tech-type" data-config-field="backend" id="tech-backend-${value}" value="${value}" ${checked ? 'checked' : ''}><span><strong>${title}</strong><small>${hint}</small></span></label>`;
  }).join('');
  const agent = config.backend ? `<div class="tech-project-title">${configCheckbox('applicationAgent','智能体工程',config.applicationAgent)}
      <span class="hint">生成智能体的前端交互和后端逻辑。</span></div>` : '';
  return `<div class="tech-project-title"><h3>工程类型</h3><span class="hint">确认后将初始化工程模板，工程类型${config.backend ? '和智能体工程均' : ''}不可更改。</span></div>
    <div class="tech-types" role="radiogroup" aria-label="工程类型">${choices}</div>
    ${agent}`;
}

// 只展示当前工程需要配置的参数。
export function techConfigForm() {
  if (state.dataJourney.typeLocked) return `<div class="tech-config-groups">${engineeringSummary(state)}</div>`;
  const config = state.dataJourney.config;
  const route = configField('rootPath', '页面根路由', config.rootPath, {
    note: `所有页面路径的公共前缀。首页路径为 <code data-config-derived="homePath">${safe(config.homePath)}</code>`
  });
  const domains = state.domains.map(name => {
    const origin = serviceOrigin(state.domainConfigs[name]?.url || '');
    return `<option value="${safe(name)}" ${config.backendDomain === name ? 'selected' : ''} ${origin ? '' : 'disabled'}>${safe(name)} · ${safe(origin ? new URL(origin).host : '未配置有效域名')}</option>`;
  }).join('');
  const address = `<div class="tech-config-field"><label for="tech-backendDomain">后端接口域 <span aria-hidden="true">*</span></label>
    <select id="tech-backendDomain" data-config-field="backendDomain" required><option value="">${domains ? '请选择接口域' : '尚未添加接口域'}</option>${domains}<option value="" data-add-domain>＋ 添加接口域</option></select>
    <div class="tech-config-help"><p class="hint">页面通过所选域的地址直接调用外部 API。</p><button type="button" class="ghost" data-pane="external">维护接口域</button></div></div>`;
  const groups = `${projectTypes(config)}
    <div class="tech-config-group">
      <section class="tech-project"><strong>前端配置</strong><div class="tech-config-front">${route}${config.backend ? '' : address}</div>
      </section>
      ${config.backend ? `<section class="tech-project"><strong>后端配置</strong>${backendConfig(config)}</section>` : ''}
    </div>`;
  const status = config.backend || config.backendDomain ? techConfigIssue(state) : '';
  return `<div class="tech-config-groups">${groups}</div><p class="hint tech-config-issue" role="status" ${status ? '' : 'hidden'}>${safe(status)}</p>`;
}
