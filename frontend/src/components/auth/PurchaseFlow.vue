<script setup lang="ts">
/**
 * 注册页内嵌的激活码购买流程。
 *
 * 四步一窗，不跳页：
 *   notice  购买须知（内部滚动，必须勾选才能继续）
 *   pay     先填购买邮箱+验证码下单，再显示站点收款二维码 + 只读轮询
 *   done    欢迎语 + 高亮激活码 + 复制 + 自动回填注册框
 *   error   人话错误 + 重试
 *
 * 为什么不复用 PurchaseView
 * ------------------------
 * 那个页面是**独立路由**的三步流程，付完引导用户"返回登录"。这里的需求不同：
 * 用户在注册表单里点购买，付完要**留在原地**并把码填进输入框。把它做成组件
 * 而不是跳转，避免用户付完钱回来发现表单已清空。
 *
 * 激活码为什么现在能显示
 * --------------------
 * 项目原本只存激活码哈希（明文生成即丢弃），所以"付完显示码"做不到。迁移
 * 0017 加了 Fernet 密文列，后端在**订单已支付**时解密返回该单自己的码。
 * 待支付订单绝不返回码 —— 否则拿着订单号轮询就能白拿货。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { NButton, NCheckbox, NInput, NSpin } from "naive-ui";

import { toApiError } from "@/api/client";
import { createOrder, getOrderStatus } from "@/api/paymentApi";
import { getMyCodes } from "@/api/siteApi";
import { useAuthStore } from "@/stores/auth";
import { useSiteStore } from "@/stores/site";

const site = useSiteStore();
const props = defineProps<{
  open: boolean;
  email: string;
  /**
   * 站内（已登录）入口。两个渠道同时开着时走爱发电（1.2.1 任务一）；
   * 后台切到收款码、关掉爱发电以后，和其他入口一样走站内扫码。
   */
  forceAfdian?: boolean;
}>();
/** 爱发电关闭后任何入口都不再出现爱发电字句；开着时，收款码也开则只有站内入口走它。 */
const afdianMode = computed(
  () =>
    !!site.config?.afdian_enabled &&
    (!!props.forceAfdian || !site.config?.manual_pay_enabled),
);
const emit = defineEmits<{
  "update:open": [value: boolean];
  /** 付款成功拿到码，交给登录页填进注册输入框。 */
  acquired: [code: string];
  /** 站内入口扫码付款已确认：后端已直接开通，无需再兑换，刷新访问状态即可。 */
  activated: [];
}>();

const auth = useAuthStore();

type Step = "notice" | "pay" | "done" | "error" | "afdian";
const step = ref<Step>("notice");
const agreed = ref(false);
const email = ref("");
const code = ref("");
const sending = ref(false);
const creating = ref(false);
const errText = ref("");
const copied = ref(false);
/** 发码成功后的送达说明，与登录页同一口径。 */
const sentNotice = ref("");
/** 爱发电赞助后的取码状态（试用入口专用）。 */
const lookingUp = ref(false);
const lookupNotice = ref("");

const outTradeNo = ref("");
const qrcodeUrl = ref("");
const payeeName = ref("");
const payNotice = ref("");
const acquiredCode = ref("");

/** 邮箱验证码倒计时（与登录页同一套 store 计时）。 */
let pollTimer: ReturnType<typeof setInterval> | null = null;
let pollStartedAt = 0;

const emailValid = computed(() => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value.trim()));
const canOrder = computed(
  () => emailValid.value && code.value.trim().length >= 4 && !creating.value,
);

function close(): void {
  emit("update:open", false);
}

function stopPolling(): void {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}

/** 打开时重置到须知页，并把登录页已填的邮箱带过来，少输一次。 */
watch(
  () => props.open,
  (open) => {
    if (!open) {
      stopPolling();
      return;
    }
    step.value = "notice";
    agreed.value = false;
    errText.value = "";
    copied.value = false;
    acquiredCode.value = "";
    email.value = props.email?.trim() ?? "";
    code.value = "";
  },
);

