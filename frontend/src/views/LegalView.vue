<script setup lang="ts">
/**
 * 隐私政策与用户协议（/privacy、/terms），无需登录即可阅读。
 *
 * 内容按系统实际行为写：收集哪些字段、保留多久、交给哪些第三方，都能在后端
 * 对上（models/session.py、models/log.py、sponsor_lookup.py 等）。
 * 改了数据处理方式，必须同步改这里并更新 UPDATED。
 */
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";

import { FEEDBACK_EMAIL } from "@/constants/site";
import { useSiteStore } from "@/stores/site";

const route = useRoute();
const router = useRouter();
const site = useSiteStore();
void site.load();

const UPDATED = "2026 年 12 月 27 日";
const isPrivacy = computed(() => route.name === "privacy");

function goBack(): void {
  // 从登录页点进来的回登录页；直接打开链接的没有上一页，也去登录页。
  if (window.history.state?.back) router.back();
  else void router.push({ name: "login" });
}
</script>

<template>
  <div class="legal">
    <article class="legal__page">
      <button type="button" class="legal__back" @click="goBack">← 返回</button>
      <nav class="legal__tabs" aria-label="协议">
        <router-link :to="{ name: 'privacy' }" replace>隐私政策</router-link>
        <router-link :to="{ name: 'terms' }" replace>用户协议</router-link>
      </nav>

      <template v-if="isPrivacy">
        <h1>隐私政策</h1>
        <p class="legal__meta">更新日期：{{ UPDATED }}</p>
        <p>
          Flute（www.flutekb.cn，以下称“我们”）只收集提供学习服务所需的信息，不出售你的个人信息，也不用它投放广告。
        </p>

        <h2>一、我们收集什么</h2>
        <ul>
          <li><strong>账号信息：</strong>邮箱地址，以及你自愿设置的昵称。登录使用邮箱验证码，读者账号没有密码。</li>
          <li><strong>登录与安全信息：</strong>IP 地址、浏览器标识、登录时间和访问记录，用来保护账号、防止滥用。</li>
          <li><strong>学习内容：</strong>笔记、划线、收藏、答题与错题、和 AI 的对话，以及你上传的文档和图片。</li>
          <li><strong>赞助与激活信息：</strong>订单号、赞助时填写的邮箱、激活码状态。我们不收集银行卡号或支付密码。</li>
        </ul>
        <p>邮箱是注册必需的。其他内容由你在使用对应功能时产生，不使用该功能就不会收集。</p>

        <h2>二、用来做什么</h2>
        <ul>
          <li>创建和登录账号，保存并同步你的学习进度；</li>
          <li>提供 AI 问答、命题、批改、文档解析和手写识别；</li>
          <li>发送验证码、试用到期等必要通知；</li>
          <li>核对赞助订单、发放激活码，排查故障与安全问题。</li>
        </ul>

        <h2>三、哪些内容会交给第三方处理</h2>
        <p>只在你使用相应功能时，传送完成该功能所需的内容：</p>
        <ul>
          <li><strong>AI 模型服务商</strong>（如阿里云百炼、智谱）：你的提问，以及回答所需的资料片段；</li>
          <li><strong>文档解析服务</strong>（MinerU）：你上传到自建库的文档；</li>
          <li><strong>手写识别服务</strong>（SimpleTex）：你手写的公式图像；</li>
          <li><strong>人机验证</strong>（阿里云验证码）：开启时处理验证所需的设备与操作信息；</li>
          <li><strong>邮件服务商</strong>：你的邮箱地址和邮件内容；</li>
          <li v-if="site.config?.afdian_enabled"><strong>爱发电</strong>：你前往爱发电赞助时，适用爱发电自己的隐私政策。</li>
        </ul>
        <p>请不要在提问或上传的文档中填写身份证号、银行卡号等敏感信息。除上述情形和法律法规要求外，我们不会向他人提供你的个人信息。</p>

        <h2>四、谁能看到你的内容</h2>
        <p>你的笔记和自建库默认只有你自己能看到。站点管理员在维护服务、处理你的反馈或应对安全问题时，可能接触到必要的数据，管理操作会留下审计记录。</p>

        <h2>五、保存多久</h2>
        <ul>
          <li>账号和学习内容：账号存续期间保存；</li>
          <li>免费试用到期未激活：学习数据保留 30 天，之后不再提供访问，激活后可恢复尚未清除的数据；</li>
          <li>访问记录：一般保留 30 天；安全审计和订单记录会为核对与追责保留更久。</li>
        </ul>

        <h2>六、本地存储与 Cookie</h2>
        <p>我们用 Cookie 和浏览器本地存储保持登录状态，并记住主题、字号和未发送的草稿。清除浏览器数据后需要重新登录。</p>

        <h2>七、你的权利</h2>
        <p>
          你可以在站内查看、修改、导出和删除自己的学习内容。如需查询、更正、复制或删除个人信息，撤回同意，或注销账号，请用注册邮箱写信到
          <a :href="`mailto:${FEEDBACK_EMAIL}`">{{ FEEDBACK_EMAIL }}</a>，我们核实身份后会在 15 个工作日内处理。撤回同意不影响此前已进行的处理。
        </p>

        <h2>八、未成年人</h2>
        <p>本站面向大学生。未满 18 周岁请在监护人同意和指导下使用；未满 14 周岁请勿自行注册，监护人如发现孩子已注册，可联系我们删除相关信息。</p>

        <h2>九、政策更新</h2>
        <p>政策更新后会在本页公布并修改更新日期。涉及收集范围、用途等重大变化时，我们会以站内提示或邮件告知。</p>
      </template>

      <template v-else>
        <h1>用户协议</h1>
        <p class="legal__meta">更新日期：{{ UPDATED }}</p>

        <h2>一、账号</h2>
        <p>注册需要你本人能收到邮件的邮箱。请妥善保管邮箱和账号，不要批量注册，也不要把账号出租、转让或公开共享。</p>

        <h2>二、免费试用与激活</h2>
        <ul>
          <li>不填激活码注册，即开始 {{ site.config?.trial_days ?? 7 }} 天免费试用，不需要付款，到期不会自动扣费；</li>
          <li>试用期间，自建库等部分功能需要激活后使用，AI 功能有每日次数限制；</li>
          <li>激活码与账号一对一绑定。赞助、发放与退款规则以下单前展示的“赞助须知”为准。</li>
        </ul>

        <h2>三、你上传的内容</h2>
        <p>你保留自己内容的权利，并确认有权上传和使用这些资料。我们仅为向你提供服务而存储和处理它们。请勿上传违法、侵权或含有他人隐私的内容。</p>

        <h2>四、AI 生成内容</h2>
        <p>AI 的回答、批改和题目可能有错误，仅供学习参考，请结合教材和老师的意见判断。请遵守学校关于作业、考试使用 AI 的规定。</p>

        <h2>五、使用规范</h2>
        <p>不得攻击或干扰本站，不得绕过访问限制、批量抓取内容，不得传播或转售站内付费内容。违反时我们可能限制或停用账号。</p>

        <h2>六、服务变更</h2>
        <p>我们会尽力保持服务稳定，但维护、故障或第三方服务异常可能造成中断。重要资料请自行备份。对功能的重大调整会提前公告。</p>

        <h2>七、联系我们</h2>
        <p>
          对本协议有疑问，请写信到 <a :href="`mailto:${FEEDBACK_EMAIL}`">{{ FEEDBACK_EMAIL }}</a>。如有争议，双方先友好协商；协商不成的，依法解决。
        </p>
      </template>
    </article>
  </div>
