const { Window } = require("happy-dom");
const win = new Window({ url: "http://localhost" });
const D = require("dompurify")(win);

const P = { USE_PROFILES: { html: true } };
console.log("WS>>>", JSON.stringify(D.sanitize(" <h1>x</h1><p>y</p>", P)));
console.log("SCRIPT>>>", JSON.stringify(D.sanitize(" <script>alert(1)</script><p>ok</p>", P)));
console.log("IMG>>>", JSON.stringify(D.sanitize(' <img src=x onerror="alert(1)"><p>ok</p>', P)));
console.log("ONCLICK>>>", JSON.stringify(D.sanitize(' <p onclick="alert(1)">ok</p>', P)));
console.log("JS_HREF>>>", JSON.stringify(D.sanitize(' <a href="javascript:alert(1)">x</a>', P)));
console.log(
  "DETAILS>>>",
  JSON.stringify(
    D.sanitize(
      ' <div class="callout" data-callout-type="summary"><details><summary>t</summary><table><tr><td>c</td></tr></table></details></div>',
      { USE_PROFILES: { html: true }, ADD_TAGS: ["details", "summary"], ADD_ATTR: ["open", "class", "data-callout-type"] },
    ),
  ),
);
console.log("NEWLINE>>>", JSON.stringify(D.sanitize("\n<h1>x</h1><p>y</p>", P)));
