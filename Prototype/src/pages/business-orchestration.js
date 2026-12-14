import { safe } from '../state.js';
import { action } from '../components/video-common.js';
import { apiCaseFields } from '../data/api-case-fields.js';
import { casePayload } from '../data/orchestration.js';

// 已知数字、布尔字段用对应控件，其他字段直接填文本。
function valueField(field, values, { side, index, listField, listIndex }) {
  const { name, type } = field;
  const value = Object.hasOwn(values, name) ? values[name] : '';
  const label = `案例 ${index + 1} ${side === 'input' ? '预期输入' : '预期结果'} ${listField ? `${listField} 第 ${listIndex + 1} 条 ` : ''}${name}`;
  const attrs = `name="${side}" aria-label="${safe(label)}" data-case-index="${index}" data-case-field="${safe(name)}"${listField ? ` data-list-field="${safe(listField)}" data-list-index="${listIndex}"` : ''}`;
  const control = type === 'boolean'
    ? `<select ${attrs}><option value="">未填写</option><option value="true" ${value === 'true' ? 'selected' : ''}>true</option><option value="false" ${value === 'false' ? 'selected' : ''}>false</option></select>`
    : `<input type="${type}" ${attrs} value="${safe(value)}" autocomplete="off">`;
  return `<label class="case-field"><code>${safe(name)}</code>${control}</label>`;
}

// 列表响应在同一单元格按记录展开，明确区分不校验和预期为空。
function listFields(field, values, index) {
  const list = safe(field.name);
  const records = Object.hasOwn(values, field.name) ? values[field.name] : undefined;
  const mode = records === undefined ? 'ignore' : records.length ? 'items' : 'empty';
  const attrs = `data-case-index="${index}" data-list-field="${list}"`;
  const rows = records?.map((record, listIndex) => `<div class="case-record">
    <div class="case-record-heading"><span>第 ${listIndex + 1} 条</span>${records.length > 1 ? `<button type="button" class="section-link" data-action="orchestration-remove-record" ${attrs} data-list-index="${listIndex}" aria-label="移除第 ${listIndex + 1} 条 ${list} 记录">移除</button>` : ''}</div>
    ${field.items.map(item => valueField(item, record, { side:'expected', index, listField:field.name, listIndex })).join('')}
  </div>`).join('');
  return `<div class="case-list"><label class="case-field"><code>${list}</code><select id="case-${index}-list-${list}" aria-label="案例 ${index + 1} 预期结果 ${list}" data-list-check ${attrs}>
    <option value="ignore">不校验</option><option value="empty" ${mode === 'empty' ? 'selected' : ''}>空列表</option><option value="items" ${mode === 'items' ? 'selected' : ''}>填写记录</option>
  </select></label>${rows || ''}${mode === 'items' ? `<button type="button" class="section-link" data-action="orchestration-add-record" ${attrs}>添加记录</button>` : ''}</div>`;
}

// 每个案例占一行，可以按场景区分多组输入与结果。
function caseFields(test, index, removable, inputs, outputs) {
  const number = index + 1;
  return `<tr>
    <td><input type="text" name="name" data-case-index="${index}" aria-label="案例 ${number} 场景" placeholder="例如：来源缺失" value="${safe(test.name)}"></td>
    <td><div class="case-fields">${inputs.map(field => valueField(field, test.input, { side:'input', index })).join('') || '<span class="hint">此接口无入参</span>'}</div></td>
    <td><div class="case-fields">${outputs.map(field => field.items ? listFields(field, test.expected, index) : valueField(field, test.expected, { side:'expected', index })).join('')}</div></td>
    <td>${removable ? `<button type="button" class="section-link" data-action="orchestration-remove-case" data-case-index="${index}" aria-label="移除案例 ${number}">移除</button>` : ''}</td>
  </tr>`;
}

// 在前置检查中编辑一个自然语言提示词和至少一条用户验收案例。
export function orchestrationForm(draft, endpoint) {
  const inputs = apiCaseFields(endpoint.input);
  const outputs = apiCaseFields(endpoint.output);
  return `<form id="orchestration-form" class="orchestration-form">
    <div class="orchestration-form-heading"><label for="orchestration-prompt">编排规则</label><span id="orchestration-resource-hint" class="hint">输入 @ 引用已登记资源</span></div>
    <div class="orchestration-editor">
      <textarea id="orchestration-prompt" name="prompt" rows="16" aria-describedby="orchestration-resource-hint" aria-controls="orchestration-mentions" aria-autocomplete="list">${safe(draft.prompt)}</textarea>
      <div id="orchestration-mentions" class="orchestration-mentions" role="listbox" aria-label="可引用的资源" hidden></div>
    </div>
    <div class="orchestration-form-heading"><strong>验收案例</strong>${action('添加案例', 'orchestration-add-case', 'class="section-link"')}</div>
    <p class="hint">留空的入参不发送，留空的结果字段不校验。</p>
    <table class="video-table orchestration-cases" aria-label="验收案例"><thead><tr><th scope="col">场景</th><th scope="col">预期输入</th><th scope="col">预期结果</th><th scope="col">操作</th></tr></thead><tbody>
      ${draft.cases.map((test, index) => caseFields(test, index, draft.cases.length > 1, inputs, outputs)).join('')}
    </tbody></table>
    <p role="alert" hidden></p>
    <div class="step-actions"><button type="submit" class="primary">生成开发任务</button></div>
  </form>`;
}

// 任务确认时保留原始规则，便于核对计划是否覆盖用户提交的内容。
export function orchestrationReview(draft, endpoint) {
  const resources = draft.resources.map(({ label }) => safe(label)).join('、');
  return `<details class="orchestration-review"><summary>查看编排规则与验收案例</summary><pre>${safe(draft.prompt)}</pre>${resources ? `<p class="hint">资源上下文 · ${resources}</p>` : ''}${orchestrationCases(draft, endpoint)}</details>`;
}

// 回顾与验收沿用逐字段展示，数组附带记录条数与各记录字段。
function caseValues(data, prefix = '') {
  return Object.entries(data).map(([field, value]) => {
    const name = `${prefix}${field}`;
    const display = Array.isArray(value) ? (value.length ? `${value.length} 条记录` : '空列表') : String(value);
    const records = Array.isArray(value) ? value.map((item, index) => caseValues(item, `${name}[${index + 1}].`)).join('') : '';
    return `<div><dt><code>${safe(name)}</code></dt><dd>${safe(display)}</dd></div>${records}`;
  }).join('');
}

// 执行后同时展示预期和实际响应，默认展开首个未通过的案例。
export function orchestrationCases(draft, endpoint) {
  const failed = draft.results.findIndex(result => !result.passed);
  return draft.cases.map((test, index) => {
    const result = draft.results[index];
    const { input, expected } = casePayload(endpoint, test);
    return `<details class="orchestration-case-result" ${index === (failed < 0 ? 0 : failed) ? 'open' : ''}>
      <summary>${safe(test.name.trim() || `案例 ${index + 1}`)}${result ? `<span class="task-status ${result.passed ? 'is-done' : ''}">${result.passed ? '通过' : '未通过'}</span>` : ''}</summary>
      <div class="orchestration-case-fields">
        <div><span>预期输入</span><dl class="case-values">${caseValues(input) || '<div><dd>未填写</dd></div>'}</dl></div>
        <div><span>预期结果</span><dl class="case-values">${caseValues(expected)}</dl></div>
        ${result ? `<div><span>实际结果（演示）</span><dl class="case-values">${caseValues(result.actual)}</dl></div>` : ''}
      </div>
    </details>`;
  }).join('');
}
