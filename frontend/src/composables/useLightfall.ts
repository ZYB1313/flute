/**
 * Lightfall 光流背景 —— 用户提供的 WebGL 源码的 Vue 移植。
 *
 * 原组件是 React 写的（reactbits 风格），这里按**同一套着色器与渲染管线**
 * 移植成 Vue，不引入 React。着色器逐字保留，视觉与原组件一致。
 *
 * 2GB 内存服务器的性能约束（本项目硬约束，逐条落实）
 * ------------------------------------------------
 * WebGL 跑在**访客的 GPU** 上，不吃服务器内存；但低端设备也可能卡，所以：
 *   1. DPR 封顶 1.25 —— 高分屏不再按 2x/3x 渲染，像素量直接砍半以上。
 *   2. 30fps 封顶 —— 背景光流是慢速氛围动画，60fps 纯属浪费。
 *   3. 页签隐藏即停 —— visibilitychange 时取消 rAF，回来再续。
 *   4. prefers-reduced-motion —— 只渲染一帧静态画面，不循环。
 *   5. WebGL2 不可用 / 着色器编译失败 —— 返回失败信号，由调用方回退 CSS 星空。
 *   6. 组件卸载彻底释放 —— 删纹理、帧缓冲、程序、缓冲，丢上下文。
 *
 * 相对源码的裁剪：去掉了鼠标透镜/按住加速交互（登录表单上不需要，且省掉
 * pointermove 监听与每帧 uniform 计算），保留光流本体、辉光与入场动画。
 */

const MAX_COLORS = 8;
const BLOOM_LEVELS = 4;

const VERTEX = `#version 300 es
in vec2 aPosition;
void main() {
  gl_Position = vec4(aPosition, 0.0, 1.0);
}`;

