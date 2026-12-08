import { Area, AreaChart, Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

/** DESIGN.md section 2: chart series palette (in order). */
export const SERIES = ["#378a2e", "#54b848", "#1d5fa8", "#8a5a00", "#6b4fbb", "#b3261e", "#0f7c8a", "#7a8a2e"];
const axis = { tick: { fontSize: 11, fill: "#5e6b5c" }, axisLine: { stroke: "#c9d3cd" }, tickLine: { stroke: "#c9d3cd" } };
const tooltip = { contentStyle: { borderRadius: 8, border: "1px solid #e3e9e5", fontSize: 12 } };
const compact = (v: number) => (Math.abs(v) >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : Math.abs(v) >= 1e3 ? `${(v / 1e3).toFixed(0)}k` : String(v));

export type Series = { key: string; label: string };

/** Thin lines, 15% area fill, no dots, legend, and a table alternative for screen readers. */
export function TrendChart({ data, x, series, height = 240, caption }: { data: Record<string, any>[]; x: string; series: Series[]; height?: number; caption: string }) {
  return (
    <figure>
      <div style={{ height }} aria-hidden>
        <ResponsiveContainer>
          <AreaChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
            <CartesianGrid stroke="#eef3f0" vertical={false} />
            <XAxis dataKey={x} {...axis} />
            <YAxis {...axis} tickFormatter={compact} width={48} />
            <Tooltip {...tooltip} formatter={(v: number) => v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} />
            <Legend wrapperStyle={{ fontSize: 12 }} />
            {series.map((s, i) => (
              <Area key={s.key} type="monotone" dataKey={s.key} name={s.label} stroke={SERIES[i % SERIES.length]} strokeWidth={2}
                    fill={SERIES[i % SERIES.length]} fillOpacity={0.15} dot={false} isAnimationActive={false} />
            ))}
          </AreaChart>
        </ResponsiveContainer>
      </div>
      <ChartTable caption={caption} data={data} x={x} series={series} />
    </figure>
  );
}

export function BarsChart({ data, x, series, height = 220, caption }: { data: Record<string, any>[]; x: string; series: Series[]; height?: number; caption: string }) {
  return (
    <figure>
      <div style={{ height }} aria-hidden>
        <ResponsiveContainer>
          <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
            <CartesianGrid stroke="#eef3f0" vertical={false} />
            <XAxis dataKey={x} {...axis} />
            <YAxis {...axis} tickFormatter={compact} width={48} />
            <Tooltip {...tooltip} />
            <Legend wrapperStyle={{ fontSize: 12 }} />
            {series.map((s, i) => <Bar key={s.key} dataKey={s.key} name={s.label} fill={SERIES[i % SERIES.length]} radius={[3, 3, 0, 0]} isAnimationActive={false} />)}
          </BarChart>
        </ResponsiveContainer>
      </div>
      <ChartTable caption={caption} data={data} x={x} series={series} />
    </figure>
  );
}

function ChartTable({ caption, data, x, series }: { caption: string; data: Record<string, any>[]; x: string; series: Series[] }) {
  return (
    <table className="sr-only">
      <caption>{caption}</caption>
      <thead><tr><th>{x}</th>{series.map((s) => <th key={s.key}>{s.label}</th>)}</tr></thead>
      <tbody>{data.map((d, i) => <tr key={i}><td>{d[x]}</td>{series.map((s) => <td key={s.key}>{d[s.key]}</td>)}</tr>)}</tbody>
    </table>
  );
}
