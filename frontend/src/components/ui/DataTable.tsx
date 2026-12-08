import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { flexRender, getCoreRowModel, useReactTable, type ColumnDef, type VisibilityState } from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Columns3, Download, Rows3 } from "lucide-react";
import { download, get } from "@/lib/api/client";
import { Empty, ErrorBox, Skeleton } from "./Layout";

export type Col<T> = {
  key: string;
  header: string;
  cell?: (row: T) => ReactNode;
  align?: "right" | "left";
  sortKey?: string; // server sort field; omit to make the column unsortable
  hidden?: boolean; // hidden by default (user can show it)
  width?: string;
};

export type Page<T> = { items: T[]; total: number; page: number; page_size: number };

function usePersisted<T>(key: string, init: T): [T, (v: T) => void] {
  const [v, setV] = useState<T>(() => {
    try {
      const s = localStorage.getItem(key);
      return s ? (JSON.parse(s) as T) : init;
    } catch {
      return init;
    }
  });
  return [v, (nv: T) => {
    setV(nv);
    try {
      localStorage.setItem(key, JSON.stringify(nv));
    } catch {
      /* ignore */
    }
  }];
}

/** Server-backed table: sorting, page sizes 10/20/50, column chooser, density toggle, CSV export, sticky header. */
export function DataTable<T extends Record<string, any>>({
  id, caption, endpoint, query = {}, columns, onRowClick, empty, exportable = false, rowKey = (r: T) => r.id, toolbar, initialSort, selectable,
  onSelectionChange,
}: {
  id: string; caption: string; endpoint: string; query?: Record<string, unknown>; columns: Col<T>[]; onRowClick?: (row: T) => void;
  empty?: { title: string; body?: ReactNode; action?: ReactNode }; exportable?: boolean; rowKey?: (r: T) => string; toolbar?: ReactNode;
  initialSort?: string; selectable?: boolean; onSelectionChange?: (rows: T[]) => void;
}) {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = usePersisted<number>(`th.table.${id}.size`, 20);
  const [dense, setDense] = usePersisted<boolean>(`th.table.${id}.dense`, false);
  const [visibility, setVisibility] = usePersisted<VisibilityState>(
    `th.table.${id}.cols`,
    Object.fromEntries(columns.filter((c) => c.hidden).map((c) => [c.key, false])),
  );
  const [sort, setSort] = useState<string | undefined>(initialSort);
  const [chooser, setChooser] = useState(false);
  const [selected, setSelected] = useState<Record<string, T>>({});
  const qkey = JSON.stringify(query);
  useEffect(() => setPage(1), [qkey]);
  useEffect(() => setSelected({}), [qkey, page]);

  const q = useQuery({
    queryKey: [endpoint, query, page, pageSize, sort],
    queryFn: () => get<Page<T>>(endpoint, { ...query, page, page_size: pageSize, sort }),
    placeholderData: keepPreviousData,
  });

  const defs = useMemo<ColumnDef<T>[]>(
    () =>
      columns.map((c) => ({
        id: c.key,
        header: c.header,
        accessorFn: (r: T) => r[c.key],
        cell: (info) => (c.cell ? c.cell(info.row.original) : (info.getValue() as ReactNode) ?? ""),
        meta: c,
      })),
    [columns],
  );
  const table = useReactTable({
    data: q.data?.items || [],
    columns: defs,
    state: { columnVisibility: visibility },
    onColumnVisibilityChange: (u) => setVisibility(typeof u === "function" ? u(visibility) : u),
    getCoreRowModel: getCoreRowModel(),
    manualPagination: true,
    manualSorting: true,
  });

  const total = q.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const from = total ? (page - 1) * pageSize + 1 : 0;
  const to = Math.min(total, page * pageSize);
  const toggleSel = (r: T) => {
    const k = rowKey(r);
    const n = { ...selected };
    if (n[k]) delete n[k];
    else n[k] = r;
    setSelected(n);
    onSelectionChange?.(Object.values(n));
  };
  const allOnPage = (q.data?.items || []).length > 0 && (q.data?.items || []).every((r) => selected[rowKey(r)]);
  const toggleAll = () => {
    const n: Record<string, T> = allOnPage ? {} : Object.fromEntries((q.data?.items || []).map((r) => [rowKey(r), r]));
    setSelected(n);
    onSelectionChange?.(Object.values(n));
  };
  const chooserRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!chooser) return;
    const h = (e: MouseEvent) => !chooserRef.current?.contains(e.target as Node) && setChooser(false);
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, [chooser]);

  return (
    <div className="card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2">
        <div className="flex flex-wrap items-center gap-2">{toolbar}</div>
        <div className="flex items-center gap-1">
          <button className="btn btn-ghost btn-sm" onClick={() => setDense(!dense)} aria-pressed={dense} title="Row density">
            <Rows3 size={14} aria-hidden /> {dense ? "Compact" : "Comfortable"}
          </button>
          <div className="relative" ref={chooserRef}>
            <button className="btn btn-ghost btn-sm" onClick={() => setChooser(!chooser)} aria-expanded={chooser}>
              <Columns3 size={14} aria-hidden /> Columns
            </button>
            {chooser && (
              <div className="absolute right-0 z-20 mt-1 w-56 rounded-lg border border-line bg-white p-2 shadow-pop">
                {table.getAllLeafColumns().map((c) => (
                  <label key={c.id} className="flex items-center gap-2 rounded px-2 py-1 hover:bg-surface-alt">
                    <input type="checkbox" className="accent-[var(--brand-600)]" checked={c.getIsVisible()} onChange={c.getToggleVisibilityHandler()} />
                    {String(c.columnDef.header)}
                  </label>
                ))}
              </div>
            )}
          </div>
          {exportable && (
            <button
              className="btn btn-ghost btn-sm"
              onClick={() => {
                const p = new URLSearchParams(Object.entries({ ...query, sort, export: "csv" }).filter(([, v]) => v !== undefined && v !== "" && v !== null).map(([k, v]) => [k, String(v)]));
                download(`${endpoint}?${p.toString()}`, "GET", `${id}.csv`);
              }}
            >
              <Download size={14} aria-hidden /> Export CSV
            </button>
          )}
        </div>
      </div>
      {q.isError ? (
        <div className="p-4"><ErrorBox error={q.error} onRetry={() => q.refetch()} /></div>
      ) : q.isLoading ? (
        <Skeleton rows={6} />
      ) : total === 0 ? (
        <Empty title={empty?.title || "Nothing to show."} action={empty?.action}>{empty?.body || "Change the filters or try again later."}</Empty>
      ) : (
        <div className={`max-h-[70vh] overflow-auto ${dense ? "dense" : ""}`}>
          <table className="w-full border-collapse text-[14px]">
            <caption className="sr-only">{caption}</caption>
            <thead className="sticky top-0 z-10">
              <tr>
                {selectable && (
                  <th className="th w-8">
                    <input type="checkbox" aria-label="Select all on this page" className="accent-[var(--brand-600)]" checked={allOnPage} onChange={toggleAll} />
                  </th>
                )}
                {table.getHeaderGroups()[0].headers.map((h) => {
                  const c = (h.column.columnDef.meta as Col<T>);
                  const active = sort === c.sortKey || sort === `-${c.sortKey}`;
                  const desc = sort === `-${c.sortKey}`;
                  return (
                    <th key={h.id} className={`th ${c.align === "right" ? "text-right" : ""}`} style={{ width: c.width }} aria-sort={active ? (desc ? "descending" : "ascending") : undefined}>
                      {c.sortKey ? (
                        <button className="inline-flex items-center gap-1 uppercase hover:text-ink" onClick={() => setSort(active && !desc ? `-${c.sortKey}` : c.sortKey)}>
                          {c.header}
                          {active && (desc ? <ArrowDown size={12} aria-hidden /> : <ArrowUp size={12} aria-hidden />)}
                        </button>
                      ) : (
                        c.header
                      )}
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody className={q.isFetching ? "opacity-70" : ""}>
              {table.getRowModel().rows.map((r) => (
                <tr
                  key={rowKey(r.original)}
                  className={onRowClick ? "cursor-pointer hover:bg-surface-alt" : ""}
                  onClick={(e) => {
                    if ((e.target as HTMLElement).closest("button,a,input,select,label")) return;
                    onRowClick?.(r.original);
                  }}
                  onKeyDown={(e) => e.key === "Enter" && onRowClick?.(r.original)}
                  tabIndex={onRowClick ? 0 : undefined}
                >
                  {selectable && (
                    <td className="td">
                      <input type="checkbox" aria-label="Select row" className="accent-[var(--brand-600)]" checked={!!selected[rowKey(r.original)]} onChange={() => toggleSel(r.original)} />
                    </td>
                  )}
                  {r.getVisibleCells().map((cell) => {
                    const c = cell.column.columnDef.meta as Col<T>;
                    return (
                      <td key={cell.id} className={`td ${c.align === "right" ? "num text-right" : ""}`}>
                        {flexRender(cell.column.columnDef.cell, cell.getContext())}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {total > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-[13px] text-ink-muted">
          <div className="num">
            {from}–{to} of {total.toLocaleString()}
          </div>
          <div className="flex items-center gap-2">
            <label className="flex items-center gap-1">
              Rows
              <select className="input !min-h-0 !w-auto !py-1" value={pageSize} onChange={(e) => { setPageSize(Number(e.target.value)); setPage(1); }}>
                {[10, 20, 50].map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </label>
            <button className="btn btn-sm" disabled={page <= 1} onClick={() => setPage(page - 1)} aria-label="Previous page"><ChevronLeft size={14} aria-hidden /></button>
            <span className="num">Page {page} of {pages}</span>
            <button className="btn btn-sm" disabled={page >= pages} onClick={() => setPage(page + 1)} aria-label="Next page"><ChevronRight size={14} aria-hidden /></button>
          </div>
        </div>
      )}
    </div>
  );
}

/** Simple client-side table for small arrays (no paging). */
export function SimpleTable<T extends Record<string, any>>({ caption, rows, columns, onRowClick, empty, rowKey = (r: T, i: number) => r.id ?? String(i) }: {
  caption: string; rows: T[]; columns: Col<T>[]; onRowClick?: (r: T) => void; empty?: string; rowKey?: (r: T, i: number) => string;
}) {
  if (!rows.length) return <Empty title={empty || "Nothing to show."} />;
  return (
    <div className="overflow-auto">
      <table className="w-full border-collapse text-[14px]">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>{columns.map((c) => <th key={c.key} className={`th ${c.align === "right" ? "text-right" : ""}`}>{c.header}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={rowKey(r, i)} className={onRowClick ? "cursor-pointer hover:bg-surface-alt" : ""} onClick={() => onRowClick?.(r)}>
              {columns.map((c) => (
                <td key={c.key} className={`td ${c.align === "right" ? "num text-right" : ""}`}>{c.cell ? c.cell(r) : r[c.key]}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
