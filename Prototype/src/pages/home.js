import { state, projectMemory, safe } from '../state.js';
import { readShowcaseProject } from '../../showcase/demo-entry.js';

// 首页骨架来自入口 HTML，路由切换时用初始副本恢复同一个页面。
const welcomeScreen = document.querySelector('#app > .welcome-screen');
const welcomeMarkup = welcomeScreen.outerHTML;
export const showcaseProject = readShowcaseProject(welcomeScreen.querySelector('[data-open-demo]'));

// 返回首页以及新建、打开弹窗共用的背景。
export function home() {
  return welcomeMarkup;
}

// 只更新本次会话的项目，固定项目卡片由首页 HTML 提供。
export function refreshHome(app) {
  const recent = app.querySelector('.welcome-project-list');
  if (!recent) return;
  const current = state.isDemo ? projectMemory.current : (state.hasProject ? state : null);
  recent.querySelector('[data-open-current]')?.remove();
  if (current) {
    recent.insertAdjacentHTML('beforeend', `<button type="button" class="welcome-project-row" data-open-current="true"><span class="project-mark">项</span><span class="project-copy"><strong>${safe(current.name)}</strong><small>${safe(current.projectPath)}</small></span><span class="project-description">${safe(current.description)}</span><time class="project-open">最近打开</time></button>`);
  }
  app.querySelector('[data-welcome-project]').textContent = state.name ? '⌄　' + state.name : '⌄';
}
