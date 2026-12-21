import { expect, type Locator } from "@playwright/test";

/**
 * Real-geometry assertions for the scientific calculator (issue 4).
 *
 * The component's vitest suite runs in jsdom, which performs no layout, so the
 * basic-mode regression — the hidden science grid still owning the `1fr`
 * column while the basic keypad was squeezed into the `0fr` column — passed
 * every unit test. Everything here measures real boxes in Chromium.
 *
 * The wide layout (`>460px`) is two columns in DOM order: science first, pad
 * second. Basic mode must collapse the science column to 0 and give the whole
 * stage to the pad. Below 460px the stage is a single column with the science
 * block above the pad (rows follow DOM order), so that layout gets its own
 * `expectStacked*` helpers.
 */

type Box = {
  x: number;
  y: number;
  width: number;
  height: number;
  right: number;
  bottom: number;
};

type KeyBox = Box & { label: string };

export type CalculatorLayoutSnapshot = {
  mode: string | null;
  viewport: { width: number; height: number };
  panel: Box;
  stage: Box;
  pad: Box;
  science: Box;
  padKeys: KeyBox[];
  scienceKeys: KeyBox[];
  body: { scrollWidth: number; clientWidth: number };
  stageColumns: string;
};

const TOLERANCE = 1;

/**
 * Final border-box width of the floating panel for the given mode
 * (FloatingPanel.vue: min(width, max(280, innerWidth - 16)); 400 / 680 from
 * ScientificCalculator.vue). While the open/enter transition is running the
 * panel is scaled 0.97 and its bounding box is narrower, so gating on this
 * value also waits for that transform to finish before measuring 44px keys.
 */
function expectedPanelWidth(layout: CalculatorLayoutSnapshot, mode: "basic" | "scientific"): number {
  return Math.min(mode === "basic" ? 400 : 680, Math.max(280, layout.viewport.width - 16));
}

/**
 * Read the whole calculator in ONE page.evaluate so panel/stage/key boxes can
 * never come from different frames of the 260ms mode transition.
 */
export async function readCalculatorLayout(panel: Locator): Promise<CalculatorLayoutSnapshot> {
  return await panel.evaluate((root) => {
    const toBox = (el: Element): Box => {
      const rect = el.getBoundingClientRect();
      return {
        x: rect.x,
        y: rect.y,
        width: rect.width,
        height: rect.height,
        right: rect.right,
        bottom: rect.bottom,
      };
    };
    const toKeys = (container: Element) =>
      Array.from(container.querySelectorAll<HTMLElement>(".calc__key")).map((key) => ({
        label: key.dataset.key ?? "",
        ...toBox(key),
      }));

    const stage = root.querySelector('[data-test="calc-key-stage"]')!;
    const pad = root.querySelector(".calc__pad")!;
    const science = root.querySelector('[data-test="calc-scientific-keys"]')!;
    const body = root.querySelector(".pbl-float__body")!;
    const calc = root.querySelector('[data-test="calculator"]')!;
    return {
      mode: calc.getAttribute("data-mode"),
      viewport: { width: window.innerWidth, height: window.innerHeight },
      panel: toBox(root),
      stage: toBox(stage),
      pad: toBox(pad),
      science: toBox(science),
      padKeys: toKeys(pad),
      scienceKeys: toKeys(science),
      body: { scrollWidth: body.scrollWidth, clientWidth: body.clientWidth },
      stageColumns: getComputedStyle(stage).gridTemplateColumns,
    };
  });
}

async function waitForLayout(
  panel: Locator,
  predicate: (layout: CalculatorLayoutSnapshot) => boolean,
  message: string,
): Promise<CalculatorLayoutSnapshot> {
  let last: CalculatorLayoutSnapshot | undefined;
  await expect
    .poll(
      async () => {
        last = await readCalculatorLayout(panel);
        return predicate(last);
      },
      { message, timeout: 5_000 },
    )
    .toBe(true);
  return last!;
}

