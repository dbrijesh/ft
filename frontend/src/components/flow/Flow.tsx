/* One style for every React Flow canvas (spec 17): white nodes with thin grey borders and a small icon per node type, status as a
   coloured dot and label; edges grey, animated dashes while in flight, green when complete, red when failed. Layout by elkjs. */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Background, BackgroundVariant, Controls, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, type Edge, type Node,
  type NodeProps } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { ArrowRightLeft, Building2, CheckCheck, CircleDollarSign, Cog, FileText, Inbox, Layers, Mail, Send, Server, Split, StickyNote, Type,
  Variable, type LucideIcon } from "lucide-react";
import ELK from "elkjs/lib/elk.bundled.js";

export type FlowStatus = "done" | "ok" | "live" | "in_flight" | "pending" | "partial" | "failed" | "disabled" | "review" | string;
export type FlowNodeIn = { id: string; type?: string; label: string; sub?: ReactNode; status?: FlowStatus; data?: Record<string, any>; width?: number };
export type FlowEdgeIn = { id?: string; source: string; target: string; status?: FlowStatus; label?: string; dashed?: boolean };

export const STATUS_COLOR: Record<string, string> = {
  done: "#54B848", ok: "#54B848", live: "#54B848", completed: "#54B848", in_flight: "#1d5fa8", sending: "#1d5fa8", pending: "#9aa5b1",
  waiting: "#9aa5b1", partial: "#c58a00", review: "#c58a00", warn: "#c58a00", failed: "#b3261e", bad: "#b3261e", disabled: "#c5ccd3",
};
const STATUS_TEXT: Record<string, string> = {
  done: "Done", ok: "OK", live: "Live", in_flight: "In flight", pending: "Waiting", partial: "Partly done", failed: "Failed", disabled: "Off",
  review: "Needs review",
};
export const statusColor = (s?: string) => STATUS_COLOR[s || "pending"] || STATUS_COLOR.pending;

const elk = new ELK();
const NODE_H = 64;

export async function layoutElk(nodes: { id: string; width?: number; height?: number }[], edges: { source: string; target: string }[],
                                direction: "RIGHT" | "DOWN" = "RIGHT"): Promise<Record<string, { x: number; y: number }>> {
  const g = await elk.layout({
    id: "root",
    layoutOptions: { "elk.algorithm": "layered", "elk.direction": direction, "elk.spacing.nodeNode": "28", "elk.layered.spacing.nodeNodeBetweenLayers": "64",
      "elk.layered.nodePlacement.strategy": "BRANDES_KOEPF" },
    children: nodes.map((n) => ({ id: n.id, width: n.width ?? 220, height: n.height ?? NODE_H })),
    edges: edges.filter((e) => nodes.some((n) => n.id === e.source) && nodes.some((n) => n.id === e.target))
      .map((e, i) => ({ id: `e${i}`, sources: [e.source], targets: [e.target] })),
  });
  return Object.fromEntries((g.children || []).map((c) => [c.id, { x: c.x || 0, y: c.y || 0 }]));
}

export const KIND_ICON: Record<string, LucideIcon> = {
  source: FileText, lane: Split, paytype: Split, outbound: Send, transport: ArrowRightLeft, processor: Server, ack: CheckCheck, customer: Building2,
  settlement: CircleDollarSign, files: Layers, mailbox: Inbox, email: Mail, target: Layers, format: Type, convert: Cog, combine: Layers,
  condition: Split, lookup: Inbox, company_map: Building2, constant: Variable, expression: Variable, note: StickyNote,
};

/** Status dot and label, shared by every canvas node. */
export function StatusDot({ status }: { status?: string }) {
  if (!status) return null;
  return (
    <span className="inline-flex shrink-0 items-center gap-1 text-[11px] text-ink-muted">
      <span className="inline-block h-2 w-2 rounded-full" style={{ background: statusColor(status) }} aria-hidden />{STATUS_TEXT[status] || status}
    </span>
  );
}

/** The outer frame every canvas node uses: white, thin grey border, brand ring when selected. */
export function nodeFrame(selected: boolean, width = 220) {
  return { className: `rounded-md border bg-white text-[12px] ${selected ? "border-brand-500 ring-2 ring-brand-200" : "border-line-strong"}`, style: { width } };
}

/** The shared node card. Handles on left and right (or top and bottom when vertical). */
export function ThNode({ data, selected }: NodeProps<Node<{ label: string; sub?: ReactNode; status?: string; kind?: string; type?: string; vertical?: boolean;
  width?: number; handles?: boolean }>>) {
  const Icon = KIND_ICON[data.type || ""] || FileText;
  return (
    <div {...nodeFrame(!!selected, data.width ?? 220)} role="group"
      aria-label={`${data.kind ? data.kind + ": " : ""}${data.label}${data.status ? ", " + (STATUS_TEXT[data.status] || data.status) : ""}`}>
      {data.handles !== false && <Handle type="target" position={data.vertical ? Position.Top : Position.Left} className="!h-2 !w-2 !border-0 !bg-line-strong" />}
      <div className="px-2.5 py-1.5">
        <div className="flex items-center justify-between gap-2">
          <span className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-ink-muted"><Icon size={12} aria-hidden />{data.kind}</span>
          <StatusDot status={data.status} />
        </div>
        <div className="truncate font-semibold text-ink" title={data.label}>{data.label}</div>
        {data.sub && <div className="truncate text-ink-muted">{data.sub}</div>}
      </div>
      {data.handles !== false && <Handle type="source" position={data.vertical ? Position.Bottom : Position.Right} className="!h-2 !w-2 !border-0 !bg-line-strong" />}
    </div>
  );
}