const STREAKS = `#version 300 es
precision highp float;
uniform vec2 uView;
uniform float uSpan;
uniform float uZoom;
uniform float uPhase;
uniform float uTwinkleClock;
uniform float uRings;
uniform vec3 uColors[8];
uniform int uColorCount;
uniform int uStreakCount;
uniform int uColumns;
uniform float uWidth;
uniform float uTail;
uniform float uTwinkle;
uniform float uHead;
uniform float uDepth;
uniform float uLightMode;
uniform float uEncode;
out vec4 outColor;

const vec3 CAMERA = vec3(0.0, -0.8888889, -0.2222222);
const float TAU = 6.28318530718;
const float SPACING = 0.005;

uint scramble(uint x) {
  x ^= x >> 16;
  x *= 0x7feb352du;
  x ^= x >> 15;
  x *= 0x846ca68bu;
  x ^= x >> 16;
  return x;
}

float unit(uint x) {
  return float(x & 0xffffu) / 65535.0;
}

float stroke(float d, float w) {
  float s = max(0.75 * w, 0.55);
  return 0.75 * w / s * exp(-0.5 * d * d / (s * s));
}

float orb(float d, float r) {
  float s = max(0.6 * r, 0.7);
  float e = 0.6 * r / s;
  return e * e * exp(-0.5 * d * d / (s * s));
}

void main() {
  vec2 frag = gl_FragCoord.xy;
  vec2 screen = (2.0 * frag - uView) / uSpan;
  vec2 p = screen;

  vec3 dir = vec3(p, uZoom);
  vec3 exits = (1.0 - CAMERA * sign(dir)) / max(abs(dir), vec3(1e-6));
  float u = min(exits.x, min(exits.y, exits.z));
  for (int i = 0; i < 5; i++) {
    vec3 h = CAMERA + u * dir;
    vec3 h2 = h * h;
    u -= (dot(h2, h2) - 1.0) / (4.0 * dot(dir, h2 * h));
  }
  vec3 hit = CAMERA + u * dir;
  vec3 normal = hit * hit * hit;
  float facing = dot(normal, dir);
  vec3 stepX = u * (vec3(1.0, 0.0, 0.0) - dir * (normal.x / facing));
  vec3 stepY = u * (vec3(0.0, 1.0, 0.0) - dir * (normal.y / facing));
  float ring = hit.y * hit.y + hit.z * hit.z;
  float theta = atan(hit.z, hit.y);
  mat2 jacobian = mat2(
    stepX.x,
    (hit.y * stepX.z - hit.z * stepX.y) / ring,
    stepY.x,
    (hit.y * stepY.z - hit.z * stepY.y) / ring
  ) * (2.0 / uSpan);

  vec2 gradX = vec2(jacobian[0][0], jacobian[1][0]);
  vec2 gradTheta = vec2(jacobian[0][1], jacobian[1][1]);
  float scale = max(length(gradX), 1e-8);
  float det = max(abs(gradX.x * gradTheta.y - gradX.y * gradTheta.x), 1e-12);
  float along = scale / det;
  float skew = dot(gradX, gradTheta) / det;
  float spacing = SPACING / scale;
  float detail = smoothstep(1.6, 3.2, spacing);
  if (detail <= 0.0) {
    outColor = vec4(0.0, 0.0, 0.0, 1.0);
    return;
  }
  float halfWidth = min(uWidth / scale, 0.2 * spacing);
  float headRadius = min(2.0 * uWidth / scale, 0.35 * spacing);
  float headReach = 4.0 * max(0.6 * headRadius, 0.7);
  float edge = uColumns > 1 ? 1.0 : 0.5;
  float period = TAU / uRings;
  float fog = exp(-max(u * length(dir) - 0.6, 0.0) * 1.6 * uDepth);

  int count = max(uColorCount, 1);
  vec3 total = vec3(0.0);
  for (int layer = 0; layer < 16; layer++) {
    if (layer >= uStreakCount) break;
    float x = hit.x + float(layer) * SPACING / 8.0;
    float nearest = floor(x / SPACING + 0.5);
    float side = x >= nearest * SPACING ? 1.0 : -1.0;
    for (int k = 0; k < 2; k++) {
      if (k >= uColumns) break;
      float column = nearest + side * float(k);
      float across = (x - column * SPACING) / scale;
      uint seed = scramble(uint(int(column) + 65536) + uint(layer) * 0x9e3779b9u);
      uint next = scramble(seed);
      float hue = unit(seed >> 16);
      float delta = theta - uPhase * (1.0 + floor(unit(seed) * 16.0) / 16.0) - unit(next) * period;
      delta -= period * floor(delta / period + 0.5);
      float ahead = delta * along - across * skew;
      if (abs(ahead) > headReach && (delta > 0.0 || -delta * uTail > 3.2)) continue;
      float behind = max(-delta, 0.0);
      float fall = exp(-uTail * behind) * (1.0 - smoothstep(0.5, 0.95, behind / (0.5 * period)));
      fall *= 1.0 - smoothstep(1.2, 3.2, uTail * behind);
      float reach = length(vec2(across, ahead));
      float trail = stroke(ahead > 0.0 ? reach : abs(across), halfWidth * mix(0.4, 1.0, fall)) * fall;
      float glint = orb(reach, headRadius) * mix(3.0, 1.8, uLightMode);
      float weight = mix(1.5, 1.0 + sin(uTwinkleClock + 7.0 * hue + 4.0), uTwinkle);
      weight *= 1.0 - smoothstep(0.72 * edge, edge, abs(across) / spacing);
      vec3 color = uColors[min(int(hue * float(count)), count - 1)];
      vec3 hot = mix(color, vec3(1.0), uHead * (1.0 - uLightMode));
      total += (trail * color + glint * hot) * weight;
    }
  }

  outColor = vec4(total * fog * detail * uEncode, 1.0);
}`;

const DOWNSAMPLE = `#version 300 es
precision highp float;
uniform sampler2D uSource;
uniform vec2 uTarget;
uniform vec2 uTexel;
uniform float uLimit;
out vec4 outColor;

void main() {
  vec2 uv = gl_FragCoord.xy / uTarget;
  vec3 color = texture(uSource, uv - uTexel).rgb;
  color += texture(uSource, uv + uTexel).rgb;
  color += texture(uSource, uv + vec2(uTexel.x, -uTexel.y)).rgb;
  color += texture(uSource, uv + vec2(-uTexel.x, uTexel.y)).rgb;
  outColor = vec4(min(color * 0.25, vec3(uLimit)), 1.0);
}`;

const BLUR = `#version 300 es
precision highp float;
uniform sampler2D uSource;
uniform vec2 uTarget;
uniform vec2 uStep;
out vec4 outColor;

void main() {
  vec2 uv = gl_FragCoord.xy / uTarget;
  vec3 color = texture(uSource, uv).rgb * 0.181862;
  color += (texture(uSource, uv + uStep * 1.423135).rgb + texture(uSource, uv - uStep * 1.423135).rgb) * 0.284316;
  color += (texture(uSource, uv + uStep * 3.326702).rgb + texture(uSource, uv - uStep * 3.326702).rgb) * 0.106598;
  color += (texture(uSource, uv + uStep * 5.242989).rgb + texture(uSource, uv - uStep * 5.242989).rgb) * 0.018156;
  outColor = vec4(color, 1.0);
}`;

