"use client";

import { Bot, SendHorizonal, Trash2, UserRound } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { ForecastChart } from "@/components/charts/forecast-chart";
import { SimulationChart } from "@/components/charts/simulation-chart";
import { DataTable, type Column } from "@/components/data-table";
import { PageHeader } from "@/components/page-header";
import { RiskBadge } from "@/components/risk-badge";
import { ActionError } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Textarea } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api/errors";
import type { AssistantResult } from "@/lib/api/types";
import { askAnalyst } from "@/lib/assistant";
import { formatNumber, formatPercent } from "@/lib/utils";

const SUGGESTIONS = ["What should we do this week?", "Which products will run out first?", "What should I reorder?", "Which supplier is the riskiest?"];

type Row = Record<string, unknown>;

interface Message {
  id: number;
  role: "user" | "assistant";
  text: string;
  result?: AssistantResult;
  pending?: boolean;
  error?: string;
}

function cell(value: unknown): string {
  if (value === null || value === undefined || value === "") return "\u2014";
  if (typeof value === "number" || (typeof value === "string" && value !== "" && !Number.isNaN(Number(value)) && /^-?\d/.test(value))) return formatNumber(value as number | string, 1);
  return String(value);
}

function table(caption: string, rows: unknown, spec: Array<[string, string]>, riskKeys: string[] = []) {
  if (!Array.isArray(rows) || rows.length === 0) return null;
  const columns: Column<Row>[] = spec.map(([key, header]) => ({
    key,
    header,
    cell: (r) => (riskKeys.includes(key) ? <RiskBadge risk={String(r[key] ?? "")} /> : key === "reliability" && r[key] !== null ? formatPercent(r[key] as number) : cell(r[key])),
  }));
  return <DataTable caption={caption} columns={columns} rows={rows as Row[]} rowKey={(_, i) => i} pageSize={10} />;
}