export const NODE_TYPES = { th: ThNode };

const EDGE_COLOR: Record<string, string> = { done: "#54B848", ok: "#54B848", live: "#54B848", completed: "#54B848", failed: "#b3261e", bad: "#b3261e" };

/** Edges: grey by default, green when complete, red when failed, animated dashes while in flight. */
export function edgeStyle(status?: string, dashed?: boolean) {
  const c = EDGE_COLOR[status || ""] || "#9aa5b1";
  return { animated: status === "in_flight" || status === "sending", style: { stroke: c, strokeWidth: 1.6, strokeDasharray: dashed ? "5 4" : undefined },
    markerEnd: { type: MarkerType.ArrowClosed, color: c, width: 16, height: 16 } };
}

const KIND_LABEL: Record<string, string> = {
  source: "Source file", lane: "Payment type", outbound: "Outbound file", transport: "Transport", processor: "Processor", ack: "Acknowledgement",
  customer: "Customer", paytype: "Payment type", settlement: "Settlement",
};

/** Read-only graph with automatic layout: file journey, routing diagram, payables flow. */
export function FlowGraph({ nodes, edges, height = 420, direction = "RIGHT", onNodeClick, caption, nodeWidth = 220 }: {
  nodes: FlowNodeIn[]; edges: FlowEdgeIn[]; height?: number; direction?: "RIGHT" | "DOWN"; onNodeClick?: (n: FlowNodeIn) => void; caption: string;
  nodeWidth?: number;
}) {
  const [pos, setPos] = useState<Record<string, { x: number; y: number }> | null>(null);
  const key = useMemo(() => JSON.stringify([nodes.map((n) => n.id), edges.map((e) => [e.source, e.target])]), [nodes, edges]);
  useEffect(() => {
    let live = true;
    layoutElk(nodes.map((n) => ({ id: n.id, width: n.width ?? nodeWidth })), edges, direction).then((p) => live && setPos(p));
    return () => {
      live = false;
    };
  }, [key, direction, nodeWidth]); // eslint-disable-line react-hooks/exhaustive-deps
  const rfNodes: Node[] = useMemo(() => nodes.map((n) => ({
    id: n.id, type: "th", position: pos?.[n.id] ?? { x: 0, y: 0 }, draggable: false, connectable: false,
    data: { label: n.label, sub: n.sub, status: n.status, type: n.type, kind: KIND_LABEL[n.type || ""] ?? n.type, vertical: direction === "DOWN", width: n.width ?? nodeWidth },
  })), [nodes, pos, direction, nodeWidth]);
  const rfEdges: Edge[] = useMemo(() => edges.map((e, i) => ({ id: e.id ?? `e${i}`, source: e.source, target: e.target, label: e.label,
    ...edgeStyle(e.status, e.dashed) })), [edges]);
  return (
    <figure className="m-0">
      <figcaption className="sr-only">{caption}</figcaption>
      <div style={{ height }} className="rounded-md border border-line bg-surface-sunken">
        {pos && (
          <ReactFlowProvider>
            <ReactFlow nodes={rfNodes} edges={rfEdges} nodeTypes={NODE_TYPES} fitView fitViewOptions={{ padding: 0.15 }} proOptions={{ hideAttribution: true }}
              nodesDraggable={false} nodesConnectable={false} elementsSelectable={!!onNodeClick} minZoom={0.2}
              onNodeClick={(_, n) => onNodeClick?.(nodes.find((x) => x.id === n.id)!)}>
              <Background variant={BackgroundVariant.Dots} gap={16} size={1} color="#d9dee3" />
              <Controls showInteractive={false} />
            </ReactFlow>
          </ReactFlowProvider>
        )}
      </div>
      <FlowLegend />
    </figure>
  );
}

export function FlowLegend() {
  return (
    <div className="mt-2 flex flex-wrap gap-3 text-[12px] text-ink-muted" aria-hidden>
      {(["done", "in_flight", "partial", "failed", "pending"] as const).map((s) => (
        <span key={s} className="inline-flex items-center gap-1"><span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: statusColor(s) }} />{STATUS_TEXT[s]}</span>
      ))}
    </div>
  );
}

/** Text alternative listing every node, for screen readers and printing. */
export function FlowTable({ nodes }: { nodes: FlowNodeIn[] }) {
  return (
    <table className="sr-only">
      <caption>Steps</caption>
      <tbody>{nodes.map((n) => <tr key={n.id}><td>{KIND_LABEL[n.type || ""] ?? n.type}</td><td>{n.label}</td><td>{STATUS_TEXT[n.status || ""] ?? n.status}</td></tr>)}</tbody>
    </table>
  );
}
