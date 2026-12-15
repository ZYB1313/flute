<script setup lang="ts">
/**
 * Site configuration console (E8).
 *
 * One form over the whole SiteConfig whitelist, grouped by concern. The shape is
 * driven by a field schema declared here rather than hand-written markup per
 * key: the config surface is wide (SMTP, sales channel, AI seam, notice board)
 * and a schema keeps "which key is a bool vs a secret vs a number" in one
 * reviewable place — the same reason the backend keeps `CONFIG_KEYS`/
 * `SECRET_KEYS` as data rather than branches.
 *
 * Two behaviours are load-bearing and come straight from the backend contract:
 *
 * - Secrets arrive masked as `***set***`. Submitting that mask back is a no-op
 *   server-side (`config_service.set_config`), so the form can send EVERY field
 *   without clobbering an untouched credential. A secret field left showing the
 *   mask therefore means "keep what's stored"; typing a new value replaces it.
 * - The whole batch is all-or-nothing: one non-whitelisted key rejects the lot,
 *   so a half-applied save that looks successful cannot happen.
 *
 * The notice board is one JSON object (`login_notice`), edited as a structured
 * sub-form because a partial board (enabled with no body) would otherwise be a
 * representable but meaningless state.
 */
import {
  NButton,
  NCard,
  NForm,
  NFormItem,
  NInput,
  NInputNumber,
  NSpin,
  NSwitch,
  useMessage,
} from "naive-ui";
import { computed, onMounted, reactive, ref } from "vue";

import {
  checkCaptcha,
  getAllConfig,
  getPublicPreview,
  probePayment,
  putConfig,
  sendTestMail,
} from "@/api/adminApi";
import { toApiError } from "@/api/client";
import { checkSolveApkUpdate } from "@/api/adminConsole";
import type { ConfigEntry, NoticeBoard, PublicSiteConfig } from "@/api/adminTypes";

const message = useMessage();

/** The mask the backend substitutes for a stored secret. */
const MASK = "***set***";

type Control = "switch" | "number" | "text" | "textarea" | "secret";

interface FieldSchema {
  key: string;
  label: string;
  control: Control;
  hint?: string;
  /** Present for number controls: the inclusive bounds the backend enforces. */
  min?: number;
  max?: number;
  /**
   * Seed value when the key has no stored row yet. Must match the backend
   * default: the form submits EVERY field, so seeding a backend-default-true
   * switch with false would silently turn the feature off on first save.
   */
  default?: string | number | boolean;
}

interface GroupSchema {
  title: string;
  description?: string;
  fields: FieldSchema[];
}

/**
 * The field layout, grouped. Every key here is in the backend whitelist; a key
 * that is NOT whitelisted would make the whole save fail, so this list must stay
 * in step with `models/site_config.py::CONFIG_KEYS`.
 */