onBeforeUnmount(stopPolling);

async function sendCode(): Promise<void> {
  if (!emailValid.value || sending.value) return;
  sending.value = true;
  errText.value = "";
  sentNotice.value = "";
  try {
    // purpose=purchase：购买码与登录码互不通用，避免一个码两用。
    await auth.requestCode(email.value.trim(), "purchase");
    sentNotice.value = "因技术原因，邮件送达速度较慢，敬请理解";
  } catch {
    errText.value = auth.error ?? "验证码发送失败，请稍后重试";
  } finally {
    sending.value = false;
  }
}

async function startPay(): Promise<void> {
  if (!canOrder.value) return;
  creating.value = true;
  errText.value = "";
  try {
    const order = await createOrder(email.value.trim(), code.value.trim());
    outTradeNo.value = order.out_trade_no;
    qrcodeUrl.value = order.qrcode_url ?? "";
    payeeName.value = order.payee_name ?? "";
    payNotice.value = order.notice ?? "";
    step.value = "pay";
    beginPolling();
  } catch (err) {
    errText.value = toApiError(err).message;
    step.value = "error";
  } finally {
    creating.value = false;
  }
}

/**
 * 每 6 秒只读轮询一次，最多 30 分钟。
 *
 * 收款码是站点静态二维码，不会过期；到账以站长核实确认为准，可能比扫码晚。
 * 超时只停轮询并提示等待，订单不会被取消 —— 绝不把「还没确认」当成「支付失败」。
 */
function beginPolling(): void {
  stopPolling();
  pollStartedAt = Date.now();
  pollTimer = setInterval(async () => {
    if (Date.now() - pollStartedAt > 30 * 60 * 1000) {
      stopPolling();
      errText.value =
        "暂未确认到账。订单不会取消，站长确认后重新打开本窗口或刷新页面即可看到激活码；如已付款请联系客服核实。";
      step.value = "error";
      return;
    }
    try {
      const status = await getOrderStatus(outTradeNo.value);
      if (status.status === "paid") {
        stopPolling();
        acquiredCode.value = status.activation_code ?? "";
        step.value = "done";
        if (props.forceAfdian) {
          // 确认到账时码已绑到该邮箱并标为已用，再兑换只会报「已绑定」。
          await auth.refreshUser();
          emit("activated");
        } else if (acquiredCode.value) {
          emit("acquired", acquiredCode.value);
        }
      } else if (status.status === "cancelled") {
        stopPolling();
        errText.value = "订单已取消，请重新下单";
        step.value = "error";
      }
    } catch {
      // 单次轮询失败不终止：网络抖动很常见，下一轮会重试。
    }
  }, 6000);
}

async function copyCode(): Promise<void> {
  if (!acquiredCode.value) return;
  try {
    await navigator.clipboard.writeText(acquiredCode.value);
    copied.value = true;
    setTimeout(() => {
      copied.value = false;
    }, 2000);
  } catch {
    // 剪贴板被拒（非 HTTPS 或用户拒绝）：码就明晃晃显示着，手动选中即可。
    errText.value = "浏览器拒绝了剪贴板访问，请手动选中复制";
  }
}

function useCode(): void {
  // 站内扫码付款的码已经用掉了，这里只需关窗。
  const alreadyActive = props.forceAfdian && !afdianMode.value;
  if (acquiredCode.value && !alreadyActive) emit("acquired", acquiredCode.value);
  close();
}

const doneText = computed(() => {
  if (props.forceAfdian) return afdianMode.value ? "立即激活并继续" : "继续使用";
  return acquiredCode.value ? "填入并继续注册" : "去登录";
});

function retry(): void {
  step.value = "notice";
  agreed.value = false;
  errText.value = "";
}

