import assert from "node:assert/strict";
import test from "node:test";

import { executeCommand } from "../src/executor";

class FakeNode {
  id: string;
  type: string;
  name?: string;
  children: FakeNode[] = [];
  parent: FakeNode | undefined;
  removed = false;
  constructor(type: string, id: string) { this.type = type; this.id = id; }
  appendChild(node: FakeNode) {
    const hasComponentAncestor = () => {
      let ancestor: FakeNode | undefined = this;
      while (ancestor) {
        if (ancestor.type === "COMPONENT") return true;
        ancestor = ancestor.parent;
      }
      return false;
    };
    const containsComponent = (candidate: FakeNode): boolean =>
      candidate.type === "COMPONENT" ||
      candidate.type === "COMPONENT_SET" ||
      candidate.children.some(containsComponent);
    if (hasComponentAncestor() && containsComponent(node)) {
      throw new Error("Cannot move node. Reparenting would create a component inside a component");
    }
    node.parent = this;
    this.children.push(node);
  }
  remove() { this.removed = true; }
  resize(width: number, height: number) { Object.assign(this, { width, height }); }
  createInstance() { return new FakeNode("INSTANCE", `${this.id}-instance`); }
}

function fakeFigma(failText = false, failRemove = false) {
  let sequence = 0;
  const calls: string[] = [];
  const variableTypes: string[] = [];
  const node = (type: string) => new FakeNode(type, `${type}-${++sequence}`);
  const page = node("PAGE");
  if (failRemove) page.remove = () => { throw new Error("Removing this node is not allowed"); };
  const originalPage = node("PAGE");
  return {
    calls,
    page,
    variableTypes,
    api: {
      createPage: () => page,
      setCurrentPageAsync: async () => { calls.push("page"); },
      createFrame: () => node("FRAME"),
      createText: () => { if (failText) throw new Error("injected"); return node("TEXT"); },
      createRectangle: () => node("RECTANGLE"),
      createEllipse: () => node("ELLIPSE"),
      createComponent: () => node("COMPONENT"),
      combineAsVariants: (items: FakeNode[]) => {
        calls.push("variants");
        const set = node("COMPONENT_SET");
        items.forEach((item) => set.appendChild(item));
        return set;
      },
      createImage: (bytes: Uint8Array) => { calls.push(`image:${bytes.length}`); return { hash: "hash" }; },
      fetch: async () => ({ arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer }),
      loadFontAsync: async () => { calls.push("font"); },
      variables: {
        createVariableCollection: () => ({ id: "collection", defaultModeId: "mode" }),
        createVariable: (name: string, collection: unknown, resolvedType: string) => {
          if (typeof collection === "string") throw new Error("collection node required");
          variableTypes.push(resolvedType);
          return { id: `variable:${name}`, setValueForMode: () => calls.push("variable") };
        },
        setBoundVariableForPaint: (paint: object, field: string, variable: { id: string }) => ({
          ...paint,
          boundVariables: { [field]: { type: "VARIABLE_ALIAS", id: variable.id } },
        }),
      },
      currentPage: originalPage,
      viewport: { scrollAndZoomIntoView: () => calls.push("viewport") },
    },
  };
}

test("creates variables, images, variants, instances, and selects roots", async () => {
  const fake = fakeFigma();
  const command = {
    version: 1,
    name: "Dashboard",
    variables: [{ ref: "brand", type: "COLOR", value: "#2563EB" }],
    nodes: [
      {
        type: "COMPONENT_SET",
        ref: "buttons",
        variants: [{ type: "COMPONENT", ref: "primary", children: [{ type: "TEXT", content: "Go" }] }],
      },
      { type: "IMAGE", url: "https://example.com/a.png", width: 10, height: 10 },
      { type: "INSTANCE", componentRef: "primary" },
    ],
  };

  const result = await executeCommand(command, fake.api, fake.api.fetch);

  assert.equal(result.pageId, fake.page.id);
  assert.equal(result.rootNodeIds.length, 3);
  assert.deepEqual(fake.calls, ["page", "variable", "font", "variants", "image:3", "viewport"]);
});

test("preserves explicit root coordinates", async () => {
  const fake = fakeFigma();
  const command = {
    version: 1,
    name: "Positioned roots",
    variables: [],
    nodes: [{ type: "FRAME", width: 320, height: 200, x: 480, y: 240 }],
  };

  await executeCommand(command, fake.api, fake.api.fetch);

  assert.equal((fake.page.children[0] as any).x, 480);
  assert.equal((fake.page.children[0] as any).y, 240);
});

