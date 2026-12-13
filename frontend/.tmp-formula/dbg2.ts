import { normalizeFormulaInput, parseFormula } from "../src/composables/useFormulaParse";
console.log(JSON.stringify(normalizeFormulaInput("π")));
console.log(JSON.stringify(parseFormula("π")));
console.log(JSON.stringify(parseFormula("\\pi")));
