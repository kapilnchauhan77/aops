"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const SOURCE = path.join(__dirname, "..", "docs", "friction-data.js");
const frictionData = require(SOURCE);
const MARKER = "zq-private-marker";
const MAX_BYTES = 2 * 1024 * 1024;

// Synthetic group with a receipt for every attempt.
const group = (overrides = {}) => ({
  operator: "alpha", task_type: "build", issue: "quota", attempts: 3, runs: 2, runs_with_later_ok: 1,
  attempt_seconds: 7.5, total_list_cost_usd: 0.75, list_cost_reported_attempts: 3,
  reported_list_cost_usd: 0.75, ...overrides,
});
const unpriced = (overrides = {}) => group({
  total_list_cost_usd: null, list_cost_reported_attempts: 0, reported_list_cost_usd: null, ...overrides,
});
const partial = (overrides = {}) => group({
  total_list_cost_usd: null, list_cost_reported_attempts: 2, reported_list_cost_usd: 0.5, ...overrides,
});
const json = (...rows) => JSON.stringify(rows);
// Fixtures for summarize and rank go through parse, so an impossible group fails the test.
const valid = (...rows) => frictionData.parse(json(...rows));
// Writes a number that JSON.stringify cannot produce, such as 1e999 or -0.
const withRaw = (key, raw, base = group()) => `[${JSON.stringify({ ...base, [key]: "__RAW__" }).replace('"__RAW__"', raw)}]`;

const isSafeError = error => error instanceof Error && error.name === "FrictionDataError"
  && !error.message.includes(MARKER) && !/\d{4,}/.test(error.message.replace(/2000|2 MiB/g, ""));
const rejects = text => assert.throws(() => frictionData.parse(text), isSafeError);

const limits = [0, 300, 600, 1200, 1800, 2400, 3600, 5400, 7200];
const replayGroup = (overrides = {}) => ({
  task_type: "build", role: "build", runs: 5, affected_runs: 0,
  later_failed_attempts: 0, later_ok_runs: 0, later_failed_seconds: 0, ...overrides,
});
const report = () => ({
  schema: "aops.report.v1", days: 2, groups: [group()],
  replays: limits.map(retry_budget_seconds => ({
    retry_budget_seconds, excluded_runs: 1,
    groups: [replayGroup(retry_budget_seconds === 0 ? {
      affected_runs: 1, later_failed_attempts: 1, later_ok_runs: 1, later_failed_seconds: 4.5,
    } : {})],
  })),
});
const openReport = data => frictionData.parseReport(JSON.stringify(data));
const rejectsReport = edit => {
  const data = report();
  edit(data);
  assert.throws(() => openReport(data), isSafeError);
};

test("opens a combined file with its failure groups and all nine replay results", () => {
  const data = report();
  for (const replay of data.replays) replay.groups.push(replayGroup({ role: "review", runs: 2 }));
  data.replays[1].groups.reverse();
  assert.deepEqual(openReport(data), data);
  assert.throws(() => frictionData.parse(JSON.stringify(data)), isSafeError);
});

test("opens a legacy array and a combined report without failures", () => {
  assert.deepEqual(openReport([group()]), [group()]);
  assert.deepEqual(openReport([]), []);
  const data = report();
  data.groups = [];
  data.replays[0].groups = [replayGroup()];
  assert.deepEqual(openReport(data), data);
  for (const replay of data.replays) replay.groups = [];
  assert.deepEqual(openReport(data), data);
});

test("requires a supported schema, exact report fields and a day count from 1 through 36500", () => {
  for (const days of [1, 7, 36500]) assert.equal(openReport({ ...report(), days }).days, days);
  for (const days of [0, -1, 1.5, 36501, null, "7"]) rejectsReport(data => { data.days = days; });
  for (const key of Object.keys(report())) rejectsReport(data => { delete data[key]; });
  rejectsReport(data => { data.schema = MARKER; });
  rejectsReport(data => { data[MARKER] = MARKER; });
  rejectsReport(data => { data.groups = {}; });
  rejectsReport(data => { data.groups[0].attempts = 0; });
  rejectsReport(data => { data.groups.push(data.groups[0]); });
  rejectsReport(data => { data.groups[0].run_id = MARKER; });
});

