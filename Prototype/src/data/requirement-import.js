export const requirementSections = [
  {id:'概览', title:'应用目标与范围', add:'添加功能'},
  {id:'页面', title:'页面与操作', add:'添加页面'},
  {id:'业务流程与规则', title:'业务流程与规则', add:'添加业务规则'},
  {id:'角色与权限', title:'角色与权限', add:'添加权限规则'}
];

// 将多张截图汇总为单页视觉参考，材料面板仍保留每张截图的独立来源。
export function screenshotReference(screenshots) {
  return {
    kind:'screenshot',
    name:screenshots.length === 1 ? screenshots[0].name : `${screenshots.length} 张 UI 截图`,
    count:screenshots.length
  };
}

// 只计算还有哪些澄清需要处理，供工作流和确认动作复用。
export function unresolvedQuestions(review) {
  return review.questions.filter(question => !review.answers[question.id]);
}
