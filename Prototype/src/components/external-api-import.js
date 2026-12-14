import { safe, state } from '../state.js';
import { importBase, importCandidates } from '../data/openapi-import.js';

// 从所选域及文档推导实际地址、重复项和可提交接口，预览和确认共用此结果。
export function importModel(draft) {
  const domain = state.domains.includes(draft.domain) ? draft.domain : '';
  const address = domain ? importBase(draft.spec?.servers || [],state.domainConfigs[domain]?.url) : '';
  const rows = importCandidates(draft.spec?.rows || [],address,state.domainApis[domain] || []);
  const eligible = rows.flatMap((row,index) => row.url && !row.duplicate ? [index] : []);
  return {domain,address,rows,eligible,selected:eligible.filter(index => draft.selected.includes(index))};
}

// 缺少可用地址时提示到已有接口域的设置中配置。
export function importAddressNote(draft, {address,domain}) {
  if (address) return `<code>${safe(address)}</code>`;
  if (!draft.spec || !domain) return '';
  return '地址不可用。请在「域设置」中填写有效的域名地址，或更换包含服务地址的文档。';
}

// 每一行都展示接口身份及转换结果，失败和重复项仍可核对。
export function importPreview(draft, {rows,eligible,selected}) {
  if (!draft.spec) return '';
  return `<div class="openapi-preview-heading"><h3>选择要导入的接口</h3><span class="muted">共 ${rows.length} 条</span></div>
    <div class="openapi-table"><table class="video-table"><colgroup><col class="openapi-col-check"><col class="openapi-col-method"><col class="openapi-col-path"><col><col class="openapi-col-status"></colgroup>
    <thead><tr><th><input type="checkbox" id="openapi-select-all" aria-label="选择全部可导入接口" ${eligible.length ? '' : 'disabled'} ${selected.length && selected.length === eligible.length ? 'checked' : ''}></th><th>方式</th><th>路径</th><th>接口名称</th><th>导入状态</th></tr></thead><tbody>
    ${rows.map((row,index) => {
      const available = Boolean(row.url && !row.duplicate);
      const status = row.duplicate ? '已存在，跳过' : row.error ? '无法导入' : !row.url ? '待配置地址' : row.warnings.length ? '需核对' : '可导入';
      const detail = row.error || (!row.duplicate ? row.warnings?.join('；') : '');
      return `<tr><td><input type="checkbox" data-openapi-row="${index}" aria-label="导入 ${safe(row.method)} ${safe(row.path)}" ${available ? selected.includes(index) ? 'checked' : '' : 'disabled'}></td>
        <td><span class="tag">${safe(row.method)}</span></td><td><code>${safe(row.path)}</code></td><td>${safe(row.name)}${row.tags ? `<small>${safe(row.tags)}</small>` : ''}</td>
        <td><span class="${available ? '' : 'muted'}">${status}</span>${detail ? `<small>${safe(detail)}</small>` : ''}</td></tr>`;
    }).join('')}
    </tbody></table></div>`;
}

// 在新增接口抽屉选择已有域和文件，文档解析完成后展开预览。
export function externalImportForm(draft, model) {
  const {spec,loading,fileName,error} = draft;
  return `<form class="openapi-form" id="openapi-import-form">
    <div class="openapi-target">
      <label for="openapi-domain">导入到接口域</label>
      <select id="openapi-domain" name="domain" required aria-describedby="openapi-address-note">${state.domains.map(domain => `<option value="${safe(domain)}" ${domain === model.domain ? 'selected' : ''}>${safe(domain)}</option>`).join('')}</select>
      <small class="muted" id="openapi-address-note">${importAddressNote(draft,model)}</small>
    </div>
    <div class="openapi-file"><div><strong>${safe(fileName || '接口定义文件')}</strong>
      <p class="hint" role="status">${loading ? '正在解析文档…' : spec ? safe([spec.version,spec.title].filter(Boolean).join(' · ')) : 'Swagger 2.0 或 OpenAPI 3.0 · JSON / YAML · 最大 2 MB'}</p></div>
      <button type="button" data-openapi-action="choose" ${loading ? 'disabled' : ''}>${fileName ? '更换文件' : '选择文件'}</button>
      <input type="file" id="openapi-file" accept=".json,.yaml,.yml" hidden></div>
    <p class="notice" data-openapi-error role="alert" ${error ? '' : 'hidden'}>${safe(error)}</p>
    <div data-openapi-preview>${importPreview(draft,model)}</div>
  </form>`;
}

// 提交按钮留在抽屉底部，滚动长清单时也可操作。
export function externalImportFooter({rows,selected}) {
  const count = selected.length;
  return `<footer class="openapi-footer"><span class="muted" data-openapi-count role="status">${rows.length ? `已选择 ${count} 条` : ''}</span>
    <button type="button" data-aux="detail-close">取消</button>
    <button class="primary" form="openapi-import-form" data-openapi-submit ${count ? '' : 'disabled'}>${count ? `导入 ${count} 条接口` : '导入'}</button></footer>`;
}
