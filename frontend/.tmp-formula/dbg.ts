import { normalizeFormulaInput, parseFormula } from "../src/composables/useFormulaParse";
console.log(JSON.stringify(normalizeFormulaInput("2倍根号3")));
console.log(JSON.stringify(normalizeFormulaInput("2乘3")));
console.log(JSON.stringify(parseFormula("2乘3")));
