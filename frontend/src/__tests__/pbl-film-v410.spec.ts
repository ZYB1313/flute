/**
 * v4.1.0 讲解动画：每一章在开头、中间、结尾都画得出来，没有 NaN；播放器能翻章、拖进度。
 */
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { createSSRApp, h } from "vue";
import { renderToString } from "vue/server-renderer";

import CourseFilm from "@/components/pbl/film/CourseFilm.vue";
import { FILMS, filmFor } from "@/components/pbl/film";
import bundled from "../../../backend/app/content/pbl/robotics_pack.json";
import bundledV2 from "../../../backend/app/content/pbl/robotics_v2_pack.json";

const codes = new Set([...bundled.micros, ...bundledV2.micros].map((m) => m.code));

describe("course films", () => {
  it("only cover lessons that exist", () => {
    expect(Object.keys(FILMS).length).toBeGreaterThanOrEqual(6);
    for (const code of Object.keys(FILMS)) expect(codes.has(code), code).toBe(true);
    expect(filmFor("nope")).toBeNull();
  });

  for (const [code, film] of Object.entries(FILMS)) {
    it(`draws every chapter cleanly: ${code}`, async () => {
      expect(film.chapters.length).toBeGreaterThanOrEqual(4);
      for (const chapter of film.chapters) {
        expect(chapter.say.length, chapter.title).toBeLessThanOrEqual(120);
        for (const t of [0, 0.37, 0.5, 0.81, 1]) {
          const html = await renderToString(createSSRApp({ render: () => h("svg", chapter.draw(t)) }));
          expect(html, `${chapter.title} @ ${t}`).not.toMatch(/NaN|Infinity|undefined/);
        }
        expect((await renderToString(createSSRApp({ render: () => h("svg", chapter.draw(1)) }))).length).toBeGreaterThan(400);
      }
    });
  }

  it("plays, jumps between chapters and scrubs", async () => {
    const film = FILMS["robot-pid-1-see"]!;
    const wrapper = mount(CourseFilm, { props: { film, autoplay: false } });
    expect(wrapper.find('[data-test="pbl-film-say"]').text()).toContain(film.chapters[0]!.title);
    await wrapper.find('[data-test="pbl-film-next"]').trigger("click");
    expect(wrapper.find('[data-test="pbl-film-say"]').text()).toContain(film.chapters[1]!.title);
    await wrapper.findAll('[data-test="pbl-film-chapter"]')[3]!.trigger("click");
    expect(wrapper.find(".film__list .is-now").text()).toContain(film.chapters[3]!.title);
    const bar = wrapper.find<HTMLInputElement>(".film__bar");
    bar.element.value = "600";
    await bar.trigger("input");
    expect(wrapper.find('[data-test="pbl-film-play"]').text()).toBe("播放");
    wrapper.unmount();
  });
});