const GROUPS: GroupSchema[] = [
  {
    title: "站点信息",
    fields: [
      { key: "site_name", label: "站点名称", control: "text" },
      { key: "site_logo_url", label: "Logo 地址", control: "text", hint: "留空则用默认标识" },
      { key: "icp_number", label: "ICP 备案号", control: "text" },
      { key: "contact_text", label: "联系方式文案", control: "textarea" },
      { key: "registration_enabled", label: "开放注册", control: "switch" },
      { key: "robots_noindex", label: "禁止搜索引擎收录", control: "switch", hint: "防盗建议保持开启" },
    ],
  },
  {
    title: "内容保护",
    fields: [
      { key: "announcement", label: "全站公告", control: "textarea" },
      { key: "expiry_notice", label: "到期提示文案", control: "textarea" },
      { key: "watermark_enabled", label: "启用水印", control: "switch" },
      { key: "content_protection_default", label: "默认内容保护", control: "switch" },
    ],
  },
  {
    title: "邮件（SMTP）",
    description:
      "验证码邮件发送。此处填写后立即生效，无需重启。用阿里云邮件推送时：主机填 smtpdm.aliyun.com，端口 465 并打开「使用 TLS」（关闭 STARTTLS），用户名与发件人填已验证的发信地址，密码填该地址的 SMTP 密码。",
    fields: [
      { key: "mail_backend", label: "邮件后端", control: "text", hint: "smtp / resend / dev" },
      { key: "smtp_host", label: "SMTP 主机", control: "text" },
      { key: "smtp_port", label: "SMTP 端口", control: "number", min: 1, max: 65535 },
      { key: "smtp_user", label: "SMTP 用户名", control: "text" },
      { key: "smtp_password", label: "SMTP 密码", control: "secret" },
      { key: "smtp_from", label: "发件人地址", control: "text" },
      { key: "smtp_use_tls", label: "使用 TLS", control: "switch" },
      { key: "smtp_starttls", label: "使用 STARTTLS", control: "switch" },
      {
        key: "mail_rate_limit_per_hour",
        label: "每个邮箱每小时最多发几封",
        control: "number",
        min: 1,
        max: 1000,
        hint: "防刷上限，默认 20。调小更省邮件额度，调大方便测试；改完立即生效",
      },
      {
        key: "verify_code_ttl_seconds",
        label: "验证码有效期（秒）",
        control: "number",
        min: 60,
        max: 86400,
        hint: "默认 300（5 分钟）。邮件里写的分钟数会自动跟着变，不会邮件说 10 分钟、实际 5 分钟作废",
      },
    ],
  },
  {
    title: "人机验证（阿里云验证码 2.0）",
    description:
      "开启后，用户点「获取验证码」需先通过滑块，可挡住脚本批量刷邮件。需先在阿里云开通验证码 2.0、新建 Web/H5 验证场景，并给 RAM 子账号授予 AliyunYundunAFSFullAccess。未开通时请保持关闭，站点照常可用。身份标在控制台概览页，场景 ID 在场景管理页。",
    fields: [
      { key: "captcha_enabled", label: "启用人机验证", control: "switch" },
      { key: "captcha_scene_id", label: "场景 ID", control: "text" },
      { key: "captcha_prefix", label: "身份标", control: "text" },
      { key: "captcha_region", label: "地域", control: "text", hint: "cn 中国内地 / sgp 新加坡" },
      { key: "captcha_access_key_id", label: "AccessKey ID", control: "text" },
      { key: "captcha_access_key_secret", label: "AccessKey Secret", control: "secret" },
    ],
  },
  {
    title: "虎皮椒支付（当前渠道）",
    description:
      "买家输入邮箱并通过验证码后下单，扫码支付成功即自动开通。appsecret 仅存于服务端，此处掩码显示，留空提交表示保持不变。启用前请先在「支付订单」页生成激活码入池，否则下单会因无码可用而失败。",
    fields: [
      { key: "hupijiao_enabled", label: "启用虎皮椒支付", control: "switch" },
      { key: "hupijiao_test_mode", label: "测试模式", control: "switch", hint: "上线前用小额订单验证回调链路" },
      { key: "hupijiao_appid", label: "AppID", control: "text" },
      { key: "hupijiao_appsecret", label: "AppSecret", control: "secret", hint: "签名密钥，切勿泄露；用于下单签名与回调验签" },
      { key: "hupijiao_gateway", label: "下单网关", control: "text", hint: "默认 https://api.xunhupay.com/payment/do.html" },
      { key: "hupijiao_query_gateway", label: "查单网关", control: "text", hint: "默认 https://api.xunhupay.com/payment/query.html" },
      {
        key: "hupijiao_notify_url",
        label: "回调地址",
        control: "text",
        hint: "需公网可达，形如 https://你的域名/api/v1/payments/hupijiao/notify；须与虎皮椒商户后台登记的域名一致",
      },
      { key: "hupijiao_return_url", label: "支付完成跳转", control: "text", hint: "买家支付后浏览器返回的地址，可留空" },
      { key: "hupijiao_price", label: "售价（元）", control: "text", hint: "例如 19.90；留空则无法下单，避免误按 0 元收费" },
      { key: "hupijiao_title", label: "商品名称", control: "text", hint: "最长 42 字，不可含 % 与表情符号" },
      { key: "hupijiao_code_kind", label: "激活码类型", control: "text", hint: "full / trial / internal" },
      { key: "hupijiao_code_length", label: "激活码长度", control: "number", min: 8, max: 32 },
      { key: "hupijiao_code_expire_days", label: "激活码有效天数", control: "number", min: 0, max: 3650, hint: "0 表示永久" },
      { key: "hupijiao_order_ttl_minutes", label: "订单锁定分钟数", control: "number", min: 5, max: 1440, hint: "超时未支付则释放激活码" },
    ],
  },
  {
    title: "爱发电赞助",
    description:
      "打开「启用爱发电售卖」与「显示爱发电入口」即可开放爱发电渠道（也可在「爱发电订单」页一键启用）；买家在作者主页赞助并填注册邮箱后回调自动发码绑定。请先配齐 user_id / token / 主页地址，回调接口始终可用，历史订单不会掉单。",
    fields: [
      { key: "afdian_entry_visible", label: "显示爱发电入口", control: "switch", hint: "关闭后登录页隐藏爱发电购买按钮与激活码查询面板" },
      { key: "afdian_enabled", label: "启用爱发电售卖", control: "switch" },
      { key: "afdian_user_id", label: "爱发电 user_id", control: "text" },
      { key: "afdian_token", label: "爱发电 token", control: "secret" },
      { key: "afdian_home_url", label: "爱发电主页地址", control: "text", hint: "登录页「购买激活码」按钮的目标" },
      { key: "afdian_email_field", label: "邮箱字段名", control: "text", hint: "自定义收集信息里承载邮箱的字段名，留空则从订单留言解析" },
      { key: "afdian_webhook_secret", label: "回调密钥", control: "secret", hint: "webhook URL 里的路径密钥，防伪造订单" },
      { key: "afdian_trust_webhook", label: "信任回调数据", control: "switch", hint: "关闭时会用回调单号回查平台核实，更安全" },
      { key: "afdian_code_kind", label: "激活码类型", control: "text", hint: "full / trial / internal" },
      { key: "afdian_code_length", label: "激活码长度", control: "number", min: 8, max: 32 },
      { key: "afdian_code_expire_days", label: "激活码有效天数", control: "number", min: 0, max: 3650, hint: "0 表示永久" },
    ],
  },
  {
    title: "AI 大模型（预留）",
    description: "已接入但默认关闭。日后启用 AI 功能时在此填写，无需改代码或迁移。",
    fields: [
      { key: "ai_enabled", label: "启用 AI", control: "switch" },
      { key: "ai_provider", label: "提供方", control: "text", hint: "openai / dashscope / openai_compatible" },
      // 接口地址与 Key 同等对待（I16 / 门禁一：DOM 内不得出现 base_url）。
      // 后端已把它加进 SECRET_KEYS 做掩码，这里必须同步改成 secret 控件 ——
      // 否则前端仍会把它当普通文本回显，掩码后端也挡不住一个明文输入框。
      { key: "ai_base_url", label: "接口地址", control: "secret", hint: "只入不出；留空保持不变" },
      { key: "ai_api_key", label: "API Key", control: "secret" },
      { key: "ai_model", label: "模型名称", control: "text" },
      { key: "ai_temperature", label: "温度", control: "number", min: 0, max: 2 },
      { key: "ai_max_tokens", label: "最大 tokens", control: "number", min: 1, max: 128000 },
      { key: "ai_system_prompt", label: "系统提示词", control: "textarea" },
      // v1.2.4 适度联网：书内检索为空且问题学科相关时联网简答。默认关，
      // 开启只是配置变更；超限自动降级为书内拒答，不会报错。
      { key: "ai_web_search_enabled", label: "允许联网搜索", control: "switch", default: false, hint: "书内检索为空且问题学科相关时联网简答；默认关" },
      { key: "ai_web_search_daily_limit", label: "每人每日联网次数", control: "number", min: 0, max: 1000, default: 10, hint: "超限降级为书内拒答，默认 10" },
    ],
  },
  // v1.2.6 需求4：费曼/命题/问答的系统提示词后台可配。迁移已预填现行全文，
  // 打开即见；收尾 JSON 契约、命题输出契约、问答安全底线由代码恒追加，
  // 改正文删不掉；整段清空则回退代码内置版本。
  {
    title: "AI 模式提示词（v1.2.6）",
    description:
      "费曼 / 命题 / 问答三种模式的系统提示词，已预填当前版本全文，可直接改。" +
      "输出格式契约与问答安全底线由系统自动追加在末尾，改正文不会破坏它们；" +
      "整段清空保存则回退到代码内置版本。",
    fields: [
      { key: "ai_feynman_system_prompt", label: "费曼模式提示词", control: "textarea", hint: "「好奇的学生」人设与判定/收尾规则；档位段与收尾契约系统自动追加" },
      { key: "ai_quiz_system_prompt", label: "命题模式提示词", control: "textarea", hint: "命题人角色与出题规则；JSON 输出契约系统自动追加" },
      { key: "ai_chat_system_prompt", label: "问答模式提示词", control: "textarea", hint: "书内问答角色与引用规则；安全底线（B1-B5）系统自动追加" },
    ],
  },
  // v1.2.4：自建库（AI 解析与建库）配置已整体迁至「自建库」专栏
  // （AdminSelfBuildView.vue），站点配置页不再重复展示，避免两处入口改花。
  {
    title: "Git 同步",
    fields: [{ key: "git_sync_enabled", label: "启用 Git 同步", control: "switch" }],
  },
  {
    title: "免费试用（v1.9）",
    description: "总开关关闭后后端整体退回「必须激活码」旧逻辑，回滚不动数据。",
    fields: [
      { key: "trial_enabled", label: "启用免费试用", control: "switch" },
      { key: "trial_days", label: "试用天数", control: "number", min: 1, max: 365, hint: "默认 7；到期按北京时间自然日计算" },
      { key: "trial_ai_daily_limit", label: "试用每日 AI 次数", control: "number", min: 1, max: 100000, hint: "问答/命题/费曼合并计数，默认 50" },
      { key: "trial_ip_register_limit", label: "同 IP 24h 试用注册上限", control: "number", min: 1, max: 100, hint: "默认 3" },
      { key: "trial_email_domain_blacklist", label: "临时邮箱域名黑名单", control: "textarea", hint: "JSON 数组，如 [\"mailinator.com\",\"yopmail.com\"]" },
      { key: "sponsor_lookup_credential_type", label: "赞助查询凭据类型", control: "text", hint: "order_no 或 email" },
      { key: "trial_data_physical_purge", label: "超期数据物理清理", control: "switch", hint: "默认关（只逻辑删除）；开启后超 30 天数据真删" },
    ],
  },
  {
    title: "试用提醒邮件（v1.9）",
    description: "自定义文案，占位符 {site} {days_left} {data_until} {afdian_url} {domain}；留空用内置模板。",
    fields: [
      { key: "trial_mail_expiring_template", label: "到期前提醒模板", control: "textarea", hint: "JSON：{\"subject\":\"…\",\"body\":\"…\"}" },
      { key: "trial_mail_expired_template", label: "到期当天模板", control: "textarea", hint: "JSON：{\"subject\":\"…\",\"body\":\"…\"}" },
    ],
  },
  // v2.1.1（契约9）：APK 镜像从「大题陪写」页挪到站点配置。schema 只放开关；
  // apk_current_version / apk_local_filename 是镜像流程写的只读键，绝不进
  // FieldSchema（表单全量提交会把它们错写回去），只在分组附加区只读展示。
  {
    title: "APK 镜像",
    description:
      "开启后从固定 GitHub 仓库镜像安卓安装包，供站内高速下载。版本号由镜像流程写入，" +
      "此处只读；「立即检查更新」触发一次上游版本核对（接口未上线时会如实报错）。",
    fields: [
      { key: "apk_mirror_enabled", label: "启用 APK 镜像", control: "switch", default: true },
    ],
  },
];