/** Every key is at least a 44px touch target and stays inside the panel box. */
function expectKeysAtLeast44(
  keys: KeyBox[],
  layout: CalculatorLayoutSnapshot,
  context: string,
): void {
  expect(keys.length, `${context}: key count`).toBeGreaterThan(0);
  for (const key of keys) {
    const name = `${context} key "${key.label}"`;
    expect(key.width, `${name} width >= 44`).toBeGreaterThanOrEqual(44 - 0.5);
    expect(key.height, `${name} height >= 44`).toBeGreaterThanOrEqual(44 - 0.5);
    expect(key.x, `${name} left inside panel`).toBeGreaterThanOrEqual(layout.panel.x - TOLERANCE);
    expect(key.right, `${name} right inside panel`).toBeLessThanOrEqual(
      layout.panel.right + TOLERANCE,
    );
    expect(key.y, `${name} top inside panel`).toBeGreaterThanOrEqual(layout.panel.y - TOLERANCE);
    expect(key.bottom, `${name} bottom inside panel`).toBeLessThanOrEqual(
      layout.panel.bottom + TOLERANCE,
    );
  }
}

function expectPanelInsideViewport(layout: CalculatorLayoutSnapshot): void {
  expect(layout.panel.x, "panel left inside viewport").toBeGreaterThanOrEqual(-TOLERANCE);
  expect(layout.panel.y, "panel top inside viewport").toBeGreaterThanOrEqual(-TOLERANCE);
  expect(layout.panel.right, "panel right inside viewport").toBeLessThanOrEqual(
    layout.viewport.width + TOLERANCE,
  );
  expect(layout.panel.bottom, "panel bottom inside viewport").toBeLessThanOrEqual(
    layout.viewport.height + TOLERANCE,
  );
}

function expectNoHorizontalBodyOverflow(
  layout: CalculatorLayoutSnapshot,
  context: string,
): void {
  expect(
    layout.body.scrollWidth - layout.body.clientWidth,
    `${context}: .pbl-float__body must not overflow horizontally`,
  ).toBeLessThanOrEqual(1);
}

/** `>460px`, mode=basic: science column 0 wide, pad owns the stage. */
export async function expectWideBasicLayout(panel: Locator): Promise<void> {
  const layout = await waitForLayout(
    panel,
    (current) =>
      current.mode === "basic" &&
      current.science.width < 1 &&
      current.pad.width > 350 &&
      Math.abs(current.panel.width - expectedPanelWidth(current, "basic")) <= 1,
    "basic mode should collapse the science column and give the stage to the pad",
  );
  expect(layout.science.width, "hidden science keypad must not reserve width").toBeLessThan(1);
  expect(layout.pad.width, "basic keypad should fill the stage").toBeGreaterThanOrEqual(
    layout.stage.width - TOLERANCE,
  );
  expect(layout.pad.x, "pad starts at the stage start").toBeGreaterThanOrEqual(
    layout.stage.x - TOLERANCE,
  );
  expect(layout.pad.right, "pad ends at the stage end").toBeLessThanOrEqual(
    layout.stage.right + TOLERANCE,
  );
  expect(layout.padKeys.length, "all 20 basic keys exist").toBe(20);
  for (const key of layout.padKeys) {
    expect(key.x, `basic key "${key.label}" left inside stage`).toBeGreaterThanOrEqual(
      layout.stage.x - TOLERANCE,
    );
    expect(key.right, `basic key "${key.label}" right inside stage`).toBeLessThanOrEqual(
      layout.stage.right + TOLERANCE,
    );
  }
  expectKeysAtLeast44(layout.padKeys, layout, "basic");
  expectPanelInsideViewport(layout);
  expectNoHorizontalBodyOverflow(layout, "basic mode");

  const tracks = layout.stageColumns.trim().split(/\s+/).map(Number.parseFloat);
  expect(tracks.length, "basic mode keeps two grid tracks").toBe(2);
  expect(tracks[0], "science track is the collapsed first column").toBeLessThan(1);
  expect(tracks[1], "pad track is the expanded second column").toBeGreaterThan(300);
}

