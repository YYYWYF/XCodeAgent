// 新建应用选择工程方向，智能体依赖后端；切换时保留需求输入和附件。
export function syncCreationDataConfig(form) {
  const frontend = form.elements['generate-frontend'].checked;
  const backendToggle = form.querySelector('input[type="checkbox"][name="generate-backend"]');
  const requiresBackend = form.querySelector('#create-agent').checked;
  if (requiresBackend) backendToggle.checked = true;
  const backend = backendToggle.checked;
  form.querySelector('#create-frontend-config').hidden = !frontend;
  form.querySelector('#create-backend-config').hidden = !backend;
  backendToggle.disabled = requiresBackend;
  form.querySelector('#module-backend-required').disabled = !requiresBackend;
  form.elements['generate-frontend'].setCustomValidity(frontend || backend ? '' : '请至少启用前端或后端。');
}

// 应用方向变化时只更新新建表单里的联动控件。
export function handleCreationConfigChange(input) {
  if (input.type !== 'checkbox' || input.form?.id !== 'create-form') return false;
  syncCreationDataConfig(input.form);
  return true;
}
