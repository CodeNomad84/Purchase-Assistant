/**
 * Client-side mirror of `src/procurement/core/passwords.py`. It exists to give immediate feedback;
 * the API validates every password again and remains authoritative. Keep the constants and the
 * character classes in sync with the Python module.
 */
export const PASSWORD_MIN_LENGTH = 8;
export const PASSWORD_MAX_BYTES = 72;

export type PasswordIssue =
  | "min_length"
  | "max_bytes"
  | "uppercase"
  | "lowercase"
  | "digit"
  | "special"
  | "whitespace";

const SPECIAL = /[!-/:-@[-`{-~]/; // ASCII punctuation, same set as Python's string.punctuation
const UPPER = /[A-Z]/;
const LOWER = /[a-z]/;
const DIGIT = /[0-9]/;
const WHITESPACE = /\s/;

/** Returns the failed rules, in the same order as the backend, so both agree on the first error. */
export function passwordIssues(value: string): PasswordIssue[] {
  const issues: PasswordIssue[] = [];
  const bytes = new TextEncoder().encode(value).length;
  if ([...value].length < PASSWORD_MIN_LENGTH) issues.push("min_length");
  if (bytes > PASSWORD_MAX_BYTES) issues.push("max_bytes");
  if (!UPPER.test(value)) issues.push("uppercase");
  if (!LOWER.test(value)) issues.push("lowercase");
  if (!DIGIT.test(value)) issues.push("digit");
  if (!SPECIAL.test(value)) issues.push("special");
  if (WHITESPACE.test(value)) issues.push("whitespace");
  return issues;
}

/** Human-readable summary used under password fields. */
export const PASSWORD_POLICY_SUMMARY =
  "at least 8 characters with an uppercase and a lowercase letter, a digit and a special character";
