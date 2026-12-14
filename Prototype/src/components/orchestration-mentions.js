import { state, safe } from '../state.js';
import { orchestrationResources } from '../data/orchestration.js';

// 绑定提示词输入框的资源候选。候选出现时保留编辑器焦点和当前插入位置。
export function bindOrchestrationMentions() {
  const input = document.getElementById('orchestration-prompt');
  if (!input) return;
  const menu = document.getElementById('orchestration-mentions');
  const resources = orchestrationResources(state);
  let matches = [];
  let active = 0;
  let range;

  // 关闭候选并清除辅助技术的当前选项。
  function close() {
    menu.hidden = true;
    input.removeAttribute('aria-activedescendant');
  }

  // 切换高亮的候选项，键盘浏览时使该项可见。
  function highlight(index) {
    active = index;
    const options = [...menu.querySelectorAll('[role="option"]')];
    options.forEach((option, position) => option.setAttribute('aria-selected', String(position === active)));
    const option = options[active];
    input.setAttribute('aria-activedescendant', option.id);
    if (option.offsetTop < menu.scrollTop) menu.scrollTop = option.offsetTop;
    if (option.offsetTop + option.offsetHeight > menu.scrollTop + menu.clientHeight) {
      menu.scrollTop = option.offsetTop + option.offsetHeight - menu.clientHeight;
    }
  }

  // 在光标前匹配半角或全角 @，按名称和类型筛选；完整变量和邮箱不会重新触发。
  function refresh() {
    const end = input.selectionEnd;
    const token = input.value.slice(0, end).match(/(?<![\w.])[@＠]([^\s@＠「」【】，。；、]*)$/u);
    if (!token || end !== input.selectionStart) { close(); return; }
    range = [end - token[0].length, end];
    const query = token[1].toLowerCase();
    matches = resources.filter(({ label, kind }) => `${label} ${kind}`.toLowerCase().includes(query));
    menu.innerHTML = matches.length
      ? matches.map(({ label, kind }, index) => `<button type="button" role="option" tabindex="-1" id="orchestration-option-${index}" data-mention-index="${index}"><span>${safe(label)}</span><small>${safe(kind)}</small></button>`).join('')
      : `<div role="status" class="hint">${resources.length ? '找不到匹配的资源' : '暂无已登记资源'}</div>`;
    menu.hidden = false;
    const bounds = input.getBoundingClientRect();
    const viewport = input.closest('.work-center').getBoundingClientRect();
    menu.classList.toggle('opens-up', viewport.bottom - bounds.bottom < menu.offsetHeight && bounds.top - viewport.top > viewport.bottom - bounds.bottom);
    if (matches.length) highlight(0);
    else input.removeAttribute('aria-activedescendant');
  }

  // 用可解析的资源变量替换正在输入的 @ 关键字，再触发同一个草稿更新事件。
  function choose(index) {
    input.setRangeText(`@「${matches[index].label}」 `, ...range, 'end');
    input.focus();
    input.dispatchEvent(new Event('input', { bubbles:true }));
    close();
  }

  input.addEventListener('input', event => { if (!event.isComposing) refresh(); });
  input.addEventListener('compositionend', refresh);
  input.addEventListener('click', refresh);
  input.addEventListener('blur', close);
  input.addEventListener('keyup', event => {
    if (['ArrowLeft','ArrowRight','Home','End'].includes(event.key) && !event.isComposing) refresh();
  });
  input.addEventListener('keydown', event => {
    if (event.isComposing || menu.hidden) return;
    if (event.key === 'Escape') { event.preventDefault(); close(); return; }
    if (!matches.length) return;
    if (event.key === 'Enter') { event.preventDefault(); choose(active); }
    if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      event.preventDefault();
      const offset = event.key === 'ArrowUp' ? -1 : 1;
      highlight((active + offset + matches.length) % matches.length);
    }
  });
  menu.addEventListener('mousedown', event => event.preventDefault());
  menu.addEventListener('click', event => {
    const option = event.target.closest('[data-mention-index]');
    if (!option) return;
    event.stopPropagation();
    choose(Number(option.dataset.mentionIndex));
  });
}
