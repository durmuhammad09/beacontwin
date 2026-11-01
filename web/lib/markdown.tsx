import { Fragment, type ReactNode } from "react";

// A small, safe renderer for the Markdown subset used by the legal documents (headings #..####, paragraphs, bold,
// italic, inline code, links, bullet and numbered lists with one level of nesting, tables and horizontal rules).
// It builds React elements only: text is escaped by React and raw HTML in the source is shown as plain text.

export interface Heading {
  id: string;
  text: string;
  level: number;
}

/** Only web, mail and same-site links are clickable; anything else (javascript:, data:, //host) is shown as text. */
export function isSafeHref(href: string): boolean {
  const url = href.trim();
  if (/^https?:\/\//i.test(url) || /^mailto:/i.test(url)) return true;
  return (url.startsWith("/") && !url.startsWith("//") && !url.startsWith("/\\")) || url.startsWith("#");
}

export function slugify(text: string): string {
  const slug = text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return slug || "section";
}

/** Plain text of a piece of inline Markdown (markers removed): used for heading ids. */
function plainText(src: string): string {
  return src
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/(\*\*|\*|`)/g, "");
}

const CODE = /^`([^`]+)`/;
const LINK = /^\[([^\]]+)\]\(([^)\s]+)\)/;
const BOLD = /^\*\*(?=\S)([\s\S]+?)\*\*/;
const ITALIC = /^\*(?=[^\s*])([^*]+?)\*/;

/** Inline Markdown to React nodes. */
export function renderInline(src: string, keyPrefix = "i"): ReactNode[] {
  const out: ReactNode[] = [];
  let text = "";
  let n = 0;
  const flush = () => {
    if (text) out.push(text);
    text = "";
  };
  let i = 0;
  while (i < src.length) {
    const rest = src.slice(i);
    const ch = rest[0];
    let m: RegExpExecArray | null = null;
    if (ch === "`" && (m = CODE.exec(rest))) {
      flush();
      out.push(<code key={`${keyPrefix}${n++}`}>{m[1]}</code>);
    } else if (ch === "[" && (m = LINK.exec(rest))) {
      flush();
      const label = renderInline(m[1]!, `${keyPrefix}${n}l`);
      const href = m[2]!;
      if (isSafeHref(href)) {
        const external = /^https?:\/\//i.test(href);
        out.push(
          <a key={`${keyPrefix}${n++}`} href={href} {...(external ? { target: "_blank", rel: "noopener noreferrer" } : {})}>
            {label}
          </a>,
        );
      } else {
        out.push(<Fragment key={`${keyPrefix}${n++}`}>{label}</Fragment>);
      }
    } else if (ch === "*" && (m = BOLD.exec(rest))) {
      flush();
      out.push(<strong key={`${keyPrefix}${n++}`}>{renderInline(m[1]!, `${keyPrefix}${n}b`)}</strong>);
    } else if (ch === "*" && (m = ITALIC.exec(rest))) {
      flush();
      out.push(<em key={`${keyPrefix}${n++}`}>{renderInline(m[1]!, `${keyPrefix}${n}e`)}</em>);
    } else {
      text += ch;
      i += 1;
      continue;
    }
    i += m[0].length;
  }
  flush();
  return out;
}

const HEADING = /^(#{1,4})\s+(.+?)\s*#*\s*$/;
const HR = /^\s*([-*_])(\s*\1){2,}\s*$/;
const LIST_ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

interface ListItem {
  text: string;
  children: ListNode | null;
}
interface ListNode {
  ordered: boolean;
  items: ListItem[];
}

function splitRow(line: string): string[] {
  let row = line.trim();
  if (row.startsWith("|")) row = row.slice(1);
  if (row.endsWith("|")) row = row.slice(0, -1);
  return row.split("|").map((cell) => cell.trim());
}

function renderList(list: ListNode, key: string): ReactNode {
  const Tag = list.ordered ? "ol" : "ul";
  return (
    <Tag key={key}>
      {list.items.map((item, idx) => (
        <li key={idx}>
          {renderInline(item.text, `${key}.${idx}`)}
          {item.children && renderList(item.children, `${key}.${idx}c`)}
        </li>
      ))}
    </Tag>
  );
}

/** Markdown to React elements, plus the list of headings (with ids) for a table of contents. */
export function renderMarkdown(src: string): { content: ReactNode[]; headings: Heading[] } {
  const lines = src.replace(/\r\n?/g, "\n").split("\n");
  const content: ReactNode[] = [];
  const headings: Heading[] = [];
  const usedIds = new Set<string>();
  let b = 0;
  let i = 0;

  const isBlockStart = (line: string, next: string | undefined) =>
    HEADING.test(line) || HR.test(line) || LIST_ITEM.test(line) || (line.includes("|") && next !== undefined && TABLE_SEP.test(next));

  while (i < lines.length) {
    const line = lines[i]!;
    if (!line.trim()) {
      i += 1;
      continue;
    }

    const heading = HEADING.exec(line);
    if (heading) {
      const level = heading[1]!.length;
      const text = plainText(heading[2]!);
      let id = slugify(text);
      for (let k = 2; usedIds.has(id); k++) id = `${slugify(text)}-${k}`;
      usedIds.add(id);
      headings.push({ id, text, level });
      const Tag = `h${level}` as "h1" | "h2" | "h3" | "h4";
      content.push(
        <Tag key={`b${b++}`} id={id}>
          {renderInline(heading[2]!, `h${b}`)}
        </Tag>,
      );
      i += 1;
      continue;
    }

    if (HR.test(line)) {
      content.push(<hr key={`b${b++}`} />);
      i += 1;
      continue;
    }

    if (line.includes("|") && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]!)) {
      const head = splitRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i]!.includes("|") && lines[i]!.trim()) rows.push(splitRow(lines[i++]!));
      const key = `b${b++}`;
      content.push(
        <div key={key} className="table-wrap">
          <table>
            <thead>
              <tr>
                {head.map((cell, c) => (
                  <th key={c}>{renderInline(cell, `${key}h${c}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, r) => (
                <tr key={r}>
                  {head.map((_, c) => (
                    <td key={c}>{renderInline(row[c] ?? "", `${key}r${r}c${c}`)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }

    if (LIST_ITEM.test(line)) {
      const base = LIST_ITEM.exec(line)![1]!.length;
      const root: ListNode = { ordered: /\d/.test(LIST_ITEM.exec(line)![2]!), items: [] };
      let current: ListItem | null = null;
      while (i < lines.length && lines[i]!.trim()) {
        const m = LIST_ITEM.exec(lines[i]!);
        if (m) {
          const indent = m[1]!.length;
          const ordered = /\d/.test(m[2]!);
          if (indent > base && current) {
            if (!current.children) current.children = { ordered, items: [] };
            current.children.items.push({ text: m[3]!, children: null });
          } else if (indent <= base) {
            current = { text: m[3]!, children: null };
            root.items.push(current);
          } else {
            break;
          }
        } else if (current && /^\s+\S/.test(lines[i]!)) {
          // A wrapped line of the previous item.
          const target: ListItem = current.children?.items.at(-1) ?? current;
          target.text += ` ${lines[i]!.trim()}`;
        } else {
          break;
        }
        i += 1;
      }
      content.push(renderList(root, `b${b++}`));
      continue;
    }

    // Paragraph: consecutive lines until a blank line or another block.
    const parts = [line.trim()];
    i += 1;
    while (i < lines.length && lines[i]!.trim() && !isBlockStart(lines[i]!, lines[i + 1])) parts.push(lines[i++]!.trim());
    content.push(<p key={`b${b++}`}>{renderInline(parts.join(" "), `p${b}`)}</p>);
  }

  return { content, headings };
}

const DOCUMENT_STYLE = [
  "text-[15.5px] leading-7 text-foreground/90",
  "[&_h1]:hidden",
  "[&_h2]:mt-12 [&_h2]:scroll-mt-24 [&_h2]:text-2xl [&_h2]:font-extrabold [&_h2]:tracking-tight [&_h2]:text-foreground",
  "[&_h3]:mt-8 [&_h3]:scroll-mt-24 [&_h3]:text-lg [&_h3]:font-bold [&_h3]:text-foreground",
  "[&_h4]:mt-6 [&_h4]:scroll-mt-24 [&_h4]:font-bold [&_h4]:text-foreground",
  "[&_p]:mt-4 [&_ul]:mt-4 [&_ol]:mt-4 [&_ul]:list-disc [&_ol]:list-decimal [&_ul]:pl-6 [&_ol]:pl-6 [&_li]:mt-1.5",
  "[&_a]:font-medium [&_a]:text-primary [&_a]:underline [&_a]:underline-offset-2 [&_strong]:font-bold [&_strong]:text-foreground",
  "[&_code]:rounded [&_code]:bg-muted [&_code]:px-1.5 [&_code]:py-0.5 [&_code]:text-[13px]",
  "[&_hr]:my-8 [&_hr]:border-border",
  "[&_.table-wrap]:mt-4 [&_.table-wrap]:overflow-x-auto [&_.table-wrap]:rounded-xl [&_.table-wrap]:border",
  "[&_table]:w-full [&_table]:min-w-[560px] [&_table]:border-collapse [&_table]:text-sm",
  "[&_th]:bg-muted/60 [&_th]:px-3 [&_th]:py-2 [&_th]:text-left [&_th]:font-bold",
  "[&_td]:border-t [&_td]:px-3 [&_td]:py-2 [&_td]:align-top",
].join(" ");

/** A rendered legal document: title, a table of contents of its "##" headings, then the body. */
export function LegalDocument({ title, source }: { title: string; source: string }) {
  const { content, headings } = renderMarkdown(source);
  const sections = headings.filter((h) => h.level === 2);
  return (
    <div className="mx-auto max-w-[820px] px-4 pb-24 pt-14 sm:px-6 lg:pt-20">
      <h1 className="text-4xl font-extrabold tracking-tight sm:text-5xl">{title}</h1>
      <nav aria-label="Contents" className="mt-8 rounded-[20px] border bg-muted/40 p-6">
        <p className="text-xs font-bold tracking-[0.08em] text-primary-strong">CONTENTS</p>
        <ol className="mt-3 grid gap-x-8 gap-y-1.5 text-sm sm:grid-cols-2">
          {sections.map((h) => (
            <li key={h.id}>
              <a href={`#${h.id}`} className="text-foreground/80 hover:text-primary">
                {h.text}
              </a>
            </li>
          ))}
        </ol>
      </nav>
      <div className={DOCUMENT_STYLE}>{content}</div>
    </div>
  );
}
