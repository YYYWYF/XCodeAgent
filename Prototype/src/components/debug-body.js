import { safe } from '../state.js';
import { jsonTypes, parseBody } from '../data/api-debug.js';

// JSON 对象逐字段编辑，根数组和标量保留在 JSON 视图，避免改变请求格式。
function rowsFromBody(body) {
  const value = parseBody(body);
  if (value === undefined) return [];
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('根节点不是对象，请使用 JSON 编辑。');
  return Object.entries(value).map(([name,item]) => ({
    name, type:item === null ? 'null' : Array.isArray(item) ? 'array' : Number.isInteger(item) ? 'integer' : typeof item,
    value:typeof item === 'string' ? item : JSON.stringify(item)
  }));
}

// 只在开始编辑后保留表格草稿，未修改的原始 JSON 无需重新序列化。
export function editBodyRows(draft) {
  return draft.bodyRows ??= rowsFromBody(draft.body);
}

// 序列化前检查类型和重名字段，防止静默覆盖或将数字转成字符串。
export function syncBodyRows(draft) {
  if (!draft.bodyRows) return;
  const fields = new Map();
  for (const {name,type,value} of draft.bodyRows) {
    if (!name.trim()) throw new Error('请填写请求体字段名。');
    if (fields.has(name)) throw new Error(`请求体字段 ${name} 重复。`);
    let item = value;
    if (type !== 'string') {
      try {
        item = JSON.parse(value);
        const actual = item === null ? 'null' : Array.isArray(item) ? 'array' : typeof item;
        if (type === 'integer' ? !Number.isInteger(item) : actual !== type) throw new Error();
      } catch { throw new Error(`请检查字段 ${name} 的值，类型应为 ${type}。`); }
    }
    fields.set(name,item);
  }
  draft.body = fields.size ? JSON.stringify(Object.fromEntries(fields),null,2) : '';
}

// 切换编辑方式前校验，失败时仍停留在当前视图，保留输入。
export function changeBodyView(draft, view) {
  if (view === 'fields') rowsFromBody(draft.body);
  else syncBodyRows(draft);
  draft.bodyRows = null;
  draft.bodyView = view;
}

// 与编辑接口沿用同一组字段类型，调试时最后一列填写本次请求的实际值。
export function debugBody(draft, tabs) {
  let rows;
  try { rows = draft.bodyRows || rowsFromBody(draft.body); } catch { rows = null; }
  const raw = draft.bodyView === 'json' || !rows;
  const tools = tabs([['fields','表单'],['json','JSON']],raw ? 'json' : 'fields','body-view','请求体视图','api-view-switch');
  const head = `<div class="api-exchange-label"><strong>请求体</strong><div class="api-response-tools">${raw ? '' : '<button class="section-link" type="button" data-body-add>＋ 添加字段</button>'}${tools}</div></div>`;
  if (raw) return head + `<textarea data-debug-field="body" class="api-json" aria-label="请求体" rows="8" placeholder="输入 JSON 请求体">${safe(draft.body)}</textarea>`;
  if (!rows.length) return head + `<p class="muted">当前请求未设置请求体。${draft.path.length || draft.query.length ? '路径和查询参数请在「请求参数」中填写。' : ''}</p>`;
  return head + `<table class="video-table api-exchange-table body-fields"><colgroup><col class="api-col-key"><col class="api-col-type"><col><col class="api-col-remove"></colgroup>
    <thead><tr><th>字段</th><th>类型</th><th>值</th><th aria-label="操作"></th></tr></thead><tbody>
    ${rows.map(({name,type,value},i) => `<tr>
      <td><input aria-label="请求体字段 ${i+1}" data-body-field="name" data-index="${i}" value="${safe(name)}" placeholder="字段名"></td>
      <td><select aria-label="字段 ${i+1} 类型" data-body-field="type" data-index="${i}">${jsonTypes.map(t=>`<option ${type===t?'selected':''}>${t}</option>`).join('')}</select></td>
      <td><input aria-label="字段 ${i+1} 值" data-body-field="value" data-index="${i}" value="${safe(value)}" placeholder="${['object','array'].includes(type) ? '输入 JSON' : '填写值'}"></td>
      <td class="api-exchange-remove"><button type="button" class="ghost" aria-label="移除字段 ${i+1}" data-body-remove="${i}">×</button></td>
    </tr>`).join('')}</tbody></table>`;
}