test("requires every threshold in order with a consistent exclusion count", () => {
  rejectsReport(data => { data.replays = null; });
  rejectsReport(data => { data.replays.pop(); });
  rejectsReport(data => { data.replays.push(data.replays[0]); });
  rejectsReport(data => { data.replays.reverse(); });
  rejectsReport(data => { data.replays[0].retry_budget_seconds = 60; });
  rejectsReport(data => { data.replays[1].retry_budget_seconds = 0; });
  rejectsReport(data => { data.replays[0].excluded_runs = "1"; });
  rejectsReport(data => { data.replays[0].excluded_runs = 2; });
  rejectsReport(data => { data.replays[0].groups = null; });
  rejectsReport(data => { data.replays[0].attempts = MARKER; });
  rejectsReport(data => { delete data.replays[0].excluded_runs; });
});

test("checks replay labels, counts and seconds without echoing rejected fields", () => {
  const editGroup = changes => rejectsReport(data => { Object.assign(data.replays[0].groups[0], changes); });
  editGroup({ role: 3 });
  editGroup({ role: " " });
  editGroup({ task_type: MARKER + "\u202e" });
  editGroup({ run_id: MARKER });
  for (const key of Object.keys(replayGroup())) rejectsReport(data => { delete data.replays[0].groups[0][key]; });
  editGroup({ runs: 0 });
  editGroup({ affected_runs: 6 });
  editGroup({ affected_runs: 3, later_failed_attempts: 1, later_ok_runs: 1 });
  editGroup({ affected_runs: 0, later_ok_runs: 0 });
  editGroup({ later_ok_runs: 2 });
  editGroup({ later_failed_attempts: 0 });
  editGroup({ later_failed_attempts: 1.5 });
  editGroup({ later_failed_seconds: -0.01 });
  editGroup({ later_failed_seconds: "4.5" });
  const data = report();
  for (const replay of data.replays) replay.groups[0].task_type = "<b>Build</b> café";
  assert.equal(openReport(data).replays[0].groups[0].task_type, "<b>Build</b> café");
  data.replays[0].groups[0].later_failed_seconds = 0;
  assert.deepEqual(openReport(data), data);
});

test("rejects mixes of task and role groups or counts from different thresholds", () => {
  rejectsReport(data => { data.replays[3].groups.push(data.replays[3].groups[0]); });
  rejectsReport(data => { data.replays[3].groups.pop(); });
  rejectsReport(data => { data.replays[3].groups[0].role = MARKER; });
  rejectsReport(data => { data.replays[3].groups[0].runs++; });
  for (const field of ["affected_runs", "later_failed_attempts", "later_ok_runs", "later_failed_seconds"]) {
    rejectsReport(data => {
      const first = data.replays[0].groups[0];
      Object.assign(data.replays[1].groups[0], first, { [field]: first[field] + 1 });
    });
  }
});

test("rejects unsafe combined totals and enforces the import byte limit", () => {
  rejectsReport(data => { data.replays[0].groups[0].later_failed_seconds = Number.MAX_VALUE; });
  rejectsReport(data => {
    data.replays[0].groups[0].later_failed_seconds = Number.MAX_SAFE_INTEGER;
    data.replays[0].groups.push(replayGroup({
      task_type: "test", affected_runs: 1, later_failed_attempts: 1, later_failed_seconds: 1,
    }));
  });
  rejectsReport(data => {
    for (const replay of data.replays) replay.groups[0].runs = Number.MAX_SAFE_INTEGER;
  });
  rejectsReport(data => {
    data.replays[0].groups[0].later_failed_attempts = Number.MAX_SAFE_INTEGER;
    data.replays[0].groups.push(replayGroup({ task_type: "test", affected_runs: 1, later_failed_attempts: 1 }));
  });
  const text = JSON.stringify(report());
  assert.doesNotThrow(() => frictionData.parseReport(text.padEnd(MAX_BYTES)));
  assert.throws(() => frictionData.parseReport(text + "é".repeat(MAX_BYTES / 2)), isSafeError);
});

test("checks count lexemes throughout a combined file", () => {
  const text = JSON.stringify(report());
  for (const [integer, invalid] of [
    ['"days":2', '"days":2e0'],
    ['"excluded_runs":1', '"excluded_runs":1.0000000000000001'],
    ['"retry_budget_seconds":0', '"retry_budget_seconds":-0'],
    ['"attempts":3', '"attempts":3.0'],
    ['"runs":5', '"runs":5e0'],
    ['"affected_runs":1', '"affected_runs":1.0'],
    ['"later_failed_attempts":1', '"later_failed_attempts":1e0'],
    ['"later_ok_runs":1', '"later_ok_runs":1.0000000000000001'],
    ['"later_failed_seconds":4.5', '"later_failed_seconds":1e999'],
  ]) assert.throws(() => frictionData.parseReport(text.replace(integer, invalid)), isSafeError);
});