/** 须知读完后的下一步：爱发电模式进赞助取码步骤，否则进入收款码下单页。 */
function proceed(): void {
  if (afdianMode.value) {
    step.value = "afdian";
    return;
  }
  if (!site.config?.manual_pay_enabled) {
    errText.value = "购买渠道暂未开启，请联系站长";
    return;
  }
  step.value = "pay";
}

/** 打开爱发电作者主页（新标签）。赞助时须在自定义信息里填注册邮箱。 */
function openAfdian(): void {
  const url = site.config?.afdian_home_url;
  if (url) window.open(url, "_blank", "noopener");
}

/**
 * 赞助完成后凭邮箱取码（与登录页浮窗同一接口 /site/my-codes）。
 *
 * 命中未兑换的码 → 走 done 步展示 + acquired 事件（试用入口自动兑换）。
 * 未命中 → 提示核对邮箱或稍后再查（webhook 到账可能有延迟），不暗示存在。
 * 该接口每 IP 每分钟限 5 次，手动点按不会触顶；失败不弹错误墙。
 */
async function lookupAfdianCode(): Promise<void> {
  const address = email.value.trim();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address) || lookingUp.value) return;
  lookingUp.value = true;
  errText.value = "";
  lookupNotice.value = "";
  try {
    const out = await getMyCodes(address);
    const live = out.codes[0];
    if (live?.code) {
      acquiredCode.value = live.code;
      step.value = "done";
      emit("acquired", live.code);
    } else {
      lookupNotice.value =
        "暂未查询到该邮箱的激活码。请确认赞助时自定义信息填写的邮箱与此处一致；刚赞助成功可稍等片刻再查。";
    }
  } catch (err) {
    const apiErr = toApiError(err);
    errText.value =
      apiErr.httpStatus === 429 ? "查询过于频繁，请稍后再试" : apiErr.message;
  } finally {
    lookingUp.value = false;
  }
}
</script>

