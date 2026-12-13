import { parseFormula } from "../src/composables/useFormulaParse";
const cases = [
  "括号a方加5减b立方除以3",
  "(a^2+5-b^3)/3",
  "H2SO4",
  "Ca(OH)2",
  "a分之b",
  "3分之x加1",
  "根号x加1",
  "sin x 加 cos x",
  "a_n 加 a_1",
  "x平方加y立方",
  "阿尔法加贝塔",
  "x的3次方",
  "积分x",
  "求和n",
  "x等于负b加根号b方减4ac除以2a",
  "今天天气不错",
  "\\frac{1}{2}",
  "pi r平方",
  "2倍根号3",
];
for (const c of cases) console.log(JSON.stringify(c), "=>", JSON.stringify(parseFormula(c)));