const COMPOSITE = `#version 300 es
precision highp float;
uniform sampler2D uScene;
uniform sampler2D uBloom0;
uniform sampler2D uBloom1;
uniform sampler2D uBloom2;
uniform sampler2D uBloom3;
uniform vec2 uView;
uniform float uDecode;
uniform float uGlow;
uniform float uBloom;
uniform float uPresence;
uniform float uOpacity;
uniform float uFade;
uniform vec3 uTopColor;
uniform float uTopGlow;
out vec4 outColor;

float smootherstep01(float t) {
  t = clamp(t, 0.0, 1.0);
  return t * t * t * (t * (t * 6.0 - 15.0) + 10.0);
}

void main() {
  vec2 uv = gl_FragCoord.xy / uView;
  vec3 light = texelFetch(uScene, ivec2(gl_FragCoord.xy), 0).rgb;
  if (uBloom > 0.0) {
    vec3 halo = texture(uBloom0, uv).rgb * 0.42;
    halo += texture(uBloom1, uv).rgb * 0.3;
    halo += texture(uBloom2, uv).rgb * 0.18;
    halo += texture(uBloom3, uv).rgb * 0.1;
    light += halo * uBloom;
  }
  light *= uDecode * uGlow * uPresence;

  if (uTopGlow > 0.0) {
    float aspect = uView.x / uView.y;
    vec2 q = vec2((uv.x - 0.5) * aspect, 1.04 - uv.y);
    float spread = 0.34 * max(aspect, 0.75);
    float core = exp(-q.x * q.x / (spread * spread) - q.y * q.y / 0.06);
    float halo = exp(-q.x * q.x / (3.6 * spread * spread) - q.y * q.y / 0.18);
    light += uTopColor * uTopGlow * (core * 0.85 + halo * 0.3) * uPresence;
  }

  vec3 lit = max(light, 0.0);
  vec3 mapped = sqrt(1.0 - exp(-1.3 * lit * lit / (lit + 0.025)));

  float mask = uOpacity;
  float edge = uFade * 0.5;
  if (edge > 0.0) {
    mask *= smootherstep01(uv.x / edge) * smootherstep01((1.0 - uv.x) / edge);
    mask *= smootherstep01(uv.y / edge) * smootherstep01((1.0 - uv.y) / edge);
  }
  float grain = (fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715)))) - 0.5) / 255.0;
  vec3 color = clamp(mapped + grain, 0.0, 1.0) * mask;
  outColor = vec4(color, max(color.r, max(color.g, color.b)));
}`;

const INTRO_SECONDS = 2.6;
const TAU = Math.PI * 2;
/** 性能封顶：DPR 上限与帧间隔（约 30fps）。 */
const MAX_DPR = 1.25;
const FRAME_MS = 1000 / 30;
/**
 * 画面按这个宽度（CSS 像素）构图，更窄的屏幕只取中间一块（v4.1.1）。
 *
 * 原来按实际宽度缩放：平板竖屏只有 768~834px，光流间距跟着缩到着色器的
 * 淡出阈值附近，光点变小变暗，大片直接消失。固定构图宽度后，平板上每个
 * 光点的大小、亮度都与电脑一致。不低于此宽度的屏幕画面不变。
 */
const REFERENCE_WIDTH = 1280;

export interface LightfallOptions {
  colors: string[];
  speed?: number;
  streakCount?: number;
  streakWidth?: number;
  streakLength?: number;
  glow?: number;
  density?: number;
  twinkle?: number;
  zoom?: number;
  backgroundGlow?: number;
  headGlow?: number;
  depth?: number;
  bloom?: number;
  opacity?: number;
  fade?: number;
  topColor?: string;
}

interface Target {
  texture: WebGLTexture | null;
  framebuffer: WebGLFramebuffer | null;
  width: number;
  height: number;
}

interface Program {
  program: WebGLProgram;
  uniforms: Record<string, WebGLUniformLocation | null>;
}

