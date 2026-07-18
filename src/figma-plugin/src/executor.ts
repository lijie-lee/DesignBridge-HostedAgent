import { CommandNode, DesignCommand, planCommand } from "./command";


type FigmaNode = Record<string, any> & {
  id: string;
  appendChild?: (child: any) => void;
  remove?: () => void;
  resize?: (width: number, height: number) => void;
  createInstance?: () => FigmaNode;
};

export type FigmaApi = Record<string, any> & {
  createPage: () => FigmaNode;
  setCurrentPageAsync: (page: FigmaNode) => Promise<void>;
};

type Fetcher = (url: string) => Promise<{ arrayBuffer: () => Promise<ArrayBuffer> }>;

const ROOT_GAP = 120;
const ROOT_ROW_WIDTH = 2400;

function rgb(color: string) {
  return {
    r: parseInt(color.slice(1, 3), 16) / 255,
    g: parseInt(color.slice(3, 5), 16) / 255,
    b: parseInt(color.slice(5, 7), 16) / 255,
    ...(color.length === 9 ? { a: parseInt(color.slice(7, 9), 16) / 255 } : {}),
  };
}

function toFigmaPaint(paint: any, api: FigmaApi, variables: Map<string, any>) {
  if (paint.type === "SOLID") {
    return { type: "SOLID", color: rgb(paint.color), ...(paint.opacity === undefined ? {} : { opacity: paint.opacity }) };
  }

  const variable = variables.get(paint.variableRef);
  if (!variable) throw new Error(`Variable not available: ${paint.variableRef}`);
  const solid = { type: "SOLID", color: { r: 0, g: 0, b: 0 }, ...(paint.opacity === undefined ? {} : { opacity: paint.opacity }) };
  return api.variables.setBoundVariableForPaint(solid, "color", variable);
}

function applyCommon(target: FigmaNode, source: CommandNode, api: FigmaApi, variables: Map<string, any>) {
  if (source.name !== undefined) target.name = source.name;
  if (source.visible !== undefined) target.visible = source.visible;
  if (source.x !== undefined) target.x = source.x;
  if (source.y !== undefined) target.y = source.y;
  if (source.opacity !== undefined) target.opacity = source.opacity;
  if (source.width !== undefined && source.height !== undefined) {
    target.resize?.(source.width as number, source.height as number);
  }
  if (source.cornerRadius !== undefined) target.cornerRadius = source.cornerRadius;
  if (source.constraints !== undefined) target.constraints = source.constraints;
  if (source.fills !== undefined) {
    target.fills = (source.fills as any[]).map((paint) => toFigmaPaint(paint, api, variables));
  }
  if (source.strokes !== undefined) {
    target.strokes = (source.strokes as any[]).map((paint) => toFigmaPaint(paint, api, variables));
  }
}