<template>
  <transition name="pf-mask">
    <div v-if="open" class="pf" role="dialog" aria-modal="true" :aria-label="afdianMode ? '赞助激活码' : '购买激活码'">
      <div class="pf__backdrop" @click="close" />
      <transition name="pf-card" mode="out-in">
        <!-- 第一步：购买须知。内部滚动，读完勾选才能继续。 -->
        <section v-if="step === 'notice'" key="notice" class="pf__card">
          <header class="pf__head">
            <h2 class="pf__title">{{ afdianMode ? "激活码赞助须知" : "激活码购买须知" }}</h2>
            <button class="pf__close" type="button" aria-label="关闭" @click="close">
              关闭
            </button>
          </header>

          <div class="pf__scroll" data-test="purchase-notice">
            <h3>一、关于激活码</h3>
            <p>
              激活码是 Flute 知识库的付费访问授权凭证。成功激活后，对应账号即可访问站内需要授权的内容。激活码为虚拟商品，一经发出，不涉及实物寄送。
            </p>
            <p>
              激活码授予的是<strong>永久授权</strong>：阅读、全文搜索、知识图谱、命题测验、费曼讲解、「我的学习」看板，永久不限次、不再收费。
              「上传 PDF / PPT 自动建库」、AI 生图与刷题 AI 出题需要真实 AI 算力，按 <strong>Credits</strong> 计量：注册即赠送一笔 Credits，用完可在「订阅」页自愿购买加量包补充。
              <strong>Credits 用尽不影响上述任何永久功能</strong>，已建好的书永久可读可练。页数与 Credits 的对照见「订阅」页。
            </p>
            <p>
              <strong>试用账号激活后立即解锁完整版，试用剩余天数不另作补偿。</strong>
            </p>

            <h3>二、激活期限</h3>
            <p>
              现阶段所有激活码均为永久激活：激活成功后，账号的访问权限长期有效，不再另行收取订阅费用。后续如调整计费方式（例如改为按年订阅或分区授权），将提前在站内公告说明；已激活的账号按激活当时的规则继续有效，不受后续调整影响。
            </p>
            <p>
              加量包 Credits <strong>永不过期</strong>，绑定当前账号、不可转赠。价格调整只对新购生效，已购 Credits 永不追溯。
            </p>

            <h3>{{ afdianMode ? "三、赞助与发放" : "三、购买与发放" }}</h3>
            <p v-if="afdianMode">
              1. 请在爱发电作者主页赞助第一个发电方案（18.80 元），并在自定义信息中准确填写你的注册邮箱。赞助成功后，激活码自动与该邮箱一对一绑定，可在本站凭该邮箱查询。
            </p>
            <p v-else>1. 下单并支付成功后，激活码将通过页面直接展示的方式发放，同时权限已绑定到你的邮箱。</p>
            <p>
              2. 请在收到激活码后及时复制保存。因个人原因丢失、截图遗失或未保存导致的损失，需由用户自行承担，可联系客服协助查询发放记录。
            </p>
            <p>
              3. 如支付成功但未收到激活码，请在 24 小时内联系客服，并提供支付凭证与下单账号，我们会核实后补发。
            </p>

            <h3>四、使用规则</h3>
            <p>1. 一个激活码仅可绑定一个账号，激活后不可解绑、不可重复使用。</p>
            <p>2. 激活码不可转让、不可转售、不可赠与，亦不可用于任何商业用途的批量分发。</p>
            <p>3. 请勿将激活码公开张贴或分享于社交平台、群聊、论坛等公共渠道。</p>
            <p>
              4. 若出现同一激活码被异常批量使用、盗用、破解或绕过授权访问等行为，我们有权中止该激活码的效力并收回访问权限，且不另行补偿。
            </p>

            <h3>五、退款说明</h3>
            <p>1. 激活码属于虚拟商品，发出后原则上不支持无理由退款。</p>
            <p>2. 以下情况可申请退款，核实后全额退回原支付渠道：</p>
            <p>（1）支付成功但未发放激活码，且无法补发；</p>
            <p>（2）激活码无效、被占用等非用户原因导致无法激活；</p>
            <p>（3）因我方服务故障导致已激活账号长时间无法正常访问。</p>
            <p>3. 已正常激活且可正常使用的激活码，不支持因个人不再使用而申请退款。</p>

            <h3>六、服务与变更</h3>
            <p>
              1. 我们会尽力保障服务稳定，但因网络故障、不可抗力、第三方服务中断等原因造成的临时不可用，我们将尽快恢复，不承担由此产生的间接损失。
            </p>
            <p>2. 我们可能根据运营情况调整站内内容、功能与价格。价格调整不影响已购买激活码的效力。</p>
            <p>3. 若服务长期停止运营，我们将提前在站内公告，并按公告说明处理已购用户的权益。</p>

            <h3>七、联系方式</h3>
            <p>
              使用中遇到任何问题，欢迎联系客服邮箱：<a href="mailto:flute1266@qq.com">flute1266@qq.com</a>
            </p>
            <p>请在邮件中注明下单账号与问题描述，我们会在 1—2 个工作日内回复。</p>

            <h3>八、其他</h3>
            <p>下单即视为你已阅读并同意本须知。本须知可能不定期更新，更新后将在本页面公示。</p>
          </div>

          <p v-if="errText" class="pf__error" role="alert">{{ errText }}</p>

          <div class="pf__agree">
            <n-checkbox v-model:checked="agreed" data-test="purchase-agree">
              我已阅读并知悉
            </n-checkbox>
          </div>

          <div class="pf__actions">
            <n-button
              type="primary"
              size="large"
              block
              :disabled="!agreed"
              data-test="purchase-next"
              @click="proceed"
            >
              {{ afdianMode ? "前往爱发电赞助" : "购买" }}
            </n-button>
          </div>
        </section>

        <!-- 爱发电赞助步骤：跳主页赞助 → 回本站凭邮箱取码（试用入口闭环）。 -->
        <section v-else-if="step === 'afdian'" key="afdian" class="pf__card">
          <header class="pf__head">
            <h2 class="pf__title">前往爱发电赞助</h2>
            <button class="pf__close" type="button" aria-label="关闭" @click="close">
              关闭
            </button>
          </header>

          <div class="pf__form">
            <p class="pf__hint">
              1. 在爱发电作者主页赞助第一个发电方案（18.80 元），并在<strong>自定义信息</strong>中准确填写你的注册邮箱。
            </p>
            <n-button
              type="primary"
              size="large"
              block
              data-test="purchase-afdian-open"
              @click="openAfdian"
            >
              打开爱发电主页 →
            </n-button>
            <p class="pf__hint">
              2. 赞助完成后回到这里，用同一邮箱查询你的激活码，查到即可一键激活。
            </p>
            <label class="pf__field">
              <span>注册邮箱</span>
              <n-input
                v-model:value="email"
                size="large"
                placeholder="you@example.com"
                data-test="purchase-afdian-email"
              />
            </label>
            <p v-if="errText" class="pf__error" role="alert">{{ errText }}</p>
            <p v-if="lookupNotice" class="pf__hint" role="status" data-test="purchase-afdian-notice">
              {{ lookupNotice }}
            </p>
            <n-button
              type="primary"
              size="large"
              block
              :disabled="!emailValid"
              :loading="lookingUp"
              data-test="purchase-afdian-lookup"
              @click="lookupAfdianCode"
            >
              我已赞助，查询激活码
            </n-button>
            <p class="pf__hint">
              支付成功但未收到激活码，请在 24 小时内联系 flute1266@qq.com，附上支付凭证与下单邮箱。
            </p>
          </div>
        </section>

        <!-- 第二步：填邮箱取码下单，然后显示二维码。 -->
        <section v-else-if="step === 'pay'" key="pay" class="pf__card">
          <header class="pf__head">
            <h2 class="pf__title">{{ outTradeNo ? "扫码支付" : "确认下单邮箱" }}</h2>
            <button class="pf__close" type="button" aria-label="关闭" @click="close">
              关闭
            </button>
          </header>

          <div v-if="!outTradeNo" class="pf__form">
            <p class="pf__hint">
              支付成功后权限会绑定到这个邮箱，请确认填写正确。
            </p>
            <label class="pf__field">
              <span>邮箱</span>
              <n-input
                v-model:value="email"
                size="large"
                placeholder="you@example.com"
                :disabled="forceAfdian && !!props.email"
              />
            </label>
            <label class="pf__field">
              <span>邮箱验证码</span>
              <div class="pf__code-row">
                <n-input v-model:value="code" size="large" placeholder="6 位数字" />
                <n-button
                  size="large"
                  :disabled="!emailValid || auth.resendAfter > 0"
                  :loading="sending"
                  @click="sendCode"
                >
                  {{ auth.resendAfter > 0 ? `${auth.resendAfter}s` : "获取验证码" }}
                </n-button>
              </div>
            </label>
            <p v-if="errText" class="pf__error" role="alert">{{ errText }}</p>
            <p v-if="sentNotice" class="pf__hint" role="status">{{ sentNotice }}</p>
            <n-button
              type="primary"
              size="large"
              block
              :disabled="!canOrder"
              :loading="creating"
              data-test="purchase-create"
              @click="startPay"
            >
              生成付款二维码
            </n-button>
          </div>

          <div v-else class="pf__pay">
            <p class="pf__hint">
              请用手机扫码支付<template v-if="payeeName">（收款方：{{ payeeName }}）</template>。
            </p>
            <div class="pf__qr">
              <img
                v-if="qrcodeUrl"
                :src="qrcodeUrl"
                alt="收款二维码"
                class="pf__qr-img"
              />
              <n-spin v-else :size="22" />
            </div>
            <p v-if="payNotice" class="pf__hint">{{ payNotice }}</p>
            <p class="pf__polling">
              <span class="pf__dot" />
              正在等待付款确认，站长核实到账后会自动显示激活码…
            </p>
            <p class="pf__order">订单号：{{ outTradeNo }}</p>
          </div>
        </section>

        <!-- 第三步：欢迎 + 激活码。带入场动效。 -->
        <section v-else-if="step === 'done'" key="done" class="pf__card pf__card--done">
          <div class="pf__welcome">
            <span class="pf__spark" aria-hidden="true" />
            <h2 class="pf__welcome-title">欢迎使用 Flute</h2>
            <p class="pf__welcome-sub">我们共同探索 AI 时代的新的学习。</p>
          </div>

          <div v-if="acquiredCode" class="pf__code-box" data-test="purchase-code">
            <span class="pf__code-label">你的激活码</span>
            <div class="pf__code-row2">
              <code class="pf__code-value">{{ acquiredCode }}</code>
              <n-button
                size="small"
                type="primary"
                data-test="purchase-copy"
                @click="copyCode"
              >
                {{ copied ? "已复制" : "复制" }}
              </n-button>
            </div>
            <p class="pf__code-note">
              <template v-if="forceAfdian && !afdianMode">已为 {{ email }} 开通，无需再填激活码。</template>
              <template v-else>
                已自动填入注册表单。权限同时绑定到 {{ email }}，也可以直接用邮箱验证码登录。
              </template>
            </p>
          </div>
          <div v-else class="pf__code-box">
            <p class="pf__code-note">
              权限已绑定到 {{ email }}，直接用邮箱验证码登录即可开始阅读。
            </p>
          </div>

          <p v-if="errText" class="pf__error" role="alert">{{ errText }}</p>

          <n-button type="primary" size="large" block data-test="purchase-use" @click="useCode">
            {{ doneText }}
          </n-button>
        </section>

        <!-- 错误态：人话 + 重试。 -->
        <section v-else key="error" class="pf__card">
          <header class="pf__head">
            <h2 class="pf__title">下单未成功</h2>
            <button class="pf__close" type="button" aria-label="关闭" @click="close">
              关闭
            </button>
          </header>
          <p class="pf__error pf__error--block" role="alert">{{ errText }}</p>
          <p class="pf__hint">
            如果已经付款但没看到激活码，请在 24 小时内联系 flute1266@qq.com，附上支付凭证与下单邮箱。
          </p>
          <n-button type="primary" size="large" block @click="retry">重新下单</n-button>
        </section>
      </transition>
    </div>
  </transition>
