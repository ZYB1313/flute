<script setup lang="ts">
/**
 * Knowledge graph (B6) -- a force-directed map, not a static drawing.
 *
 * WHY A PHYSICS SIMULATION
 * ------------------------
 * An earlier revision placed nodes on fixed rings by degree. That was stable and
 * dependency-free, but it could not do three things a reader expects of a graph
 * view: drag a node out of a tangled cluster, watch edges stretch as it moves, and
 * see crowded regions push themselves apart. All three come from a simulation, so
 * `d3-force` now does the layout.
 *
 * The old objection -- "a simulation gives a different picture every load" -- is
 * handled rather than ignored: nodes are SEEDED at the deterministic radial
 * positions the old layout computed, so the simulation starts from the same place
 * every time and settles into a recognisably similar shape. It is not
 * pixel-identical across loads, and cannot be while forces are involved, but
 * "where is that node" stays answerable because hubs still end up central.
 *
 * INTERACTION MODEL
 * -----------------
 * * **Single click opens the note.** This is what readers expect from a node, and
 *   the previous two-step click (click to focus, click again to open) made the
 *   most common action the second one.
 * * **Double click enters that node's sub-graph.** One click cannot do both, and a
 *   single click that navigates immediately leaves no way to reach the second --
 *   so the click is delayed by `DBLCLICK_MS` and a double click cancels it. That
 *   delay is the cost of having both gestures; it is short enough to read as
 *   instant and is stated in the hint line so it is not a mystery.
 * * **Drag a node** to rearrange; it is released when the pointer lifts so the
 *   layout can settle again, rather than staying pinned where it was dropped.
 * * **Drag the background** to pan, **wheel** to zoom about the cursor.
 *
 * ARROW DIRECTION
 * ---------------
 * The server emits each edge as `{source: citing, target: cited}` -- the note that
 * contains the link, and the note it points at. The arrow is drawn the other way,
 * from the CITED note to the CITING one, because that is the direction the brief
 * asks for ("被引用笔记指向引用其的笔记") and it matches how backlinks read: a
 * document feeds the notes that reference it. `buildSimulation` is the one place
 * that decides it -- it assigns the server's `target` to the arrow tail and
 * `source` to the head, so flipping the convention is swapping those two lines.
 */
import { NSelect, NSpin } from "naive-ui";
import {
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  forceX,
  forceY,
  type Simulation,
  type SimulationLinkDatum,
  type SimulationNodeDatum,
} from "d3-force";
import { computed, onBeforeUnmount, ref, shallowRef, watch } from "vue";
import { useRouter } from "vue-router";

import EmptyState from "@/components/common/EmptyState.vue";
import { toApiError } from "@/api/client";
import * as contentApi from "@/api/content";
import type { GraphOut, NodeOut } from "@/api/types";
import { useReaderStore } from "@/stores/reader";

const store = useReaderStore();
const router = useRouter();

const graph = ref<GraphOut | null>(null);
const loading = ref(false);
const errorMsg = ref<string | null>(null);
const hovered = ref<string | null>(null);

// ---------------------------------------------------------------------------
// 1.1: book picker + single-book knowledge list
// ---------------------------------------------------------------------------

/**
 * Selected library slug. 1.2：图谱**仅限一本书**（一个知识库）——不再有「全部书籍」
 * 的全站视图。null 只出现在「尚未选书」的初始态（书目还在加载，或可见书目为空）。
 */
const selectedSpace = ref<string | null>(null);
/** Flat node list of the selected book (folders included, for the list view). */
const bookNodes = ref<NodeOut[]>([]);
const bookNodesLoading = ref(false);
/** Whether the knowledge-list panel is open. */
const listOpen = ref(false);

/** Dropdown options: every visible book. 1.2：无「全部书籍」项，图谱恒为单书。 */
const spaceOptions = computed(() =>
  store.spaces.map((s) => ({ value: s.slug, label: s.name })),
);

/** The selected book's documents (folders are structure, not knowledge items). */
const bookDocuments = computed(() => bookNodes.value.filter((n) => n.kind !== "folder"));

/**
 * Switch the graph (and the knowledge list) to one book.
 *
 * Args:
 *   value: the chosen slug. 空值忽略——单书模式下没有「全站」可切回。
 */
function onSpaceChange(value: string | null): void {
  if (!value || value === selectedSpace.value) {
    return;
  }
  selectedSpace.value = value;
  focusId.value = null;
  listOpen.value = false;
  void load();
  void loadBookNodes(value);
}

/**
 * Fetch the selected book's flat node list for the knowledge-list panel.
 *
 * Args:
 *   slug: the book to list.
 */
async function loadBookNodes(slug: string): Promise<void> {
  bookNodesLoading.value = true;
  try {
    const payload = await contentApi.getSpaceTree(slug);
    // Guard against a stale response landing after another switch.
    if (selectedSpace.value === slug) {
      bookNodes.value = payload.nodes;
    }
  } catch {
    if (selectedSpace.value === slug) {
      bookNodes.value = [];
    }
  } finally {
    bookNodesLoading.value = false;
  }
}

/** Open one document from the knowledge list. */
function openBookDoc(node: NodeOut): void {
  const slug = selectedSpace.value;
  if (!slug) return;
  void router.push({ name: "doc", params: { slug, nodeId: node.id } });
}

const VIEW = 900;
const CENTER = VIEW / 2;
/** Zoom bounds: below 0.4 the map is unreadable, above 8 it is meaningless. */
const MIN_SCALE = 0.4;
const MAX_SCALE = 8;
/** Movement beyond this many screen pixels counts as a drag, not a click. */
const DRAG_THRESHOLD = 4;
/**
 * How long a single click waits for a possible second one.
 *
 * Without this delay a click that navigates away destroys the element before a
 * double click can register, so "double click enters the sub-graph" could never
 * fire. 250ms is under the threshold at which a pause feels like lag.
 */
const DBLCLICK_MS = 250;

const svgRef = ref<SVGSVGElement | null>(null);
const canvasRef = ref<HTMLElement | null>(null);

/** Pan/zoom transform applied to the single `<g>` that holds the drawing. */
const scale = ref(1);
const tx = ref(0);
const ty = ref(0);

/** The node whose neighbourhood is being shown, or null for the whole graph. */
const focusId = ref<string | null>(null);

interface SimNode extends SimulationNodeDatum {
  id: string;
  title: string;
  kind: string;
  degree: number;
  /** Drawn radius; degree-scaled so hubs read as hubs at a glance. */
  r: number;
}

interface SimLink extends SimulationLinkDatum<SimNode> {
  key: string;
  /** Arrow tail (the cited note). */
  fromId: string;
  /** Arrow head (the note doing the citing). */
  toId: string;
}

