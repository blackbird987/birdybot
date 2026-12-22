// Writes contract/schema.json from the types. A test runs `buildSchema` too and
// fails when the committed file is out of date.
import { writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createGenerator } from "ts-json-schema-generator";

const here = dirname(fileURLToPath(import.meta.url));
export const SCHEMA_PATH = join(here, "schema.json");

export function buildSchema() {
  const schema = createGenerator({
    path: join(here, "index.ts"),
    tsconfig: join(here, "..", "tsconfig.json"),
    type: "*",
    skipTypeCheck: true,
  }).createSchema("*");
  return JSON.stringify(schema, null, 2) + "\n";
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  writeFileSync(SCHEMA_PATH, buildSchema());
  console.log(`wrote ${SCHEMA_PATH}`);
}