test("rejects duplicate JSON fields even when the last value would pass", () => {
  const text = JSON.stringify(report());
  const duplicate = text.replace('"days":2', '"days":99,"d\\u0061ys":2');
  assert.throws(() => frictionData.parseReport(duplicate), isSafeError);
  const overwritten = text.replace('"role":"build"', `"role":{"run_id":"${MARKER}"},"role":"build"`);
  assert.throws(() => frictionData.parseReport(overwritten), isSafeError);
  const data = report();
  data.groups[0].operator = 'quote "days":2.0, slash \\ and {braces}';
  assert.deepEqual(openReport(data), data);
});

test("accepts an empty array and returns it", () => {
  assert.deepEqual(frictionData.parse("[]"), []);
  assert.deepEqual(frictionData.parse(" \n[ ]\n"), []);
});

test("returns valid groups without changing them", () => {
  const rows = [
    group(),
    partial({ issue: "timeout" }),
    unpriced({ issue: "auth", attempt_seconds: 0, runs: 0, runs_with_later_ok: 0 }),
    group({ issue: "free", total_list_cost_usd: 0, reported_list_cost_usd: 0 }),
    group({ issue: "overflow", total_list_cost_usd: null, reported_list_cost_usd: null }),
    partial({ issue: "overflow_partial", reported_list_cost_usd: null }),
  ];
  const text = JSON.stringify(rows);
  const parsed = frictionData.parse(text);
  assert.deepEqual(parsed, rows);
  assert.equal(JSON.stringify(parsed), text);
});

test("accepts keys in any order and integer durations", () => {
  const reversed = Object.fromEntries(Object.entries(unpriced({ attempt_seconds: 4 })).reverse());
  assert.equal(frictionData.parse(JSON.stringify([reversed]))[0].attempt_seconds, 4);
});

test("rejects input that is not JSON or not an array", () => {
  for (const text of ["", "not json", "[", `[${MARKER}]`, "{}", "null", "1", '"[]"', "NaN", "[NaN]", "[1,]",
    `{"${MARKER}":1}`, "﻿[]"]) {
    rejects(text);
  }
  for (const value of [undefined, null, 5, [], {}, Buffer.from("[]")]) rejects(value);
});

test("rejects raw ledger lines and rows", () => {
  const ledger = JSON.stringify({ ts: "2026-01-01T00:00:00+00:00", operator: "alpha", task_type: "build",
    outcome: "error", duration_s: 2, run_id: MARKER, reason: MARKER });
  rejects(`${ledger}\n${ledger}\n`);
  rejects(`[${ledger}]`);
  rejects(JSON.stringify({ rows: [group()] }));
});

test("rejects rows that are not objects", () => {
  for (const row of [null, 1, "text", true, [], [group()]]) rejects(JSON.stringify([row]));
  rejects(`[${JSON.stringify(group())},null]`);
});

test("rejects extra and missing keys", () => {
  rejects(json({ ...group(), [MARKER]: 1 }));
  rejects(json({ ...group(), run_id: "abc" }));
  rejects(json({ ...group(), model: "x" }));
  for (const key of Object.keys(group())) {
    const row = group();
    delete row[key];
    rejects(json(row));
    rejects(json({ ...row, [MARKER]: 1 }));
  }
  rejects('[{"__proto__":{"attempts":1}}]');
});

test("rejects labels that are empty, unsafe or not text", () => {
  for (const key of ["operator", "task_type", "issue"]) {
    for (const value of ["", null, 7, [], {}, `${MARKER}\u0000`, `${MARKER}\n`, `${MARKER}\t`, "a\u001Bb", "a\u007Fb",
      "a\u0085b", "a‮b", "a​b", "a b", "a b", "a﻿b", "a\uD800b", "a\uDC00"]) {
      rejects(json(group({ [key]: value })));
    }
  }
  for (const key of ["operator", "task_type", "issue"]) {
    for (const value of [" ", "   ", "\u00a0", "\u2003", "\u3000", " \u00a0 "]) {
      rejects(json(group({ [key]: value })));
    }
  }
  assert.equal(frictionData.parse(json(group({ operator: "<img src=x onerror=alert(1)> é 名前" })))[0].operator,
    "<img src=x onerror=alert(1)> é 名前");
});

