/**
 * prepare-home.mjs — 官网首页（public/home）资源自托管准备脚本。
 *
 * 用法：node frontend/scripts/prepare-home.mjs [Q群base64.txt 路径]
 *
 * 做四件事（全部只写 frontend/public/home/ 下的自托管资产）：
 *  1. 把 Google Fonts 的 Poppins CSS 下载到 public/home/poppins.css，
 *    并把其中 latin / latin-ext 子集的 woff2 下载到 public/home/fonts/，
 *    CSS 内的 URL 改写为相对路径 —— 中国大陆访问 fonts.gstatic.com 不稳，
 *    自托管后首屏字体不依赖外网。
 *  1b. 下载 three r169 核心与三个 addons 到 public/home/vendor/（扁平布局，
 *      addons 的 ../utils/ 相对引用在扁平目录下解析到同目录文件），
 *      首屏 3D 不依赖 jsdelivr。
 *  2. 校验 glass-cube.glb 的 glTF magic（缺失时尝试从备援源下载）。
 *  3. 读取 Q群二维码 base64（默认 D:\我的文件\Flute资料\Q群-base64.txt），
 *    校验 JPEG magic 后内联进模板占位符 __QQ_QRCODE_BASE64__。
 *  4. 产出 public/home/index.html（Vite 会原样拷贝进 dist）。
 *
 * 注意：index.template.html 是源文件；index.html 是产物，改文案改模板后重跑。
 */
import { readFileSync, writeFileSync, existsSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const homeDir = join(here, "..", "public", "home");
const fontsDir = join(homeDir, "fonts");
mkdirSync(fontsDir, { recursive: true });

const UA =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36";

async function fetchBuffer(url) {
  const res = await fetch(url, { headers: { "User-Agent": UA } });
  if (!res.ok) throw new Error(`fetch ${url} -> ${res.status}`);
  return Buffer.from(await res.arrayBuffer());
}

/* ---- 1. 字体自托管 ---- */
const cssUrl =
  "https://fonts.googleapis.com/css2?family=Poppins:wght@300;400;500;600;700;800&display=swap";
let css = (await fetchBuffer(cssUrl)).toString("utf8");
const blocks = css.split("/*").slice(1);
let kept = 0;
let out = "";
for (const block of blocks) {
  const subset = block.slice(0, block.indexOf("*/")).trim();
  const body = "/*" + block;
  if (subset !== "latin" && subset !== "latin-ext") continue; // 中文走系统回退，天城文等子集不需要
  const m = body.match(/url\((https:\/\/fonts\.gstatic\.com\/[^)]+)\)/);
  if (!m) continue;
  const name = m[1].split("/").pop();
  const buf = await fetchBuffer(m[1]);
  writeFileSync(join(fontsDir, name), buf);
  out += body.replace(m[1], `fonts/${name}`);
  kept += 1;
}
if (kept === 0) throw new Error("未能解析到 latin 子集字体");
writeFileSync(join(homeDir, "poppins.css"), out);
console.log(`PASS 字体自托管：${kept} 个 woff2，poppins.css 已改写为相对路径`);

/* ---- 1b. three 模块自托管（r169，版本固定） ---- */
const vendorDir = join(homeDir, "vendor");
mkdirSync(vendorDir, { recursive: true });
const vendorFiles = [
  ["build/three.module.js", "three.module.js"],
  ["examples/jsm/loaders/GLTFLoader.js", "GLTFLoader.js"],
  ["examples/jsm/utils/BufferGeometryUtils.js", "BufferGeometryUtils.js"],
  ["examples/jsm/geometries/RoundedBoxGeometry.js", "RoundedBoxGeometry.js"],
];
for (const [src, name] of vendorFiles) {
  const dest = join(vendorDir, name);
  if (!existsSync(dest)) {
    let buf = await fetchBuffer(`https://cdn.jsdelivr.net/npm/three@0.169.0/${src}`);
    if (name === "GLTFLoader.js") {
      // 扁平布局：../utils/ 会解析到 vendor 之外（404），重写为同目录引用
      const txt = buf.toString("utf8");
      if (!txt.includes("../utils/BufferGeometryUtils.js")) throw new Error("GLTFLoader 内部引用与预期不符");
      buf = Buffer.from(txt.replaceAll("../utils/BufferGeometryUtils.js", "./BufferGeometryUtils.js"), "utf8");
    }
    writeFileSync(dest, buf);
  }
}
console.log(`PASS three 自托管：${vendorFiles.length} 个模块（r169，GLTFLoader 引用已扁平化）`);

