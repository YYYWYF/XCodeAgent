import { serviceOrigin } from '../data/frontend-domain.js';
import { safe } from '../state.js';
import { appIconPicker, themePicker } from '../pages/data-journey-create.js';

// 两处共用已确认的参数展示，应用设置提供纯前端工程的换域入口。
export function engineeringSummary(state, editable = false) {
  const journey = state.dataJourney;
  const confirmed = journey?.settingsTechSummary;
  if (!confirmed) return '';
  const config = journey.config;
  const domain = journey.appliedBackendDomain;
  const address = serviceOrigin(state.domainConfigs[domain]?.url || '');
  const options = editable && !config.backend ? state.domains.map(name => {
    const origin = serviceOrigin(state.domainConfigs[name]?.url || '');
    return origin ? `<option value="${safe(name)}" ${name === domain ? 'selected' : ''}>${safe(name)} · ${safe(new URL(origin).host)}</option>` : '';
  }).join('') : '';
  const domainField = editable
    ? `<dt><label for="settings-backend-domain">后端接口域</label></dt><dd><select id="settings-backend-domain" name="backendDomain" required>${options}</select></dd>`
    : `<dt>后端接口域</dt><dd>${safe(domain)}</dd>`;
  return `<section class="settings-group" ${editable ? 'aria-labelledby="settings-engineering-title"' : 'aria-label="已确认的技术配置"'}>
    ${editable ? '<h3 id="settings-engineering-title">技术配置</h3>' : ''}
    <dl class="settings-summary">
      <dt>工程类型</dt><dd>${config.backend ? '前后端工程' : '纯前端工程'}</dd>
      ${config.backend ? `<dt>智能体工程</dt><dd>${config.applicationAgent ? '已启用' : '未启用'}</dd>` : ''}
    </dl>
    <div class="settings-tech-group">
      <h4>前端配置</h4>
      <dl class="settings-summary">
        <dt>页面根路由</dt><dd><code>${safe(confirmed.rootPath)}</code></dd>
        ${config.backend ? '' : `${domainField}<dt>域名地址</dt><dd ${editable ? 'id="settings-backend-address"' : ''}>${safe(address)}</dd>`}
      </dl>
      ${editable && !config.backend ? '<p class="hint">保存后，前端会访问新域。请确认新域支持现有 API 契约。</p>' : ''}
    </div>
    ${config.backend ? `<div class="settings-tech-group">
      <h4>后端配置</h4>
      <dl class="settings-summary">
        <dt>登录认证</dt><dd>${confirmed.bankLogin ? '一事通认证' : '未启用'}</dd>
        <dt>权限管理</dt><dd>${confirmed.permissions ? '已启用' : '未启用'}</dd>
        <dt>行内第三方资源</dt><dd>${safe(confirmed.resources.join('、') || '未启用')}</dd>
      </dl>
    </div>` : ''}
  </section>`;
}

// 应用外观可在各阶段维护，后端接口域在纯前端工程确认后可更换。
export function applicationSettings(state) {
  return `<form id="settings-form">
    <section class="settings-group" aria-labelledby="settings-basic-title">
      <h3 id="settings-basic-title">基础信息</h3>
      <dl class="settings-facts">
        <div><dt>应用名称</dt><dd>${safe(state.name)}</dd></div>
        <div><dt>应用需求描述</dt><dd>${safe(state.description || '未填写')}</dd></div>
      </dl>
    </section>
    <section class="settings-group" aria-labelledby="settings-appearance-title">
      <h3 id="settings-appearance-title">应用外观</h3>
      <div class="creation-appearance">${appIconPicker(state.appIcon)}${themePicker(state.dataJourney.config.primaryColor)}</div>
    </section>
    <section class="settings-group" aria-labelledby="settings-project-title">
      <h3 id="settings-project-title">项目与仓库</h3>
      <dl class="settings-facts">
        <div><dt>项目目录</dt><dd>${safe(state.projectPath || '未填写')}</dd></div>
        <div><dt>码云地址</dt><dd>${safe(state.repoUrl || '未填写')}</dd></div>
      </dl>
    </section>
    ${engineeringSummary(state, true)}
  </form>`;
}