</template>

<style scoped>
.pf {
  position: fixed;
  inset: 0;
  z-index: 200;
  display: grid;
  place-items: center;
  padding: var(--sp-4);
}

.pf__backdrop {
  position: absolute;
  inset: 0;
  background: rgba(4, 6, 12, 0.72);
  backdrop-filter: blur(6px);
}

.pf__card {
  position: relative;
  width: min(560px, 94vw);
  max-height: min(86vh, 720px);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-5);
  background: var(--c-bg-elev);
  border: 1px solid var(--nm-edge);
  border-radius: 18px;
  box-shadow: 0 24px 60px -20px rgba(0, 0, 0, 0.6);
}

.pf__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
}

.pf__title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 660;
}

.pf__close {
  border: 1px solid var(--c-border);
  background: none;
  color: var(--c-text-muted);
  border-radius: var(--r-md);
  padding: 4px 10px;
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
}

.pf__close:hover {
  color: var(--c-text);
  border-color: var(--c-border-strong);
}

/* 须知内部滚动：卡片整体不超屏，长文在自己的区域里滚。 */
.pf__scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--sp-3) var(--sp-4);
  background: var(--c-bg-sunken);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  font-size: var(--fs-sm);
  line-height: 1.85;
  color: var(--c-text-muted);
  box-shadow: var(--nm-inset-sm);
}

