// Exact decimal arithmetic on strings for the quotation form's live line-total preview. Money never
// goes through floating point. The server recomputes every figure on save and is authoritative.

const ZERO = BigInt(0);
const ONE = BigInt(1);
const TWO = BigInt(2);
const TEN = BigInt(10);
const NUMBER = /^\d+(\.\d+)?$/;

export function isDecimal(value: string): boolean {
  return NUMBER.test(value.trim());
}

function split(value: string): { digits: bigint; scale: number } {
  const [whole, frac = ""] = value.trim().split(".");
  return { digits: BigInt(whole + frac), scale: frac.length };
}

function format(digits: bigint, scale: number): string {
  const text = digits.toString().padStart(scale + 1, "0");
  return scale === 0 ? text : `${text.slice(0, -scale)}.${text.slice(-scale)}`;
}

/** quantity x unit price, rounded half-even to 4 places (the server's money quantum). */
export function lineTotal(quantity: string, unitPrice: string): string | null {
  if (!isDecimal(quantity) || !isDecimal(unitPrice)) return null;
  const q = split(quantity);
  const p = split(unitPrice);
  let digits = q.digits * p.digits;
  let scale = q.scale + p.scale;
  const target = 4;
  if (scale > target) {
    const divisor = TEN ** BigInt(scale - target);
    const quotient = digits / divisor;
    const remainder = digits % divisor;
    const twice = remainder * TWO;
    if (twice > divisor || (twice === divisor && quotient % TWO === ONE)) digits = quotient + ONE;
    else digits = quotient;
    scale = target;
  }
  return format(digits * TEN ** BigInt(target - scale), target);
}

/** Sum of amounts that each carry exactly 4 decimals (the output of ``lineTotal``). */
export function sumAmounts(values: string[]): string {
  let total = ZERO;
  for (const v of values) total += BigInt(v.replace(".", ""));
  return format(total, 4);
}
