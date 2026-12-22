const isbnWhitespace = String.raw`\t\n\f\r \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff`;
const isbnSeparators = new RegExp(`[${isbnWhitespace}-]`, "g");
const isbnWhitespaceEdges = new RegExp(
  `^[${isbnWhitespace}]+|[${isbnWhitespace}]+$`,
  "g",
);

export function trimIsbnWhitespace(raw: string): string {
  return raw.replace(isbnWhitespaceEdges, "");
}

export function normalizeIsbn(raw: string): string | null {
  const value = raw.replace(isbnSeparators, "").toUpperCase();
  if (/^\d{9}[\dX]$/.test(value)) {
    const sum = [...value].reduce(
      (total, c, i) => total + (10 - i) * (c === "X" ? 10 : Number(c)),
      0,
    );
    if (sum % 11 === 0) {
      const base = "978" + value.slice(0, 9);
      const check =
        (10 -
          ([...base].reduce(
            (total, c, i) => total + Number(c) * (i % 2 ? 3 : 1),
            0,
          ) %
            10)) %
        10;
      return base + check;
    }
  }
  if (
    /^\d{13}$/.test(value) &&
    [...value].reduce(
      (total, c, i) => total + Number(c) * (i % 2 ? 3 : 1),
      0,
    ) %
      10 ===
      0
  )
    return value;
  return null;
}

export function canonicalIsbn(raw: string): string {
  return normalizeIsbn(raw) ?? raw.replace(isbnSeparators, "").toUpperCase();
}

export function isbnFromBarcode(raw: string): string | null {
  const isbn = normalizeIsbn(raw);
  if (!isbn) return null;
  if (!/^97[89]\d{10}$/.test(isbn)) return null;
  return isbn;
}
