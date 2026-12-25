import assert from "node:assert/strict";
import { dispatchBody } from "./src/index.js";

assert.deepEqual(dispatchBody(Date.UTC(2026, 11, 28, 1, 47)).inputs, { action: "draft", topic: "auto_mon", dry_run: "false" });
assert.equal(dispatchBody(Date.UTC(2026, 11, 30, 1, 47)).inputs.topic, "auto_wed");
assert.equal(dispatchBody(Date.UTC(2027, 0, 1, 1, 47)).inputs.topic, "auto_fri");
assert.equal(dispatchBody(Date.UTC(2026, 11, 29, 1, 47)).inputs.dry_run, "true");
console.log("ok");
