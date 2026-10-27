// A small RFC 4180 CSV reader (quoted fields, doubled quotes, CRLF, BOM) for the import screens.

export interface ParsedCsv {
  headers: string[];
  rows: Record<string, string>[];
}

export function parseCsv(text: string, maxRows = 50_000): ParsedCsv {
  const source = text.replace(/^\uFEFF/, "");
  const records: string[][] = [];
  let field = "";
  let record: string[] = [];
  let quoted = false;

  for (let i = 0; i < source.length; i++) {
    const ch = source[i];
    if (quoted) {
      if (ch === '"') {
        if (source[i + 1] === '"') {
          field += '"';
          i++;
        } else quoted = false;
      } else field += ch;
    } else if (ch === '"' && field === "") quoted = true;
    else if (ch === ",") {
      record.push(field);
      field = "";
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && source[i + 1] === "\n") i++;
      record.push(field);
      field = "";
      if (record.some((v) => v.trim() !== "")) records.push(record);
      record = [];
      if (records.length > maxRows + 1) throw new Error(`The file has more than ${maxRows.toLocaleString("en-US")} rows.`);
    } else field += ch;
  }
  record.push(field);
  if (record.some((v) => v.trim() !== "")) records.push(record);

  const [head, ...body] = records;
  if (!head) return { headers: [], rows: [] };
  const headers = head.map((h) => h.trim());
  if (body.length > maxRows) throw new Error(`The file has more than ${maxRows.toLocaleString("en-US")} rows.`);

  const rows = body.map((cells) => {
    const row: Record<string, string> = {};
    headers.forEach((h, idx) => {
      row[h] = (cells[idx] ?? "").trim();
    });
    return row;
  });
  return { headers, rows };
}