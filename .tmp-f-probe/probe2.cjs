const { Window } = require("happy-dom");
const win = new Window({ url: "http://localhost" });
const createDOMPurify = require("dompurify");
const DOMPurify = createDOMPurify(win);
const doc = win.document;

const dirty = "<h1>x</h1><p>y</p>";
const parsed = new win.DOMParser().parseFromString(dirty, "text/html");
console.log("PARSED_BODY>>>", JSON.stringify(parsed.body.innerHTML));
console.log("FIRST_CHILD>>>", String(parsed.body.childNodes[0] && parsed.body.childNodes[0].nodeName));

console.log("FORCE_BODY>>>", DOMPurify.sanitize(dirty, { USE_PROFILES: { html: true }, FORCE_BODY: true }));
console.log("LEADING_WS>>>", DOMPurify.sanitize("  " + dirty, { USE_PROFILES: { html: true } }));
console.log("LEADING_COMMENT>>>", DOMPurify.sanitize("<!---->" + dirty, { USE_PROFILES: { html: true } }));
console.log("TWO_H1>>>", DOMPurify.sanitize("<h1>a</h1><h1>b</h1>", { USE_PROFILES: { html: true } }));
console.log("TEXT_FIRST>>>", DOMPurify.sanitize("hello<h1>x</h1>", { USE_PROFILES: { html: true } }));

const b = doc.createElement("body");
b.innerHTML = dirty;
console.log("BEFORE_INSERT>>>", String(b.childNodes.length), String(b.firstChild.nodeName));
b.insertBefore(doc.createTextNode(" "), b.childNodes[0] || null);
console.log("AFTER_INSERT>>>", String(b.childNodes.length), String(b.firstChild.nodeName), JSON.stringify(b.innerHTML));
