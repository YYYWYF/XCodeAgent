// 字段映射里的“AI 辅助说明”悬浮提示：指针停留或键盘聚焦标记时显示，移开后延迟隐藏。

let tipTimer = null;

// 关闭字段辅助说明浮层，并清理尚未触发的延迟显示任务。
function hideTip() {
  clearTimeout(tipTimer);
  document.querySelector('#mapping-assistance-tooltip')?.remove();
}

// 在字段标记旁显示悬浮说明，不改变表格行高。
function showTip(marker) {
  hideTip();
  const tip = document.createElement('div');
  tip.id = 'mapping-assistance-tooltip'; tip.className = 'mapping-assistance-tooltip'; tip.setAttribute('role', 'tooltip');
  const title = document.createElement('strong'); title.textContent = 'AI 辅助说明';
  const copy = document.createElement('p'); copy.className = 'mapping-assistance-copy'; copy.textContent = marker.dataset.mappingTip || '';
  tip.append(title, copy); document.body.append(tip);
  const rect = marker.getBoundingClientRect(), tipRect = tip.getBoundingClientRect();
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - tipRect.width - 8));
  const below = rect.bottom + 6;
  const top = below + tipRect.height <= window.innerHeight - 8 ? below : Math.max(8, rect.top - tipRect.height - 6);
  tip.style.left = `${Math.round(left)}px`; tip.style.top = `${Math.round(top)}px`;
}

// 指针是否仍停留在同一个标记或提示浮层内。
function stays(marker, related) {
  return related instanceof Node && Boolean(marker?.contains(related) || document.querySelector('#mapping-assistance-tooltip')?.contains(related));
}

// 挂载提示需要的鼠标、键盘和滚动事件。
export function installMappingTips() {
  document.addEventListener('mouseover', event => {
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest('#mapping-assistance-tooltip')) { clearTimeout(tipTimer); return; }
    const marker = target?.closest('.mapping-assistance-marker');
    if (!marker) return;
    clearTimeout(tipTimer); tipTimer = setTimeout(() => showTip(marker), 120);
  });
  document.addEventListener('mouseout', event => {
    const target = event.target instanceof Element ? event.target : null;
    const marker = target?.closest('.mapping-assistance-marker');
    if (!marker && !target?.closest('#mapping-assistance-tooltip')) return;
    if (stays(marker, event.relatedTarget)) return;
    clearTimeout(tipTimer); tipTimer = setTimeout(hideTip, 220);
  });
  document.addEventListener('focusin', event => {
    const marker = event.target instanceof Element ? event.target.closest('.mapping-assistance-marker') : null;
    if (marker) showTip(marker);
  });
  document.addEventListener('focusout', event => {
    if (!stays(event.target instanceof Element ? event.target.closest('.mapping-assistance-marker') : null, event.relatedTarget)) return;
    clearTimeout(tipTimer); tipTimer = setTimeout(hideTip, 220);
  });
  document.addEventListener('scroll', hideTip, true);
  window.addEventListener('resize', hideTip);
}
