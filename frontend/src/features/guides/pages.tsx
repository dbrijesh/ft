import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { BookOpen, Printer } from "lucide-react";
import { get } from "@/lib/api/client";
import { Card, Empty, ErrorBox, PageHeader, Skeleton } from "@/components/ui/Layout";
import { Markdown, headings } from "./Markdown";

type Guide = { slug: string; title: string; summary: string; audience: string; body?: string };

export function GuidesPage() {
  const q = useQuery({ queryKey: ["guides"], queryFn: () => get<Guide[]>("/home/guides") });
  if (q.isLoading) return <Skeleton rows={4} />;
  if (q.isError) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  return (
    <>
      <PageHeader title="Guides" subtitle="Step-by-step help for the things you do in TreasuryHub." />
      {q.data!.length === 0 ? <Empty title="No guides yet" /> : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 xl:grid-cols-3">
          {q.data!.map((g) => (
            <Card key={g.slug} title={g.title}>
              <p className="mb-3 text-[13px] text-ink-muted">{g.summary}</p>
              <Link className="btn btn-sm no-underline" to={`/guides/${g.slug}`}><BookOpen size={14} aria-hidden /> Read the guide</Link>
            </Card>
          ))}
        </div>
      )}
    </>
  );
}

export function GuidePage() {
  const { slug } = useParams();
  const q = useQuery({ queryKey: ["guide", slug], queryFn: () => get<Guide>(`/home/guides/${slug}`) });
  if (q.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const g = q.data!;
  const body = (g.body || "").replace(/^#\s+.*\n/, "");
  const toc = headings(body).filter((h) => h.level === 2);
  return (
    <>
      <PageHeader title={g.title} subtitle={g.summary} back={{ to: "/guides", label: "Guides" }}
        actions={<button className="btn" onClick={() => window.print()}><Printer size={14} aria-hidden /> Print</button>} />
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-[1fr_240px]">
        <article className="max-w-3xl text-[14px]"><Markdown text={body} /></article>
        {toc.length > 2 && (
          <nav aria-label="On this page" className="order-first xl:order-none">
            <div className="sticky top-4 rounded-md border border-line p-3 text-[13px]">
              <div className="label mb-2">On this page</div>
              <ul className="space-y-1">{toc.map((h) => <li key={h.id}><a href={`#${h.id}`}>{h.text}</a></li>)}</ul>
            </div>
          </nav>
        )}
      </div>
    </>
  );
}