.pf__scroll h3 {
  margin: var(--sp-4) 0 var(--sp-2);
  font-size: var(--fs-sm);
  font-weight: 660;
  color: var(--c-text);
}

.pf__scroll h3:first-child {
  margin-top: 0;
}

.pf__scroll p {
  margin: 0 0 var(--sp-2);
}

.pf__scroll a {
  color: var(--c-accent);
}

.pf__agree {
  padding: var(--sp-1) 0;
}

.pf__actions {
  flex: none;
}

.pf__form,
.pf__pay {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.pf__field {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.pf__code-row {
  display: flex;
  gap: var(--sp-2);
}

.pf__hint {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: 1.7;
}

.pf__error {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-danger);
}

.pf__error--block {
  padding: var(--sp-3);
  background: color-mix(in srgb, var(--c-danger) 10%, transparent);
  border-radius: var(--r-md);
}

.pf__qr {
  display: grid;
  place-items: center;
  min-height: 260px;
  background: #fff;
  border-radius: var(--r-md);
  overflow: hidden;
}

.pf__qr-img {
  width: 240px;
  height: 240px;
  object-fit: contain;
}

.pf__polling {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.pf__dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--c-accent);
  animation: pf-pulse 1.4s ease-in-out infinite;
}

@keyframes pf-pulse {
  0%, 100% { opacity: 0.3; transform: scale(0.85); }
  50% { opacity: 1; transform: scale(1.15); }
}