</template>

<style scoped>
.legal { height: 100%; overflow-y: auto; background: var(--c-bg); }
.legal__page {
  max-width: 44rem;
  margin: 0 auto;
  padding: var(--sp-5) var(--sp-5) var(--sp-7);
  color: var(--c-text);
  line-height: 1.8;
}
.legal__back {
  min-height: 44px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--c-text-muted);
  font: inherit;
  cursor: pointer;
}
.legal__tabs { display: flex; gap: var(--sp-5); border-bottom: 1px solid var(--c-border); }
.legal__tabs a {
  padding: var(--sp-3) 0;
  margin-bottom: -1px;
  border-bottom: 2px solid transparent;
  color: var(--c-text-muted);
  text-decoration: none;
}
.legal__tabs a.router-link-active { color: var(--c-text); border-color: var(--c-accent); font-weight: 600; }
.legal h1 { margin: var(--sp-5) 0 0; font-size: var(--fs-2xl); }
.legal h2 { margin: var(--sp-5) 0 var(--sp-2); font-size: var(--fs-lg); }
.legal p, .legal ul { margin: 0 0 var(--sp-3); }
.legal ul { padding-left: 1.3em; }
.legal a { color: var(--c-accent); }
.legal .legal__meta { color: var(--c-text-muted); font-size: var(--fs-sm); }
</style>
