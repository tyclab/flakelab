import assert from "node:assert/strict";
import { parentKey, previousParentSession } from "./ownership.js";

const lead = { address: "t1", labels: { "flakelab.session": "original" } };
const worker = { address: "t2", parent: "t1", labels: { "flakelab.parent-session": "original", "flakelab.session": "worker" } };
const grandchild = { address: "t3", parent: "t2", labels: { "flakelab.parent-session": "worker" } };
const all = [lead, worker, grandchild];

assert.equal(parentKey(worker, all), "t1");
assert.equal(previousParentSession(worker, all), null);
lead.labels["flakelab.session"] = "new";
assert.equal(parentKey(worker, all), "conversation:original");
assert.equal(previousParentSession(worker, all), "original");
assert.equal(parentKey(grandchild, all), "t2");
lead.labels["flakelab.session"] = "original";
assert.equal(parentKey(worker, all), "t1");
assert.equal(parentKey({ parent: "t1" }, all), "t1");
assert.equal(parentKey(lead, all), undefined);
const unseenParent = { address: "t4", labels: { "flakelab.parent-session": "original" } };
assert.equal(previousParentSession(unseenParent, all), "original");
assert.equal(parentKey(unseenParent, all), "conversation:original");
assert.equal(parentKey(worker, [worker, grandchild]), "conversation:original");
console.log("agent ownership: ok");