export async function executeCommand(input: unknown, api: FigmaApi, fetcher: Fetcher = fetch) {
  const steps = planCommand(input);
  const command = input as DesignCommand;
  const originalPage = api.currentPage;
  const page = api.createPage();
  page.name = command.name;
  const refs = new Map<string, FigmaNode>();
  const variables = new Map<string, any>();
  const pageEntries: Array<{ node: FigmaNode; source: CommandNode }> = [];

  const appendToPage = (node: FigmaNode, source: CommandNode) => {
    page.appendChild?.(node);
    pageEntries.push({ node, source });
  };

  const createNode = async (source: CommandNode, insideComponent = false): Promise<FigmaNode> => {
    if (insideComponent && (source.type === "COMPONENT" || source.type === "COMPONENT_SET")) {
      const definition = await createNode(source);
      appendToPage(definition, source);
      const component = source.type === "COMPONENT"
        ? definition
        : refs.get(source.variants?.[0]?.ref as string);
      if (!component?.createInstance) throw new Error(`Component not available: ${source.ref}`);
      return component.createInstance();
    }

    let target: FigmaNode;
    switch (source.type) {
      case "FRAME": {
        target = api.createFrame();
        const layout = source.layout as Record<string, any> | undefined;
        if (layout) {
          target.layoutMode = layout.mode;
          target.itemSpacing = layout.gap ?? 0;
          target.primaryAxisAlignItems = layout.primaryAxisAlign ?? "MIN";
          target.counterAxisAlignItems = layout.counterAxisAlign ?? "MIN";
          Object.assign(target, {
            paddingTop: layout.padding?.top ?? 0,
            paddingRight: layout.padding?.right ?? 0,
            paddingBottom: layout.padding?.bottom ?? 0,
            paddingLeft: layout.padding?.left ?? 0,
          });
        }
        break;
      }
      case "TEXT": {
        target = api.createText();
        const fontName = {
          family: source.fontFamily ?? "Inter",
          style: source.fontStyle ?? "Regular",
        };
        await api.loadFontAsync(fontName);
        target.fontName = fontName;
        target.characters = source.content;
        if (source.fontSize !== undefined) target.fontSize = source.fontSize;
        if (source.textAlign !== undefined) target.textAlignHorizontal = source.textAlign;
        if (source.color !== undefined) target.fills = [{ type: "SOLID", color: rgb(source.color as string) }];
        break;
      }
      case "RECTANGLE":
        target = api.createRectangle();
        break;
      case "ELLIPSE":
        target = api.createEllipse();
        break;
      case "IMAGE": {
        target = api.createRectangle();
        const imageResponse = await fetcher(source.url as string);
        const image = api.createImage(new Uint8Array(await imageResponse.arrayBuffer()));
        target.fills = [{ type: "IMAGE", imageHash: image.hash, scaleMode: "FILL" }];
        break;
      }
      case "COMPONENT":
        target = api.createComponent();
        break;
      case "COMPONENT_SET": {
        const variants = [];
        for (const variant of source.variants ?? []) variants.push(await createNode(variant));
        target = api.combineAsVariants(variants, page);
        break;
      }
      case "INSTANCE": {
        const component = refs.get(source.componentRef as string);
        if (!component?.createInstance) throw new Error(`Component not available: ${source.componentRef}`);
        target = component.createInstance();
        break;
      }
      default:
        throw new Error(`Unsupported node type: ${source.type}`);
    }

    applyCommon(target, source, api, variables);
    if (source.ref) refs.set(source.ref, target);
    if (source.type !== "COMPONENT_SET") {
      const childInsideComponent = insideComponent || source.type === "COMPONENT";
      for (const child of source.children ?? []) {
        target.appendChild?.(await createNode(child, childInsideComponent));
      }
    }
    return target;
  };

  try {
    await api.setCurrentPageAsync(page);
    const collection = command.variables.length
      ? api.variables.createVariableCollection(command.name)
      : undefined;
    for (const step of steps.filter((item) => item.kind === "variable")) {
      const variable = step.value as any;
      const created = api.variables.createVariable(variable.name ?? variable.ref, collection, variable.type === "NUMBER" ? "FLOAT" : variable.type);
      created.setValueForMode(collection.defaultModeId, variable.type === "COLOR" ? rgb(variable.value) : variable.value);
      variables.set(variable.ref, created);
    }

    const roots: FigmaNode[] = [];
    for (const step of steps.filter((item) => item.kind !== "variable")) {
      const source = step.value as CommandNode;
      const root = await createNode(source);
      appendToPage(root, source);
      roots.push(root);
    }
    let gridX = 0;
    let gridY = pageEntries.reduce((bottom, { node, source }) => {
      if (source.x === undefined && source.y === undefined) return bottom;
      return Math.max(bottom, (node.y ?? 0) + (node.height ?? 0) + ROOT_GAP);
    }, 0);
    let rowHeight = 0;
    for (const { node, source } of pageEntries) {
      if (source.x !== undefined || source.y !== undefined) continue;
      const width = node.width ?? 0;
      const height = node.height ?? 0;
      if (gridX > 0 && gridX + width > ROOT_ROW_WIDTH) {
        gridX = 0;
        gridY += rowHeight + ROOT_GAP;
        rowHeight = 0;
      }
      node.x = gridX;
      node.y = gridY;
      gridX += width + ROOT_GAP;
      rowHeight = Math.max(rowHeight, height);
    }
    api.currentPage.selection = roots;
    api.viewport.scrollAndZoomIntoView(roots);
    return { pageId: page.id, rootNodeIds: roots.map((root) => root.id) };
  } catch (error) {
    try {
      await api.setCurrentPageAsync(originalPage);
      page.remove?.();
    } catch {
      // Preserve the creation failure; rollback is best-effort.
    }
    throw error;
  }
}