/**
 * Simulation state, held in `shallowRef` on purpose.
 *
 * d3-force mutates `x`/`y`/`vx`/`vy` on every node several times per frame. Making
 * those objects deeply reactive would turn each mutation into a proxy write --
 * around a thousand per frame at 300 nodes -- and the animation would stutter. So
 * the arrays stay plain, and `tick` is bumped once per frame to tell Vue to
 * re-read the (now updated) coordinates.
 */
const simNodes = shallowRef<SimNode[]>([]);
const simLinks = shallowRef<SimLink[]>([]);
/** Frame counter; the SVG binds it as `data-tick` purely to trigger re-render. */
const tick = ref(0);

let simulation: Simulation<SimNode, SimLink> | null = null;

const byId = computed<Map<string, SimNode>>(
  () => new Map(simNodes.value.map((n) => [n.id, n])),
);

/** Adjacency list, rebuilt per graph load rather than per hover. */
const adjacency = computed<Map<string, Set<string>>>(() => {
  const map = new Map<string, Set<string>>();
  const add = (a: string, b: string): void => {
    const set = map.get(a);
    if (set) set.add(b);
    else map.set(a, new Set([b]));
  };
  for (const e of graph.value?.edges ?? []) {
    add(e.source, e.target);
    add(e.target, e.source);
  }
  return map;
});

/**
 * The set of node ids currently drawn.
 *
 * In focus mode it is the focused node plus its direct neighbours; otherwise the
 * whole graph. A focused node with no edges renders alone, which is the truthful
 * answer to "what connects to this?" -- nothing does.
 */
const visibleIds = computed<Set<string>>(() => {
  const id = focusId.value;
  if (!id) return new Set(simNodes.value.map((n) => n.id));
  const set = new Set<string>([id]);
  for (const neighbour of adjacency.value.get(id) ?? []) {
    set.add(neighbour);
  }
  return set;
});

const placed = computed<SimNode[]>(() =>
  simNodes.value.filter((n) => visibleIds.value.has(n.id)),
);

/**
 * Visible edges, with their drawn geometry already resolved.
 *
 * Geometry is computed HERE rather than in the template for two reasons. First,
 * cost: a template binding would evaluate the endpoint helper four times per edge
 * per frame (once per attribute), and at 300 nodes that is thousands of redundant
 * hypotenuse calculations during an animation. Second, correctness of skipping: the
 * helper returns null when two nodes coincide, and deciding that once per edge is
 * what keeps the `v-if` and the four coordinates consistent with each other.
 *
 * Reads `tick` explicitly. `simNodes` is a shallowRef, so d3-force mutating `x`/`y`
 * does NOT invalidate this computed -- without `tick` in the dependency list the
 * arrows would be drawn at their first-frame positions forever, while the dots
 * (whose coordinates the template reads directly during render) moved correctly.
 * That mismatch is subtle enough to look like a rendering bug rather than a stale
 * computed, so the dependency is called out here rather than left implicit.
 */
const edges = computed(() => {
  // Frame dependency: see the note above.
  void tick.value;
  const visible = visibleIds.value;
  const lookup = byId.value;
  const out: {
    key: string;
    fromId: string;
    toId: string;
    x1: number;
    y1: number;
    x2: number;
    y2: number;
    active: boolean;
  }[] = [];
  const hoveredId = hovered.value;
  for (const link of simLinks.value) {
    if (!visible.has(link.fromId) || !visible.has(link.toId)) continue;
    const from = lookup.get(link.fromId);
    const to = lookup.get(link.toId);
    if (!from || !to) continue;
    const ep = edgeEndpoints(from, to);
    if (!ep) continue;
    out.push({
      key: link.key,
      fromId: link.fromId,
      toId: link.toId,
      ...ep,
      active: hoveredId !== null && (link.fromId === hoveredId || link.toId === hoveredId),
    });
  }
  return out;
});

/** Neighbours of the hovered node, for dimming everything else. */
const hoveredNeighbours = computed<Set<string>>(() => {
  const set = new Set<string>();
  const id = hovered.value;
  if (!id) return set;
  set.add(id);
  for (const neighbour of adjacency.value.get(id) ?? []) {
    set.add(neighbour);
  }
  return set;
});

const focusNode = computed<SimNode | null>(() =>
  focusId.value ? (byId.value.get(focusId.value) ?? null) : null,
);

const focusTitle = computed<string>(() => focusNode.value?.title ?? "");

const transform = computed<string>(
  () => `translate(${tx.value} ${ty.value}) scale(${scale.value})`,
);

function clampScale(value: number): number {
  return Math.min(MAX_SCALE, Math.max(MIN_SCALE, value));
}

/**
 * Endpoints for one edge, shortened so the arrowhead lands on the rim.
 *
 * A line drawn centre-to-centre hides its arrowhead under the target circle, which
 * is why the head is pulled back by that node's radius plus a small gap. Returning
 * all four coordinates avoids recomputing the vector twice per edge per frame.
 *
 * Args:
 *   from: the tail node.
 *   to: the head node.
 *
 * Returns:
 *   The four coordinates, or null when the nodes sit on top of each other and the
 *   direction is undefined (drawing that edge would flicker as the angle jumps).
 */
function edgeEndpoints(
  from: SimNode,
  to: SimNode,
): { x1: number; y1: number; x2: number; y2: number } | null {
  const fx = from.x ?? 0;
  const fy = from.y ?? 0;
  const tox = to.x ?? 0;
  const toy = to.y ?? 0;
  const dx = tox - fx;
  const dy = toy - fy;
  const dist = Math.hypot(dx, dy);
  if (dist < 0.001) return null;
  const ux = dx / dist;
  const uy = dy / dist;
  // Pull the head back to the rim; push the tail out too, so a line never starts
  // inside a circle and pokes through it while the layout is still moving.
  const GAP = 3;
  return {
    x1: fx + ux * (from.r + GAP),
    y1: fy + uy * (from.r + GAP),
    x2: tox - ux * (to.r + GAP + 2),
    y2: toy - uy * (to.r + GAP + 2),
  };
}

function edgeClass(edge: { active: boolean }): string {
  // The hover test already ran once in the `edges` computed, so this only maps the
  // result onto classes. Re-deriving it from `hovered` here would duplicate the
  // comparison for every edge on every frame.
  if (!hovered.value) return "graph__edge";
  return edge.active ? "graph__edge graph__edge--active" : "graph__edge graph__edge--dim";
}

function nodeClass(node: SimNode): string {
  const base = `graph__node graph__node--${node.kind}`;
  const extra: string[] = [];
  if (focusId.value === node.id) extra.push("graph__node--focus");
  if (draggedId.value === node.id) extra.push("graph__node--dragging");
  if (hovered.value) {
    extra.push(
      hoveredNeighbours.value.has(node.id) ? "graph__node--near" : "graph__node--dim",
    );
  }
  return [base, ...extra].join(" ");
}