test("arranges unpositioned roots in a wrapping grid with a 120 pixel gap", async () => {
  const fake = fakeFigma();
  const command = {
    version: 1,
    name: "Unpositioned roots",
    variables: [],
    nodes: [
      { type: "FRAME", width: 1000, height: 200 },
      { type: "FRAME", width: 1000, height: 300 },
      { type: "FRAME", width: 1000, height: 400 },
    ],
  };

  await executeCommand(command, fake.api, fake.api.fetch);

  assert.deepEqual(
    fake.page.children.map((node) => ({ x: (node as any).x, y: (node as any).y })),
    [{ x: 0, y: 0 }, { x: 1120, y: 0 }, { x: 0, y: 420 }],
  );
});

test("hoists a nested component definition and inserts its instance", async () => {
  const fake = fakeFigma();
  const command = {
    version: 1,
    name: "Nested component",
    variables: [],
    nodes: [{
      type: "COMPONENT",
      ref: "card",
      name: "Card",
      children: [{
        type: "FRAME",
        children: [{ type: "COMPONENT", ref: "button", name: "Button" }],
      }],
    }],
  };

  await executeCommand(command, fake.api, fake.api.fetch);

  const card = fake.page.children.find((node) => node.name === "Card");
  const button = fake.page.children.find((node) => node.name === "Button");
  assert.equal(card?.children[0].children[0].type, "INSTANCE");
  assert.equal(button?.type, "COMPONENT");
});

test("hoists a nested component set and inserts its default variant instance", async () => {
  const fake = fakeFigma();
  const command = {
    version: 1,
    name: "Nested component set",
    variables: [],
    nodes: [{
      type: "COMPONENT",
      ref: "card",
      name: "Card",
      children: [{
        type: "COMPONENT_SET",
        ref: "buttons",
        name: "Buttons",
        variants: [{ type: "COMPONENT", ref: "button-primary" }],
      }],
    }],
  };

  await executeCommand(command, fake.api, fake.api.fetch);

  const card = fake.page.children.find((node) => node.name === "Card");
  const buttons = fake.page.children.find((node) => node.name === "Buttons");
  assert.equal(card?.children[0].type, "INSTANCE");
  assert.equal(buttons?.type, "COMPONENT_SET");
});

test("binds variable fills without forwarding command-only keys to Figma", async () => {
  const fake = fakeFigma();
  const command = {
    version: 1,
    name: "Variable fill",
    variables: [{ ref: "brand", type: "COLOR", value: "#2563EB" }],
    nodes: [{ type: "RECTANGLE", fills: [{ type: "VARIABLE", variableRef: "brand" }] }],
  };

  await executeCommand(command, fake.api, fake.api.fetch);

  const rectangle = fake.page.children[0] as FakeNode & { fills: Record<string, unknown>[] };
  assert.equal("variableRef" in rectangle.fills[0], false);
  assert.deepEqual(rectangle.fills[0].boundVariables, {
    color: { type: "VARIABLE_ALIAS", id: "variable:brand" },
  });
});

test("maps number variables to Figma float variables", async () => {
  const fake = fakeFigma();
  const command = {
    version: 1,
    name: "Spacing",
    variables: [{ ref: "spacing", type: "NUMBER", value: 16 }],
    nodes: [{ type: "FRAME" }],
  };

  await executeCommand(command, fake.api, fake.api.fetch);

  assert.deepEqual(fake.variableTypes, ["FLOAT"]);
});

test("removes the new page after a creation failure", async () => {
  const fake = fakeFigma(true);
  await assert.rejects(
    executeCommand({ version: 1, name: "Bad", variables: [], nodes: [{ type: "TEXT", content: "fail" }] }, fake.api, fake.api.fetch),
    /injected/,
  );
  assert.equal(fake.page.removed, true);
});

test("preserves the creation error when rollback cleanup fails", async () => {
  const fake = fakeFigma(true, true);
  await assert.rejects(
    executeCommand({ version: 1, name: "Bad", variables: [], nodes: [{ type: "TEXT", content: "fail" }] }, fake.api, fake.api.fetch),
    /injected/,
  );
});