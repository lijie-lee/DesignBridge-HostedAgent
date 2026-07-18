import validateSchema from "./generated/design-command-validator.mjs";


export type CommandNode = Record<string, unknown> & {
  type: string;
  ref?: string;
  children?: CommandNode[];
  variants?: CommandNode[];
  componentRef?: string;
};

export type DesignCommand = {
  version: number;
  name: string;
  variables: Array<Record<string, unknown> & { ref: string; type: string }>;
  nodes: CommandNode[];
};

export type PlanStep = {
  kind: "variable" | "component" | "node";
  value: Record<string, unknown>;
};

function descendants(node: CommandNode): CommandNode[] {
  const nested = [...(node.children ?? []), ...(node.variants ?? [])];
  return [node, ...nested.flatMap(descendants)];
}

export function validateCommand(input: unknown): asserts input is DesignCommand {
  if (!validateSchema(input)) {
    throw new Error(`Invalid design command: ${validateSchema.errors?.[0]?.message ?? "schema mismatch"}`);
  }

  const command = input as DesignCommand;
  const refs = new Map<string, CommandNode | Record<string, unknown>>();
  for (const item of [...command.variables, ...command.nodes.flatMap(descendants)]) {
    const ref = item.ref as string | undefined;
    if (!ref) continue;
    if (refs.has(ref)) throw new Error(`Duplicate ref: ${ref}`);
    refs.set(ref, item);
  }

  const instances = command.nodes.flatMap(descendants).filter((node) => node.type === "INSTANCE");
  for (const instance of instances) {
    const target = refs.get(instance.componentRef!);
    if (!target) throw new Error(`Missing component ref: ${instance.componentRef}`);
    if (target.type !== "COMPONENT") {
      throw new Error(`Ref ${instance.componentRef} does not identify a component`);
    }
  }

  const components = command.nodes
    .flatMap(descendants)
    .filter((node) => node.type === "COMPONENT" && node.ref);
  const states = new Map<string, "visiting" | "visited">();
  const visit = (component: CommandNode) => {
    const ref = component.ref!;
    if (states.get(ref) === "visiting") throw new Error(`Component reference cycle at ${ref}`);
    if (states.get(ref) === "visited") return;
    states.set(ref, "visiting");
    for (const instance of descendants(component).filter((node) => node.type === "INSTANCE")) {
      visit(refs.get(instance.componentRef!) as CommandNode);
    }
    states.set(ref, "visited");
  };
  components.forEach(visit);
}

export function planCommand(input: unknown): PlanStep[] {
  validateCommand(input);
  const command = input as DesignCommand;
  const componentNodes = command.nodes.filter(
    (node) => node.type === "COMPONENT" || node.type === "COMPONENT_SET",
  );
  const ownerByRef = new Map<string, CommandNode>();
  for (const owner of componentNodes) {
    for (const node of descendants(owner)) {
      if (node.ref) ownerByRef.set(node.ref, owner);
    }
  }
  const orderedComponents: CommandNode[] = [];
  const visited = new Set<CommandNode>();
  const order = (owner: CommandNode) => {
    if (visited.has(owner)) return;
    visited.add(owner);
    for (const instance of descendants(owner).filter((node) => node.type === "INSTANCE")) {
      const dependency = ownerByRef.get(instance.componentRef!);
      if (dependency && dependency !== owner) order(dependency);
    }
    orderedComponents.push(owner);
  };
  componentNodes.forEach(order);
  const documentNodes = command.nodes.filter(
    (node) => node.type !== "COMPONENT" && node.type !== "COMPONENT_SET",
  );
  return [
    ...command.variables.map((value) => ({ kind: "variable" as const, value })),
    ...orderedComponents.map((value) => ({ kind: "component" as const, value })),
    ...documentNodes.map((value) => ({ kind: "node" as const, value })),
  ];
}