// ---------------------------------------------------------------------------
// layout: seed positions, then let the simulation settle them
// ---------------------------------------------------------------------------

/**
 * Deterministic starting positions, on two rings by degree.
 *
 * The simulation needs SOMEWHERE to start, and a random start gives a different
 * map every load. Seeding hubs on an inner ring and leaves on an outer one means
 * the settled layout is recognisably the same shape each time -- which is what
 * makes the graph a map a reader can learn rather than a new puzzle per visit.
 *
 * Args:
 *   nodes: the server's nodes.
 *
 * Returns:
 *   SimNode[]: positioned, ready to hand to the simulation.
 */
function seedPositions(nodes: GraphOut["nodes"]): SimNode[] {
  if (!nodes.length) return [];
  const sorted = [...nodes].sort((a, b) => b.degree - a.degree);
  const maxDegree = Math.max(1, sorted[0]?.degree ?? 1);
  // Two rings rather than a proportional radius: a dense graph collapses into an
  // unreadable blob if every node's distance scales with its own degree.
  const hubs = sorted.filter((n) => n.degree >= maxDegree * 0.5);
  const leaves = sorted.filter((n) => n.degree < maxDegree * 0.5);

  const out: SimNode[] = [];
  const place = (list: typeof sorted, radius: number, baseR: number): void => {
    list.forEach((n, index) => {
      const angle = (index / Math.max(1, list.length)) * Math.PI * 2 - Math.PI / 2;
      out.push({
        id: n.id,
        title: n.title,
        kind: n.kind,
        degree: n.degree,
        r: baseR + Math.min(7, n.degree * 1.6),
        x: CENTER + Math.cos(angle) * radius,
        y: CENTER + Math.sin(angle) * radius,
      });
    });
  };
  place(hubs, VIEW * 0.18, 9);
  place(leaves, VIEW * 0.34, 6);
  return out;
}

/**
 * Build the simulation over the given nodes.
 *
 * Four forces, each answering one part of the brief:
 * * `forceLink` keeps referenced notes near each other, and re-stretches whenever
 *   a node is dragged -- that is what makes edges follow the node.
 * * `forceManyBody` (negative) is the repulsion that stops unrelated clusters from
 *   collapsing onto one another.
 * * `forceCollide` is a hard floor on overlap: charge alone lets two labels sit on
 *   top of each other, and collide is sized off each node's radius plus its label.
 * * `forceX`/`forceY` pull gently toward the centre, which is what makes the layout
 *   spread outward FROM the middle instead of drifting off-canvas.
 *
 * A previous simulation is stopped first. Without that, reloading the graph leaves
 * the old timer running and mutating nodes that are no longer drawn.
 *
 * Args:
 *   nodes: positioned nodes to simulate.
 *   links: the edges between them.
 */
function startSimulation(nodes: SimNode[], links: SimLink[]): void {
  simulation?.stop();
  simulation = null;
  if (!nodes.length) {
    simNodes.value = nodes;
    simLinks.value = links;
    return;
  }

  const sim = forceSimulation<SimNode, SimLink>(nodes)
    .force(
      "link",
      forceLink<SimNode, SimLink>(links)
        .id((d) => d.id)
        // Slightly longer than the default so a hub with many edges does not pull
        // its whole neighbourhood into a tight knot.
        .distance((l) => 70 + (l.source as SimNode).r + (l.target as SimNode).r)
        .strength(0.35),
    )
    .force("charge", forceManyBody<SimNode>().strength(-260).distanceMax(VIEW))
    .force("collide", forceCollide<SimNode>((d) => d.r + 14).strength(0.85).iterations(2))
    .force("x", forceX<SimNode>(CENTER).strength(0.045))
    .force("y", forceY<SimNode>(CENTER).strength(0.045))
    // Alpha decay controls how fast it settles; the default (0.0228) takes ~300
    // ticks, which is right for a map the reader watches form itself.
    .on("tick", () => {
      tick.value += 1;
    });

  simNodes.value = nodes;
  simLinks.value = links;
  simulation = sim;
}

/** Stop the simulation and drop it, e.g. on unmount or before a reload. */
function stopSimulation(): void {
  simulation?.stop();
  simulation = null;
}

// ---------------------------------------------------------------------------
// viewport: fit, zoom, pan
// ---------------------------------------------------------------------------

/**
 * Fit the given nodes into the viewBox.
 *
 * Args:
 *   nodes: the nodes to frame. Empty resets to the identity transform, which is
 *     correct because the seeded layout already fills the viewBox.
 */
function fitTo(nodes: SimNode[]): void {
  if (!nodes.length) {
    scale.value = 1;
    tx.value = 0;
    ty.value = 0;
    return;
  }
  // Padding covers the dot radius and the label below it, so neither is clipped.
  const PAD = 64;
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const n of nodes) {
    const x = n.x ?? 0;
    const y = n.y ?? 0;
    minX = Math.min(minX, x);
    minY = Math.min(minY, y);
    maxX = Math.max(maxX, x);
    maxY = Math.max(maxY, y);
  }
  const width = Math.max(1, maxX - minX + PAD * 2);
  const height = Math.max(1, maxY - minY + PAD * 2);
  const next = clampScale(Math.min(VIEW / width, VIEW / height));
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  scale.value = next;
  tx.value = CENTER - next * cx;
  ty.value = CENTER - next * cy;
}

/** Restore the whole graph and the identity transform. */
function resetView(): void {
  focusId.value = null;
  fitTo(simNodes.value);
}

/**
 * Zoom by a factor about the centre of the canvas.
 *
 * Used by the +/- buttons. Anchoring on the centre is right for a button (there is
 * no cursor to anchor on) and is the same point the reader is looking at.
 *
 * Args:
 *   factor: multiplier; >1 zooms in.
 */
function zoomBy(factor: number): void {
  const next = clampScale(scale.value * factor);
  if (next === scale.value) return;
  const ratio = next / scale.value;
  tx.value = CENTER - ratio * (CENTER - tx.value);
  ty.value = CENTER - ratio * (CENTER - ty.value);
  scale.value = next;
}

/**
 * Convert a screen point into the SVG's viewBox coordinate space.
 *
 * Goes through `getScreenCTM` rather than dividing by the element's size: the SVG
 * uses `preserveAspectRatio="xMidYMid meet"`, so on a non-square container the
 * drawing is letterboxed and a naive width/height ratio would put the point in the
 * wrong place -- visibly, as zoom that drifts from the cursor.
 *
 * Args:
 *   clientX: screen x.
 *   clientY: screen y.
 *
 * Returns:
 *   `{x, y}` in viewBox units, or null when no CTM is available.
 */
