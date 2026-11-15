const { Window } = require("happy-dom");
const win = new Window({ url: "http://localhost" });
global.window = win;
global.document = win.document;
global.DOMParser = win.DOMParser;
global.Node = win.Node;
global.Element = win.Element;
global.NodeFilter = win.NodeFilter;
global.HTMLElement = win.HTMLElement;
global.DocumentFragment = win.DocumentFragment;
global.HTMLTemplateElement = win.HTMLTemplateElement;
global.HTMLFormElement = win.HTMLFormElement;
global.NamedNodeMap = win.NamedNodeMap;
global.trustedTypes = win.trustedTypes;

const createDOMPurify = require("dompurify");
const DOMPurify = createDOMPurify(win);

const tags = ["h1", "h2", "p", "div", "span", "img", "table", "details", "summary", "blockquote", "input", "a", "pre", "code"];
const survived = [];
const dropped = [];
for (const t of tags) {
  const out = DOMPurify.sanitize(`<${t}>x</${t}>`, { USE_PROFILES: { html: true } });
  if (out.includes(`<${t}`)) survived.push(t); else dropped.push(t);
}
console.log("SURVIVED>>>", survived.join(","));
console.log("DROPPED>>>", dropped.join(","));
console.log("H1>>>", DOMPurify.sanitize("<h1>x</h1><p>y</p>", { USE_PROFILES: { html: true } }));
console.log("DETAILS>>>", DOMPurify.sanitize('<div class="callout"><details open><summary>t</summary><p>b</p></details></div>', { USE_PROFILES: { html: true }, ADD_TAGS: ["details","summary"], ADD_ATTR: ["open","class"] }));
console.log("SCRIPT>>>", DOMPurify.sanitize('<script>alert(1)</script><p>ok</p>', { USE_PROFILES: { html: true } }));
console.log("IMG>>>", DOMPurify.sanitize('<img src=x onerror="alert(1)">', { USE_PROFILES: { html: true } }));