/** key -> schema, for fast lookup while rendering. */
const FIELD_BY_KEY = new Map<string, FieldSchema>(
  GROUPS.flatMap((g) => g.fields).map((f) => [f.key, f]),
);

const loading = ref(true);
const saving = ref(false);
const loadError = ref<string | null>(null);

/** The editable form: key -> current value. Booleans/numbers/strings/objects. */
const form = reactive<Record<string, unknown>>({});
/** Which secret keys were already set on load, to drive the placeholder. */
const secretWasSet = reactive<Record<string, boolean>>({});
/** The notice board, edited as its own structured object. */
const board = reactive<NoticeBoard>({
  enabled: false,
  title: "",
  body: "",
  link_url: "",
  link_text: "",
});
/** Preview of what the public login page will actually receive. */
const preview = ref<PublicSiteConfig | null>(null);

/**
 * v2.1.1（契约9）：APK 镜像当前版本，只读展示。由镜像流程写入，绝不进
 * FieldSchema/提交载荷——这里单独接住，避免全量保存把只读键错写回去。
 */
const apkCurrentVersion = ref("");
const apkChecking = ref(false);
const apkCheckMsg = ref("");
const apkCheckOk = ref(false);

/** Every schema field, so the form is seeded even for keys with no stored row. */
const allKeys = computed<string[]>(() => [...FIELD_BY_KEY.keys()]);