function toSvgPoint(clientX: number, clientY: number): { x: number; y: number } | null {
  const svg = svgRef.value;
  if (!svg) return null;
  const ctm = svg.getScreenCTM();
  if (!ctm) return null;
  const point = new DOMPoint(clientX, clientY).matrixTransform(ctm.inverse());
  return { x: point.x, y: point.y };
}

/**
 * Convert a screen point into GRAPH space (undoing pan and zoom).
 *
 * Node dragging needs this: the pointer moves in screen pixels, but `fx`/`fy` are
 * in the same space as the seeded layout.
 *
 * Args:
 *   clientX: screen x.
 *   clientY: screen y.
 *
 * Returns:
 *   `{x, y}` in graph units, or null when no CTM is available.
 */
function toGraphPoint(clientX: number, clientY: number): { x: number; y: number } | null {
  const p = toSvgPoint(clientX, clientY);
  if (!p) return null;
  return {
    x: (p.x - tx.value) / scale.value,
    y: (p.y - ty.value) / scale.value,
  };
}

/**
 * Zoom about the pointer.
 *
 * The point under the cursor is held fixed. With the drawing transformed as
 * `p = t + s * c` (viewBox point `p`, graph point `c`), keeping `p` constant across
 * a scale change gives `t' = p - (s'/s) * (p - t)`.
 *
 * Registered by hand with `passive: false` rather than through the template: the
 * browser must be told this handler WILL cancel the event, otherwise the page
 * scrolls as well as zooms.
 */
function onWheel(event: WheelEvent): void {
  event.preventDefault();
  const anchor = toSvgPoint(event.clientX, event.clientY);
  if (!anchor) return;
  // Exponential so a flick covers a wide range while a slow roll stays fine.
  // deltaY is positive when scrolling down, which conventionally zooms out.
  const factor = Math.exp(-event.deltaY * 0.0015);
  const next = clampScale(scale.value * factor);
  if (next === scale.value) return;
  const ratio = next / scale.value;
  tx.value = anchor.x - ratio * (anchor.x - tx.value);
  ty.value = anchor.y - ratio * (anchor.y - ty.value);
  scale.value = next;
}

// ---------------------------------------------------------------------------
// pointer handling: pan the canvas, drag a node
// ---------------------------------------------------------------------------

/**
 * Pan state. `panning` is a ref because the canvas binds its cursor to it; a
 * non-reactive flag would leave the cursor stuck on "grab" for the whole drag.
 */
const panning = ref(false);
let panMoved = false;
let lastClientX = 0;
let lastClientY = 0;

/**
 * The node being dragged.
 *
 * A `ref` rather than a plain variable: `nodeClass` reads it to add the dragging
 * class, and a plain variable would leave the styling stale for the whole drag --
 * only a reactive read inside a render function makes the highlight appear.
 */
const draggedId = ref<string | null>(null);
/**
 * The node OBJECT, held alongside the id.
 *
 * Plain because nothing renders it. Looking it up by id on every pointermove would
 * be a map hit per frame for no benefit, and d3-force mutates these objects in
 * place, so holding the reference is also what keeps the drag pinned to the same
 * node even if the graph is rebuilt mid-gesture.
 */
let draggedNode: SimNode | null = null;
let nodeMoved = false;
let dragClientX = 0;
let dragClientY = 0;

/**
 * WHERE POINTER EVENTS ARE HANDLED -- the subtle part of this file.
 *
 * Both panning and node dragging capture the pointer on the SVG. Pointer capture
 * retargets EVERY subsequent event for that pointer -- `pointermove`, `pointerup`,
 * and the `click` synthesised on release -- to the capturing element. So a handler
 * bound to a node's `<g>` cannot receive move or up events once capture is set;
 * only the SVG-level handlers run.
 *
 * That is why the node group binds `pointerdown` only: it records WHICH node is
 * being dragged and stops the event from also starting a pan. From then on the
 * SVG's move/up handlers do the work, consulting `draggedNode` to decide whether
 * they are dragging a node or panning the canvas.
 *
 * Capture is on the SVG rather than on the canvas wrapper for a separate reason:
 * capturing on the wrapper also retargets the `click` that the zoom buttons need,
 * which is why those buttons appeared dead. The SVG contains no controls, so
 * capturing there costs nothing.
 */

function onCanvasPointerDown(event: PointerEvent): void {
  // Only the left button pans; a right-click keeps the browser's own menu.
  if (event.button !== 0) return;
  panning.value = true;
  panMoved = false;
  // Reset the node-drag flag here too. It is otherwise only cleared by a node's
  // own pointerdown, so after dragging a node the flag would stay true and the
  // next click on EMPTY canvas would be swallowed -- reading as "the graph stopped
  // responding to clicks" rather than as a leftover from the previous gesture.
  nodeMoved = false;
  lastClientX = event.clientX;
  lastClientY = event.clientY;
  svgRef.value?.setPointerCapture(event.pointerId);
}

function onCanvasPointerMove(event: PointerEvent): void {
  // A node drag takes precedence. Both cannot be active at once: the node's
  // pointerdown stops propagation before the pan handler can start.
  if (draggedNode) {
    if (
      Math.abs(event.clientX - dragClientX) + Math.abs(event.clientY - dragClientY) >
      DRAG_THRESHOLD
    ) {
      nodeMoved = true;
    }
    const p = toGraphPoint(event.clientX, event.clientY);
    if (p) {
      draggedNode.fx = p.x;
      draggedNode.fy = p.y;
    }
    return;
  }
  if (!panning.value) return;
  const dx = event.clientX - lastClientX;
  const dy = event.clientY - lastClientY;
  if (!dx && !dy) return;
  if (Math.abs(dx) + Math.abs(dy) > DRAG_THRESHOLD) panMoved = true;
  lastClientX = event.clientX;
  lastClientY = event.clientY;
  // Screen pixels to viewBox units. With `meet` scaling the CTM's x-scale is
  // uniform, so dividing by it is exact on both axes.
  const ctm = svgRef.value?.getScreenCTM();
  const perPixel = ctm && ctm.a !== 0 ? 1 / ctm.a : 1;
  tx.value += dx * perPixel;
  ty.value += dy * perPixel;
}

function onCanvasPointerUp(event: PointerEvent): void {
  // Resolve the gesture BEFORE clearing state: `endNodeDrag` drops the node
  // reference, and the tap decision needs both the node and whether it moved.
  const node = draggedNode;
  const wasPanning = panning.value;

  if (node) {
    endNodeDrag();
    // A drag that actually moved is a rearrangement, not a tap. Treating it as one
    // would navigate away every time the reader repositioned a node.
    if (!nodeMoved) handleNodeTap(node);
  } else if (wasPanning) {
    panning.value = false;
    if (!panMoved) handleCanvasTap();
  }

  if (svgRef.value?.hasPointerCapture(event.pointerId)) {
    svgRef.value.releasePointerCapture(event.pointerId);
  }
}

