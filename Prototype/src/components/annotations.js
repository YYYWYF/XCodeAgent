// 在技术配置的接口域选择处说明前端工程的依赖规则。
function annotationsFor() {
  return [['#tech-backendDomain', '前端工程依赖此处选定的接口域。只要仍被引用，该接口域就不能删除。']];
}

// 用页面实际位置连接控件和页面边界外的编号说明。
export function updateAnnotations(route) {
  const sheet = document.querySelector('.prototype-sheet');
  const frame = document.querySelector('#app');
  const lines = document.querySelector('#annotation-lines');
  const notes = document.querySelector('#annotation-notes');
  lines.replaceChildren(); notes.replaceChildren();
  const sheetRect = sheet.getBoundingClientRect();
  const frameRect = frame.getBoundingClientRect();
  const canvas = document.querySelector('.prototype-canvas');
  const canvasRect = canvas.getBoundingClientRect();
  const visibleLeft = Math.max(frameRect.left, canvasRect.left);
  const visibleRight = Math.min(frameRect.right, canvasRect.right);
  const visibleCenter = visibleRight > visibleLeft ? (visibleLeft + visibleRight) / 2 : frameRect.left + frameRect.width / 2;
  // 画布滚动时，让弹框始终位于可见的页面区域。
  frame.style.setProperty('--dialog-shift-x', `${visibleCenter - (frameRect.left + frameRect.width / 2)}px`);
  frame.style.setProperty('--dialog-shift-y', `${canvas.scrollTop}px`);
  const frameHeight = frame.offsetHeight;
  const noteLeft = notes.offsetLeft;
  const targets = annotationsFor().map(([selector, text]) => {
    const element = frame.querySelector(selector);
    if (!element) return null;
    const rect = element.getBoundingClientRect();
    const clip = element.closest('.assistant-scroll, .document-content, .work-center.is-scroll')?.getBoundingClientRect() || frameRect;
    if (!rect.width || !rect.height || rect.bottom <= clip.top || rect.bottom >= clip.bottom) return null;
    const section = element.closest('.tech-project')?.getBoundingClientRect() || rect;
    return { rect, section, text };
  }).filter(Boolean).sort((a, b) => a.rect.top - b.rect.top);
  targets.forEach(({rect, section, text}, index) => {
    // 从控件底边向下引线，在配置框下方转弯，避开同一行的说明与按钮。
    const x = rect.right - sheetRect.left - 12;
    const y = rect.bottom - sheetRect.top;
    const destination = Math.max(y, Math.min(frameHeight - 12, section.bottom - sheetRect.top + 10));
    const top = destination - 11.5;
    const note = document.createElement('div');
    note.className = 'annotation-note'; note.style.top = `${top}px`;
    const number = document.createElement('span'); number.className = 'annotation-number'; number.textContent = index + 1;
    const description = document.createElement('span'); description.className = 'annotation-text'; description.textContent = text;
    note.append(number, description); notes.append(note);
    const svg = 'http://www.w3.org/2000/svg';
    const path = document.createElementNS(svg, 'path');
    path.setAttribute('d', `M ${x} ${y} V ${destination} H ${noteLeft}`);
    const dot = document.createElementNS(svg, 'circle');
    dot.setAttribute('cx', x); dot.setAttribute('cy', y); dot.setAttribute('r', '3');
    lines.append(path, dot);
  });
}