function compile(gl: WebGL2RenderingContext, type: number, source: string): WebGLShader | null {
  const shader = gl.createShader(type);
  if (!shader) return null;
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (gl.getShaderParameter(shader, gl.COMPILE_STATUS)) return shader;
  gl.deleteShader(shader);
  return null;
}

function link(gl: WebGL2RenderingContext, fragmentSource: string): Program | null {
  const vertex = compile(gl, gl.VERTEX_SHADER, VERTEX);
  const fragment = compile(gl, gl.FRAGMENT_SHADER, fragmentSource);
  const program = gl.createProgram();
  if (!vertex || !fragment || !program) return null;
  gl.attachShader(program, vertex);
  gl.attachShader(program, fragment);
  gl.bindAttribLocation(program, 0, "aPosition");
  gl.linkProgram(program);
  gl.deleteShader(vertex);
  gl.deleteShader(fragment);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    gl.deleteProgram(program);
    return null;
  }
  const uniforms: Record<string, WebGLUniformLocation | null> = {};
  const count = gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS) as number;
  for (let i = 0; i < count; i++) {
    const info = gl.getActiveUniform(program, i);
    if (info) uniforms[info.name.replace(/\[0\]$/, "")] = gl.getUniformLocation(program, info.name);
  }
  return { program, uniforms };
}

/**
 * 在给定 canvas 上启动光流渲染。
 *
 * @returns 停止函数；WebGL 不可用时返回 null（调用方回退 CSS 背景）。
 */
