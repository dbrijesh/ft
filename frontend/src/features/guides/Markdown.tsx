import { Fragment, type ReactNode } from "react";
import { Link } from "react-router-dom";

/** Small markdown renderer for the guides: headings, paragraphs, lists, task lists, tables, code blocks, bold, italic, inline code
 *  and links. It builds React elements (never raw HTML), so guide text cannot inject markup. */
export function inline(text: string, key = "i"): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\*[^*\s][^*]*\*)|(\[[^\]]+\]\([^)\s]+\))/g;
  let last = 0, m: RegExpExecArray | null, n = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const t = m[0];
    const k = `${key}-${n++}`;
    if (m[1]) out.push(<code key={k} className="rounded bg-surface-alt px-1 text-[0.92em]">{t.slice(1, -1)}</code>);
    else if (m[2]) out.push(<strong key={k}>{inline(t.slice(2, -2), k)}</strong>);
    else if (m[3]) out.push(<em key={k}>{inline(t.slice(1, -1), k)}</em>);
    else {
      const [, label, href] = t.match(/^\[([^\]]+)\]\(([^)]+)\)$/)!;
      out.push(href.startsWith("/") ? <Link key={k} to={href}>{label}</Link>
        : /^https?:\/\//.test(href) ? <a key={k} href={href} target="_blank" rel="noreferrer noopener">{label}</a> : <Fragment key={k}>{label}</Fragment>);
    }
    last = m.index + t.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export const slugify = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

export function headings(md: string): { level: number; text: string; id: string }[] {
  let inCode = false;
  return md.split("\n").flatMap((l) => {
    if (l.trim().startsWith("```")) inCode = !inCode;
    const m = !inCode && l.match(/^(#{2,3})\s+(.*)$/);
    return m ? [{ level: m[1].length, text: m[2].replace(/[*`]/g, ""), id: slugify(m[2]) }] : [];
  });
}

export function Markdown({ text }: { text: string }) {
  const lines = text.replace(/\r/g, "").split("\n");
  const blocks: ReactNode[] = [];
  let i = 0, k = 0;
  const isBlockStart = (l: string) => /^(#{1,4}\s|```|\s*[-*]\s|\s*\d+\.\s|\|)/.test(l);
  while (i < lines.length) {
    const l = lines[i];
    const key = `b${k++}`;
    if (!l.trim()) { i++; continue; }
    if (l.trim().startsWith("```")) {
      const code: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) code.push(lines[i++]);
      i++;
      const indent = Math.min(...code.filter((c) => c.trim()).map((c) => c.match(/^\s*/)![0].length), 99);
      blocks.push(<pre key={key} className="my-3 overflow-auto rounded-md bg-surface-alt p-3 text-[12.5px]"><code>{code.map((c) => c.slice(indent === 99 ? 0 : indent)).join("\n")}</code></pre>);
      continue;
    }
    const h = l.match(/^(#{1,4})\s+(.*)$/);
    if (h) {
      const lvl = h[1].length;
      const cls = ["", "text-[22px] font-semibold mb-3", "text-[18px] font-semibold mt-8 mb-2", "text-[15px] font-semibold mt-6 mb-2", "text-[14px] font-semibold mt-4 mb-1"][lvl];
      const Tag = (`h${Math.min(lvl + 0, 4)}`) as "h1" | "h2" | "h3" | "h4";
      blocks.push(<Tag key={key} id={slugify(h[2])} className={`${cls} scroll-mt-20`}>{inline(h[2], key)}</Tag>);
      i++;
      continue;
    }
    if (l.trim().startsWith("|")) {
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        const cells = lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) rows.push(cells);
        i++;
      }
      const [head, ...body] = rows;
      blocks.push(
        <div key={key} className="my-3 overflow-auto"><table className="w-full text-[13px]">
          <thead><tr>{head.map((c, j) => <th key={j} className="th">{inline(c, `${key}h${j}`)}</th>)}</tr></thead>
          <tbody>{body.map((r, ri) => <tr key={ri}>{r.map((c, j) => <td key={j} className="td align-top">{inline(c, `${key}${ri}${j}`)}</td>)}</tr>)}</tbody>
        </table></div>);
      continue;
    }
    const li = l.match(/^(\s*)([-*]|\d+\.)\s+(.*)$/);
    if (li) {
      const ordered = /\d/.test(li[2]);
      const items: { text: string; more: string[] }[] = [];
      while (i < lines.length) {
        const m = lines[i].match(/^(\s*)([-*]|\d+\.)\s+(.*)$/);
        if (m && m[1].length <= li[1].length) { items.push({ text: m[3], more: [] }); i++; continue; }
        if (items.length && lines[i].trim() && (lines[i].startsWith("   ") || lines[i].startsWith("\t"))) { items[items.length - 1].more.push(lines[i]); i++; continue; }
        if (!lines[i].trim() && i + 1 < lines.length && (lines[i + 1].startsWith("   ") || /^(\s*)([-*]|\d+\.)\s/.test(lines[i + 1]))) {
          if (/^(\s*)([-*]|\d+\.)\s/.test(lines[i + 1]) && !!lines[i + 1].match(/^(\s*)\d+\./) !== ordered) break;
          if (items.length) items[items.length - 1].more.push("");
          i++; continue;
        }
        break;
      }
      const L = ordered ? "ol" : "ul";
      blocks.push(
        <L key={key} className={`my-2 ml-5 space-y-1 ${ordered ? "list-decimal" : "list-disc"}`}>
          {items.map((it, j) => {
            const task = it.text.match(/^\[( |x)\]\s+(.*)$/i);
            return (
              <li key={j} className={task ? "list-none -ml-5" : ""}>
                {task ? <label className="flex items-start gap-2"><input type="checkbox" defaultChecked={task[1].toLowerCase() === "x"} className="mt-1" /> <span>{inline(task[2], `${key}${j}`)}</span></label>
                  : inline(it.text, `${key}${j}`)}
                {it.more.length > 0 && <Markdown text={it.more.join("\n")} />}
              </li>);
          })}
        </L>);
      continue;
    }
    const para: string[] = [];
    while (i < lines.length && lines[i].trim() && !isBlockStart(lines[i])) para.push(lines[i++].trim());
    if (!para.length) { para.push(lines[i++].trim()); }
    blocks.push(<p key={key} className="my-2 leading-relaxed">{inline(para.join(" "), key)}</p>);
  }
  return <>{blocks}</>;
}