test("rejects issues that usage_friction never emits", () => {
  for (const issue of ["ok", "fallback"]) {
    rejects(json(group({ issue, attempts: 1, runs: 1, runs_with_later_ok: 0, list_cost_reported_attempts: 1,
      reported_list_cost_usd: 0.25, total_list_cost_usd: 0.25 })));
  }
  assert.equal(frictionData.parse(json(group({ issue: "ok_but_slow" }), group({ issue: "Fallback" }))).length, 2);
});

test("rejects duplicate operator, task type and issue", () => {
  rejects(json(group(), group({ attempts: 9 })));
  rejects(json(group({ issue: "a" }), group({ issue: "b" }), group({ issue: "a" })));
  const rows = [group(), group({ operator: "beta" }), group({ task_type: "docs" }), group({ issue: "timeout" })];
  assert.equal(frictionData.parse(JSON.stringify(rows)).length, 4);
  // Joining labels with a separator must not make different triples collide.
  assert.equal(frictionData.parse(json(group({ operator: "a b", task_type: "c" }),
    group({ operator: "a", task_type: "b c" }))).length, 2);
});

test("rejects invalid counts", () => {
  for (const key of ["attempts", "runs", "runs_with_later_ok", "list_cost_reported_attempts"]) {
    for (const value of [-1, 1.5, "3", null, true, [3], 2 ** 53, 1e20]) {
      rejects(json(group({ [key]: value })));
    }
    rejects(withRaw(key, "-0"));
    rejects(withRaw(key, "1e999"));
  }
  rejects(json(group({ attempts: 0 })));
  rejects(json(unpriced({ attempts: 0, runs: 0, runs_with_later_ok: 0 })));
  rejects('[{"attempts":1}]');
});

test("rejects fractional counts that JSON.parse rounds to whole numbers", () => {
  for (const key of ["attempts", "runs", "runs_with_later_ok", "list_cost_reported_attempts"]) {
    for (const raw of ["1.0000000000000001", "3.0", "3e0", "3E0"]) {
      const sample = key === "list_cost_reported_attempts" ? partial({ attempts: 4 }) :
        unpriced({ attempts: 3, runs: key === "attempts" ? 1 : 3 });
      // The equivalent integer must pass, so a conflicting run or price count cannot mask this bug.
      assert.doesNotThrow(() => frictionData.parse(withRaw(key, String(Number(raw)), sample)));
      rejects(withRaw(key, raw, sample));
    }
  }
  // Durations and prices may still be fractional.
  assert.equal(frictionData.parse(withRaw("attempt_seconds", "7.0"))[0].attempt_seconds, 7);
});

test("accepts counts up to the safe integer limit", () => {
  const big = Number.MAX_SAFE_INTEGER;
  const rows = frictionData.parse(json(unpriced({ attempts: big, runs: big, runs_with_later_ok: big })));
  assert.equal(rows[0].attempts, big);
});

test("rejects contradictory counts", () => {
  rejects(json(group({ runs: 4 })));
  rejects(json(group({ runs: 2, runs_with_later_ok: 3 })));
  rejects(json(group({ attempts: 1, runs: 2, runs_with_later_ok: 0 })));
  rejects(json(group({ list_cost_reported_attempts: 4 })));
  assert.equal(frictionData.parse(json(group({ runs: 3 })))[0].runs, 3);
  assert.equal(frictionData.parse(json(group({ runs: 2, runs_with_later_ok: 2 })))[0].runs_with_later_ok, 2);
  // Failures without a run id add attempts but no runs.
  assert.equal(frictionData.parse(json(unpriced({ runs: 0, runs_with_later_ok: 0 })))[0].runs, 0);
});

test("rejects invalid durations", () => {
  for (const value of [-0.001, "7", null, true, [], {}]) rejects(json(group({ attempt_seconds: value })));
  for (const raw of ["1e999", "-1e999", "-0", "-1"]) rejects(withRaw("attempt_seconds", raw));
  assert.equal(frictionData.parse(json(group({ attempt_seconds: 0 })))[0].attempt_seconds, 0);
  assert.equal(frictionData.parse(withRaw("attempt_seconds", "1.7976931348623157e308"))[0].attempt_seconds,
    Number.MAX_VALUE);
});

