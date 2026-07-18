import Ajv2020 from "ajv/dist/2020.js";
import standaloneCode from "ajv/dist/standalone/index.js";
import { mkdir, readFile, writeFile } from "node:fs/promises";

const schema = JSON.parse(
  await readFile("../../contracts/design-command.schema.json", "utf8"),
);
const ajv = new Ajv2020({
  code: { source: true, esm: true },
  strict: false,
  validateFormats: false,
});
const output = standaloneCode(ajv, ajv.compile(schema));

await mkdir("src/generated", { recursive: true });
await writeFile("src/generated/design-command-validator.mjs", output);