/**
 * Seed the form from the fetched rows.
 *
 * Args:
 *   items: the config rows returned by `GET /admin/config`.
 */
function applyItems(items: ConfigEntry[]): void {
  // Start from schema defaults so an unset key still renders a usable control.
  for (const key of allKeys.value) {
    const schema = FIELD_BY_KEY.get(key);
    if (!(key in form)) {
      form[key] =
        schema?.default !== undefined
          ? schema.default
          : schema?.control === "switch"
            ? false
            : schema?.control === "number"
              ? null
              : "";
    }
  }
  for (const row of items) {
    // v2.1.1（契约9）：APK 版本是镜像流程写的只读键，单独展示、不进表单。
    if (row.key === "apk_current_version") {
      if (typeof row.value === "string") apkCurrentVersion.value = row.value;
      continue;
    }
    form[row.key] = row.value;
    if (row.is_secret) {
      secretWasSet[row.key] = row.value === MASK;
    }
  }
}

async function load(): Promise<void> {
  loading.value = true;
  loadError.value = null;
  try {
    const data = await getAllConfig();
    applyItems(data.items);
    Object.assign(board, data.notice_board);
  } catch (err) {
    loadError.value = toApiError(err).message;
  } finally {
    loading.value = false;
  }
}

async function refreshPreview(): Promise<void> {
  try {
    preview.value = await getPublicPreview();
  } catch {
    // Non-fatal: the preview panel just stays empty.
  }
}

