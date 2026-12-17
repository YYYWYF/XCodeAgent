import { safe } from '../state.js';
import { home } from './home.js';
import { requirementEditor } from '../components/requirement-editor.js';

import { appIconPicker, themePicker } from './data-journey-create.js';

// 新建只收集业务需求、外观和保存位置，工程范围在技术规划中确认。
export function create({ projectPath = '', name = '', description = '', repoUrl = '', primaryColor } = {}) {
  return `${home()}<div class="overlay"><form id="create-form" class="dialog">
    <div class="dialog-head"><div><h2>新建应用</h2><p class="muted">设置应用外观，描述业务需求或添加需求材料。</p></div><a href="#home" class="close" aria-label="关闭">×</a></div>
    <div class="dialog-body create-body">
      <section><h3>项目目录</h3><p class="hint">在创建应用时选择，保存后无法修改。</p><div class="row"><input id="project-path" aria-label="项目目录" required value="${safe(projectPath)}"><button type="button" data-action="choose-folder">选择文件夹</button></div><p class="hint">请输入一个新的项目目录，或选择一个空目录；已有应用目录不能复用。</p></section>
      <section><h3>基础信息</h3><label for="name">应用名称 *</label><input id="name" required value="${safe(name)}">
      <div class="creation-appearance">${appIconPicker()}${themePicker(primaryColor)}</div>
      <div class="req-create">
        <label id="requirement-description-label" for="description">应用需求描述 *</label>
        <p class="req-editor-hint">可添加 PRD 文档、HTML 原型或老系统 UI 截图；图片材料仅限系统界面截图，请勿上传其他图片。</p>
        ${requirementEditor({}, description)}
      </div>
      <label for="repo-url">码云地址</label><input id="repo-url" name="repoUrl" value="${safe(repoUrl)}" placeholder="请输入代码仓库地址">
      </section>
    </div>
    <div class="dialog-foot"><a class="button" href="#home">取消</a><button class="primary">创建并规划页面</button></div>
  </form></div>`;
}
