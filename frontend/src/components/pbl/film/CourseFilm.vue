<script setup lang="ts">
/**
 * 自动讲解动画的播放器（v4.1.0）：分章播放，带字幕、进度条、倍速和朗读。
 *
 * 画面由 films.ts 里的代码逐帧画出来。没有视频文件，深色浅色自动适配，放多大都清楚。
 * 滚到眼前自动开始；系统设了「减少动态效果」的，停在每章的最后一幅，由读者自己翻。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import { H, W, type Film, type Mark } from "./kit";

const props = withDefaults(defineProps<{ film: Film; autoplay?: boolean; start?: number }>(), { autoplay: true, start: 0 });

const SPEEDS = [0.75, 1, 1.5];
const at = ref(Math.min(props.start, props.film.chapters.length - 1));
const t = ref(0);
const playing = ref(false);
const speed = ref(1);
const voice = ref(false);
const ended = ref(false);
const root = ref<HTMLElement | null>(null);
const canSpeak = typeof window !== "undefined" && "speechSynthesis" in window;
const still = typeof window !== "undefined" && (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false);

const chapter = computed(() => props.film.chapters[at.value]!);
/** 画面时长与读完字幕的时间取长的：中文每秒约 5.5 个字。 */
const length = (k: number): number => {
  const c = props.film.chapters[k]!;
  return Math.max(c.seconds, c.say.length / 5.5 + 1);
};
const total = computed(() => props.film.chapters.reduce((n, _c, k) => n + length(k), 0));
const Picture = (): Mark[] => chapter.value.draw(t.value);

let frame = 0;
let last = 0;
let speaking = false;
let observer: IntersectionObserver | null = null;

function tick(now: number): void {
  const dt = Math.min(0.1, (now - last) / 1000);
  last = now;
  t.value = Math.min(1, t.value + (dt * speed.value) / length(at.value));
  // 开着朗读时等这一章念完再翻页。
  if (t.value >= 1 && !speaking) {
    if (at.value + 1 >= props.film.chapters.length) {
      ended.value = true;
      pause();
      return;
    }
    at.value += 1;
    t.value = 0;
    say();
  }
  frame = requestAnimationFrame(tick);
}

function say(): void {
  if (!canSpeak) return;
  window.speechSynthesis.cancel();
  speaking = false;
  if (!voice.value || !playing.value) return;
  const words = new SpeechSynthesisUtterance(chapter.value.say);
  words.lang = "zh-CN";
  words.rate = speed.value;
  words.onend = words.onerror = () => (speaking = false);
  speaking = true;
  window.speechSynthesis.speak(words);
}

function play(): void {
  if (playing.value) return;
  if (ended.value) {
    at.value = 0;
    t.value = 0;
    ended.value = false;
  } else if (t.value >= 1) t.value = 0;
  playing.value = true;
  last = performance.now();
  frame = requestAnimationFrame(tick);
  say();
}

function pause(): void {
  playing.value = false;
  if (frame) cancelAnimationFrame(frame);
  frame = 0;
  speaking = false;
  if (canSpeak) window.speechSynthesis.cancel();
}

function open(k: number): void {
  if (k < 0 || k >= props.film.chapters.length) return;
  at.value = k;
  ended.value = false;
  t.value = still && !playing.value ? 1 : 0;
  if (playing.value) say();
  else if (!still) play();
}

function scrub(event: Event): void {
  pause();
  ended.value = false;
  t.value = Number((event.target as HTMLInputElement).value) / 1000;
}

function nextSpeed(): void {
  speed.value = SPEEDS[(SPEEDS.indexOf(speed.value) + 1) % SPEEDS.length]!;
  if (playing.value) say();
}

function toggleVoice(): void {
  voice.value = !voice.value;
  say();
}

watch(
  () => [props.film, props.start] as const,
  () => {
    pause();
    at.value = Math.min(props.start, props.film.chapters.length - 1);
    t.value = 0;
    ended.value = false;
  },
);

onMounted(() => {
  if (still) {
    t.value = 1;
    return;
  }
  if (!root.value || typeof IntersectionObserver === "undefined") return;
  // 看得到才播，划走就停；读者自己按过暂停的不再替他打开。
  let started = false;
  let hidden = false;
  observer = new IntersectionObserver(
    ([entry]) => {
      if (entry!.isIntersecting) {
        if ((props.autoplay && !started) || hidden) play();
        started = true;
        hidden = false;
      } else if (playing.value) {
        hidden = true;
        pause();
      }
    },
    { threshold: 0.45 },
  );
  observer.observe(root.value);
});
onBeforeUnmount(() => {
  observer?.disconnect();
  pause();
});
defineExpose({ play, pause, open });
</script>

<template>
  <section ref="root" class="film" :aria-label="`讲解动画：${film.title}`" data-test="pbl-film">
    <header class="film__head">
      <span class="film__badge">讲解动画</span>
      <strong>{{ film.title }}</strong>
      <small>{{ film.chapters.length }} 章 · 约 {{ Math.max(1, Math.round(total / 60)) }} 分钟</small>
    </header>
    <div class="film__stage" @click="playing ? pause() : play()">
      <svg :viewBox="`0 0 ${W} ${H}`" role="img" :aria-label="chapter.say"><Picture /></svg>
      <button v-if="!playing" type="button" class="film__big" :aria-label="ended ? '重新播放' : '播放'" data-test="pbl-film-big" @click.stop="play">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path :d="ended ? 'M12 5V2L7 6l5 4V7a5 5 0 11-5 5H5a7 7 0 107-7z' : 'M8 5v14l11-7z'" /></svg>
      </button>
    </div>
    <div class="film__say" data-test="pbl-film-say">
      <Transition name="film-say" mode="out-in">
        <p :key="at"><b>{{ at + 1 }}. {{ chapter.title }}</b>{{ chapter.say }}</p>
      </Transition>
    </div>
    <input class="film__bar" type="range" min="0" max="1000" :value="Math.round(t * 1000)" :style="{ '--t': t }" aria-label="这一章的进度" @input="scrub" />
    <div class="film__row">
      <button type="button" class="film__btn film__btn--main" data-test="pbl-film-play" @click="playing ? pause() : play()">{{ playing ? "暂停" : ended ? "重新播放" : "播放" }}</button>
      <button type="button" class="film__btn" :disabled="at === 0" @click="open(at - 1)">上一章</button>
      <button type="button" class="film__btn" :disabled="at + 1 >= film.chapters.length" data-test="pbl-film-next" @click="open(at + 1)">下一章</button>
      <button type="button" class="film__btn" :aria-label="`播放速度 ${speed} 倍`" @click="nextSpeed">{{ speed }}×</button>
      <button v-if="canSpeak" type="button" class="film__btn" :aria-pressed="voice" data-test="pbl-film-voice" @click="toggleVoice">{{ voice ? "关闭朗读" : "朗读" }}</button>
    </div>
    <ol class="film__list">
      <li v-for="(c, k) in film.chapters" :key="c.title">
        <button type="button" :class="{ 'is-now': k === at, 'is-done': k < at }" :aria-current="k === at ? 'step' : undefined" data-test="pbl-film-chapter" @click="open(k)">
          <i aria-hidden="true">{{ k + 1 }}</i>{{ c.title }}
        </button>
      </li>
    </ol>
  </section>
</template>

<style scoped src="./film.css"></style>