test("rejects invalid prices", () => {
  for (const key of ["total_list_cost_usd", "reported_list_cost_usd"]) {
    for (const value of [-0.01, "0.5", true, [], {}]) rejects(json(group({ [key]: value })));
    for (const raw of ["1e999", "-1e999", "-0"]) rejects(withRaw(key, raw));
  }
});

test("rejects prices that contradict receipt coverage", () => {
  // Zero receipts means both prices are null. Zero USD is a real price only with a receipt.
  rejects(json(unpriced({ reported_list_cost_usd: 0 })));
  rejects(json(unpriced({ total_list_cost_usd: 0 })));
  rejects(json(unpriced({ reported_list_cost_usd: 1, total_list_cost_usd: 1 })));
  // A total needs a receipt for every attempt and must equal the reported sum.
  rejects(json(partial({ total_list_cost_usd: 0.5 })));
  rejects(json(group({ total_list_cost_usd: 0.76 })));
  rejects(json(group({ total_list_cost_usd: null })));
  rejects(json(group({ total_list_cost_usd: 1, reported_list_cost_usd: null })));
});

test("accepts partial, zero, unpriced and overflow pricing", () => {
  const rows = frictionData.parse(json(
    partial({ issue: "partial" }),
    group({ issue: "zero", total_list_cost_usd: 0, reported_list_cost_usd: 0 }),
    partial({ issue: "zero_partial", reported_list_cost_usd: 0 }),
    unpriced({ issue: "none" }),
    group({ issue: "overflow", total_list_cost_usd: null, reported_list_cost_usd: null }),
    partial({ issue: "partial_overflow", reported_list_cost_usd: null }),
  ));
  assert.equal(rows.length, 6);
});

test("rejects totals that cannot be added up", () => {
  const half = 2 ** 52 + 1;
  rejects(json(unpriced({ issue: "a", attempts: half, runs: 0, runs_with_later_ok: 0 }),
    unpriced({ issue: "b", attempts: half, runs: 0, runs_with_later_ok: 0 })));
  rejects(json(unpriced({ issue: "a", attempt_seconds: 1e308 }), unpriced({ issue: "b", attempt_seconds: 1e308 })));
});

test("enforces the size limits", () => {
  assert.deepEqual(frictionData.parse("[]" + " ".repeat(MAX_BYTES - 2)), []);
  assert.throws(() => frictionData.parse("[]" + " ".repeat(MAX_BYTES - 1)), /larger than 2 MiB/);
  // Two bytes per character puts this label over the limit while its length stays under it.
  const wide = "é".repeat(MAX_BYTES / 2 - 200);
  assert.ok(wide.length < MAX_BYTES);
  assert.equal(frictionData.parse(json(group({ operator: wide }))).length, 1);
  assert.throws(() => frictionData.parse(json(group({ operator: wide + "é".repeat(200) }))), /larger than 2 MiB/);
  assert.throws(() => frictionData.parse(`[${"[".repeat(MAX_BYTES / 2)}`), isSafeError);

  const many = count => json(...Array.from({ length: count }, (_, i) => group({ issue: `issue-${i}` })));
  assert.equal(frictionData.parse(many(2000)).length, 2000);
  assert.throws(() => frictionData.parse(many(2001)), /more than 2000 groups/);
});

test("error messages never echo input", () => {
  const bad = [
    `{"${MARKER}": `,
    json({ ...group(), [MARKER]: MARKER }),
    json(group({ operator: `${MARKER}\u0000` })),
    json(group({ operator: MARKER }), group({ operator: MARKER })),
    json(group({ operator: MARKER, runs: 99 })),
    json(group({ operator: MARKER, total_list_cost_usd: 123456789 })),
    json(group({ operator: MARKER, attempt_seconds: MARKER })),
    json(group({ operator: MARKER, issue: [MARKER] })),
    `[{"operator":"${MARKER}"}]`,
  ];
  for (const text of bad) {
    assert.throws(() => frictionData.parse(text), error => {
      assert.ok(isSafeError(error), error.message);
      assert.doesNotMatch(error.message, /alpha|build|quota/);
      return true;
    });
  }
});

