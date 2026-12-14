import { screenshotReference } from './data/requirement-import.js';
import { buildPortalRequirement } from '../showcase/requirement-case.js';
import { attachmentChips } from './components/requirement-editor.js';
import { toast } from './components/feedback.js';

const drafts = new WeakMap();

// 将材料选择暂存于当前创建表单，避免重绘其它已经填写的字段。
function creationDraft(form) {
  if (!drafts.has(form)) drafts.set(form, {});
  return drafts.get(form);
}

// 用调用方准备的附件初始化创建表单，之后沿用相同的增删和提交逻辑。
export function prefillRequirementMaterials(form, materials) {
  drafts.set(form, structuredClone(materials));
  refreshMaterials(form);
}

// 更新材料附件、描述提示和必填状态，不抢焦点或移动表单视口。
function refreshMaterials(form) {
  const materials = creationDraft(form);
  const hasMaterials = Object.keys(materials).length > 0;
  const text = form.querySelector('#description');
  text.required = !hasMaterials && !text.value.trim();
  text.placeholder = hasMaterials ? '可继续编辑需求描述，或补充材料未说明的规则、页面和操作' : '描述应用目标、用户、页面和业务规则';
  form.querySelector('#requirement-description-label').textContent = hasMaterials ? '需求描述与补充说明' : '应用需求描述 *';
  form.querySelector('.req-editor-hint').textContent = materials.screenshot?.length
    ? `已添加 ${materials.screenshot.length} 张 UI 截图；仅用于提取系统页面信息和视觉参考，请勿上传其他类型图片。`
    : '可添加 PRD 文档、HTML 原型或老系统 UI 截图；图片材料仅限系统界面截图，请勿上传其他图片。';
  const attachments = form.querySelector('#requirement-attachments');
  attachments.innerHTML = attachmentChips(materials) || '<span class="req-attachment-empty">添加的材料将显示在这里</span>';
  attachments.classList.toggle('is-empty', !hasMaterials);
  // “PRD文档 / HTML原型 / UI截图”是可以连续点击的添加入口，按钮文字保持不变；已添加的材料只在下方附件区显示。
}

// 按材料组合初始化各自的需求条目、澄清问题和视觉参考。
export function prepareRequirementImport(form, showcase) {
  const materials = creationDraft(form);
  const intro = form.querySelector('#description').value.trim();
  const { document: documentSource, html, screenshot = [] } = materials;
  const hasScreenshots = screenshot.length > 0;
  if (!intro && !documentSource && !html && !hasScreenshots) {
    toast('请填写应用需求描述。');
    form.querySelector('#description').focus();
    return null;
  }
  // 只有案例入口能整理预置材料；普通项目记录本人提交的描述和附件。
  const attachments = Object.values(materials).flat();
  if (showcase && attachments.length && attachments.every(file => file.showcase)) {
    return buildPortalRequirement(materials, intro);
  }
  const description = intro || '请根据已添加的需求材料补充应用目标和业务规则。';
  const frontend = form.elements['generate-frontend'].checked;
  const sourceKind = Object.keys(materials)[0] || '';
  return {
    description,
    review:{
      materials:{...materials}, sourceKind, sourceScreenshotIndex:0,
      sections:{
        '概览':[{id:'scope',title:'应用目标',body:description}],
        '页面':frontend ? [{id:'home',title:'首页',body:intro,operations:[]}] : [],
        '业务流程与规则':[], '角色与权限':[]
      },
      questions:[], answers:{}, answerDrafts:{},
      references:frontend && hasScreenshots ? {home:screenshotReference(screenshot)}
        : frontend && html ? {home:{kind:'html',name:html.name}} : {},
      generated:{}, focus:'', nextId:1
    }
  };
}

// 使用浏览器文件选择器登记用户输入。只预览可直接读取的内容，不执行导入的 HTML。
export function chooseMaterial(kind, onPick) {
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = {document:'.doc,.docx,.pdf,.md,.txt',html:'.html,.htm,.zip',screenshot:'image/*'}[kind];
  input.multiple = kind === 'screenshot';
  input.onchange = async () => {
    const materials = await Promise.all([...input.files].map(async file => {
      if (kind === 'screenshot') return { name:file.name, imagePath:URL.createObjectURL(file) };
      const readable = /\.(md|txt|html?)$/i.test(file.name);
      const excerpt = readable ? await file.slice(0, 32000).text() : '';
      return {name:file.name,excerpt};
    }));
    if (materials.length) onPick(materials);
  };
  input.click();
}

// 在创建表单打开文件选择器或移除材料，保留用户已填写的其它内容。
export function handleCreationMaterial(button) {
  const {req:type,kind} = button.dataset;
  const form = button.closest('#create-form');
  if (!form || !['pick','remove'].includes(type)) return false;
  const materials = creationDraft(form);
  if (type === 'pick') {
    chooseMaterial(kind, files => {
      if (!form.isConnected) return;
      if (kind === 'screenshot') materials.screenshot = [...(materials.screenshot || []),...files];
      else materials[kind] = files[0];
      refreshMaterials(form);
    });
    return true;
  } else if (kind === 'screenshot') {
    const screenshots = materials.screenshot || [];
    const index = Number(button.dataset.index);
    const remaining = screenshots.filter((_,fileIndex) => fileIndex !== index);
    if (remaining.length) materials.screenshot = remaining;
    else delete materials.screenshot;
  } else {
    delete materials[kind];
  }
  refreshMaterials(form);
  return true;
}