/**
 * Clean up after a CANCELLED gesture without activating anything.
 *
 * `pointercancel` fires when the browser takes the pointer over for its own
 * gesture, or when a touch is interrupted. Treating it like `pointerup` would
 * navigate the reader to a note they never chose, or drop them out of a sub-graph
 * they were inspecting -- so this ends the drag and releases capture, and stops
 * there. The node still needs unpinning, otherwise a cancelled drag would leave it
 * frozen in place with the simulation unable to move it again.
 */
function onCanvasPointerCancel(event: PointerEvent): void {
  if (draggedNode) {
    endNodeDrag();
  } else if (panning.value) {
    panning.value = false;
  }
  if (svgRef.value?.hasPointerCapture(event.pointerId)) {
    svgRef.value.releasePointerCapture(event.pointerId);
  }
}

/**
 * Release the dragged node and let the layout cool.
 *
 * The node is unpinned rather than left where it was dropped: the brief asks for a
 * layout that keeps spreading outward from the centre, and a pinned node never
 * rejoins it. `alphaTarget(0)` also lets the simulation settle instead of churning
 * forever, which would keep the CPU busy on an idle tab.
 */
function endNodeDrag(): void {
  const node = draggedNode;
  draggedNode = null;
  draggedId.value = null;
  if (node) {
    node.fx = null;
    node.fy = null;
  }
  simulation?.alphaTarget(0);
}

/**
 * Start dragging a node.
 *
 * Reheats the simulation (`alphaTarget`) so the dragged node actually moves the
 * rest of the graph -- without it the layout has already cooled, and the node
 * would slide through a frozen picture with nothing responding to it. That is the
 * difference between "edges stretch as I drag" and "the node moves alone".
 *
 * Args:
 *   event: the pointerdown on the node.
 *   node: the node under the pointer.
 */
function onNodePointerDown(event: PointerEvent, node: SimNode): void {
  if (event.button !== 0) return;
  // Stop the canvas pan handler from also firing: a node drag is not a pan.
  event.stopPropagation();
  draggedId.value = node.id;
  draggedNode = node;
  nodeMoved = false;
  dragClientX = event.clientX;
  dragClientY = event.clientY;
  const p = toGraphPoint(event.clientX, event.clientY);
  if (p) {
    // Pinning with fx/fy is what makes the node follow the cursor exactly instead
    // of being fought over by the forces.
    node.fx = p.x;
    node.fy = p.y;
  }
  simulation?.alphaTarget(0.3).restart();
  svgRef.value?.setPointerCapture(event.pointerId);
}

// ---------------------------------------------------------------------------
// node activation: single click opens, double click drills in
// ---------------------------------------------------------------------------

/** Pending single-click timer, cancelled by a second tap. */
let clickTimer: ReturnType<typeof setTimeout> | null = null;
/** Which node the pending tap belongs to, and when it happened. */
let lastTapId: string | null = null;
let lastTapTime = 0;

function clearClickTimer(): void {
  if (clickTimer !== null) {
    clearTimeout(clickTimer);
    clickTimer = null;
  }
  lastTapId = null;
  lastTapTime = 0;
}

function openDoc(nodeId: string): void {
  // 1.1: when a book is picked, its slug is authoritative -- the reader store's
  // currentSpaceSlug may point at a different book (or be empty on a deep link).
  const slug = selectedSpace.value ?? store.currentSpaceSlug;
  if (!slug) {
    // A deep link straight to /graph never loaded a tree, so there is no slug to
    // navigate within. Send the reader home to pick a library first.
    void router.push({ name: "home" });
    return;
  }
  void router.push({ name: "doc", params: { slug, nodeId } });
}

/**
 * Decide between "open this note" and "drill into its sub-graph".
 *
 * WHY THIS IS NOT A NATIVE `click` / `dblclick` PAIR
 * --------------------------------------------------
 * Node dragging captures the pointer on the SVG. Pointer capture retargets the
 * `click` that the browser synthesises on release to the CAPTURING element, not to
 * the node the pointer started on -- so a `<g>`-level `@click` handler does not
 * reliably fire. That is exactly how "single click no longer opens the note"
 * happens, and it would be invisible in any test that dispatches a synthetic click
 * straight at the node.
 *
 * Judging the gesture here, from the pointer sequence this module already owns,
 * makes the behaviour deterministic across browsers instead of dependent on where
 * each one chooses to deliver a retargeted click.
 *
 * A second tap on the SAME node within `DBLCLICK_MS` wins and cancels the pending
 * open. Tapping a different node restarts the single-click wait, which is what
 * makes walking from node to node feel immediate rather than sticky.
 *
 * Args:
 *   node: the tapped node.
 */
function handleNodeTap(node: SimNode): void {
  const now = Date.now();
  const isDouble = lastTapId === node.id && now - lastTapTime <= DBLCLICK_MS;
  if (isDouble) {
    clearClickTimer();
    focusId.value = node.id;
    return;
  }
  clearClickTimer();
  lastTapId = node.id;
  lastTapTime = now;
  clickTimer = setTimeout(() => {
    clickTimer = null;
    lastTapId = null;
    openDoc(node.id);
  }, DBLCLICK_MS);
}

/**
 * Leave focus mode after a tap on empty canvas.
 *
 * Called from the same pointerup path as the node tap, and only when the pointer
 * genuinely did not move -- otherwise releasing after a pan would read as a tap and
 * drop the reader out of the neighbourhood they were inspecting.
 */
function handleCanvasTap(): void {
  if (focusId.value !== null) focusId.value = null;
}

/** Leave focus mode from the banner's button. */
function exitFocus(): void {
  focusId.value = null;
}

/** Monotonic load id: a stale response must not overwrite a newer selection. */
let loadSeq = 0;

