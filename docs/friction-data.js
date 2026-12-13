"use strict";

// Calculation and validation for `aops usage --friction --days N --json` (aops v0.6.1).
// Classic script, no dependencies. Labels are untrusted text: insert them with textContent.
const frictionData = (() => {
  const MAX_BYTES = 2 * 1024 * 1024;
  const MAX_GROUPS = 2000;
  const KEYS = [
    "operator", "task_type", "issue", "attempts", "runs", "runs_with_later_ok",
    "attempt_seconds", "total_list_cost_usd", "list_cost_reported_attempts", "reported_list_cost_usd",
  ];
  const LABELS = KEYS.slice(0, 3);
  const COUNT_KEYS = new Set(["attempts", "runs", "runs_with_later_ok", "list_cost_reported_attempts"]);
  const WHOLE_NUMBER = /^(?:0|[1-9]\d*)$/;
  // usage_friction skips successful and fallback records, so neither can be a failure issue.
  const NOT_FAILURES = new Set(["ok", "fallback"]);
  // Control, format (bidi, zero width), lone surrogate and line separator characters.
  const UNSAFE_TEXT = /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u;

  class FrictionDataError extends Error {
    constructor(message) {
      super(message);
      this.name = "FrictionDataError";
    }
  }

  const isCount = value => Number.isSafeInteger(value) && !Object.is(value, -0) && value >= 0;
  const isAmount = value => Number.isFinite(value) && !Object.is(value, -0) && value >= 0;
  const isLabel = value => typeof value === "string" && value.trim() !== "" && !UNSAFE_TEXT.test(value);

  // Adds smallest first, so the result does not depend on row order. Infinity means the sum overflowed.
  const sum = values => Array.from(values).sort((a, b) => a - b).reduce((total, value) => total + value, 0);

  // Returns a fixed reason string. Never include input values in it.
  function groupProblem(row) {
    if (row === null || typeof row !== "object" || Array.isArray(row)) return "is not an object";
    const keys = Object.keys(row);
    if (keys.length !== KEYS.length || !KEYS.every(key => Object.hasOwn(row, key))) {
      return "does not have exactly the expected fields";
    }
    if (!LABELS.every(key => isLabel(row[key]))) return "has an empty, unsafe or non-text label";
    if (NOT_FAILURES.has(row.issue)) return "has an issue that is not a failure";

    const { attempts, runs, runs_with_later_ok: later, list_cost_reported_attempts: receipts,
      attempt_seconds: seconds, reported_list_cost_usd: reported, total_list_cost_usd: total } = row;
    if (![attempts, runs, later, receipts].every(isCount) || attempts < 1) return "has an invalid count";
    if (!(later <= runs && runs <= attempts && receipts <= attempts)) return "has contradictory counts";
    if (!isAmount(seconds)) return "has an invalid duration";
    if (![reported, total].every(value => value === null || isAmount(value))) return "has an invalid price";
    if (receipts === 0 && reported !== null) return "has a price without receipts";
    // The CLI prints a total only when every attempt has a receipt, and then it equals the reported sum.
    if (total !== (receipts === attempts ? reported : null)) return "has contradictory prices";
    return null;
  }

  function parse(text) {
    if (typeof text !== "string") throw new FrictionDataError("Input must be text.");
    if (text.length > MAX_BYTES || new TextEncoder().encode(text).length > MAX_BYTES) {
      throw new FrictionDataError("Input is larger than 2 MiB.");
    }
    let rows;
    let fractional = false;
    try {
      // JSON.parse rounds 1.0000000000000001 to 1, so counts are also checked against their source text.
      // Runtimes without source text access rely on isCount alone.
      rows = JSON.parse(text, (key, value, context) => {
        if (COUNT_KEYS.has(key) && typeof value === "number" && typeof context?.source === "string"
          && !WHOLE_NUMBER.test(context.source)) fractional = true;
        return value;
      });
    } catch {
      throw new FrictionDataError("Input is not valid JSON.");
    }
    if (fractional) throw new FrictionDataError("Input has a count that is not a whole number.");
    if (!Array.isArray(rows)) throw new FrictionDataError("Input must be a JSON array of friction groups.");
    if (rows.length > MAX_GROUPS) throw new FrictionDataError("Input has more than 2000 groups.");

    const seen = new Set();
    rows.forEach((row, index) => {
      const problem = groupProblem(row);
      if (problem) throw new FrictionDataError(`Group ${index + 1} ${problem}.`);
      const id = JSON.stringify(LABELS.map(key => row[key]));
      if (seen.has(id)) throw new FrictionDataError(`Group ${index + 1} repeats an earlier operator, task type and issue.`);
      seen.add(id);
    });
    const { attempts, seconds } = summarize(rows);
    if (!Number.isSafeInteger(attempts) || !Number.isFinite(seconds)) {
      throw new FrictionDataError("Totals are too large to add up.");
    }
    return rows;
  }

  // Expects rows that parse() accepted. Runs are not summed because one run can appear in several groups.
  function summarize(rows) {
    const attempts = sum(rows.map(row => row.attempts));
    const priced = sum(rows.map(row => row.list_cost_reported_attempts));
    const receipts = rows.filter(row => row.list_cost_reported_attempts > 0);
    const subtotal = sum(receipts.map(row => row.reported_list_cost_usd ?? 0));
    const known = priced > 0 && receipts.every(row => row.reported_list_cost_usd !== null) && Number.isFinite(subtotal);
    const reported = known ? subtotal : null;
    return { attempts, seconds: sum(rows.map(row => row.attempt_seconds)), priced, reported,
      total: priced === attempts ? reported : null };
  }

  const compare = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  const ORDERS = {
    time: () => 0,
    price(a, b) {
      const x = a.reported_list_cost_usd;
      const y = b.reported_list_cost_usd;
      if (x === null || y === null) return (x === null) - (y === null);
      return y - x;
    },
    open(a, b) {
      return (a.runs === 0) - (b.runs === 0) || (b.runs - b.runs_with_later_ok) - (a.runs - a.runs_with_later_ok);
    },
  };

  function rank(rows, by) {
    if (!Object.hasOwn(ORDERS, by)) throw new FrictionDataError("Unknown ranking.");
    const primary = ORDERS[by];
    return Array.from(rows).sort((a, b) => primary(a, b)
      || b.attempt_seconds - a.attempt_seconds
      || compare(a.operator, b.operator)
      || compare(a.task_type, b.task_type)
      || compare(a.issue, b.issue));
  }

  return Object.freeze({ parse, summarize, rank });
})();

if (typeof module !== "undefined" && module.exports) module.exports = frictionData;
