import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { connectRecall } from "../examples/recall.mjs";

const args = JSON.parse(readFileSync(0, "utf8"));
const disabled = await connectRecall(process.argv[2]);
const api = await connectRecall(process.argv[3]);
const { consent, ...local } = args;
await assert.rejects(disabled.consult(args), { code: "consult_disabled" });
await assert.rejects(api.consult(local), { code: "invalid_consult" });
await assert.rejects(api.consult({ ...args, query: "仅本地" }), { code: "invalid_consult" });
await assert.rejects(api.ask(args), { code: "invalid_ask" });
assert.deepEqual((await api.ask(local)).sources, []);
assert.equal((await api.consult(args)).sources[0].branch, args.branch);
