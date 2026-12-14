import { safe } from '../state.js';

export const materialNames = { document:'PRD文档', html:'HTML原型', screenshot:'UI截图' };

// 把已添加材料绘制成需求输入框内的可移除附件标签。
export function attachmentChips(materials = {}) {
  const attachments = Object.entries(materialNames).flatMap(([kind, name]) => {
    const material = materials[kind];
    if (!material) return [];
    const files = Array.isArray(material) ? material : [material];
    return files.map((file,index) => ({kind,name,file,index}));
  });
  return attachments.map(({kind,name,file,index}) => {
    return `<span class="req-attachment-chip" title="${safe(file.name)}">
      <span class="req-attachment-icon" aria-hidden="true">▤</span><span class="req-attachment-name">${safe(file.name)}</span>
      <button type="button" data-req="remove" data-kind="${kind}" data-index="${index}" aria-label="移除${name} ${safe(file.name)}">×</button></span>`;
  }).join('');
}

// 在一个需求编辑框中同时展示附件和可编辑的需求文字。
export function requirementEditor(materials = {}, description = '') {
  const attachments = attachmentChips(materials);
  return `<div class="req-composer" id="requirement-editor">
    <div class="req-composer-topline">
      <div class="req-composer-actions"><span class="muted">添加需求材料</span><button type="button" data-req="pick" data-kind="document">PRD文档</button><button type="button" data-req="pick" data-kind="html">HTML原型</button><button type="button" data-req="pick" data-kind="screenshot">UI截图</button></div>
      <div class="req-attachment-list${attachments ? '' : ' is-empty'}" id="requirement-attachments" aria-label="已添加的参考材料">${attachments || '<span class="req-attachment-empty">添加的材料将显示在这里</span>'}</div>
    </div>
      <textarea id="description" rows="5" placeholder="描述应用目标、用户、页面和业务规则；也可以添加 PRD 文档、HTML 原型或多张老系统 UI 截图，再在这里补充说明">${safe(description)}</textarea>
  </div>`;
}
