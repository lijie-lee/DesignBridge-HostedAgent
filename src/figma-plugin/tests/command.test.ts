import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { planCommand, validateCommand } from "../src/command";

const base = { version: 1, name: "Test", variables: [], nodes: [{ type: "FRAME" }] };

test("uses a Figma-safe precompiled schema validator", () => {
  const validator = readFileSync("src/generated/design-command-validator.mjs", "utf8");
  assert.ok(validator.includes("export default"));
  assert.ok(!validator.includes("new Function"));
});

test("validates the shared JSON schema", () => {
  assert.throws(() => validateCommand({ ...base, version: 2 }), /invalid/i);
  assert.doesNotThrow(() => validateCommand(base));
});

test("rejects duplicate refs", () => {
  assert.throws(
    () => validateCommand({
      ...base,
      nodes: [
        { type: "COMPONENT", ref: "button" },
        { type: "COMPONENT", ref: "button" },
      ],
    }),
    /duplicate ref/i,
  );
});

test("rejects missing component refs", () => {
  assert.throws(
    () => validateCommand({
      ...base,
      nodes: [{ type: "INSTANCE", componentRef: "missing" }],
    }),
    /missing component ref/i,
  );
});

test("rejects component reference cycles", () => {
  assert.throws(
    () => validateCommand({
      ...base,
      nodes: [
        {
          type: "COMPONENT",
          ref: "a",
          children: [{ type: "INSTANCE", componentRef: "b" }],
        },
        {
          type: "COMPONENT",
          ref: "b",
          children: [{ type: "INSTANCE", componentRef: "a" }],
        },
      ],
    }),
    /cycle/i,
  );
});

test("orders variables and components before document roots", () => {
  const command = {
    ...base,
    variables: [{ ref: "brand", type: "COLOR", value: "#2563EB" }],
    nodes: [
      { type: "INSTANCE", componentRef: "button" },
      { type: "COMPONENT", ref: "button" },
    ],
  };

  assert.deepEqual(
    planCommand(command).map((step) => step.kind),
    ["variable", "component", "node"],
  );
});

test("orders component dependencies before dependent components", () => {
  const command = {
    ...base,
    nodes: [
      {
        type: "COMPONENT",
        ref: "toolbar",
        children: [{ type: "INSTANCE", componentRef: "button" }],
      },
      { type: "COMPONENT", ref: "button" },
    ],
  };

  assert.deepEqual(
    planCommand(command).map((step) => step.value.ref),
    ["button", "toolbar"],
  );
});