/** `>460px`, mode=scientific: both keypads side by side, every key >= 44px. */
export async function expectWideScientificLayout(panel: Locator): Promise<void> {
  const layout = await waitForLayout(
    panel,
    (current) =>
      current.mode === "scientific" &&
      current.science.width > 320 &&
      current.pad.width > 300 &&
      Math.abs(current.panel.width - expectedPanelWidth(current, "scientific")) <= 1,
    "scientific mode should show both keypads side by side",
  );
  expect(layout.science.width, "science keypad width").toBeGreaterThan(320);
  expect(layout.pad.width, "pad width in scientific mode").toBeGreaterThan(300);
  expect(layout.science.x, "science keypad starts at the stage start").toBeGreaterThanOrEqual(
    layout.stage.x - TOLERANCE,
  );
  expect(layout.science.right, "science keypad ends before the pad").toBeLessThanOrEqual(
    layout.pad.x + 0.5,
  );
  expect(layout.pad.right, "pad ends at the stage end").toBeLessThanOrEqual(
    layout.stage.right + TOLERANCE,
  );
  expect(layout.scienceKeys.length, "all 16 science keys exist").toBe(16);
  expect(layout.padKeys.length, "all 20 basic keys exist").toBe(20);
  expectKeysAtLeast44([...layout.scienceKeys, ...layout.padKeys], layout, "scientific");
  expectPanelInsideViewport(layout);
  expectNoHorizontalBodyOverflow(layout, "scientific mode");
}

/** `<=460px`, mode=basic: single column, science row collapsed to 0 height. */
export async function expectStackedBasicLayout(panel: Locator): Promise<void> {
  const layout = await waitForLayout(
    panel,
    (current) =>
      current.mode === "basic" &&
      current.science.height < 1 &&
      current.pad.width > 330 &&
      Math.abs(current.panel.width - expectedPanelWidth(current, "basic")) <= 1,
    "<=460px: basic mode should collapse the science row and show the stacked pad",
  );
  expect(layout.science.height, "hidden science keypad height").toBeLessThan(1);
  expect(layout.pad.width, "basic keypad should fill the single column").toBeGreaterThanOrEqual(
    layout.stage.width - TOLERANCE,
  );
  expect(layout.padKeys.length, "all 20 basic keys exist").toBe(20);
  expectKeysAtLeast44(layout.padKeys, layout, "stacked basic");
  expectPanelInsideViewport(layout);
  expectNoHorizontalBodyOverflow(layout, "stacked basic mode");
}

/** `<=460px`, mode=scientific: science keypad stacked above the basic pad. */
export async function expectStackedScientificLayout(panel: Locator): Promise<void> {
  const layout = await waitForLayout(
    panel,
    (current) =>
      current.mode === "scientific" &&
      current.science.height > 190 &&
      current.pad.width > 330 &&
      Math.abs(current.panel.width - expectedPanelWidth(current, "scientific")) <= 1,
    "<=460px: scientific mode should stack science keys above the pad",
  );
  expect(layout.science.height, "science keypad height").toBeGreaterThan(190);
  expect(layout.science.bottom, "science keys sit above the pad").toBeLessThanOrEqual(
    layout.pad.y + 0.5,
  );
  expect(layout.science.width, "science keypad fills the column").toBeGreaterThanOrEqual(
    layout.stage.width - TOLERANCE,
  );
  expect(layout.pad.width, "basic keypad fills the column").toBeGreaterThanOrEqual(
    layout.stage.width - TOLERANCE,
  );
  expect(layout.scienceKeys.length, "all 16 science keys exist").toBe(16);
  expect(layout.padKeys.length, "all 20 basic keys exist").toBe(20);
  expectKeysAtLeast44([...layout.scienceKeys, ...layout.padKeys], layout, "stacked scientific");
  expectPanelInsideViewport(layout);
  expectNoHorizontalBodyOverflow(layout, "stacked scientific mode");
}