function Details({ result }: { result: AssistantResult }) {
  const entry = Object.entries(result.results ?? {})[0];
  if (!entry) return null;
  const [intent, data] = entry;
  const d = data as Record<string, unknown>;

  let body: React.ReactNode = null;
  if (["inventory", "stockout", "risk"].includes(intent)) {
    body = table("Products", d.products, [["product_code", "Code"], ["product_name", "Product"], ["inventory", "Inventory"], ["daily_demand", "Daily demand"], ["coverage_days", "Coverage (days)"], ["supplier_name", "Supplier"], ["lead_time", "Lead time"], ["overall_risk", "Risk"], ["stockout_reason", "Why"]], ["overall_risk"]);
  } else if (intent === "supplier") {
    body = table("Suppliers", d.suppliers, [["supplier_name", "Supplier"], ["location", "Location"], ["lead_time", "Lead time"], ["reliability", "Reliability"], ["products_supplied", "Products"], ["risk", "Risk"], ["reason", "Why"]], ["risk"]);
  } else if (intent === "replenishment") {
    body = table("Replenishment", d.rows, [["product_code", "Code"], ["product_name", "Product"], ["inventory_position", "Position"], ["reorder_point", "Reorder point"], ["recommended_order_qty", "Order qty"], ["estimated_order_cost", "Est. cost"], ["action", "Action"]]);
  } else if (intent === "alternatives") {
    body = table("Alternative suppliers", d.alternative_suppliers, [["supplier_name", "Supplier"], ["lead_time", "Lead time"], ["reliability", "Reliability"], ["risk", "Risk"], ["score", "Score"]], ["risk"]);
  } else if (intent === "forecast" && Array.isArray(d.products)) {
    body = (
      <div className="space-y-3">
        {(d.products as Array<{ product: string; method: string; forecast: Array<{ day: number; predicted_demand: number }> }>).map((p) => (
          <ForecastChart
            key={p.product}
            title={`${p.product} (${p.method.replace(/_/g, " ")})`}
            data={p.forecast.map((r) => ({ x: r.day, forecast: r.predicted_demand }))}
            unit="Units per day"
            summary={`Forecast of ${p.forecast.length} days.`}
          />
        ))}
      </div>
    );
  } else if (intent === "simulation" && Array.isArray(d.daily)) {
    const daily = d.daily as Array<{ day: number; inventory: number }>;
    body = (
      <SimulationChart
        data={daily.map((r) => ({ day: r.day, inventory: Number(r.inventory), received: 0, lost: 0 }))}
        reorderPoint={null}
        disruptionEnd={null}
        summary={`Projected inventory over ${daily.length} days. Fill rate ${typeof d.fill_rate === "number" ? formatPercent(d.fill_rate, 1) : "unknown"}.`}
      />
    );
  } else if (intent === "planning") {
    body = (
      <div className="space-y-3">
        {Array.isArray(d.recommendations) && (
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {(d.recommendations as string[]).map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        )}
        {table("Most urgent products", d.top_risks, [["product_code", "Code"], ["product_name", "Product"], ["coverage_days", "Coverage (days)"], ["overall_risk", "Risk"], ["stockout_reason", "Why"]], ["overall_risk"])}
      </div>
    );
  }
  if (!body) return null;

  return (
    <details className="mt-3 text-sm" open={["simulation", "forecast", "replenishment", "alternatives"].includes(intent)}>
      <summary className="cursor-pointer font-medium text-primary">Details ({String(d.agent ?? intent)})</summary>
      <div className="mt-2">{body}</div>
    </details>
  );
}

function Answer({ message }: { message: Message }) {
  const llm = message.result?.llm;
  const provider = message.result?.provider;
  return (
    <div>
      {message.error ? (
        <Alert variant="destructive">
          <AlertDescription className="mt-0">{message.error}</AlertDescription>
        </Alert>
      ) : (
        <p className="whitespace-pre-wrap text-sm leading-relaxed">{message.text || (message.pending ? "Analyzing..." : "")}</p>
      )}
      {message.result && provider && provider !== "rules" && (
        <p className="mt-2 text-xs text-muted-foreground">
          Narrated by {provider}
          {llm?.model ? ` (${llm.model})` : ""} from computed facts; every number was checked against them.
          {llm?.tools_used?.length ? ` Tools used: ${[...new Set(llm.tools_used)].join(", ")}.` : ""}
        </p>
      )}
      {message.result && (!provider || provider === "rules") && llm?.fallback_reason && <p className="mt-2 text-xs text-muted-foreground">Rule-based answer (the AI narration was unavailable or could not be verified).</p>}
      {message.result && !message.pending && <Details result={message.result} />}
    </div>
  );
}

export function AiAnalystPage() {
  const inputId = useId();
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const counter = useRef(0);
  const abort = useRef<AbortController | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => () => abort.current?.abort(), []);
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const ask = async (question: string) => {
    const query = question.trim();
    if (!query || busy) return;
    const userId = ++counter.current;
    const replyId = ++counter.current;
    setMessages((m) => [...m, { id: userId, role: "user", text: query }, { id: replyId, role: "assistant", text: "", pending: true }]);
    setDraft("");
    setBusy(true);
    setFailure(null);
    abort.current = new AbortController();

    const update = (patch: Partial<Message>) => setMessages((m) => m.map((x) => (x.id === replyId ? { ...x, ...patch } : x)));
    let streamed = "";
    try {
      const result = await askAnalyst(
        query,
        { onDelta: (text) => { streamed += text; update({ text: streamed }); } },
        abort.current.signal,
      );
      update({ text: result.error ? "" : (result.response ?? ""), result, pending: false, error: result.error });
    } catch (cause) {
      if (cause instanceof DOMException && cause.name === "AbortError") return;
      const message = cause instanceof ApiError ? cause.message : "The analyst could not answer. Please try again.";
      update({ pending: false, error: message, text: "" });
      if (cause instanceof ApiError && (cause.isPaymentRequired || cause.status === 429)) setFailure(cause);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <PageHeader
        title="AI analyst"
        description='Answers are computed from your company&apos;s live data. Name a location (code, name or city) for a location answer, e.g. "Stock of P001 in Toronto"; otherwise answers cover the network. Name a product for product-specific answers.'
        actions={
          messages.length > 0 ? (
            <Button variant="outline" onClick={() => { abort.current?.abort(); setMessages([]); setBusy(false); }}>
              <Trash2 aria-hidden="true" />
              Clear conversation
            </Button>
          ) : undefined
        }
      />

      <Card>
        <CardContent className="space-y-4 pt-5">
          <div role="log" aria-live="polite" aria-label="Conversation" className="max-h-[60vh] min-h-48 space-y-4 overflow-y-auto pr-1">
            {messages.length === 0 && (
              <div>
                <p className="mb-3 text-sm text-muted-foreground">Try one of these questions:</p>
                <div className="flex flex-wrap gap-2">
                  {SUGGESTIONS.map((s) => (
                    <Button key={s} variant="outline" size="sm" onClick={() => ask(s)} disabled={busy}>
                      {s}
                    </Button>
                  ))}
                </div>
              </div>
            )}
            {messages.map((m) => (
              <div key={m.id} className="flex gap-3">
                <div className="mt-1 flex size-8 shrink-0 items-center justify-center rounded-full bg-secondary" aria-hidden="true">
                  {m.role === "user" ? <UserRound className="size-4" /> : <Bot className="size-4" />}
                </div>
                <div className="min-w-0 flex-1">
                  <p className="mb-1 text-xs font-semibold text-muted-foreground">{m.role === "user" ? "You" : "Analyst"}</p>
                  {m.role === "user" ? <p className="whitespace-pre-wrap text-sm">{m.text}</p> : <Answer message={m} />}
                </div>
              </div>
            ))}
            <div ref={endRef} />
          </div>

          <ActionError error={failure} />

          <form
            onSubmit={(e) => {
              e.preventDefault();
              void ask(draft);
            }}
            className="flex flex-col gap-2 sm:flex-row sm:items-end"
          >
            <div className="flex-1 space-y-1.5">
              <Label htmlFor={inputId}>Ask about your supply chain</Label>
              <Textarea
                id={inputId}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                maxLength={2000}
                rows={2}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    void ask(draft);
                  }
                }}
              />
              <p className="text-xs text-muted-foreground">Enter sends, Shift+Enter adds a new line.</p>
            </div>
            <Button type="submit" disabled={busy || !draft.trim()}>
              <SendHorizonal aria-hidden="true" />
              {busy ? "Analyzing..." : "Send"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </>
  );
}