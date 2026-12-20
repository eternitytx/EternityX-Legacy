import assert from "node:assert/strict";
import { connectRecall } from "../examples/recall.mjs";

const api = await connectRecall(process.argv[2]);
const topic = "青枫";
for (const fields of [
  { topic: "" }, { topic: "枫".repeat(81) }, { branch: "树".repeat(121) },
  { focus: "🌱".repeat(201) }, { focus: "token=synthetic" },
  { focus: "/home/demo" }, { focus: "用户：原文" }, { focus: "a\nb" },
  { limit: 13 }, { limit: true }, { budget: 511 }, { budget: 6001 },
  { owner: "other" }, { project: "other" },
]) {
  await assert.rejects(api.handoff({ topic, ...fields }), { code: "invalid_event" });
}
assert.deepEqual((await api.handoff({ topic })).items, []);
const result = await api.handoff({
  topic, branch: "feature/check", focus: "验收", limit: 1, budget: 512,
});
assert.equal(result.items[0].stage, "tested");
assert.equal(result.release, "unknown");
assert.equal(result.extra, 1);
for (const [topic, code] of [
  ["401", "unauthorized"], ["403", "unauthorized"],
  ["404", "handoff_unavailable"], ["405", "handoff_unavailable"],
  ["500", "request_failed"], ["bad", "request_failed"],
  ["truncated", "request_failed"],
]) {
  await assert.rejects(api.handoff({ topic }), { code });
}