.pf__order {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

/* 欢迎页：标题与码块错峰浮现，给"付款成功"一个明确的正反馈。 */
.pf__welcome {
  position: relative;
  text-align: center;
  padding: var(--sp-4) 0 var(--sp-2);
  animation: pf-rise 520ms cubic-bezier(0.22, 1, 0.36, 1) both;
}

.pf__spark {
  position: absolute;
  inset: -10px 0 auto;
  height: 90px;
  background: radial-gradient(
    60% 100% at 50% 0%,
    color-mix(in srgb, var(--c-accent) 28%, transparent),
    transparent 70%
  );
  pointer-events: none;
}

.pf__welcome-title {
  position: relative;
  margin: 0;
  font-size: var(--fs-xl);
  font-weight: 700;
  letter-spacing: -0.01em;
}

.pf__welcome-sub {
  position: relative;
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.pf__code-box {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-4);
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-accent) 10%, var(--c-bg-sunken));
  border: 1px solid color-mix(in srgb, var(--c-accent) 34%, transparent);
  animation: pf-rise 560ms 120ms cubic-bezier(0.22, 1, 0.36, 1) both;
}

.pf__code-label {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  letter-spacing: 0.06em;
}

.pf__code-row2 {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}

/* 激活码高亮：等宽字体 + 强调色 + 可选中，方便手动复制兜底。 */
.pf__code-value {
  flex: 1;
  min-width: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: var(--fs-lg);
  font-weight: 700;
  letter-spacing: 0.06em;
  color: var(--c-accent);
  word-break: break-all;
  user-select: all;
}

.pf__code-note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  line-height: 1.7;
}

@keyframes pf-rise {
  from { opacity: 0; transform: translateY(14px); }
  to { opacity: 1; transform: none; }
}

/* 进出场 */
.pf-mask-enter-active,
.pf-mask-leave-active {
  transition: opacity 260ms ease;
}
.pf-mask-enter-from,
.pf-mask-leave-to {
  opacity: 0;
}

.pf-card-enter-active {
  transition:
    opacity 300ms ease,
    transform 380ms cubic-bezier(0.22, 1, 0.36, 1);
}
.pf-card-leave-active {
  transition: opacity 180ms ease, transform 220ms ease;
}
.pf-card-enter-from {
  opacity: 0;
  transform: translateY(18px) scale(0.98);
}
.pf-card-leave-to {
  opacity: 0;
  transform: translateY(-10px) scale(0.99);
}

@media (prefers-reduced-motion: reduce) {
  .pf__welcome,
  .pf__code-box,
  .pf__dot {
    animation: none;
  }
  .pf-card-enter-active,
  .pf-card-leave-active,
  .pf-mask-enter-active,
  .pf-mask-leave-active {
    transition-duration: 1ms;
  }
}
</style>
