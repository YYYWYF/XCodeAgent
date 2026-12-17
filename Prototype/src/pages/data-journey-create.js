import { safe } from '../state.js';
import { icon } from '../components/icons.js';

// 新建应用和应用设置共用同一组图标选项。
export function appIconPicker(selected = '应用') {
  const choices = [['应用','grid'], ['桌面','monitor'], ['数据','data'], ['团队','users']];
  return `<div><span id="app-icon-label">应用图标</span><div class="icon-choices" role="radiogroup" aria-labelledby="app-icon-label">
    ${choices.map(([name,glyph]) => `<label><input type="radio" name="app-icon" value="${name}" aria-label="${name}" ${selected === name ? 'checked' : ''}> ${icon(glyph)}</label>`).join('')}
  </div></div>`;
}

// 与真实工程共用同一组预设色值，原型自身的操作控件保持灰阶。
const presets = [['默认紫','#6b3cf0'], ['招行红','#e60012'], ['蓝色','#1677ff']];

// 灰阶方块配合名称区分预设，色值框支持自定义输入。
export function themePicker(color = presets[0][1]) {
  const options = presets.map(([name,value]) => `<button type="button" data-color="${value}"><span aria-hidden="true"></span>${name}</button>`).join('');
  return `<div><label for="primary-color">应用主题色</label>
    <div class="theme-picker">${options}
      <input id="primary-color" name="primaryColor" value="${safe(color)}" required pattern="#[0-9a-fA-F]{6}" maxlength="7" spellcheck="false" title="请输入 #RRGGBB 格式的色值">
    </div></div>`;
}

// 只更新当前弹框，避免切换入口或工作台接管时清空附件及输入。
export function bindThemePicker(form) {
  const text = form.elements.primaryColor;
  const buttons = form.querySelectorAll('[data-color]');
  // 输入自定义色值时取消预设选中态。
  function update(value) {
    if (text.value !== value) text.value = value;
    buttons.forEach(button => button.setAttribute('aria-pressed',String(button.dataset.color === value.toLowerCase())));
  }
  buttons.forEach(button => button.onclick = () => update(button.dataset.color));
  text.oninput = () => update(text.value);
  update(text.value);
}
