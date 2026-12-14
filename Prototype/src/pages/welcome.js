import { portalNewsDemoForms } from '../../showcase/portal-news.js';
import { sampleMaterials } from '../../showcase/requirement-case.js';
import { prefillRequirementMaterials } from '../creation-materials.js';
import { isShowcaseCreation } from '../router.js';
import { create } from './create-application.js';
import { syncCreationDataConfig } from './data-journey-create.js';
import { home, refreshHome, showcaseProject } from './home.js';
import { openWorkspace } from './open-workspace.js';

// 欢迎页与弹框由轻量入口和工作台共用，交接时保留当前表单和所选附件。
export function renderWelcome(app, route) {
  const showcase = route === 'create' && isShowcaseCreation();
  const view = showcase ? 'showcase' : route;
  document.body.classList.remove('workbench-page');
  document.body.classList.add('welcome-active');
  if (app.dataset.welcomeView === view) return;

  const homeAlreadyVisible = route === 'home' && app.children.length === 1 && app.firstElementChild.matches('.welcome-screen');
  if (!homeAlreadyVisible) {
    app.innerHTML = route === 'create'
      ? create(showcase ? {...portalNewsDemoForms.creation,name:showcaseProject.name} : undefined)
      : route === 'open' ? openWorkspace() : home();
  }
  app.dataset.welcomeView = view;
  refreshHome(app);
  if (route === 'create') {
    const form = app.querySelector('#create-form');
    const materials = showcase ? Object.fromEntries(portalNewsDemoForms.creation.materials.map(kind => [kind,sampleMaterials[kind]])) : {};
    prefillRequirementMaterials(form,materials);
    syncCreationDataConfig(form);
  }
}
