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
  return `<section class="simple-card tech-config-group"><h3>后端工程</h3>
    <div class="tech-backend-options">
      ${configRadios('target', '新建表数据库环境', config.target, [['test','自备数据库'],['managed','模拟数据库']])}
      <fieldset class="tech-config-choice"><legend>行内第三方资源</legend><div class="tech-config-options">${integrationOptions.map(({ field, label }) => configCheckbox(field, label, config[field])).join('')}</div></fieldset>
    </div>
    <div class="tech-backend-section">
      ${configRadios('bankLogin', '登录认证', config.bankLogin, [['false','不启用登录认证'],['true','一事通认证']], authDetails)}
    </div>
    <section class="tech-backend-section tech-permissions" aria-labelledby="tech-permissions-title">
      <h4 id="tech-permissions-title">权限管理</h4>
      ${configCheckbox('permissions', '启用权限管理', config.permissions, !config.bankLogin)}
      <p id="tech-permissions-hint" class="hint" ${config.bankLogin ? 'hidden' : ''}>启用一事通认证后可配置。</p>
    </section>
  </section>`;
}

// 技术配置表单：只列出新建应用选定的方向对应的配置分组，行内直接修改；写入与校验见 src/data/tech-config.js。
export function techConfigForm() {
  const config = state.dataJourney.config;
  const groups = [
    // 前端工程：页面根路由决定首页和其余页面的挂载位置。
    config.frontend ? `<section class="simple-card tech-config-group tech-config-front"><h3>前端工程</h3>${configField('rootPath', '页面根路由', config.rootPath, { note: `首页路由 <code data-config-derived="homePath">${safe(config.homePath)}</code>` })}</section>` : '',
    config.backend ? backendConfig(config) : ''
  ].join('');
  const issue = techConfigIssue(state.dataJourney);
  const status = issue || (config.backend ? '确认后核对页面/API 清单。' : '确认后可生成技术规划。');
  return `<div class="tech-config-groups">${groups}</div><p class="hint tech-config-issue" role="status">${safe(status)}</p>`;
}