/* ---- 2. GLB 校验 ---- */
const glbPath = join(homeDir, "assets", "glass-cube.glb");
if (!existsSync(glbPath)) {
  const buf = await fetchBuffer("https://motionsites.org/assets/prompt-media/fa96096e78c8153a70d2.glb");
  mkdirSync(dirname(glbPath), { recursive: true });
  writeFileSync(glbPath, buf);
}
const glb = readFileSync(glbPath);
if (glb.readUInt32LE(0) !== 0x46546c67) throw new Error("glass-cube.glb magic 不是 glTF");
console.log(`PASS GLB 校验：${glb.length} bytes，magic=glTF`);

/* ---- 3. 官方 logo 裁边（v2.2.1 新标：白底蓝紫图形）+ favicon ---- */
// 源图 1280×1280 近白底；按「色度差」分离图形（背景 max-min<10，图形>60），
// 裁边后着亮蓝渐变（对齐深色主题 --c-accent #6ea1ff）产出透明底横版，内联进导航。
// 依赖 Python PIL（本机已有）；产物 flute-logo.png / favicon.png 随 dist 拷贝。
// 完整多配色派生（SPA 徽章/矢量）见 backups-local/gen_logo_v221.py。
import { execFileSync } from "node:child_process";
const logoSrc = process.argv[3] || join(here, "..", "..", "Flute_new_logo.jpg");
if (existsSync(logoSrc)) {
  execFileSync(
    "python",
    [
      "-c",
      `from PIL import Image, ImageFilter
im = Image.open(${JSON.stringify(logoSrc)}).convert('RGB')
w,h = im.size; px = im.load()
mask = Image.new('L',(w,h),0); mp = mask.load()
xs=[]; ys=[]
for y in range(h):
    for x in range(w):
        r,g,b = px[x,y]
        if max(r,g,b)-min(r,g,b) > 40:
            mp[x,y]=255; xs.append(x); ys.append(y)
mask = mask.filter(ImageFilter.GaussianBlur(0.8))
pad=8
box=(max(0,min(xs)-pad),max(0,min(ys)-pad),min(w,max(xs)+pad+1),min(h,max(ys)+pad+1))
mc = mask.crop(box); cw,ch = mc.size
grad = Image.new('RGB',(cw,ch)); gp = grad.load()
c1=(158,180,255); c2=(110,161,255)
for x in range(cw):
    t=x/max(1,cw-1); col=tuple(round(c1[i]+(c2[i]-c1[i])*t) for i in range(3))
    for y in range(ch): gp[x,y]=col
logo = Image.new('RGBA',(cw,ch),(0,0,0,0)); logo.paste(grad,(0,0),mc)
logo.save(${JSON.stringify(join(homeDir, "flute-logo.png"))})
art = logo.crop(logo.getbbox()); aw,ah = art.size
size=64; inner=int(size*0.78); s=min(inner/aw,inner/ah)
art = art.resize((max(1,round(aw*s)),max(1,round(ah*s))),Image.LANCZOS)
from PIL import ImageDraw
fav = Image.new('RGBA',(size,size),(0,0,0,0))
tile = Image.new('RGBA',(size,size),(22,24,28,255))
rm = Image.new('L',(size,size),0)
ImageDraw.Draw(rm).rounded_rectangle([0,0,size-1,size-1],radius=int(size*0.22),fill=255)
fav.paste(tile,(0,0),rm)
fav.alpha_composite(art,((size-art.size[0])//2,(size-art.size[1])//2))
fav.save(${JSON.stringify(join(homeDir, "favicon.png"))})`,
    ],
    { stdio: "inherit" },
  );
}
const logoB64 = readFileSync(join(homeDir, "flute-logo.png")).toString("base64");
console.log(`PASS 官方 logo 裁边内联：${logoB64.length} chars base64`);

/* ---- 4. 二维码内联 + 产出 index.html ---- */
const qrArg = process.argv[2] || "D:\\我的文件\\Flute资料\\Q群-base64.txt";
const b64 = readFileSync(qrArg, "utf8").replace(/\s+/g, "");
const jpeg = Buffer.from(b64, "base64");
if (jpeg[0] !== 0xff || jpeg[1] !== 0xd8) throw new Error("二维码 base64 解码后不是 JPEG");
const tpl = readFileSync(join(homeDir, "index.template.html"), "utf8");
if (!tpl.includes("__QQ_QRCODE_BASE64__")) throw new Error("模板缺少占位符 __QQ_QRCODE_BASE64__");
if (!tpl.includes("__FLUTE_LOGO_BASE64__")) throw new Error("模板缺少占位符 __FLUTE_LOGO_BASE64__");
writeFileSync(
  join(homeDir, "index.html"),
  tpl.replace("__QQ_QRCODE_BASE64__", b64).replace("__FLUTE_LOGO_BASE64__", logoB64),
);
console.log(`PASS 二维码内联：JPEG ${jpeg.length} bytes；index.html 已生成`);