/**
 * Assemble the values to write.
 *
 * The notice board is packed into the single `login_notice` object key. Secret
 * fields still showing the untouched mask are sent as-is; the backend treats a
 * resubmitted mask as "no change", so this is safe and means the operator can
 * save an unrelated setting without re-typing every credential.
 *
 * Returns:
 *   Record<string, unknown>: key -> value for the whole whitelist.
 */
function buildValues(): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const key of allKeys.value) {
    values[key] = form[key];
  }
  values.login_notice = {
    enabled: board.enabled,
    title: board.title,
    body: board.body,
    link_url: board.link_url,
    link_text: board.link_text,
  };
  return values;
}

async function save(): Promise<void> {
  if (saving.value) return;
  saving.value = true;
  try {
    const out = await putConfig(buildValues());
    message.success(`已保存 ${out.written.length} 项配置`);
    // Re-read so masked secrets and updated_at reflect what actually persisted.
    await load();
    await refreshPreview();
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    saving.value = false;
  }
}

/** 测试邮件收件地址。默认填站长自己的常用邮箱，可改。 */
const testMailTo = ref("");
const testMailSending = ref(false);

/**
 * 发一封测试邮件验证整条发信链路。
 *
 * 先保存再发：否则站长刚改完配置没保存就点测试，测的还是旧配置，
 * 结果对不上会让人更困惑。
 */
