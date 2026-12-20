import assert from "node:assert/strict";
import { connectRecall } from "../examples/recall.mjs";

const api = await connectRecall(process.argv[2]);
assert.equal((await api.search("蓝色风车", "images", 1))[0].title, "风车");
assert.deepEqual(await api.search("无结果", "images"), []);
assert.equal((await api.search("长文", "images"))[0].ocr.length, 500);
for (const [query, code] of [["多余", "invalid_image_response"], ["旧版", "image_search_unavailable"],
  ["撤权", "unauthorized"], ["https://hidden", "invalid_image_search"]])
  await assert.rejects(api.search(query, "images"), { code });
for (const n of [true, "2", 21, 0])
  await assert.rejects(api.search("风车", "images", n), { code: "invalid_image_search" });
await assert.rejects(api.read("a".repeat(32), "images"), /Invalid target/);