test("summarize returns only totals and does not mutate rows", () => {
  const rows = Object.freeze([
    Object.freeze(group({ issue: "a", attempts: 3, attempt_seconds: 7.5, runs: 3, reported_list_cost_usd: 0.75, total_list_cost_usd: 0.75 })),
    Object.freeze(group({ issue: "b", attempts: 1, attempt_seconds: 2, runs: 1, runs_with_later_ok: 0, list_cost_reported_attempts: 1, reported_list_cost_usd: 0.25, total_list_cost_usd: 0.25 })),
  ]);
  const summary = frictionData.summarize(valid(...rows));
  assert.deepEqual(summary, { attempts: 4, seconds: 9.5, priced: 4, reported: 1, total: 1 });
  assert.deepEqual(Object.keys(summary), ["attempts", "seconds", "priced", "reported", "total"]);
});

test("summarize handles an empty list", () => {
  assert.deepEqual(frictionData.summarize([]),
    { attempts: 0, seconds: 0, priced: 0, reported: null, total: null });
});

test("summarize keeps absent coverage out of the price", () => {
  const none = frictionData.summarize(valid(unpriced({ attempts: 2, attempt_seconds: 3 })));
  assert.deepEqual(none, { attempts: 2, seconds: 3, priced: 0, reported: null, total: null });

  const some = frictionData.summarize(valid(partial({ issue: "a", attempts: 4 }), unpriced({ issue: "b", attempts: 2 })));
  assert.deepEqual(some, { attempts: 6, seconds: 15, priced: 2, reported: 0.5, total: null });
});

test("summarize counts real zero receipts as priced", () => {
  const free = group({ total_list_cost_usd: 0, reported_list_cost_usd: 0 });
  assert.deepEqual(frictionData.summarize(valid(free)),
    { attempts: 3, seconds: 7.5, priced: 3, reported: 0, total: 0 });
  assert.deepEqual(frictionData.summarize(valid(free, unpriced({ issue: "b", attempts: 1, runs: 1, runs_with_later_ok: 0 }))),
    { attempts: 4, seconds: 15, priced: 3, reported: 0, total: null });
  const zeroPartial = partial({ reported_list_cost_usd: 0 });
  assert.deepEqual(frictionData.summarize(valid(zeroPartial)),
    { attempts: 3, seconds: 7.5, priced: 2, reported: 0, total: null });
});

test("summarize returns null for an overflowed amount", () => {
  const overflow = group({ issue: "o", total_list_cost_usd: null, reported_list_cost_usd: null });
  assert.deepEqual(frictionData.summarize(valid(overflow)),
    { attempts: 3, seconds: 7.5, priced: 3, reported: null, total: null });
  assert.equal(frictionData.summarize(valid(overflow, group({ issue: "k" }))).reported, null);
  assert.equal(frictionData.summarize(valid(overflow, group({ issue: "k" }))).total, null);

  const huge = [group({ issue: "a", reported_list_cost_usd: 1e308, total_list_cost_usd: 1e308 }),
    group({ issue: "b", reported_list_cost_usd: 1e308, total_list_cost_usd: 1e308 })];
  const summary = frictionData.summarize(valid(...huge));
  assert.equal(summary.reported, null);
  assert.equal(summary.total, null);
  assert.equal(summary.priced, 6);
});

test("summarize overflows the same way in every row order", () => {
  const priced = (issue, amount) => group({ issue, reported_list_cost_usd: amount, total_list_cost_usd: amount });
  const rows = [priced("max", Number.MAX_VALUE), priced("a", 2 ** 969), priced("b", 2 ** 969)];
  const orders = [[0, 1, 2], [0, 2, 1], [1, 0, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0]];
  for (const order of orders) {
    const summary = frictionData.summarize(valid(...order.map(i => rows[i])));
    assert.equal(summary.reported, null, order.join());
    assert.equal(summary.total, null, order.join());
    assert.equal(summary.priced, 9);
  }
  // A sum that fits gives the same number in every order.
  const small = [0.1, 0.2, 0.3, 1e-9].map((amount, i) => priced(`s${i}`, amount));
  const expected = frictionData.summarize(valid(...small)).reported;
  assert.ok(Number.isFinite(expected));
  assert.equal(frictionData.summarize(valid(...small.slice().reverse())).reported, expected);
  assert.equal(frictionData.summarize(valid(small[2], small[0], small[3], small[1])).reported, expected);
});

test("summarize does not sum runs across groups", () => {
  const summary = frictionData.summarize(valid(group({ issue: "a", runs: 2 }), group({ issue: "b", runs: 2 })));
  assert.ok(!("runs" in summary));
});

const ids = rows => rows.map(row => row.issue);

