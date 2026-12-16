import { safe } from '../state.js';
import { parseBody } from '../data/api-debug.js';
import { syncBodyRows } from './debug-body.js';

// 参数组跟随当前接口，维护入口与选择器相邻。
export function presetControls(draft) {
  const current = draft.presets[draft.preset];
  const options = draft.presets.map(({name},i)=>`<option value="${i}" ${String(i)===draft.preset?'selected':''}>${safe(name)}</option>`).join('');
  return `<div class="preset-controls">
    <label>参数组<select data-debug-preset><option value="">自定义</option>${options}</select></label>
    <span class="hint" data-preset-change>${current && draft.presetDirty?'已修改':''}</span>
    <button type="button" class="section-link" data-preset-action="edit">${current?'管理参数组':'保存参数组'}</button></div>`;
}

// 在请求区内完成另存、更新和删除，不离开调试上下文。
export function presetEditor(draft) {
  if (!draft.editingPreset) return '';
  const existing = draft.preset !== '';
  const remove = draft.editingPreset === 'delete';
  return `<div class="preset-editor">
    <span class="hint">${remove ? '删除此参数组？当前请求内容会保留。' : '仅在本次原型会话中保存请求方式、地址、路径参数、查询参数和请求体。'}</span>
    <div class="actions"><input data-preset-name aria-label="参数组名称" placeholder="参数组名称" maxlength="40" value="${safe(draft.presetName)}" ${remove?'disabled':''}>
    ${existing?'<button type="button" data-preset-action="delete">'+(remove?'确认删除':'删除')+'</button>':''}
    <button type="button" data-preset-action="cancel">取消</button>
    ${remove?'':(existing?'<button type="button" data-preset-action="save-as">另存为</button>':'')+'<button type="button" class="primary" data-preset-action="save">保存</button>'}</div>
    ${draft.presetError?`<span role="alert">${safe(draft.presetError)}</span>`:''}</div>`;
}

// 参数组只保存请求输入副本，排除请求头、鉴权和响应，避免保存后被草稿联动修改。
export function updatePreset(draft, action) {
  draft.presetError = '';
  if (action === 'edit') {
    draft.editingPreset = true;
    draft.presetName = draft.presets[draft.preset]?.name || '';
    return;
  }
  if (action === 'delete') {
    if (draft.editingPreset !== 'delete') { draft.editingPreset = 'delete'; return; }
    draft.presets.splice(Number(draft.preset),1);
    draft.preset = '';
  } else if (action !== 'cancel') {
    const name = draft.presetName.trim();
    const index = action === 'save-as' || !draft.preset ? draft.presets.length : Number(draft.preset);
    if (!name) { draft.presetError = '请填写参数组名称。'; return; }
    if (draft.presets.some((p,i)=>i!==index && p.name===name)) { draft.presetError = '名称已存在，请换一个名称。'; return; }
    try { syncBodyRows(draft); parseBody(draft.body); }
    catch { draft.presetError = '请先检查请求体的字段和 JSON 格式。'; return; }
    const {method,address,path,query,body} = draft;
    draft.presets[index] = {name,fields:structuredClone({method,address,path,query,body,requestTab:body?'body':'params'})};
    draft.preset = String(index);
    draft.presetDirty = false;
  }
  draft.editingPreset = false;
}
