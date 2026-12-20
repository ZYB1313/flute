/**
 * 科学计算器的安全表达式求值器（不执行任意 JavaScript）。
 *
 * 支持四则、括号、乘方、阶乘、百分号、常用三角函数、对数与常数。
 * 三角函数按 DEG/RAD 模式解释；结果保留 12 位有效数字并去掉浮点噪声。
 */

export type AngleMode = "deg" | "rad";

export class CalculatorError extends Error {}

type Token = { kind: "number"; value: number } | { kind: "name"; value: string } | { kind: "op"; value: string };

const FUNCTIONS = new Set(["sin", "cos", "tan", "asin", "acos", "atan", "ln", "log", "sqrt", "abs", "exp"]);

function tokenize(source: string): Token[] {
  const text = source
    .replace(/×/g, "*")
    .replace(/÷/g, "/")
    .replace(/−/g, "-")
    .replace(/π/g, "pi")
    .replace(/√/g, "sqrt");
  const tokens: Token[] = [];
  let index = 0;
  while (index < text.length) {
    const ch = text[index]!;
    if (/\s/.test(ch)) {
      index += 1;
      continue;
    }
    if (/[0-9.]/.test(ch)) {
      const match = /^(?:\d+(?:\.\d*)?|\.\d+)/.exec(text.slice(index));
      if (!match) throw new CalculatorError("数字写法不完整");
      tokens.push({ kind: "number", value: Number(match[0]) });
      index += match[0].length;
      continue;
    }
    if (/[A-Za-z]/.test(ch)) {
      const match = /^[A-Za-z]+/.exec(text.slice(index));
      const name = match?.[0] ?? "";
      if (!match) throw new CalculatorError("无法识别表达式");
      tokens.push({ kind: "name", value: name.toLowerCase() });
      index += match[0].length;
      continue;
    }
    if ("+-*/^!%()".includes(ch)) {
      tokens.push({ kind: "op", value: ch });
      index += 1;
      continue;
    }
    throw new CalculatorError(`无法识别「${ch}」`);
  }
  return tokens;
}

function factorial(value: number): number {
  if (!Number.isInteger(value) || value < 0 || value > 170) {
    throw new CalculatorError("阶乘只支持 0 到 170 的整数");
  }
  let result = 1;
  for (let n = 2; n <= value; n += 1) result *= n;
  return result;
}

function applyFunction(name: string, value: number, angle: AngleMode): number {
  const toRadians = (v: number): number => (angle === "deg" ? (v * Math.PI) / 180 : v);
  const fromRadians = (v: number): number => (angle === "deg" ? (v * 180) / Math.PI : v);
  switch (name) {
    case "sin":
      return Math.sin(toRadians(value));
    case "cos":
      return Math.cos(toRadians(value));
    case "tan":
      return Math.tan(toRadians(value));
    case "asin": {
      if (value < -1 || value > 1) throw new CalculatorError("asin 的输入要在 -1 到 1 之间");
      return fromRadians(Math.asin(value));
    }
    case "acos": {
      if (value < -1 || value > 1) throw new CalculatorError("acos 的输入要在 -1 到 1 之间");
      return fromRadians(Math.acos(value));
    }
    case "atan":
      return fromRadians(Math.atan(value));
    case "ln":
      if (value <= 0) throw new CalculatorError("ln 只能计算正数");
      return Math.log(value);
    case "log":
      if (value <= 0) throw new CalculatorError("log 只能计算正数");
      return Math.log10(value);
    case "sqrt":
      if (value < 0) throw new CalculatorError("负数不能开平方");
      return Math.sqrt(value);
    case "abs":
      return Math.abs(value);
    case "exp":
      return Math.exp(value);
    default:
      throw new CalculatorError(`不支持函数 ${name}`);
  }
}

class Parser {
  private index = 0;

  constructor(
    private readonly tokens: Token[],
    private readonly angle: AngleMode,
  ) {}