test("rank by time sorts by attempt seconds, then labels", () => {
  const rows = [
    group({ operator: "b", issue: "x", attempt_seconds: 5 }),
    group({ operator: "a", task_type: "z", issue: "x", attempt_seconds: 5 }),
    group({ operator: "a", task_type: "y", issue: "y", attempt_seconds: 5 }),
    group({ operator: "a", task_type: "y", issue: "x", attempt_seconds: 5 }),
    group({ operator: "c", issue: "slow", attempt_seconds: 50 }),
    group({ operator: "c", issue: "fast", attempt_seconds: 0 }),
  ];
  const ranked = frictionData.rank(valid(...rows), "time");
  assert.deepEqual(ranked.map(row => [row.operator, row.task_type, row.issue]), [
    ["c", "build", "slow"], ["a", "y", "x"], ["a", "y", "y"], ["a", "z", "x"], ["b", "build", "x"],
    ["c", "build", "fast"],
  ]);
});

test("rank by price puts unknowns last, even after zero", () => {
  const rows = [
    unpriced({ issue: "none", attempt_seconds: 90 }),
    group({ issue: "zero", reported_list_cost_usd: 0, total_list_cost_usd: 0, attempt_seconds: 1 }),
    group({ issue: "overflow", reported_list_cost_usd: null, total_list_cost_usd: null, attempt_seconds: 80 }),
    partial({ issue: "small", reported_list_cost_usd: 0.1, attempt_seconds: 2 }),
    group({ issue: "big", reported_list_cost_usd: 2, total_list_cost_usd: 2, attempt_seconds: 3 }),
    group({ issue: "big_tie", reported_list_cost_usd: 2, total_list_cost_usd: 2, attempt_seconds: 4 }),
  ];
  assert.deepEqual(ids(frictionData.rank(valid(...rows), "price")),
    ["big_tie", "big", "small", "zero", "none", "overflow"]);
});

test("rank by open puts groups without tracked runs last", () => {
  const rows = [
    group({ issue: "untracked", runs: 0, runs_with_later_ok: 0, attempt_seconds: 99 }),
    group({ issue: "resolved", runs: 2, runs_with_later_ok: 2, attempt_seconds: 50 }),
    group({ issue: "three", runs: 3, runs_with_later_ok: 0, attempt_seconds: 1 }),
    group({ issue: "two_fast", runs: 3, runs_with_later_ok: 1, attempt_seconds: 1 }),
    group({ issue: "two_slow", attempts: 4, list_cost_reported_attempts: 4, runs: 4, runs_with_later_ok: 2, attempt_seconds: 9 }),
  ];
  assert.deepEqual(ids(frictionData.rank(valid(...rows), "open")),
    ["three", "two_slow", "two_fast", "resolved", "untracked"]);
});

test("rank returns a new array of the same row objects", () => {
  const rows = Object.freeze(valid(group({ issue: "a", attempt_seconds: 1 }), group({ issue: "b", attempt_seconds: 2 })));
  const before = rows.slice();
  for (const by of ["time", "price", "open"]) {
    const ranked = frictionData.rank(rows, by);
    assert.notEqual(ranked, rows);
    assert.equal(ranked.length, 2);
    for (const row of ranked) assert.ok(rows.includes(row));
  }
  assert.deepEqual(rows, before);
  assert.deepEqual(frictionData.rank([], "time"), []);
  assert.equal(frictionData.rank(rows, "time")[0], rows[1]);
});

test("rank rejects unknown orders without echoing them", () => {
  for (const by of [undefined, null, "", "cost", "TIME", "toString", "__proto__", MARKER]) {
    assert.throws(() => frictionData.rank([], by), isSafeError);
  }
});

test("loads as a classic script without module support and stays frozen", () => {
  const code = fs.readFileSync(SOURCE, "utf8");
  const sandbox = vm.createContext({ TextEncoder });
  const result = vm.runInContext(`${code}\n;[typeof frictionData, Object.isFrozen(frictionData), ` +
    "frictionData.parse('[]').length, typeof module, typeof require, typeof fetch];", sandbox);
  assert.deepEqual([...result], ["object", true, 0, "undefined", "undefined", "undefined"]);
  assert.doesNotMatch(code, /\b(?:fetch|XMLHttpRequest|WebSocket|import|require|localStorage|eval)\b\s*\(/);
  assert.doesNotMatch(code, /\binnerHTML\b/);
});
