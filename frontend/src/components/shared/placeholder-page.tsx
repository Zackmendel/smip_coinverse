import Link from "next/link";
import { ArrowLeft, Construction } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export function PlaceholderPage({
  title,
  phase,
  summary,
  backendEndpoints,
  notes,
}: {
  title: string;
  phase: string;
  summary: string;
  backendEndpoints: string[];
  notes?: string;
}) {
  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <Badge variant="outline">{phase}</Badge>
          <Badge variant="muted">In Development</Badge>
        </div>
        <h1 className="font-serif text-2xl font-medium tracking-tight text-stone-900 sm:text-3xl">
          {title}
        </h1>
        <p className="text-sm leading-relaxed text-stone-600">{summary}</p>
      </div>

      <Card>
        <CardHeader>
          <div className="flex items-center gap-2">
            <Construction className="h-4 w-4 text-stone-500" aria-hidden="true" />
            <CardTitle>Scheduled for Upcoming Frontend Phase</CardTitle>
          </div>
          <CardDescription>
            No fabricated or placeholder market records are rendered here. This view will connect
            directly to the existing PostgreSQL-backed FastAPI endpoints once implemented.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div>
            <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-stone-500">
              Ready Backend Endpoints
            </p>
            <ul className="space-y-1.5">
              {backendEndpoints.map((ep) => (
                <li
                  key={ep}
                  className="rounded border border-stone-200/80 bg-stone-50 px-3 py-1.5 font-mono text-xs text-stone-700"
                >
                  {ep}
                </li>
              ))}
            </ul>
          </div>
          {notes && (
            <p className="rounded-md border border-stone-200 bg-stone-50/70 px-3.5 py-2.5 text-xs leading-relaxed text-stone-600">
              {notes}
            </p>
          )}
          <div className="pt-1">
            <Link
              href="/"
              className="inline-flex items-center gap-1.5 text-xs font-medium text-stone-800 underline-offset-4 hover:underline"
            >
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              Return to Market Overview
            </Link>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
