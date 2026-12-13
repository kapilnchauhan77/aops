"use strict";

// Calculation and validation for local aops reports and legacy failure summaries.
// Classic script, no dependencies. Labels are untrusted text: insert them with textContent.
const frictionData = (() => {
  const MAX_BYTES = 2 * 1024 * 1024;
  const MAX_GROUPS = 2000;
  const KEYS = [
    "operator", "task_type", "issue", "attempts", "runs", "runs_with_later_ok",
    "attempt_seconds", "total_list_cost_usd", "list_cost_reported_attempts", "reported_list_cost_usd",
  ];
  const LABELS = KEYS.slice(0, 3);
  const LIMITS = [0, 300, 600, 1200, 1800, 2400, 3600, 5400, 7200];
  const REPORT_KEYS = ["schema", "days", "groups", "replays"];
  const REPLAY_KEYS = ["retry_budget_seconds", "excluded_runs", "groups"];
  const SKIPPED_COUNTS = ["affected_runs", "later_failed_attempts", "later_ok_runs"];
  const SKIPPED_FIELDS = [...SKIPPED_COUNTS, "later_failed_seconds"];
  const REPLAY_GROUP_KEYS = ["task_type", "role", "runs", ...SKIPPED_FIELDS];
  const COUNT_KEYS = new Set([
    "attempts", "runs", "runs_with_later_ok", "list_cost_reported_attempts",
    "days", "retry_budget_seconds", "excluded_runs", ...SKIPPED_COUNTS,
  ]);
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
  const isObject = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const hasFields = (value, keys) => isObject(value) && Object.keys(value).length === keys.length
    && keys.every(key => Object.hasOwn(value, key));

  // Adds smallest first, so the result does not depend on row order. Infinity means the sum overflowed.
  const sum = values => Array.from(values).sort((a, b) => a - b).reduce((total, value) => total + value, 0);

  // Returns a fixed reason string. Never include input values in it.
  function groupProblem(row) {
    if (!isObject(row)) return "is not an object";
    if (!hasFields(row, KEYS)) return "does not have exactly the expected fields";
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

  function readJSON(text) {
    if (typeof text !== "string") throw new FrictionDataError("Input must be text.");
    if (text.length > MAX_BYTES || new TextEncoder().encode(text).length > MAX_BYTES) {
      throw new FrictionDataError("Input is larger than 2 MiB.");
    }
    try {
      return JSON.parse(text);
    } catch {
      throw new FrictionDataError("Input is not valid JSON.");
    }
  }

  // Run after JSON.parse. Check duplicate keys and count spelling before accepting the parsed object.
  // JSON.parse can round a fractional count to an integer and keeps only the last value of duplicate keys.
  function checkFieldTokens(text) {
    const objects = [];
    const structural = /["{}]/g;
    const stringEnd = /["\\]/g;
    const colon = /\s*:\s*/y;
    const numeric = /-?[\d.eE+-]+/y;
    for (let token; (token = structural.exec(text));) {
      if (token[0] === "{") {
        objects.push(new Set());
      } else if (token[0] === "}") {
        objects.pop();
      } else {
        stringEnd.lastIndex = structural.lastIndex;
        while (stringEnd.exec(text)[0] === "\\") stringEnd.lastIndex++;
        structural.lastIndex = stringEnd.lastIndex;
        colon.lastIndex = structural.lastIndex;
        if (!colon.test(text)) continue;

        const key = JSON.parse(text.slice(token.index, structural.lastIndex));
        const fields = objects.at(-1);
        if (fields.has(key)) throw new FrictionDataError("Input repeats a JSON field.");
        fields.add(key);
        numeric.lastIndex = colon.lastIndex;
        const value = COUNT_KEYS.has(key) && numeric.exec(text);
        if (value && !WHOLE_NUMBER.test(value[0])) {
          throw new FrictionDataError("Input has a count that is not a whole number.");
        }
      }
    }
  }

  function checkGroups(rows) {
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
  }

  function parse(text) {
    const groups = readJSON(text);
    checkGroups(groups);
    checkFieldTokens(text);
    return groups;
  }

  function replayGroupProblem(group) {
    if (!hasFields(group, REPLAY_GROUP_KEYS)) return "does not have exactly the expected fields";
    if (!isLabel(group.task_type) || !isLabel(group.role)) return "has an empty, unsafe or non-text label";
    const { runs, affected_runs: affected, later_ok_runs: replies,
      later_failed_attempts: failures, later_failed_seconds: seconds } = group;
    if (![runs, affected, replies, failures].every(isCount) || runs === 0) return "has an invalid count";
    // Each affected run must have at least one skipped failure or reply.
    if (affected > runs || replies > affected || (!affected && failures) || affected - replies > failures) {
      return "has contradictory counts";
    }
    if (!isAmount(seconds) || seconds > Number.MAX_SAFE_INTEGER || (!failures && seconds)) {
      return "has an invalid duration";
    }
    return null;
  }

  function checkReplays(replays) {
    if (!Array.isArray(replays) || replays.length !== LIMITS.length) {
      throw new FrictionDataError("The report must have nine retry comparisons.");
    }
    let previous;
    let exclusions;
    for (const [index, replay] of replays.entries()) {
      const at = `Retry comparison ${index + 1}`;
      if (!hasFields(replay, REPLAY_KEYS) || !Array.isArray(replay.groups) || replay.groups.length > MAX_GROUPS) {
        throw new FrictionDataError(`${at} has invalid fields or groups.`);
      }
      if (replay.retry_budget_seconds !== LIMITS[index]) {
        throw new FrictionDataError("The retry limits are missing or out of order.");
      }
      if (!isCount(replay.excluded_runs) || (previous && replay.excluded_runs !== exclusions)) {
        throw new FrictionDataError("The retry comparisons have invalid or different exclusion counts.");
      }
      exclusions = replay.excluded_runs;

      const current = new Map();
      for (const [groupIndex, group] of replay.groups.entries()) {
        const problem = replayGroupProblem(group);
        if (problem) throw new FrictionDataError(`${at}, group ${groupIndex + 1} ${problem}.`);
        const id = JSON.stringify([group.task_type, group.role]);
        if (current.has(id)) throw new FrictionDataError(`${at} repeats a task and role.`);
        current.set(id, group);
        if (!previous) continue;
        const earlier = previous.get(id);
        if (!earlier || earlier.runs !== group.runs) {
          throw new FrictionDataError("Run counts by task and role must match at each retry limit.");
        }
        if (SKIPPED_FIELDS.some(key => group[key] > earlier[key])) {
          throw new FrictionDataError("A higher retry limit cannot skip more runs, replies, failures or time.");
        }
      }
      if (previous && current.size !== previous.size) {
        throw new FrictionDataError("Each retry comparison must have the same tasks and roles.");
      }
      const totals = ["runs", ...SKIPPED_COUNTS].map(key => sum(replay.groups.map(group => group[key])));
      const seconds = sum(replay.groups.map(group => group.later_failed_seconds));
      if (![...totals, totals[0] + exclusions].every(isCount) || seconds > Number.MAX_SAFE_INTEGER) {
        throw new FrictionDataError("Retry totals are too large to add up.");
      }
      previous = current;
    }
  }

  function parseReport(text) {
    const data = readJSON(text);
    if (Array.isArray(data)) {
      checkGroups(data);
    } else {
      if (!hasFields(data, REPORT_KEYS) || data.schema !== "aops.report.v1") {
        throw new FrictionDataError("Expected a supported aops report or a legacy failure summary.");
      }
      if (!isCount(data.days) || data.days < 1 || data.days > 36500) {
        throw new FrictionDataError("The report has an invalid day count.");
      }
      checkGroups(data.groups);
      checkReplays(data.replays);
    }
    checkFieldTokens(text);
    return data;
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

  return Object.freeze({ MAX_BYTES, FrictionDataError, parse, parseReport, summarize, rank });
})();

if (typeof module !== "undefined" && module.exports) module.exports = frictionData;