  parse(): number {
    if (this.tokens.length === 0) throw new CalculatorError("请先输入表达式");
    const value = this.expression();
    if (this.index < this.tokens.length) throw new CalculatorError("表达式不完整");
    this.assertFinite(value);
    return value;
  }

  private peek(): Token | undefined {
    return this.tokens[this.index];
  }

  private takeOp(value: string): boolean {
    const token = this.peek();
    if (token?.kind === "op" && token.value === value) {
      this.index += 1;
      return true;
    }
    return false;
  }

  private expression(): number {
    let value = this.term();
    for (;;) {
      if (this.takeOp("+")) value += this.term();
      else if (this.takeOp("-")) value -= this.term();
      else return value;
    }
  }

  private term(): number {
    let value = this.unary();
    for (;;) {
      if (this.takeOp("*")) value *= this.unary();
      else if (this.takeOp("/")) {
        const right = this.unary();
        if (right === 0) throw new CalculatorError("不能除以 0");
        value /= right;
      } else {
        const next = this.peek();
        const starts =
          next?.kind === "number" ||
          next?.kind === "name" ||
          (next?.kind === "op" && next.value === "(");
        if (!starts) return value;
        value *= this.power();
      }
      this.assertFinite(value);
    }
  }

  private unary(): number {
    if (this.takeOp("-")) return -this.unary();
    if (this.takeOp("+")) return this.unary();
    return this.power();
  }

  private power(): number {
    const base = this.postfix();
    if (this.takeOp("^")) {
      const exponent = this.unary();
      return base ** exponent;
    }
    return base;
  }

  private postfix(): number {
    let value = this.primary();
    for (;;) {
      if (this.takeOp("!")) value = factorial(value);
      else if (this.takeOp("%")) value /= 100;
      else return value;
    }
  }

  private primary(): number {
    const token = this.peek();
    if (!token) throw new CalculatorError("表达式不完整");
    if (token.kind === "number") {
      this.index += 1;
      return token.value;
    }
    if (token.kind === "name") {
      this.index += 1;
      if (token.value === "pi") return Math.PI;
      if (token.value === "e") return Math.E;
      if (!FUNCTIONS.has(token.value)) throw new CalculatorError(`不认识「${token.value}」`);
      if (!this.takeOp("(")) throw new CalculatorError(`${token.value} 后面需要括号`);
      const arg = this.expression();
      if (!this.takeOp(")")) throw new CalculatorError("少了右括号");
      return applyFunction(token.value, arg, this.angle);
    }
    if (this.takeOp("(")) {
      const value = this.expression();
      if (!this.takeOp(")")) throw new CalculatorError("少了右括号");
      return value;
    }
    throw new CalculatorError("表达式不完整");
  }

  private assertFinite(value: number): void {
    if (!Number.isFinite(value)) throw new CalculatorError("结果超出可计算范围");
  }
}

export function evaluateExpression(expression: string, angle: AngleMode = "deg"): number {
  const parser = new Parser(tokenize(expression), angle);
  return parser.parse();
}

export function formatCalculatorResult(value: number): string {
  if (!Number.isFinite(value)) throw new CalculatorError("结果超出可计算范围");
  const cleaned = Math.abs(value) < 1e-12 ? 0 : value;
  if (Number.isInteger(cleaned) && Math.abs(cleaned) < 1e15) return String(cleaned);
  const abs = Math.abs(cleaned);
  if (abs >= 1e12 || abs < 1e-7) return cleaned.toExponential(8).replace(/\.?0+e/, "e");
  return Number(cleaned.toPrecision(12)).toString();
}

export type CalculatorResult =
  | { ok: true; value: number; display: string }
  | { ok: false; error: string };

export function calculate(expression: string, angle: AngleMode = "deg"): CalculatorResult {
  try {
    const value = evaluateExpression(expression, angle);
    return { ok: true, value, display: formatCalculatorResult(value) };
  } catch (error) {
    return {
      ok: false,
      error: error instanceof CalculatorError ? error.message : "无法计算这个表达式",
    };
  }
}
