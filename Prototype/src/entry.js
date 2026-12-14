import { toast } from './components/feedback.js';
import { updateAnnotations } from './components/annotations.js';
import { handleCreationMaterial } from './creation-materials.js';
import { handleCreationConfigChange } from './pages/data-journey-create.js';
import { renderWelcome } from './pages/welcome.js';
import { currentRoute } from './router.js';

const app = document.querySelector('#app');
const entryListeners = new AbortController();
const listenerOptions = {signal:entryListeners.signal};
let workbenchLoad;
let pendingAction;

// 只有在创建或打开项目时才加载工作台。成功后将当前动作交给正式交互。
function enterWorkbench(action) {
  pendingAction = action;
  workbenchLoad ??= import('./app.js').then(() => {
    entryListeners.abort();
    pendingAction();
  }, error => {
    workbenchLoad = undefined;
    console.error('工作台加载失败',error);
    toast('工作台加载失败，请刷新页面重试。');
  });
}

// 工作台加载完成之前，欢迎页的弹框和本地表单交互可以独立使用。
function handleEntryClick(event) {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.matches('[data-open-demo],[data-open-current]')) {
    enterWorkbench(() => { if (button.isConnected) button.click(); });
  } else if (button.id === 'help') toast('帮助入口');
  else if (button.dataset.action === 'choose-folder') toast('请在项目目录中填写本地路径。');
  else if (button.dataset.req) handleCreationMaterial(button);
}

// 从当前表单提交，等待时允许用户继续编辑或关闭弹框。
function handleEntrySubmit(event) {
  const form = event.target;
  if (form.id !== 'create-form') return;
  event.preventDefault();
  enterWorkbench(() => { if (form.isConnected) form.requestSubmit(); });
}

// 哈希地址同时支持直接打开和浏览器前进、后退。
function showWelcomeRoute() {
  const canvas = document.querySelector('.prototype-canvas');
  canvas.scrollLeft = 0;
  canvas.scrollTop = 0;
  renderWelcome(app,currentRoute());
  updateAnnotations(currentRoute());
}

// 调整窗口或滚动画布时，保持尚未进入工作台的弹框可见。
function alignWelcome() {
  updateAnnotations(currentRoute());
}

document.addEventListener('click',handleEntryClick,listenerOptions);
document.addEventListener('submit',handleEntrySubmit,listenerOptions);
document.addEventListener('change',event => handleCreationConfigChange(event.target),listenerOptions);
window.addEventListener('hashchange',showWelcomeRoute,listenerOptions);
window.addEventListener('resize',alignWelcome,listenerOptions);
document.addEventListener('scroll',alignWelcome,{...listenerOptions,capture:true});
showWelcomeRoute();
