import { safe } from '../state.js';

// 前置检查仅收集编排规则，接口验证统一交给调试器。
export function orchestrationForm(draft) {
  return `<form id="orchestration-form" class="orchestration-form">
    <div class="orchestration-form-heading"><label for="orchestration-prompt">编排规则</label><span id="orchestration-resource-hint" class="hint">输入 @ 引用已登记资源</span></div>
    <div class="orchestration-editor">
      <textarea id="orchestration-prompt" name="prompt" rows="16" aria-describedby="orchestration-resource-hint" aria-controls="orchestration-mentions" aria-autocomplete="list">${safe(draft.prompt)}</textarea>
      <div id="orchestration-mentions" class="orchestration-mentions" role="listbox" aria-label="可引用的资源" hidden></div>
    </div>
    <p role="alert" hidden></p>
    <div class="step-actions"><button type="submit" class="primary">生成开发任务</button></div>
  </form>`;
}

// 任务确认时保留原始规则，便于核对计划是否覆盖用户提交的内容。
export function orchestrationReview(draft) {
  const resources = draft.resources.map(({ label }) => safe(label)).join('、');
  return `<details class="orchestration-review"><summary>查看编排规则</summary><pre>${safe(draft.prompt)}</pre>${resources ? `<p class="hint">资源上下文 · ${resources}</p>` : ''}</details>`;
}
