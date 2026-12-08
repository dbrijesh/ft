/* Mapping canvas (spec 11.5): the profile as a graph. Source columns on the left, target fields on the right, function nodes between.
   The server compiles the graph to a definition and back; live values come from the sample file. Same visual style as every other canvas. */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { addEdge, Background, BackgroundVariant, Controls, Handle, Position, ReactFlow, ReactFlowProvider, useEdgesState, useNodesState,
  useReactFlow, type Connection, type Edge, type Node, type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { AlertTriangle, LayoutGrid, Plus, Trash2, Undo2, Wand2 } from "lucide-react";
import { get, post } from "@/lib/api/client";
import { Alert } from "@/components/ui/Layout";
import { Field, Select } from "@/components/ui/Form";
import { edgeStyle, KIND_ICON, layoutElk, nodeFrame, StatusDot } from "@/components/flow/Flow";

type Live = { nodes: Record<string, { out?: string; type?: string; error?: string; in?: Record<string, string> }>; fields: Record<string, any>; rows: number; error?: string };
const FN_TYPES = ["format", "convert", "combine", "condition", "lookup", "company_map"];
const KIND: Record<string, string> = { format: "Format", convert: "Convert", combine: "Combine", condition: "Condition", lookup: "Lookup", company_map: "Company map",
  constant: "Constant", expression: "Expression", split: "Split", aggregate: "Aggregate", filter: "Filter rows", validate: "Check", note: "Note" };
const H = "!h-2 !w-2 !border-0 !bg-line-strong";

function shell(_status: string, selected: boolean, width = 220) {
  return nodeFrame(selected, width);
}
function LiveLine({ live }: { live?: { out?: string; error?: string } }) {
  if (!live) return null;
  if (live.error) return <div className="mt-1 truncate text-bad" title={live.error}>{live.error}</div>;
  return <div className="mt-1 truncate font-mono text-[11px] text-brand-700" title={live.out}>= {live.out === "" ? "(blank)" : live.out}</div>;
}

function KindLabel({ type }: { type: string }) {
  const Icon = KIND_ICON[type];
  return <span className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-ink-muted">{Icon && <Icon size={12} aria-hidden />}{KIND[type] || type}</span>;
}

function SourceNode({ data, selected }: NodeProps<Node<any>>) {
  const cols: string[] = data.columns || [];
  return (
    <div {...shell("done", selected, 200)} role="group" aria-label="Source file columns">
      <div className="border-b border-line px-2.5 py-1.5 font-semibold">Source file</div>
      {cols.map((c) => (
        <div key={c} className="relative px-2.5 py-1">
          <div className="truncate">{c}</div>
          {data.live?.[c] !== undefined && <div className="truncate font-mono text-[11px] text-ink-muted">{data.live[c]}</div>}
          <Handle type="source" id={`col:${c}`} position={Position.Right} className={H} />
        </div>
      ))}
      {!cols.length && <div className="px-2.5 py-2 text-ink-muted">Add a sample file to see columns.</div>}
    </div>
  );
}

function TargetNode({ data, selected }: NodeProps<Node<any>>) {
  return (
    <div {...shell("done", selected, 240)} role="group" aria-label="Target fields">
      <div className="border-b border-line px-2.5 py-1.5 font-semibold">{data.label || "Target fields"}</div>
      {(data.order as string[]).map((f) => {
        const lf = data.fields?.[f];
        const bad = lf && (lf.error || lf.ok < lf.total);
        return (
          <div key={f} className={`relative px-2.5 py-1 ${data.focus === f ? "bg-brand-50 outline outline-2 outline-brand-400" : ""}`}>
            <Handle type="target" id={`field:${f}`} position={Position.Left} className={H} />
            <div className="flex justify-between gap-2"><span className="truncate font-mono">{f}</span>
              {lf && <span className={bad ? "text-bad" : "text-brand-700"}>{lf.error ? "!" : `${lf.ok}/${lf.total}`}</span>}</div>
            {lf?.value !== undefined && lf?.value !== null && <div className="truncate font-mono text-[11px] text-ink-muted">{String(lf.value)}</div>}
            {lf?.error && <div className="truncate text-[11px] text-bad" title={lf.error}>{lf.error}</div>}
          </div>
        );
      })}
    </div>
  );
}

export function inputCount(type: string, data: any) {
  if (type === "expression") {
    const used = [...String(data.expr || "").matchAll(/\$in(\d+)/g)].map((m) => Number(m[1]));
    return Math.min(8, Math.max(used.length ? Math.max(...used) + 2 : 1, 1));
  }
  const args = (data.args || []) as any[];
  return Math.max(1, args.filter((a) => "input" in a).length);
}

function FnNode({ type, data, selected }: NodeProps<Node<any>>) {
  const review = !!data.needs_review;
  const status = review ? "review" : data.live?.error ? "failed" : data.live ? "done" : "pending";
  const n = type === "constant" ? 0 : inputCount(type, data);
  const title = type === "constant" ? `Constant` : type === "expression" ? "Expression" : `${KIND[type] || type}: ${data.fn}`;
  const body = type === "constant" ? JSON.stringify(data.value) : type === "expression" ? (data.expr || (review ? "Needs review" : "Empty"))
    : (data.args || []).map((a: any) => ("input" in a ? `in${a.input}` : a.literal)).join(", ");
  return (
    <div {...shell(status, selected)} style={{ ...shell(status, selected).style, ...(review ? { borderColor: "#c58a00", borderStyle: "dashed" } : {}) }}
      role="group" aria-label={`${title}${review ? ", needs review" : ""}`}>
      {Array.from({ length: n }).map((_, i) => (
        <Handle key={i} type="target" id={`in${i}`} position={Position.Left} className={H} style={{ top: 18 + i * 14 }} />
      ))}
      <div className="px-2.5 py-1.5" style={{ minHeight: 18 + n * 14 }}>
        <div className="flex items-center justify-between gap-1">
          <KindLabel type={type} />
          {review ? <span className="inline-flex items-center gap-0.5 text-[10px] font-semibold text-warn"><AlertTriangle size={11} aria-hidden />Needs review</span>
            : <StatusDot status={status === "done" ? "ok" : status} />}
        </div>
        <div className="truncate font-semibold">{type === "expression" || type === "constant" ? title : data.fn}</div>
        <div className="truncate font-mono text-[11px] text-ink-soft" title={body}>{body}</div>
        {review && data.legacy_rule && <div className="truncate text-[11px] text-ink-muted" title={data.legacy_rule}>Legacy: {data.legacy_rule}</div>}
        <LiveLine live={data.live} />
      </div>
      <Handle type="source" id="out" position={Position.Right} className={H} />
    </div>
  );
}

function OtherNode({ type, data, selected }: NodeProps<Node<any>>) {
  const review = !!data.needs_review;
  const f = shell(type === "note" ? "pending" : "done", selected);
  return (
    <div {...f} style={{ ...f.style, ...(review ? { borderColor: "#c58a00", borderStyle: "dashed", background: "#fffaf0" } : {}) }} role="group"
      aria-label={`${KIND[type] || type}${review ? ", needs review" : ""}`}>
      <div className="px-2.5 py-1.5">
        <KindLabel type={type} />
        <div className="whitespace-pre-wrap">{type === "note" ? data.text : type === "filter" ? data.condition : type === "split" ? (data.by || []).join(", ") :
          type === "validate" ? `${data.rule} ${data.field || ""}` : "Settings on the form"}</div>
      </div>
    </div>
  );
}

const NODE_TYPES = { source: SourceNode, target: TargetNode, ...Object.fromEntries([...FN_TYPES, "constant", "expression"].map((t) => [t, FnNode])),
  split: OtherNode, aggregate: OtherNode, filter: OtherNode, validate: OtherNode, note: OtherNode };

export const toRf = (g: any): { nodes: Node[]; edges: Edge[] } => ({
  nodes: (g.nodes || []).map((n: any) => ({ id: n.id, type: n.type, position: n.position || { x: 0, y: 0 }, data: { ...(n.data || {}) },
    deletable: !["source", "target"].includes(n.type) })),
  edges: (g.edges || []).map((e: any) => ({ ...e, ...edgeStyle("done") })),
});
export const fromRf = (nodes: Node[], edges: Edge[]) => ({
  nodes: nodes.map((n) => { const { live: _l, fields: _f, focus: _x, label: _y, ...data } = n.data as any; return { id: n.id, type: n.type, position: n.position, data }; }),
  edges: edges.map((e) => ({ id: e.id, source: e.source, sourceHandle: e.sourceHandle, target: e.target, targetHandle: e.targetHandle })),
});

export type CanvasProps = {
  def: any; headers: string[]; fieldPaths: { path: string; label: string }[]; sampleId: string | null; canEdit: boolean; targetLabel?: string;
  initial: any | null; focus?: string | null; suggest?: string | null; funcs: { name: string; min: number; max: number; doc: string }[];
  onApply: (definition: any, canvas: any) => void;
};

export function MappingCanvas(props: CanvasProps) {
  return <ReactFlowProvider><CanvasInner {...props} /></ReactFlowProvider>;
}

function CanvasInner({ def, headers, fieldPaths, sampleId, canEdit, targetLabel, initial, focus, suggest, funcs, onApply }: CanvasProps) {
  const rf = useReactFlow();
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [sel, setSel] = useState<string | null>(null);
  const [live, setLive] = useState<Live | null>(null);
  const [row, setRow] = useState(0);
  const [errors, setErrors] = useState<{ field: string; message: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const [changed, setChanged] = useState(false);
  const [suggestUsed, setSuggestUsed] = useState(false);
  // undo: snapshots taken before each change; typing into one node within a second counts as one change
  const history = useRef<{ nodes: Node[]; edges: Edge[] }[]>([]);
  const lastSnap = useRef<{ key: string; at: number }>({ key: "", at: 0 });
  const [undoCount, setUndoCount] = useState(0);
  const snap = (key = "") => {
    const now = Date.now();
    if (key && lastSnap.current.key === key && now - lastSnap.current.at < 1000) { lastSnap.current.at = now; return; }
    lastSnap.current = { key, at: now };
    history.current = [...history.current.slice(-49), { nodes, edges }];
    setUndoCount(history.current.length);
  };
  const undo = () => {
    const prev = history.current.pop();
    if (!prev) return;
    setNodes(prev.nodes);
    setEdges(prev.edges);
    lastSnap.current = { key: "", at: 0 };
    setUndoCount(history.current.length);
    setChanged(true);
  };

  const load = useCallback(async (g: any | null) => {
    const graph = g ?? await post<any>("/mapping/canvas/decompile", { definition: def, columns: headers });
    const rf = toRf(graph);
    const needsLayout = rf.nodes.every((n) => n.position.x === 0 && n.position.y === 0);
    setNodes(rf.nodes);
    setEdges(rf.edges);
    if (needsLayout) relayout(rf.nodes, rf.edges);
    setChanged(false);
  }, [def, headers]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { load(initial); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (focus) setSel("target"); }, [focus]);

  async function relayout(ns = nodes, es = edges) {
    const heights = (n: Node) => n.type === "source" ? 40 + ((n.data as any).columns?.length || 1) * 34 : n.type === "target" ? 40 + ((n.data as any).order?.length || 1) * 34 : 90;
    const pos = await layoutElk(ns.map((n) => ({ id: n.id, width: n.type === "target" ? 240 : n.type === "source" ? 200 : 220, height: heights(n) })), es);
    setNodes((cur) => cur.map((n) => ({ ...n, position: pos[n.id] ?? n.position })));
  }

  const graph = useMemo(() => fromRf(nodes, edges), [nodes, edges]);
  const graphKey = useMemo(() => JSON.stringify({ n: graph.nodes.map((n) => [n.id, n.type, n.data]), e: graph.edges }), [graph]);

  // live values, debounced
  useEffect(() => {
    if (!sampleId || !nodes.length) return;
    const t = setTimeout(() => {
      post<Live>("/mapping/canvas/live", { canvas: graph, base: def, sample_file_id: sampleId, row_index: row }).then(setLive).catch(() => setLive(null));
    }, 500);
    return () => clearTimeout(t);
  }, [graphKey, sampleId, row]); // eslint-disable-line react-hooks/exhaustive-deps

  const srcLive = useMemo(() => {
    const out: Record<string, string> = {};
    edges.filter((e) => e.source === "source" && e.sourceHandle?.startsWith("col:")).forEach((e) => {
      const v = e.target === "target" ? live?.fields?.[String(e.targetHandle).slice(6)]?.value : live?.nodes?.[e.target]?.in?.[String(e.targetHandle)];
      if (v !== undefined && v !== null) out[e.sourceHandle!.slice(4)] = String(v);
    });
    return out;
  }, [live, edges]);

  const view: Node[] = useMemo(() => nodes.map((n) => {
    if (n.type === "target") return { ...n, data: { ...n.data, fields: live?.fields, focus, label: targetLabel } };
    if (n.type === "source") return { ...n, data: { ...n.data, live: srcLive } };
    return { ...n, data: { ...n.data, live: live?.nodes?.[n.id] } };
  }), [nodes, live, focus, targetLabel, srcLive]);

  const onConnect = useCallback((c: Connection) => {
    snap();
    setEdges((es) => addEdge({ ...c, id: `e${Date.now()}`, ...edgeStyle("done") },
      es.filter((e) => !(e.target === c.target && e.targetHandle === c.targetHandle))));
    setChanged(true);
  }, [setEdges, nodes, edges]); // eslint-disable-line react-hooks/exhaustive-deps

  const patch = (id: string, d: any) => { snap(`patch:${id}:${Object.keys(d).join(",")}`); setNodes((ns) => ns.map((n) => (n.id === id ? { ...n, data: { ...n.data, ...d } } : n))); setChanged(true); };
  const remove = (id: string) => { snap(); setNodes((ns) => ns.filter((n) => n.id !== id)); setEdges((es) => es.filter((e) => e.source !== id && e.target !== id)); setSel(null); setChanged(true); };
  const add = (type: string, data: any, connectTo?: string) => {
    snap();
    const id = `u${Date.now().toString(36)}`;
    const tgt = nodes.find((n) => n.type === "target");
    // drop it in the step column, below the lowest step already there, so it never covers another node; then bring it into view
    const x = (tgt?.position.x ?? 600) - 300;
    const col = nodes.filter((n) => n.type !== "source" && n.type !== "target" && Math.abs(n.position.x - x) < 260);
    const y = col.length ? Math.max(...col.map((n) => n.position.y + (n.measured?.height ?? 70))) + 30 : (tgt?.position.y ?? 0);
    setNodes((ns) => [...ns.map((n) => ({ ...n, selected: false })), { id, type, position: { x, y }, data, selected: true }]);
    window.setTimeout(() => rf.setCenter(x + 90, y + 40, { zoom: Math.max(rf.getZoom(), 0.8), duration: 300 }), 50);
    if (connectTo) setEdges((es) => [...es.filter((e) => !(e.target === "target" && e.targetHandle === `field:${connectTo}`)),
      { id: `e${id}`, source: id, sourceHandle: "out", target: "target", targetHandle: `field:${connectTo}`, ...edgeStyle("done") }]);
    setSel(id);
    setChanged(true);
  };

  async function apply() {
    setBusy(true);
    try {
      const r = await post<any>("/mapping/canvas/compile", { canvas: graph, base: def });
      setErrors(r.errors || []);
      if (r.ok) { onApply(r.definition, graph); setChanged(false); }
    } finally { setBusy(false); }
  }

  const s = nodes.find((n) => n.id === sel);
  const review = nodes.filter((n) => (n.data as any).needs_review);
  return (
    <div className="space-y-3">
      {review.length > 0 && <Alert tone="warn" title={`${review.length} item(s) need review`}>
        They have a dashed amber border. An Expression node is a legacy rule that could not be translated: write the expression, connect it to its field, then apply.
        A note explains a field that did not match every example; select it to see the records it missed. Unconnected nodes are ignored.</Alert>}
      {suggest && focus && !suggestUsed && canEdit && <Alert tone="info" title={`Suggested expression for ${focus}`}>
        <code className="break-all">{suggest}</code>
        <div className="mt-2"><button className="btn btn-sm" onClick={() => { add("expression", { expr: suggest }, focus); setSuggestUsed(true); }}><Wand2 size={14} aria-hidden /> Add it to the canvas</button></div>
      </Alert>}
      {errors.length > 0 && <Alert tone="bad" title="The canvas cannot become a profile yet"><ul className="list-disc pl-5">{errors.map((e, i) => <li key={i}>{e.message}</li>)}</ul></Alert>}
      {live?.error && <Alert tone="warn">{live.error}</Alert>}
      <div className="flex flex-wrap items-center gap-2">
        {canEdit && <>
          <button className="btn btn-sm" onClick={() => add("expression", { expr: "" })}><Plus size={14} aria-hidden /> Expression</button>
          <button className="btn btn-sm" onClick={() => add("constant", { value: "" })}><Plus size={14} aria-hidden /> Constant</button>
          <button className="btn btn-sm" onClick={() => add("format", { fn: "trim", args: [{ input: 0 }], kwargs: {} })}><Plus size={14} aria-hidden /> Format</button>
          <button className="btn btn-sm" onClick={() => add("convert", { fn: "to_minor", args: [{ input: 0 }], kwargs: {} })}><Plus size={14} aria-hidden /> Convert</button>
          <button className="btn btn-sm" onClick={() => add("combine", { fn: "concat", args: [{ input: 0 }, { input: 1 }], kwargs: {} })}><Plus size={14} aria-hidden /> Combine</button>
          <button className="btn btn-sm" onClick={() => add("note", { text: "Note" })}><Plus size={14} aria-hidden /> Note</button>
        </>}
        {canEdit && <button className="btn btn-sm btn-ghost" disabled={!undoCount} onClick={undo} title="Ctrl+Z"><Undo2 size={14} aria-hidden /> Undo</button>}
        <button className="btn btn-sm btn-ghost" onClick={() => { snap(); relayout(); }}><LayoutGrid size={14} aria-hidden /> Tidy layout</button>
        <button className="btn btn-sm btn-ghost" onClick={() => load(null)}>Rebuild from the form</button>
        {sampleId && live && live.rows > 1 && <label className="ml-auto flex items-center gap-1 text-[12px]">Sample row
          <input type="number" className="input !w-20" min={1} max={live.rows} value={row + 1} onChange={(e) => setRow(Math.max(0, Number(e.target.value) - 1))} /> of {live.rows}</label>}
        {canEdit && <button className={`btn btn-sm btn-primary ${sampleId && live ? "" : "ml-auto"}`} disabled={busy || !changed} onClick={apply}>Apply to the profile</button>}
      </div>
      <div className="flex gap-3">
        <div className="h-[72vh] min-h-[560px] flex-1 rounded-md border border-line bg-surface-sunken" aria-label="Mapping canvas"
          onKeyDown={(e) => { if (canEdit && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !(e.target as HTMLElement).closest("input,textarea,select")) { e.preventDefault(); undo(); } }}>
          <ReactFlow nodes={view} edges={edges} nodeTypes={NODE_TYPES} onNodesChange={(c) => { if (c.getByType("remove").length) snap(); onNodesChange(c); if (c.toArray().some((x) => x.type !== "select" && x.type !== "dimensions")) setChanged(true); }}
            onEdgesChange={(c) => { if (c.getByType("remove").length) { snap(); setChanged(true); } onEdgesChange(c); }} onNodeDragStart={() => snap()} onConnect={canEdit ? onConnect : undefined}
            nodesDraggable={canEdit} nodesConnectable={canEdit} onNodeClick={(_, n) => setSel(n.id)} onPaneClick={() => setSel(null)}
            fitView fitViewOptions={{ padding: 0.08, minZoom: 0.7, maxZoom: 1 }} minZoom={0.2} proOptions={{ hideAttribution: true }} deleteKeyCode={canEdit ? ["Delete", "Backspace"] : null}>
            <Background variant={BackgroundVariant.Dots} gap={16} size={1} color="#d9dee3" />
            <Controls showInteractive={false} />
          </ReactFlow>
        </div>
        {s && <aside className="w-80 shrink-0 space-y-3 rounded-md border border-line bg-white p-3" aria-label="Selected node">
          <NodeEditor n={s} canEdit={canEdit} funcs={funcs} fieldPaths={fieldPaths} onPatch={(d) => patch(s.id, d)} onRemove={() => remove(s.id)}
            liveIn={live?.nodes?.[s.id]?.in} />
        </aside>}
      </div>
      <p className="text-[12px] text-ink-muted">Drag from a column or a node's right edge to an input. Each field takes one connection; a new one replaces the old.
        Select a connection and press Delete to remove it. Changes reach the profile when you apply them, and are kept when you save the draft.</p>
    </div>
  );
}

function NodeEditor({ n, canEdit, funcs, fieldPaths, onPatch, onRemove, liveIn }: { n: Node; canEdit: boolean; funcs: CanvasProps["funcs"];
  fieldPaths: CanvasProps["fieldPaths"]; onPatch: (d: any) => void; onRemove: () => void; liveIn?: Record<string, string> }) {
  const d = n.data as any;
  const t = n.type as string;
  if (t === "source") return <><h3 className="font-semibold">Source file</h3><p className="text-[12px] text-ink-muted">Columns come from the sample file on the Source file tab.</p></>;
  if (t === "target") {
    const missing = fieldPaths.filter((f) => !(d.order as string[]).includes(f.path));
    return (
      <>
        <h3 className="font-semibold">Target fields</h3>
        <p className="text-[12px] text-ink-muted">Shows each field's result on the sample: records that produced a valid value, out of all records.</p>
        {canEdit && missing.length > 0 && <Field label="Add a field"><Select value="" onChange={(e) => e.target.value && onPatch({ order: [...d.order, e.target.value] })}
          options={[{ value: "", label: "Choose a field" }, ...missing.map((f) => ({ value: f.path, label: `${f.label} (${f.path})` }))]} /></Field>}
      </>
    );
  }
  const ro = !canEdit;
  return (
    <>
      <div className="flex items-center justify-between"><h3 className="font-semibold">{KIND[t] || t}</h3>
        {canEdit && <button className="btn btn-ghost btn-sm" aria-label="Delete node" onClick={onRemove}><Trash2 size={14} aria-hidden /></button>}</div>
      {d.needs_review && <Alert tone="warn" title="From the legacy export">
        <div className="text-[12px]">Legacy field <code>{d.legacy_target}</code>{d.target && <> maps to <code>{d.target}</code></>}.</div>
        <div className="mt-1 break-all font-mono text-[12px]">{d.legacy_rule}</div>
        {d.reason && <div className="mt-1 text-[12px]">{d.reason}</div>}
        {canEdit && <button className="btn btn-sm mt-2" onClick={() => onPatch({ needs_review: false })}>Mark as reviewed</button>}
      </Alert>}
      {t === "constant" && <Field label="Value"><input className="input" disabled={ro} value={d.value ?? ""} onChange={(e) => onPatch({ value: e.target.value })} /></Field>}
      {t === "expression" && <Field label="Expression" help="Use $in0, $in1 for the connected inputs, or col('Column') to read a column.">
        <textarea className="input min-h-[110px] font-mono text-[12px]" disabled={ro} value={d.expr || ""} onChange={(e) => onPatch({ expr: e.target.value })} /></Field>}
      {t === "note" && <Field label="Text"><textarea className="input min-h-[90px]" disabled={ro} value={d.text || ""} onChange={(e) => onPatch({ text: e.target.value })} /></Field>}
      {t === "note" && Array.isArray(d.failing) && d.failing.length > 0 && <div className="space-y-1 text-[12px]">
        <div className="label">Records the rule missed{d.target && <> for <code>{d.target}</code></>}</div>
        <ul className="space-y-1">{d.failing.slice(0, 5).map((f: any, i: number) => (
          <li key={i} className="rounded bg-surface-alt p-1.5">Expected <code className="break-all">{String(f.expected)}</code><br />got <code className="break-all">{String(f.got)}</code></li>))}</ul>
        <p className="text-ink-muted">Select the node feeding {d.target || "the field"} and change its function, or add an Expression node and connect it instead.</p>
        {canEdit && d.needs_review && <button className="btn btn-sm" onClick={() => onPatch({ needs_review: false })}>Mark as reviewed</button>}
      </div>}
      {FN_TYPES.includes(t) && <>
        <Field label="Function" help={funcs.find((f) => f.name === d.fn)?.doc}>
          <Select value={d.fn} disabled={ro} onChange={(e) => onPatch({ fn: e.target.value })} options={funcs.map((f) => ({ value: f.name, label: f.name }))} /></Field>
        <div className="space-y-2">
          <div className="label">Arguments</div>
          {(d.args as any[]).map((a, i) => (
            <div key={i} className="flex items-center gap-1">
              <select aria-label={`Argument ${i + 1} kind`} className="input !w-28" disabled={ro} value={"input" in a ? "input" : "literal"}
                onChange={(e) => {
                  const used = (d.args as any[]).filter((x) => "input" in x).length;
                  const args = [...d.args]; args[i] = e.target.value === "input" ? { input: used } : { literal: "''" };
                  let k = 0; onPatch({ args: args.map((x) => ("input" in x ? { input: k++ } : x)) });
                }}>
                <option value="input">Input</option><option value="literal">Value</option></select>
              {"input" in a ? <span className="font-mono text-[12px]">in{a.input}{liveIn?.[`in${a.input}`] !== undefined && <span className="text-ink-muted"> = {liveIn[`in${a.input}`]}</span>}</span>
                : <input className="input font-mono text-[12px]" aria-label={`Argument ${i + 1} value`} disabled={ro} value={a.literal}
                  onChange={(e) => { const args = [...d.args]; args[i] = { literal: e.target.value }; onPatch({ args }); }} />}
              {canEdit && <button className="btn btn-ghost btn-sm" aria-label={`Remove argument ${i + 1}`} onClick={() => {
                let k = 0; onPatch({ args: (d.args as any[]).filter((_, j) => j !== i).map((x) => ("input" in x ? { input: k++ } : x)) }); }}><Trash2 size={12} aria-hidden /></button>}
            </div>
          ))}
          {canEdit && <div className="flex gap-1">
            <button className="btn btn-sm" onClick={() => onPatch({ args: [...d.args, { input: (d.args as any[]).filter((x) => "input" in x).length }] })}>Add input</button>
            <button className="btn btn-sm" onClick={() => onPatch({ args: [...d.args, { literal: "''" }] })}>Add value</button></div>}
          <p className="text-[12px] text-ink-muted">Values are written as expressions: text in single quotes, numbers as they are.</p>
        </div>
      </>}
      {["split", "aggregate", "filter", "validate"].includes(t) && <p className="text-[12px] text-ink-muted">Change this on the form tabs. It is shown here so the whole profile is in one place.</p>}
    </>
  );
}

/** Loads the stored canvas for a version (or null to decompile). */
export async function loadVersionCanvas(pid: string, vid: string) {
  const r = await get<any>(`/mapping/profiles/${pid}/versions/${vid}/canvas`);
  return r.stored ? r.canvas : null;
}
