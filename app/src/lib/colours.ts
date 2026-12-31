import type { RootContent } from "hast";
import bash from "highlight.js/lib/languages/bash";
import csharp from "highlight.js/lib/languages/csharp";
import css from "highlight.js/lib/languages/css";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import python from "highlight.js/lib/languages/python";
import rust from "highlight.js/lib/languages/rust";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";
import { createLowlight } from "lowlight";
import type { Language } from "./languages";

/*
 * What colours code. Only ever loaded by itself, by lib/languages.ts: most
 * answers have no code in them.
 */

const lowlight = createLowlight({ bash, csharp, css, javascript, json, python, rust, sql, typescript, xml, yaml } satisfies Record<
  Language,
  unknown
>);

/** The code as pieces with class names. It is the same text, whatever the language makes of it. */
export const readCode = (language: Language, code: string): RootContent[] => lowlight.highlight(language, code).children;