async function onTestMail(): Promise<void> {
  const to = testMailTo.value.trim();
  if (!to.includes("@")) {
    message.warning("请先填一个能收信的邮箱地址");
    return;
  }
  testMailSending.value = true;
  try {
    await save();
    const out = await sendTestMail(to);
    message.success(`测试邮件已发出（通道：${out.backend}），请去 ${to} 查收，记得看垃圾箱`);
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    testMailSending.value = false;
  }
}

const captchaChecking = ref(false);
const captchaCheckMsg = ref("");
const captchaCheckOk = ref(false);

/** 不弹滑块，直接探测验证码配置是否正确。同样先保存再测。 */
async function onCaptchaCheck(): Promise<void> {
  captchaChecking.value = true;
  captchaCheckMsg.value = "";
  try {
    await save();
    const out = await checkCaptcha();
    captchaCheckOk.value = out.config_ok;
    captchaCheckMsg.value = out.message;
  } catch (err) {
    captchaCheckOk.value = false;
    captchaCheckMsg.value = toApiError(err).message;
  } finally {
    captchaChecking.value = false;
  }
}

const payProbing = ref(false);
const payProbeMsg = ref("");
const payProbeOk = ref(false);

/**
 * 检测虎皮椒凭据是否填对。不下单、不扣钱。
 *
 * 原理：用不存在的订单号查单，网关先验签名再找订单，所以「订单不存在」
 * 恰恰是凭据正确的证明。先保存再测，避免测到旧配置。
 */
async function onPayProbe(): Promise<void> {
  payProbing.value = true;
  payProbeMsg.value = "";
  try {
    await save();
    const out = await probePayment();
    payProbeOk.value = out.config_ok;
    payProbeMsg.value = out.message;
  } catch (err) {
    payProbeOk.value = false;
    payProbeMsg.value = toApiError(err).message;
  } finally {
    payProbing.value = false;
  }
}

/**
 * v2.1.1（契约9）：立即检查 APK 上游更新（仿邮件自检：先保存再测）。
 * 复用 checkSolveApkUpdate()；端点未上线时如实报错，不假装成功。
 */
async function onApkCheck(): Promise<void> {
  apkChecking.value = true;
  apkCheckMsg.value = "";
  try {
    await save();
    const out = await checkSolveApkUpdate();
    if (typeof out.current_version === "string" && out.current_version) {
      apkCurrentVersion.value = out.current_version;
    }
    apkCheckOk.value = true;
    apkCheckMsg.value =
      out.message ??
      (out.update_available
        ? `发现新版本 ${out.latest_version ?? ""}，镜像流程将自动跟进`
        : "已是最新版本");
  } catch (err) {
    apkCheckOk.value = false;
    apkCheckMsg.value = toApiError(err).message;
  } finally {
    apkChecking.value = false;
  }
}

/**
 * Coerce a switch binding. Naive's NSwitch emits a boolean, but `form[key]` is
 * typed `unknown`, so this narrows it for the template.
 *
 * Args:
 *   key: the config key.
 *
 * Returns:
 *   boolean: the current value, defaulting to false.
 */
function boolOf(key: string): boolean {
  return form[key] === true;
}

function setBool(key: string, value: boolean): void {
  form[key] = value;
}

/**
 * Narrow a number field for NInputNumber, treating null/empty as null.
 *
 * Args:
 *   key: the config key.
 *
 * Returns:
 *   number | null: the numeric value or null when unset.
 */
function numberOf(key: string): number | null {
  const v = form[key];
  return typeof v === "number" ? v : null;
}

function setNumber(key: string, value: number | null): void {
  form[key] = value;
}

/**
 * Narrow a text/secret/textarea field to a string for NInput.
 *
 * Args:
 *   key: the config key.
 *
 * Returns:
 *   string: the value, or "" when unset or non-string.
 */
function textOf(key: string): string {
  const v = form[key];
  return typeof v === "string" ? v : v == null ? "" : String(v);
}

function setText(key: string, value: string): void {
  form[key] = value;
}

onMounted(() => {
  void load();
  void refreshPreview();
});
</script>