async function load(): Promise<void> {
  const seq = ++loadSeq;
  const requestedSpace = selectedSpace.value;
  loading.value = true;
  errorMsg.value = null;
  try {
    const payload = await contentApi.getGraph(300, requestedSpace ?? undefined);
    if (seq !== loadSeq) return; // a newer switch already fired
    graph.value = payload;
    focusId.value = null;
    buildSimulation(payload);
  } catch (err) {
    if (seq !== loadSeq) return;
    graph.value = null;
    errorMsg.value = toApiError(err).message;
    stopSimulation();
    simNodes.value = [];
    simLinks.value = [];
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

/**
 * Turn a graph payload into simulation nodes and links.
 *
 * Edges whose endpoints are missing from the node list are dropped. The server
 * already omits dangling edges, so this only guards the `limit` case, where a node
 * can be cut off while an edge pointing at it survives.
 *
 * Args:
 *   payload: the graph from the server.
 */
function buildSimulation(payload: GraphOut): void {
  const nodes = seedPositions(payload.nodes);
  const ids = new Set(nodes.map((n) => n.id));
  const links: SimLink[] = [];
  for (const e of payload.edges) {
    if (!ids.has(e.source) || !ids.has(e.target)) continue;
    // Arrow runs from the CITED note to the CITING one -- see ARROW DIRECTION.
    // The server's `source` is the note that contains the link and `target` the one
    // it points at, so the drawn direction is the reverse of the stored pair.
    // Swapping these two assignments is all it takes to flip the convention.
    const tail = e.target;
    const head = e.source;
    links.push({ key: `${tail}->${head}`, fromId: tail, toId: head, source: tail, target: head });
  }
  startSimulation(nodes, links);
  // Frame the seeded layout immediately, so the reader sees a fitted map on the
  // first paint rather than one that slides into place as the forces settle.
  fitTo(nodes);
}

/**
 * Re-frame whenever the focused neighbourhood changes.
 *
 * Runs after a tick has had a chance to move the nodes, so the frame fits where
 * they actually are rather than where they were when focus was set.
 */
watch(focusId, (id) => {
  if (id === null) {
    fitTo(simNodes.value);
    return;
  }
  const subset = simNodes.value.filter((n) => visibleIds.value.has(n.id));
  fitTo(subset);
});

/**
 * Bind the wheel listener whenever the canvas element appears.
 *
 * This is the fix for wheel zoom being dead. The canvas sits behind a `v-else`, so
 * at `onMounted` time the graph is still loading and `canvasRef.value` is null --
 * binding there attached the listener to nothing and it was never retried. A
 * template ref is reactive, so watching it fires exactly when the element mounts
 * (and again if it is torn down and rebuilt).
 */
watch(
  canvasRef,
  (el, previous) => {
    previous?.removeEventListener("wheel", onWheel);
    el?.addEventListener("wheel", onWheel, { passive: false });
  },
  // `immediate` covers the case where the element already exists by the time the
  // watcher is set up.
  { immediate: true },
);

/**
 * 1.2：图谱仅限单书，初始化即选定一本书再取图。优先当前阅读的书，否则第一本
 * 可见书目。书目可能还在异步加载，故用 immediate watch 等它到达；一旦选定就不再
 * 自动改（用户手动切书后 store.spaces 即便刷新也不覆盖其选择）。
 */
watch(
  () => store.spaces,
  (spaces) => {
    if (selectedSpace.value !== null || spaces.length === 0) {
      return;
    }
    const current = store.currentSpaceSlug;
    const slug =
      current && spaces.some((s) => s.slug === current) ? current : spaces[0]!.slug;
    selectedSpace.value = slug;
    void load();
    void loadBookNodes(slug);
  },
  { immediate: true },
);
// The book picker needs the visible-library list. A failure here is non-fatal:
// the dropdown just stays empty and the graph shows the "no book" empty state.
if (store.spaces.length === 0) {
  void store.loadSpaces();
}

onBeforeUnmount(() => {
  clearClickTimer();
  stopSimulation();
  canvasRef.value?.removeEventListener("wheel", onWheel);
});
</script>

<template>
  <div class="graph-view">
    <header class="graph-view__head">
      <div class="graph-view__head-text">
        <h1 class="graph-view__title">知识图谱</h1>
      </div>

      <!-- 1.2: book picker. 图谱恒为单书——下拉只列可见书目，切换即换书并刷新
           该书的知识清单；没有「全部书籍」的全站视图。 -->
      <div class="graph-view__picker">
        <NSelect
          class="graph-view__space"
          :value="selectedSpace"
          :options="spaceOptions"
          :consistent-menu-width="false"
          placeholder="选择一本书"
          aria-label="选择书籍"
          @update:value="onSpaceChange"
        />
        <button
          v-if="selectedSpace"
          class="graph-view__list-toggle"
          type="button"
          :aria-expanded="listOpen"
          @click="listOpen = !listOpen"
        >
          {{ listOpen ? "收起知识清单" : `知识清单（${bookDocuments.length}）` }}
        </button>
      </div>

      <!-- The gesture rules are stated while they apply. A double click is not
           discoverable from the cursor, and the single-click delay would otherwise
           read as lag. -->
      <div v-if="focusNode" class="graph-view__focus" role="status">
        <span class="graph-view__focus-label">子图</span>
        <span class="graph-view__focus-title">{{ focusTitle }}</span>
        <span class="graph-view__focus-count">{{ placed.length }} 个相关节点</span>
        <span class="graph-view__focus-hint">单击节点打开笔记 · 双击继续下钻</span>
        <button class="graph-view__focus-exit" type="button" @click="exitFocus">
          返回全图
        </button>
      </div>
    </header>

    <div v-if="errorMsg" class="graph-view__status">
      <EmptyState variant="error" :description="errorMsg" />
    </div>

    <!-- 1.2：单书模式下没有可见书目时，先提示选书/导入，而不是画一张空图。 -->
    <EmptyState
      v-else-if="!selectedSpace && !loading && store.spaces.length === 0"
      class="graph-view__status"
      variant="empty"
      title="还没有可见的书籍"
      description="图谱按单本书展示。请先导入或解锁一本书，再在这里选择它。"
    />

    <EmptyState
      v-else-if="!loading && graph && !graph.nodes.length"
      class="graph-view__status"
      variant="empty"
      title="图谱为空"
      description="这本书里还没有文档，或文档之间还没有相互引用。"
    />

    <!-- Bounded region, never a page-scroller: the graph is a map you pan and
         zoom, not a document you read downward. A scrollbar here would mean the
         map is bigger than the window the reader is looking through, and it would
         also steal the wheel from the zoom handler. -->
    <div
      v-else
      ref="canvasRef"
      class="graph-view__canvas"
      :class="{ 'graph-view__canvas--panning': panning }"
    >
      <div v-if="loading" class="graph-view__loading">
        <n-spin :size="22" />
      </div>

      <svg
        v-show="!loading"
        ref="svgRef"
        :viewBox="`0 0 ${VIEW} ${VIEW}`"
        preserveAspectRatio="xMidYMid meet"
        class="graph"
        role="img"
        aria-label="知识图谱"
        :data-tick="tick"
        @pointerdown="onCanvasPointerDown"
        @pointermove="onCanvasPointerMove"
        @pointerup="onCanvasPointerUp"
        @pointercancel="onCanvasPointerCancel"
      >
        <defs>
          <!-- Arrowhead. `orient="auto-start-reverse"` would let one marker serve
               both ends, but only the head is wanted, so a plain `auto` marker on
               `marker-end` is enough. `context-stroke` is not used for the fill:
               support is uneven, and two explicit markers (idle and highlighted)
               give the same result everywhere. -->
          <marker
            id="graph-arrow"
            viewBox="0 0 10 10"
            refX="9"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto"
            markerUnits="strokeWidth"
          >
            <path d="M 0 1 L 9 5 L 0 9 z" class="graph__arrow" />
          </marker>
          <marker
            id="graph-arrow-active"
            viewBox="0 0 10 10"
            refX="9"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto"
            markerUnits="strokeWidth"
          >
            <path d="M 0 1 L 9 5 L 0 9 z" class="graph__arrow graph__arrow--active" />
          </marker>
        </defs>

        <g :transform="transform">
          <g class="graph__edges">
            <!-- Coordinates are already resolved in the `edges` computed, and edges
                 whose endpoints coincide were dropped there. So no `v-if` and no
                 helper call per attribute: each value is read once per frame. -->
            <line
              v-for="edge in edges"
              :key="edge.key"
              :x1="edge.x1"
              :y1="edge.y1"
              :x2="edge.x2"
              :y2="edge.y2"
              :class="edgeClass(edge)"
              :marker-end="
                edge.active ? 'url(#graph-arrow-active)' : 'url(#graph-arrow)'
              "
            />
          </g>
          <g class="graph__nodes">
            <g
              v-for="node in placed"
              :key="node.id"
              :class="nodeClass(node)"
              role="button"
              :aria-label="`${node.title}，${node.degree} 条引用。单击打开笔记，双击进入关联子图`"
              @mouseenter="hovered = node.id"
              @mouseleave="hovered = null"
              @pointerdown="onNodePointerDown($event, node)"
              @keydown.enter.prevent="openDoc(node.id)"
            >
              <circle :cx="node.x ?? 0" :cy="node.y ?? 0" :r="node.r" class="graph__dot" />
              <text
                :x="node.x ?? 0"
                :y="(node.y ?? 0) + node.r + 14"
                class="graph__label"
                text-anchor="middle"
              >
                {{ node.title.length > 12 ? `${node.title.slice(0, 12)}…` : node.title }}
              </text>
            </g>
          </g>
        </g>
      </svg>

      <!-- Controls are siblings of the SVG, not children, and the pointer capture
           now lives on the SVG -- so a press here is never retargeted away and the
           buttons actually receive their click. `@pointerdown.stop` is belt and
           braces: it keeps a press on a control from starting a canvas pan. -->
      <div class="graph-view__controls" @pointerdown.stop>
        <button
          class="graph-view__ctl"
          type="button"
          title="放大"
          aria-label="放大"
          @click="zoomBy(1.25)"
        >
          ＋
        </button>
        <button
          class="graph-view__ctl"
          type="button"
          title="缩小"
          aria-label="缩小"
          @click="zoomBy(1 / 1.25)"
        >
          －
        </button>
        <button
          class="graph-view__ctl graph-view__ctl--wide"
          type="button"
          title="回到全图并复位缩放"
          @click="resetView"
        >
          复位
        </button>
      </div>

      <div class="graph-view__legend">
        <span class="graph-view__legend-item">
          <i class="graph-view__swatch graph-view__swatch--md" /> 文档
        </span>
        <span class="graph-view__legend-item">
          <i class="graph-view__swatch graph-view__swatch--base" /> 数据集
        </span>
        <span class="graph-view__legend-item">
          {{ placed.length }} 个节点 · {{ edges.length }} 条引用
        </span>
        <span class="graph-view__legend-item graph-view__legend-item--hint">
          滚轮缩放 · 拖拽平移 · 拖动节点重排
        </span>
      </div>
    </div>

    <!-- 1.1: single-book knowledge list. A bounded, internally scrolling panel
         under the map -- the page itself still never scrolls. -->
    <section v-if="selectedSpace && listOpen" class="graph-view__booklist" aria-label="本书知识清单">
      <div v-if="bookNodesLoading" class="graph-view__booklist-loading">
        <n-spin :size="18" />
      </div>
      <EmptyState
        v-else-if="bookDocuments.length === 0"
        variant="empty"
        description="这本书还没有可见的知识条目。"
      />
      <ul v-else class="graph-view__booklist-items">
        <li v-for="node in bookDocuments" :key="node.id">
          <button class="graph-view__booklist-row" type="button" @click="openBookDoc(node)">
            <span class="graph-view__booklist-title">{{ node.title }}</span>
            <span class="graph-view__booklist-path">{{ node.path }}</span>
          </button>
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
/* Fills exactly the space the reader layout gives it: header above, footer below.
   `height: 100%` resolves because `.reader-layout__main` has a definite flex
   height, and `overflow: hidden` on this root is what guarantees no page scrollbar
   can appear. */
.graph-view {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: var(--sp-4) var(--sp-5) var(--sp-5);
  gap: var(--sp-3);
  overflow: hidden;
}

.graph-view__head {
  flex: none;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-3);
}

.graph-view__head-text {
  min-width: 0;
}

/* 1.1: book picker row. Sits beside the title on wide screens and wraps below
   it on narrow ones; the select is bounded so a long book name cannot stretch
   the header. */
.graph-view__picker {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex: none;
}

.graph-view__space {
  width: 200px;
}

.graph-view__list-toggle {
  border: 1px solid var(--nm-edge);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  border-radius: var(--r-sm);
  padding: 5px 10px;
  font-size: var(--fs-xs);
  font-family: inherit;
  cursor: pointer;
  white-space: nowrap;
  box-shadow: var(--nm-raised-sm);
}

.graph-view__list-toggle:active:not(:disabled) {
  box-shadow: var(--nm-inset-sm);
}

.graph-view__list-toggle:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

/* The knowledge list takes a bounded band under the canvas and scrolls inside
   itself. flex:none + max-height keeps the map the dominant region; the page
   root's overflow:hidden still guarantees no page scrollbar. */
.graph-view__booklist {
  flex: none;
  max-height: 220px;
  overflow-y: auto;
  overscroll-behavior: contain;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  padding: var(--sp-2);
  box-shadow: var(--nm-raised);
}

.graph-view__booklist-loading {
  display: grid;
  place-items: center;
  padding: var(--sp-4);
}

.graph-view__booklist-items {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.graph-view__booklist-row {
  width: 100%;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: 6px 10px;
  border: none;
  border-radius: var(--r-sm);
  background: transparent;
  font-family: inherit;
  font-size: var(--fs-sm);
  color: var(--c-text);
  cursor: pointer;
  text-align: left;
}

.graph-view__booklist-row:hover {
  background: var(--c-accent-soft);
}

.graph-view__booklist-title {
  font-weight: 550;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.graph-view__booklist-path {
  flex: none;
  max-width: 45%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.graph-view__title {
  margin: 0;
  font-size: var(--fs-xl);
  font-weight: 680;
  letter-spacing: -0.015em;
}

.graph-view__subtitle {
  margin: var(--sp-1) 0 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  line-height: 1.6;
}

/* Error and empty states are centred in the space the canvas would have taken, so
   switching between them does not change the page's height. */
.graph-view__status {
  flex: 1;
  min-height: 0;
  display: grid;
  place-items: center;
}

.graph-view__focus {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  background: var(--c-accent-soft);
  border: 1px solid color-mix(in srgb, var(--c-accent) 30%, transparent);
  border-radius: var(--r-md);
  font-size: var(--fs-xs);
}

.graph-view__focus-label {
  flex: none;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--c-accent);
  color: var(--c-text-inverse);
  font-weight: 650;
}

.graph-view__focus-title {
  font-weight: 620;
  color: var(--c-text);
}

.graph-view__focus-count,
.graph-view__focus-hint {
  color: var(--c-text-muted);
}

.graph-view__focus-hint {
  color: var(--c-accent);
}

.graph-view__focus-exit {
  border: 1px solid color-mix(in srgb, var(--c-accent) 35%, transparent);
  background: var(--c-bg-elev);
  color: var(--c-accent);
  border-radius: var(--r-sm);
  padding: 2px 9px;
  font-size: var(--fs-xs);
  font-family: inherit;
  cursor: pointer;
}

.graph-view__focus-exit:hover {
  background: var(--c-accent);
  color: var(--c-text-inverse);
}

.graph-view__loading {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  z-index: 1;
}

/* flex:1 + min-height:0 is the pair that makes the canvas take the remaining
   height exactly. Without min-height:0 a flex child may not shrink below its
   content, which is how a "full height" panel ends up taller than the viewport
   and reintroduces the page scrollbar this view exists to avoid.

   `max-height` additionally caps the region on very tall screens, so the graph
   stays a comfortable band rather than an endless field. */
.graph-view__canvas {
  position: relative;
  flex: 1;
  min-height: 0;
  max-height: min(78vh, 720px);
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  overflow: hidden;
  cursor: grab;
  /* The pointer handlers call preventDefault on wheel; this stops the browser from
     also treating a touch drag as a page scroll or a pinch-zoom of the document. */
  touch-action: none;
  box-shadow: var(--nm-raised);
}

.graph-view__canvas--panning {
  cursor: grabbing;
}

.graph {
  display: block;
  width: 100%;
  height: 100%;
  /* The SVG is the pan surface, so it takes the cursor state too. */
  touch-action: none;
}

.graph__edge {
  stroke: var(--c-border-strong);
  stroke-width: 1.2;
  transition:
    stroke var(--t-fast),
    opacity var(--t-fast);
}

.graph__edge--active {
  stroke: var(--c-accent);
  stroke-width: 1.8;
}

.graph__edge--dim {
  opacity: 0.18;
}

/* Arrowheads take their colour explicitly rather than inheriting `stroke`: a
   marker's fill is not the line's stroke, and leaving it unset renders black in
   most user agents. */
.graph__arrow {
  fill: var(--c-border-strong);
}

.graph__arrow--active {
  fill: var(--c-accent);
}

.graph__node {
  cursor: pointer;
  transition: opacity var(--t-fast);
  /* THE BLACK BOX FIX. These groups used to carry `tabindex="0"`, so a mouse click
     focused them -- and because base.css styles only `:focus-visible`, a
     mouse-originated focus fell through to the user agent's default outline, which
     is a black rectangle around the group's bounding box (dot AND label). Suppress
     the UA outline here; keyboard access is provided by the Enter handler plus a
     visible accent ring on `:focus-visible` below, so nothing is lost. */
  outline: none;
}

.graph__node:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
  border-radius: var(--r-sm);
}

.graph__node--dim {
  opacity: 0.22;
}

.graph__node--dragging {
  cursor: grabbing;
}

/* No stroke at all. The previous `stroke: var(--c-bg-elev)` was a "halo" meant to
   separate overlapping dots, but it resolves to the canvas background colour, so
   it was invisible in light mode and near-black in dark mode -- the second half of
   the reported black border. Separation now comes from `forceCollide`, which keeps
   the dots apart physically instead of drawing a ring around them. */
.graph__dot {
  fill: var(--c-accent);
}

.graph__node--base .graph__dot {
  fill: var(--c-warning);
}

.graph__node--asset .graph__dot {
  fill: var(--c-text-faint);
}

/* The focused node is the one a double click will drill into, so it is marked
   unmistakably: a halo rather than a colour change, which survives both themes and
   all node kinds. */
.graph__node--focus .graph__dot {
  stroke: var(--c-accent);
  stroke-width: 3;
  stroke-opacity: 0.45;
}

.graph__label {
  font-size: 11px;
  fill: var(--c-text-muted);
  pointer-events: none;
  user-select: none;
}

.graph__node--near .graph__label,
.graph__node--dragging .graph__label,
.graph__node--focus .graph__label {
  fill: var(--c-text);
  font-weight: 600;
}

/* Floating overlays sit inside the canvas rather than below it, so the canvas keeps
   the full remaining height and the page still does not scroll. They sit above the
   SVG in stacking order, which is why the pointer capture had to move off them. */
.graph-view__controls {
  position: absolute;
  top: var(--sp-3);
  right: var(--sp-3);
  z-index: 2;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.graph-view__ctl {
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-sm);
  background: var(--c-bg-elev);
  color: var(--c-text-muted);
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-sm);
  line-height: 1;
  box-shadow: var(--shadow-1);
}

.graph-view__ctl:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.graph-view__ctl:active {
  transform: translateY(1px);
}

.graph-view__ctl--wide {
  width: auto;
  padding: 0 8px;
  font-size: var(--fs-xs);
}

/* Bottom bar reserves its own height so it never covers the lower nodes: the
   canvas keeps the full flex height and the bar floats over it, so nodes near the
   bottom edge would otherwise sit under an opaque strip. */
.graph-view__legend {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 2;
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-4);
  align-items: center;
  padding: var(--sp-2) var(--sp-4);
  border-top: 1px solid var(--c-border);
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  background: color-mix(in srgb, var(--c-bg-sunken) 88%, transparent);
  pointer-events: none;
}

.graph-view__legend-item {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
}

.graph-view__legend-item--hint {
  margin-left: auto;
}

.graph-view__swatch {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  display: inline-block;
}

.graph-view__swatch--md {
  background: var(--c-accent);
}

.graph-view__swatch--base {
  background: var(--c-warning);
}

/* Narrow screens: the subtitle and the interaction hint go first, since the map
   itself is the point of the page. */
@media (max-width: 780px) {
  .graph-view__subtitle,
  .graph-view__legend-item--hint {
    display: none;
  }
}
</style>