export function startLightfall(
  canvas: HTMLCanvasElement,
  container: HTMLElement,
  opts: LightfallOptions,
): (() => void) | null {
  const gl = canvas.getContext("webgl2", {
    alpha: true,
    premultipliedAlpha: true,
    antialias: false,
    depth: false,
    stencil: false,
    powerPreference: "low-power",
  });
  if (!gl) return null;

  const floatTargets = !!gl.getExtension("EXT_color_buffer_float");
  const streakProgram = link(gl, STREAKS);
  const downProgram = link(gl, DOWNSAMPLE);
  const blurProgram = link(gl, BLUR);
  const compositeProgram = link(gl, COMPOSITE);
  if (!streakProgram || !downProgram || !blurProgram || !compositeProgram) return null;

  const buffer = gl.createBuffer();
  const vao = gl.createVertexArray();
  gl.bindVertexArray(vao);
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

  const format = floatTargets ? gl.RGBA16F : gl.RGBA8;
  const encode = floatTargets ? 1 : 0.25;
  const createTarget = (): Target => ({
    texture: null,
    framebuffer: gl.createFramebuffer(),
    width: 0,
    height: 0,
  });
  const scene = createTarget();
  const levels = Array.from({ length: BLOOM_LEVELS }, () => [createTarget(), createTarget()]);

  const allocate = (target: Target, width: number, height: number): void => {
    if (target.texture && target.width === width && target.height === height) return;
    if (target.texture) gl.deleteTexture(target.texture);
    target.texture = gl.createTexture();
    target.width = width;
    target.height = height;
    gl.bindTexture(gl.TEXTURE_2D, target.texture);
    gl.texStorage2D(gl.TEXTURE_2D, 1, format, width, height);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.bindFramebuffer(gl.FRAMEBUFFER, target.framebuffer);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, target.texture, 0);
  };

  const pass = (target: Target | null, program: Program): Record<string, WebGLUniformLocation | null> => {
    gl.bindFramebuffer(gl.FRAMEBUFFER, target ? target.framebuffer : null);
    gl.viewport(0, 0, target ? target.width : canvas.width, target ? target.height : canvas.height);
    gl.useProgram(program.program);
    return program.uniforms;
  };

  const bind = (unit: number, texture: WebGLTexture | null): void => {
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, texture);
  };

  // 颜色解析：用一个 1x1 的 2d canvas 把 CSS 颜色转成 RGB，带缓存。
  const probe = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  const colorCache = new Map<string, number[]>();
  const toLinear = (value: string): number[] => {
    const cached = colorCache.get(value);
    if (cached) return cached;
    let rgb = [1, 1, 1];
    if (probe) {
      probe.clearRect(0, 0, 1, 1);
      probe.fillStyle = "#ffffff";
      probe.fillStyle = value;
      probe.fillRect(0, 0, 1, 1);
      const [r, g, b] = probe.getImageData(0, 0, 1, 1).data;
      rgb = [(r / 255) ** 2, (g / 255) ** 2, (b / 255) ** 2];
    }
    colorCache.set(value, rgb);
    return rgb;
  };

  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  const palette = new Float32Array(MAX_COLORS * 3);
  const list = opts.colors.slice(0, MAX_COLORS).map(toLinear);
  palette.fill(0);
  for (let i = 0; i < MAX_COLORS; i++) {
    palette.set(list[Math.min(i, list.length - 1)], i * 3);
  }
  const topLinear = toLinear(opts.topColor ?? opts.colors[0] ?? "#8ab4ff");

  const speed = opts.speed ?? 0.3;
  const streakCount = Math.round(Math.min(Math.max(opts.streakCount ?? 4, 1), 16));
  const streakWidth = Math.max(0.05, opts.streakWidth ?? 0.8);
  const streakLength = Math.max(0.05, opts.streakLength ?? 1);
  const glow = Math.max(0, opts.glow ?? 1);
  const density = opts.density ?? 0.6;
  const twinkle = Math.min(Math.max(opts.twinkle ?? 0.3, 0), 1);
  const zoom = Math.max(0.1, opts.zoom ?? 3);
  const backgroundGlow = Math.max(0, opts.backgroundGlow ?? 0.1);
  const headGlow = Math.min(Math.max(opts.headGlow ?? 0.6, 0), 1);
  const depth = Math.max(0, opts.depth ?? 0.5);
  const bloom = Math.max(0, opts.bloom ?? 0.35);
  const opacity = Math.min(Math.max(opts.opacity ?? 1, 0), 1);
  const fade = Math.min(Math.max(opts.fade ?? 0, 0), 1);

  const state = { travel: 0, intro: reduce ? 1 : 0 };
  let raf = 0;
  let last = 0;
  let stopped = false;
  let sized = false;

  const resize = (): void => {
    const dpr = Math.min(window.devicePixelRatio || 1, MAX_DPR);
    const w = Math.max(1, Math.round(container.clientWidth * dpr));
    const h = Math.max(1, Math.round(container.clientHeight * dpr));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
  };

  const renderFrame = (dt: number): void => {
    resize();
    const width = canvas.width;
    const height = canvas.height;
    const cssWidth = Math.max(1, container.clientWidth);
    const cssHeight = Math.max(1, container.clientHeight);

    if (!reduce) {
      state.intro = Math.min(1, state.intro + dt / INTRO_SECONDS);
      state.travel += dt * speed;
    }
    const presence = Math.min(1, state.intro * 2.2);
    const stretch = 1 + 5 * (1 - state.intro) ** 2;
    const rings = Math.max(1, Math.floor(TAU * Math.max(density, 0.05) + 0.5));
    const period = TAU / rings;
    const clock = 9 + state.travel;

    gl.bindVertexArray(vao);
    allocate(scene, width, height);
    levels.forEach((pair, index) => {
      const lw = Math.max(1, Math.round(cssWidth / 2 ** (index + 1)));
      const lh = Math.max(1, Math.round(cssHeight / 2 ** (index + 1)));
      allocate(pair[0], lw, lh);
      allocate(pair[1], lw, lh);
    });

    const r = pass(scene, streakProgram);
    gl.uniform2f(r.uView, width, height);
    gl.uniform1f(r.uSpan, Math.max(width, (REFERENCE_WIDTH * width) / cssWidth));
    gl.uniform1f(r.uZoom, zoom);
    gl.uniform1f(r.uPhase, clock % (16 * period));
    gl.uniform1f(r.uTwinkleClock, clock % TAU);
    gl.uniform1f(r.uRings, rings);
    gl.uniform3fv(r.uColors, palette);
    gl.uniform1i(r.uColorCount, list.length);
    gl.uniform1i(r.uStreakCount, streakCount);
    gl.uniform1i(r.uColumns, streakWidth > 1 ? 2 : 1);
    gl.uniform1f(r.uWidth, 5e-4 * streakWidth);
    gl.uniform1f(r.uTail, 19 / (streakLength * stretch));
    gl.uniform1f(r.uTwinkle, twinkle);
    gl.uniform1f(r.uHead, headGlow);
    gl.uniform1f(r.uDepth, depth);
    gl.uniform1f(r.uLightMode, 0);
    gl.uniform1f(r.uEncode, encode);
    gl.drawArrays(gl.TRIANGLES, 0, 3);

    if (bloom > 0) {
      let source = scene;
      levels.forEach(([front, back]) => {
        const d = pass(front, downProgram);
        bind(0, source.texture);
        gl.uniform1i(d.uSource, 0);
        gl.uniform2f(d.uTarget, front.width, front.height);
        gl.uniform2f(d.uTexel, 1 / source.width, 1 / source.height);
        gl.uniform1f(d.uLimit, 4 * encode);
        gl.drawArrays(gl.TRIANGLES, 0, 3);

        let b = pass(back, blurProgram);
        bind(0, front.texture);
        gl.uniform1i(b.uSource, 0);
        gl.uniform2f(b.uTarget, back.width, back.height);
        gl.uniform2f(b.uStep, 1 / front.width, 0);
        gl.drawArrays(gl.TRIANGLES, 0, 3);

        b = pass(front, blurProgram);
        bind(0, back.texture);
        gl.uniform1i(b.uSource, 0);
        gl.uniform2f(b.uTarget, front.width, front.height);
        gl.uniform2f(b.uStep, 0, 1 / back.height);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
        source = front;
      });

      const c = pass(null, compositeProgram);
      bind(0, scene.texture);
      gl.uniform1i(c.uScene, 0);
      levels.forEach(([front], i) => {
        bind(i + 1, front.texture);
        gl.uniform1i(c[`uBloom${i}`], i + 1);
      });
      gl.uniform2f(c.uView, width, height);
      gl.uniform1f(c.uDecode, 1 / encode);
      gl.uniform1f(c.uGlow, glow);
      gl.uniform1f(c.uBloom, bloom);
      gl.uniform1f(c.uPresence, presence);
      gl.uniform1f(c.uOpacity, opacity);
      gl.uniform1f(c.uFade, fade);
      gl.uniform3f(c.uTopColor, topLinear[0], topLinear[1], topLinear[2]);
      gl.uniform1f(c.uTopGlow, backgroundGlow);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    } else {
      const c = pass(null, compositeProgram);
      bind(0, scene.texture);
      gl.uniform1i(c.uScene, 0);
      levels.forEach(([front], i) => {
        bind(i + 1, front.texture);
        gl.uniform1i(c[`uBloom${i}`], i + 1);
      });
      gl.uniform2f(c.uView, width, height);
      gl.uniform1f(c.uDecode, 1 / encode);
      gl.uniform1f(c.uGlow, glow);
      gl.uniform1f(c.uBloom, 0);
      gl.uniform1f(c.uPresence, presence);
      gl.uniform1f(c.uOpacity, opacity);
      gl.uniform1f(c.uFade, fade);
      gl.uniform3f(c.uTopColor, topLinear[0], topLinear[1], topLinear[2]);
      gl.uniform1f(c.uTopGlow, backgroundGlow);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }
    sized = true;
  };

  const loop = (now: number): void => {
    if (stopped) return;
    raf = requestAnimationFrame(loop);
    if (document.hidden) {
      last = now;
      return;
    }
    if (now - last < FRAME_MS) return;
    const dt = Math.min(0.1, (now - last) / 1000 || 0.033);
    last = now;
    renderFrame(dt);
  };

  const onVisibility = (): void => {
    if (!document.hidden) last = performance.now();
  };
  document.addEventListener("visibilitychange", onVisibility);

  const onResize = (): void => {
    sized = false;
  };
  window.addEventListener("resize", onResize);

  if (reduce) {
    // 减少动效：只画一帧静态画面（入场完成态），不启动循环。
    renderFrame(0);
  } else {
    last = performance.now();
    raf = requestAnimationFrame(loop);
  }

  return () => {
    stopped = true;
    cancelAnimationFrame(raf);
    document.removeEventListener("visibilitychange", onVisibility);
    window.removeEventListener("resize", onResize);
    // 彻底释放 GPU 资源，避免登录页反复进出累积显存/内存。
    const targets = [scene, ...levels.flat()];
    for (const t of targets) {
      if (t.texture) gl.deleteTexture(t.texture);
      if (t.framebuffer) gl.deleteFramebuffer(t.framebuffer);
    }
    for (const p of [streakProgram, downProgram, blurProgram, compositeProgram]) {
      gl.deleteProgram(p.program);
    }
    gl.deleteBuffer(buffer);
    gl.deleteVertexArray(vao);
    gl.getExtension("WEBGL_lose_context")?.loseContext();
    void sized;
  };
}
