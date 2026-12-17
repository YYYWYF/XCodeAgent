// 案例的介绍内容随工程发布，浏览和展开详情均无需网络请求。
export const profile = {
  id:'about', title:'分行简介', source:'document', operations:[],
  body:'介绍苏州分行的服务特色与发展历程。展示分行概况、企业文化和联系方式；点击阶段标题展开历程说明。'
};

// 设计稿、页面预览与验收共用同一份静态内容。
export function branchProfile() {
  return `<div class="portal-content">
    <section class="portal-section"><h3>分行概况</h3><article>苏州分行立足江南，面向居民、小微企业和产业园区提供金融服务。<p>个人金融　｜　普惠金融　｜　企业服务</p></article></section>
    <section class="portal-section"><h3>发展历程</h3>
      <details open><summary>扎根苏州</summary><p>设立首批服务网点，开展社区金融服务。</p></details>
      <details><summary>服务园区</summary><p>组建园区服务团队，为科技企业提供融资咨询。</p></details>
      <details><summary>数字化服务</summary><p>推出线上服务专区，连接网点与移动渠道。</p></details></section>
    <section class="portal-section"><h3>企业文化</h3><article>以客户为中心<p>倾听客户需求，以专业、诚信的服务陪伴客户成长。</p></article></section>
    <section class="portal-section"><h3>联系方式</h3><article>联系电话　0512-XXXX XXXX</article><article>分行服务邮箱　service@example.com<p>咨询时间　工作日 09:00–17:00</p></article></section>
  </div>`;
}
