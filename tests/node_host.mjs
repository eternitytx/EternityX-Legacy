import assert from "node:assert/strict";
import { connectRecall } from "../examples/recall.mjs";

const [writer, reader] = await Promise.all(
  process.argv.slice(2).map(connectRecall),
);
assert.equal(reader.grants.access, "read");
assert.equal(writer.grants.access, "write");
const notes = await writer.search("青枫排期");
assert.deepEqual(
  new Set(notes.map((row) => row.client)),
  new Set(["Codex", "Hermes"]),
);
assert.equal((await writer.read(notes[0].id)).revision, notes[0].revision);
assert.match(await writer.beforeTurn("青枫排期"), /青枫排期/);
assert.equal(await reader.beforeTurn("海星九号"), "");
assert.equal(await writer.beforeTurn("密钥：abcdefgh"), "");
assert.equal(await writer.beforeTurn("口令为 `918763`"), "");
const [source] = await writer.search("青枫样本", "library");
assert.match((await writer.read(source.id, "library")).body, /独立资料/);
assert.deepEqual(await reader.search("青枫样本", "library"), []);
await assert.rejects(reader.read(source.id, "library"));
await assert.rejects(writer.read(source.id, "../studio/library"));
const note = {
  title: "独立客户端验收",
  body: "本条由零依赖 Node 示例创建。",
  eventId: "node-draft",
};
await assert.rejects(writer.propose(note));
await assert.rejects(reader.propose({ ...note, confirmed: true }));
const saved = await writer.propose({ ...note, confirmed: true });
assert.equal(saved.scope, "private");
assert.equal(saved.status, "draft");
assert.equal((await writer.propose({ ...note, confirmed: true })).id, saved.id);
console.log(
  "Independent Node harness read two clients and proposed one idempotent private draft.",
);