<template>
  <div class="cfg">
    <n-spin :show="loading">
      <p v-if="loadError" class="cfg__error" role="alert">{{ loadError }}</p>

      <n-form label-placement="top" :disabled="loading">
        <!-- Notice board: the one value edited as a structured object. -->
        <n-card class="cfg__card" title="登录页告示板" size="small">
          <template #header-extra>
            <n-switch v-model:value="board.enabled" size="small">
              <template #checked>显示</template>
              <template #unchecked>隐藏</template>
            </n-switch>
          </template>
          <n-form-item label="标题">
            <n-input v-model:value="board.title" placeholder="例如：购买与激活说明" :disabled="!board.enabled" />
          </n-form-item>
          <n-form-item label="正文">
            <n-input
              v-model:value="board.body"
              type="textarea"
              :rows="3"
              placeholder="显示在登录/注册页的公告，纯文本渲染"
              :disabled="!board.enabled"
            />
          </n-form-item>
          <n-form-item label="链接地址">
            <n-input v-model:value="board.link_url" placeholder="https://（仅 http/https 生效）" :disabled="!board.enabled" />
          </n-form-item>
          <n-form-item label="链接文字">
            <n-input v-model:value="board.link_text" placeholder="例如：前往爱发电" :disabled="!board.enabled" />
          </n-form-item>
        </n-card>

        <!-- Schema-driven groups. -->
        <n-card
          v-for="group in GROUPS"
          :key="group.title"
          class="cfg__card"
          :title="group.title"
          size="small"
        >
          <p v-if="group.description" class="cfg__group-desc">{{ group.description }}</p>

          <n-form-item
            v-for="field in group.fields"
            :key="field.key"
            :label="field.label"
            :feedback="field.hint"
          >
            <n-switch
              v-if="field.control === 'switch'"
              :value="boolOf(field.key)"
              @update:value="setBool(field.key, $event)"
            />
            <n-input-number
              v-else-if="field.control === 'number'"
              class="cfg__number"
              :value="numberOf(field.key)"
              :min="field.min"
              :max="field.max"
              @update:value="setNumber(field.key, $event)"
            />
            <n-input
              v-else-if="field.control === 'textarea'"
              type="textarea"
              :rows="2"
              :value="textOf(field.key)"
              @update:value="setText(field.key, $event)"
            />
            <n-input
              v-else-if="field.control === 'secret'"
              type="password"
              show-password-on="click"
              :value="textOf(field.key)"
              :placeholder="secretWasSet[field.key] ? MASK + '（留空保持不变）' : '未设置'"
              @update:value="setText(field.key, $event)"
            />
            <n-input
              v-else
              :value="textOf(field.key)"
              @update:value="setText(field.key, $event)"
            />
          </n-form-item>

          <!-- 邮件分组：一键发测试信，配完立刻能验证，不用找读者试。 -->
          <div v-if="group.title.startsWith('邮件')" class="cfg__selfcheck">
            <n-input
              v-model:value="testMailTo"
              placeholder="填你自己的邮箱，用来收测试信"
              class="cfg__selfcheck-input"
            />
            <n-button
              secondary
              :loading="testMailSending"
              data-test="test-mail"
              @click="onTestMail"
            >
              发送测试邮件
            </n-button>
            <p class="cfg__selfcheck-hint">
              会先保存配置再发。收到信 = 邮件通道没问题；报错会把原因直接显示出来。
            </p>
          </div>

          <!-- 人机验证分组：不弹滑块直接探测配置对不对。 -->
          <div v-if="group.title.startsWith('人机验证')" class="cfg__selfcheck">
            <n-button
              secondary
              :loading="captchaChecking"
              data-test="captcha-check"
              @click="onCaptchaCheck"
            >
              检测配置是否正确
            </n-button>
            <p
              v-if="captchaCheckMsg"
              class="cfg__selfcheck-result"
              :class="{ 'cfg__selfcheck-result--ok': captchaCheckOk }"
            >
              {{ captchaCheckMsg }}
            </p>
            <p v-else class="cfg__selfcheck-hint">
              会先保存配置再检测。不用真人滑滑块，点一下就知道密钥和场景填对没有。
            </p>
          </div>

          <!-- 支付分组：检测凭据是否填对，不创建订单、不扣钱。 -->
          <div v-if="group.title.startsWith('虎皮椒')" class="cfg__selfcheck">
            <n-button secondary :loading="payProbing" data-test="pay-probe" @click="onPayProbe">
              检测收款配置是否正确
            </n-button>
            <p
              v-if="payProbeMsg"
              class="cfg__selfcheck-result"
              :class="{ 'cfg__selfcheck-result--ok': payProbeOk }"
            >
              {{ payProbeMsg }}
            </p>
            <p v-else class="cfg__selfcheck-hint">
              会先保存配置再检测。不会创建订单、不会扣钱，点一下就知道 AppID 与密钥填对没有。
            </p>
          </div>

          <!-- APK 镜像分组（v2.1.1 契约9）：只读当前版本 + 立即检查更新。 -->
          <div v-if="group.title.startsWith('APK')" class="cfg__selfcheck">
            <span class="cfg__selfcheck-hint" style="flex-basis: auto">
              当前镜像版本（只读）：
              <strong data-test="apk-version">{{ apkCurrentVersion || "尚未镜像" }}</strong>
            </span>
            <n-button
              secondary
              :loading="apkChecking"
              data-test="apk-check"
              @click="onApkCheck"
            >
              立即检查更新
            </n-button>
            <p
              v-if="apkCheckMsg"
              class="cfg__selfcheck-result"
              :class="{ 'cfg__selfcheck-result--ok': apkCheckOk }"
            >
              {{ apkCheckMsg }}
            </p>
            <p v-else class="cfg__selfcheck-hint">
              会先保存配置再检查。版本号由镜像流程写入，运营不能手改；接口未上线时会如实报错。
            </p>
          </div>
        </n-card>
      </n-form>

      <!-- Public preview: what the unauthenticated login page will receive. -->
      <n-card v-if="preview" class="cfg__card" title="公开页面预览" size="small">
        <p class="cfg__group-desc">
          下面是未登录访客在登录页实际收到的配置。用于确认密钥不会外泄到公开接口。
        </p>
        <pre class="cfg__preview">{{ JSON.stringify(preview, null, 2) }}</pre>
      </n-card>

      <div class="cfg__actions">
        <n-button type="primary" :loading="saving" :disabled="loading" @click="save">
          保存全部配置
        </n-button>
        <span class="cfg__actions-hint">保存为全量提交；未改动的密钥留空即保持不变。</span>
      </div>
    </n-spin>
  </div>
