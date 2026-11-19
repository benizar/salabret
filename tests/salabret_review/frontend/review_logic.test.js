"use strict";

const assert = require("assert").strict;
const logic = require("../../../salabret_review/static/review_logic.js");

const contributions = [
  { model: "agademer", roles: ["representative_geometry", "proposal"], mask_ids: ["mask-1"] },
  { model: "solarseg", roles: ["consensus_support"], mask_ids: [] },
  { model: "owlv2_crop", roles: ["validator"], mask_ids: [] },
];
assert.deepEqual(logic.maskModelLineage({ representative_prompt_model: "agademer" }, contributions), ["agademer"]);
assert.deepEqual(logic.maskModelLineage({}, contributions), ["agademer"]);
assert.deepEqual(logic.maskModelLineage({}, contributions.slice(1)), []);
assert.deepEqual(logic.maskModelLineage({ proposal_models: ["solarseg"] }, contributions.slice(1)), ["solarseg"]);
assert.deepEqual(logic.maskModelLineage({ representative_prompt_model: "deeppvmapper" }, contributions), ["deeppvmapper"]);
assert.deepEqual(logic.maskModelLineage({ _review_manually_created: true, representative_prompt_model: "solarseg" }, contributions), []);
assert.deepEqual(logic.maskModelLineage({ prompt_models: ["SOLARSEG", "solarseg"] }), ["solarseg"]);
assert.equal(logic.metadataValue(null), "");
assert.equal(logic.metadataValue(0), "0");
assert.equal(logic.metadataValue(false), "false");
assert.equal(logic.metadataValue(["a", "b"]), '[\n  "a",\n  "b"\n]');
assert.equal(logic.metadataValue({ model: "solarseg" }), '{\n  "model": "solarseg"\n}');
console.log("ok - mask origin excludes validators/support, preserves manual origin, and formats structured metadata");
