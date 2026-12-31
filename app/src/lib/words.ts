/**
 * Where the words somebody searched for are in a text on the screen, for the marks.
 *
 * The bot finds them (`bot/app_server/search_words.py`), with the same way to fold a text: no accents, no
 * capitals, no marks of writing. `fixtures/search-cases.json` holds both to the same cases.
 */

const ALIKE: Record<string, string> = {
  ø: "o", ł: "l", đ: "d", ð: "d", þ: "th", æ: "ae", œ: "oe", ħ: "h", ŧ: "t", ı: "i", ĸ: "k",
};
for (const c of "\u2018\u2019\u201a\u201b\u2032\u02bc\u02b9") ALIKE[c] = "'";
for (const c of "\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb") ALIKE[c] = '"';
for (const c of "\u2010\u2011\u2012\u2013\u2014\u2015\u2212") ALIKE[c] = "-";

const MARKS = "*_`~|";
const LOOSE = new RegExp(`(?<![\\p{L}\\p{N}${MARKS}])[${MARKS}]+|[${MARKS}]+(?![\\p{L}\\p{N}${MARKS}])`, "gu");
const known = new Map<string, string>();

function one(char: string): string {
  let out = known.get(char);
  if (out === undefined) {
    out = "";
    for (const c of char.normalize("NFKD").toUpperCase().toLowerCase().normalize("NFKD")) {
      if (/[\t\n\v\f\r\x85\p{Z}]/u.test(c)) out += " ";
      else if (!/[\p{C}\p{Mn}\p{Me}]/u.test(c)) out += ALIKE[c] ?? c;
    }
    known.set(char, out);
  }
  return out;
}

/** The folded text, and for each of its characters where it starts and ends in `text`. */
export function folded(text: string): { text: string; from: number[]; to: number[] } {
  const chars: string[] = [];
  const from: number[] = [];
  const to: number[] = [];
  let at = 0;
  for (const char of text) {
    const found = one(char);
    if (found === "" && to.length > 0) to[to.length - 1] = at + char.length; // the accent that belongs to it
    for (let i = 0; i < found.length; i += 1) {
      chars.push(found[i]!);
      from.push(at);
      to.push(at + char.length);
    }
    at += char.length;
  }
  const whole = chars.join("");
  const loose = new Set<number>();
  for (const match of whole.matchAll(LOOSE)) for (let i = 0; i < match[0].length; i += 1) loose.add(match.index + i);
  const kept: number[] = [];
  let last = " ";
  for (let i = 0; i < whole.length; i += 1) {
    const c = whole[i]!;
    if (loose.has(i) || (c === " " && last === " ")) continue;
    kept.push(i);
    last = c;
  }
  if (last === " ") kept.pop();
  return { text: kept.map((i) => whole[i]).join(""), from: kept.map((i) => from[i]!), to: kept.map((i) => to[i]!) };
}

/** What the bot looks for, folded. Its `words` does the same: nothing somebody types is an operator. */
export function wordsIn(question: string): string[] {
  const found = new Set<string>();
  for (const part of folded(question).text.split(" ")) {
    const word = part.replace(/^["'()[\]{}<>,*]+|["'()[\]{}<>,*]+$/g, "");
    if (/[\p{L}\p{N}]|[^\0-\u2000]/u.test(word)) found.add(word);
  }
  return [...found];
}

/** From and to of every place that has one of the words, in order and none over another. */
export function placesOf(text: string, words: readonly string[]): [from: number, to: number][] {
  const found = folded(text);
  const spans: [number, number][] = [];
  for (const word of words) {
    for (let at = word ? found.text.indexOf(word) : -1; at >= 0; at = found.text.indexOf(word, at + word.length)) {
      spans.push([found.from[at]!, found.to[at + word.length - 1]!]);
    }
  }
  spans.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const merged: [number, number][] = [];
  for (const [from, to] of spans) {
    const before = merged[merged.length - 1];
    if (before && from <= before[1]) before[1] = Math.max(before[1], to);
    else merged.push([from, to]);
  }
  return merged;
}