</template>

<style scoped>
.cfg {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.cfg__card {
  margin-bottom: var(--sp-4);
}

.cfg__group-desc {
  margin: 0 0 var(--sp-3);
  font-size: var(--fs-xs);
  line-height: 1.7;
  color: var(--c-text-faint);
}

.cfg__number {
  width: 180px;
}

.cfg__error {
  margin: 0 0 var(--sp-3);
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--c-danger);
  background: color-mix(in srgb, var(--c-danger) 9%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-danger) 28%, transparent);
  border-radius: var(--r-md);
}

.cfg__preview {
  margin: 0;
  padding: var(--sp-3);
  max-height: 260px;
  overflow: auto;
  font-size: var(--fs-xs);
  line-height: 1.6;
  background: var(--c-bg-sunken);
  border: 1px solid var(--c-border);
  border-radius: var(--r-md);
}

.cfg__actions {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding-top: var(--sp-2);
}

.cfg__actions-hint {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.cfg__selfcheck {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
  padding-top: var(--sp-3);
  border-top: 1px dashed var(--c-border);
}

.cfg__selfcheck-input {
  width: 260px;
}

.cfg__selfcheck-hint {
  flex-basis: 100%;
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.cfg__selfcheck-result {
  flex-basis: 100%;
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
  border-radius: var(--r-md);
  color: var(--c-danger);
  background: color-mix(in srgb, var(--c-danger) 9%, transparent);
}

.cfg__selfcheck-result--ok {
  color: var(--c-success, #2fbf6b);
  background: color-mix(in srgb, var(--c-success, #2fbf6b) 10%, transparent);
}
</style>
