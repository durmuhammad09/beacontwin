"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ClipboardCheck, FileDown, FilePlus2, PackageCheck, ShieldCheck, ShoppingCart, Truck } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { DataTable, type Column } from "@/components/data-table";
import { KpiCard } from "@/components/kpi-card";
import { PageHeader } from "@/components/page-header";
import { useProducts } from "@/components/product-picker";
import { ActionError, EmptyState, QueryBoundary } from "@/components/states";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input, Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { del, get, getBlob, patch, post, put } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import { usePermissions } from "@/lib/auth/user";
import { saveBlob } from "@/lib/download";
import { formatDate, formatDateTime, formatNumber, formatMoney, num, titleCase } from "@/lib/utils";

type PurchaseOrder = components["schemas"]["PurchaseOrderOut"];
type PoEvent = components["schemas"]["PoEventOut"];
type PoRule = components["schemas"]["PoApprovalRuleOut"];
type PoSend = components["schemas"]["PoSendOut"];
type FromRecommendations = components["schemas"]["FromRecommendationsOut"];
type SupplierContact = components["schemas"]["SupplierContactOut"];
type ContactInvite = components["schemas"]["SupplierContactInviteOut"];
interface SupplierOption {
  id: number;
  name: string;
}

export const PO_STATUS_FILTERS = ["ALL", "DRAFT", "PENDING_APPROVAL", "APPROVED", "SENT", "CONFIRMED", "PARTIALLY_RECEIVED", "RECEIVED", "CANCELLED"] as const;

export type PoAction = "submit" | "approve" | "reject" | "send" | "accept_proposal" | "reject_proposal" | "receive" | "close" | "cancel";

/** Backend: submit / send / receive / close / cancel / proposals need OWNER, ADMIN or BUYER; approve and reject need OWNER or ADMIN. */
export function availableActions(order: { status: string; proposed_at?: string | null }, who: { canPurchase: boolean; canAdmin: boolean }): PoAction[] {
  const actions: PoAction[] = [];
  const { status } = order;
  if (who.canPurchase && status === "DRAFT") actions.push("submit");
  if (who.canAdmin && status === "PENDING_APPROVAL") actions.push("approve", "reject");
  if (who.canPurchase && status === "APPROVED") actions.push("send");
  if (who.canPurchase && order.proposed_at) actions.push("accept_proposal", "reject_proposal");
  if (who.canPurchase && ["SENT", "CONFIRMED", "PARTIALLY_RECEIVED"].includes(status)) actions.push("receive");
  if (who.canPurchase && status === "PARTIALLY_RECEIVED") actions.push("close");
  if (who.canPurchase && ["DRAFT", "PENDING_APPROVAL", "APPROVED", "SENT", "CONFIRMED"].includes(status)) actions.push("cancel");
  return actions;
}

export function statusLabel(status: string): string {
  return titleCase(status.toLowerCase());
}

const STATUS_VARIANT: Record<string, "default" | "high" | "medium" | "low" | "unknown" | "outline"> = {
  DRAFT: "outline",
  PENDING_APPROVAL: "medium",
  APPROVED: "unknown",
  SENT: "unknown",
  CONFIRMED: "low",
  PARTIALLY_RECEIVED: "medium",
  RECEIVED: "low",
  CANCELLED: "default",
};

export function StatusBadge({ status }: { status: string }) {
  return <Badge variant={STATUS_VARIANT[status] ?? "default"}>{statusLabel(status)}</Badge>;
}

export function openQuantity(order: { quantity: string; quantity_received: string }): number {
  return Math.max((num(order.quantity) ?? 0) - (num(order.quantity_received) ?? 0), 0);
}

export function summarizeOrders(orders: Array<{ status: string }>) {
  const count = (...statuses: string[]) => orders.filter((o) => statuses.includes(o.status)).length;
  return {
    drafts: count("DRAFT"),
    awaitingApproval: count("PENDING_APPROVAL"),
    onOrder: count("APPROVED", "SENT", "CONFIRMED", "PARTIALLY_RECEIVED"),
    awaitingReceipt: count("SENT", "CONFIRMED", "PARTIALLY_RECEIVED"),
  };
}

export function filterOrders<T extends { status: string }>(orders: T[], status: string): T[] {
  return status === "ALL" ? orders : orders.filter((o) => o.status === status);
}

export function actorLabel(event: { actor_type: string }): string {
  return event.actor_type === "SUPPLIER" ? "supplier" : event.actor_type.toLowerCase();
}

export function eventText(event: Pick<PoEvent, "action" | "from_status" | "to_status" | "actor_type" | "note">): string {
  const from = event.from_status ? statusLabel(event.from_status) : "New";
  return `${titleCase(event.action)}: ${from} to ${statusLabel(event.to_status)} (${actorLabel(event)})${event.note ? ` - ${event.note}` : ""}`;
}

export type ContactState = "Active" | "Invited" | "Deactivated";
export function contactState(contact: Pick<SupplierContact, "is_active" | "accepted_at">): ContactState {
  if (!contact.is_active) return "Deactivated";
  return contact.accepted_at ? "Active" : "Invited";
}

/** Validates a receipt: positive and not above what is still open. */
export function validateReceipt(value: string, open: number): string | null {
  const n = Number(value);
  if (value.trim() === "" || !Number.isFinite(n) || n <= 0) return "Enter a quantity above zero.";
  if (n > open + 1e-9) return `At most ${formatNumber(open, 4)} is still open on this order.`;
  return null;
}

const ACTION_TEXT: Record<PoAction, { label: string; done: string }> = {
  submit: { label: "Submit for approval", done: "Submitted for approval." },
  approve: { label: "Approve", done: "Approved." },
  reject: { label: "Reject (back to draft)", done: "Rejected and returned to draft." },
  send: { label: "Send to supplier (PDF by email)", done: "Sent to the supplier." },
  accept_proposal: { label: "Accept proposal", done: "Proposal accepted." },
  reject_proposal: { label: "Reject proposal", done: "Proposal rejected." },
  receive: { label: "Receive", done: "Receipt recorded." },
  close: { label: "Close short", done: "Order closed short." },
  cancel: { label: "Cancel order", done: "Order cancelled." },
};

const ACTION_PATH: Record<PoAction, string> = {
  submit: "submit",
  approve: "approve",
  reject: "reject",
  send: "send",
  accept_proposal: "proposal/accept",
  reject_proposal: "proposal/reject",
  receive: "receive",
  close: "close",
  cancel: "cancel",
};

function useNames() {
  const products = useProducts();
  const suppliers = useQuery({ queryKey: ["suppliers", "options"], queryFn: () => get<SupplierOption[]>("/suppliers", { limit: 5000 }), staleTime: 60_000 });
  const productName = useMemo(() => new Map((products.data ?? []).map((p) => [p.id, `${p.product_code} ${p.name}`])), [products.data]);
  const supplierName = useMemo(() => new Map((suppliers.data ?? []).map((s) => [s.id, s.name])), [suppliers.data]);
  return {
    product: (id: number) => productName.get(id) ?? `Product #${id}`,
    supplier: (id: number | null) => (id === null ? "—" : (supplierName.get(id) ?? `Supplier #${id}`)),
    suppliers: suppliers.data ?? [],
  };
}

type Names = ReturnType<typeof useNames>;

function useInvalidate() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: ["purchasing"] });
    void queryClient.invalidateQueries({ queryKey: ["replenishment"] });
  };
}

// ------------------------------------------------------------------ order detail

function OrderDialog({ orderId, names, onClose }: { orderId: number; names: Names; onClose: () => void }) {
  const { canPurchase, canAdmin } = usePermissions();
  const invalidate = useInvalidate();
  const noteId = useId();
  const qtyId = useId();
  const lotId = useId();
  const expiryId = useId();
  const [note, setNote] = useState("");
  const [lot, setLot] = useState("");
  const [expiry, setExpiry] = useState("");
  const [received, setReceived] = useState<string | null>(null);
  const [receiptError, setReceiptError] = useState<string | null>(null);
  const [message, setMessage] = useState<{ text: string; warnings: string[] } | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);

  const order = useQuery({ queryKey: ["purchasing", "order", orderId], queryFn: () => get<PurchaseOrder>(`/purchase-orders/${orderId}`) });
  const events = useQuery({ queryKey: ["purchasing", "events", orderId], queryFn: () => get<PoEvent[]>(`/purchase-orders/${orderId}/events`) });

  const act = useMutation({
    mutationFn: async (vars: { action: PoAction; body: Record<string, unknown> }) => {
      const result = await post<PurchaseOrder | PoSend>(`/purchase-orders/${orderId}/${ACTION_PATH[vars.action]}`, vars.body);
      return result;
    },
    onSuccess: (result, vars) => {
      const warnings = "warnings" in result ? result.warnings : [];
      setMessage({ text: ACTION_TEXT[vars.action].done, warnings });
      setNote("");
      setLot("");
      setExpiry("");
      setReceived(null);
      invalidate();
    },
  });

  const pdf = useMutation({ mutationFn: async () => saveBlob(await getBlob(`/purchase-orders/${orderId}/pdf`), `purchase-order-${orderId}.pdf`) });

  const row = order.data;
  const actions = row ? availableActions(row, { canPurchase, canAdmin }) : [];
  const noteBody = note.trim() ? { note: note.trim() } : {};
  const run = (action: PoAction, extra: Record<string, unknown> = {}) => {
    setMessage(null);
    act.mutate({ action, body: { ...extra, ...noteBody } });
  };
  const open = row ? openQuantity(row) : 0;
  const receivedValue = received ?? String(open);

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Purchase order #{orderId}</DialogTitle>
          <DialogDescription>{row ? `${names.product(row.product_id)} from ${names.supplier(row.supplier_id)}` : "Loading the order..."}</DialogDescription>
        </DialogHeader>

        <QueryBoundary query={order}>
          {(po) => (
            <div className="space-y-4">
              <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm sm:grid-cols-3">
                <Fact label="Status" value={<StatusBadge status={po.status} />} />
                <Fact label="Quantity" value={`${formatNumber(po.quantity, 4)} (received ${formatNumber(po.quantity_received, 4)})`} />
                <Fact label="Unit cost" value={po.unit_cost ? formatMoney(po.unit_cost, po.currency) : "—"} />
                <Fact label="Order date" value={formatDate(po.order_date)} />
                <Fact label="Expected" value={formatDate(po.expected_date)} />
                <Fact label="Supplier confirmed" value={formatDate(po.confirmed_date)} />
                <Fact label="Supplier ETA" value={formatDate(po.supplier_eta)} />
                <Fact label="Arrived" value={formatDate(po.arrival_date)} />
                <Fact label="Approval needs" value={po.approval_required_role ? titleCase(po.approval_required_role.toLowerCase()) : "No approval needed"} />
              </dl>

              {po.proposed_at && (
                <Alert variant="info">
                  <AlertDescription className="mt-0">
                    Supplier proposal: date {formatDate(po.proposed_date)}, quantity {po.proposed_quantity ? formatNumber(po.proposed_quantity, 4) : "—"}
                    {po.proposal_note ? ` - ${po.proposal_note}` : ""}
                  </AlertDescription>
                </Alert>
              )}

              {actions.length > 0 ? (
                <div className="space-y-4">
                  <div className="space-y-1.5">
                    <Label htmlFor={noteId}>Note (optional, kept in the history)</Label>
                    <Input id={noteId} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} />
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {actions
                      .filter((a) => a !== "receive" && a !== "cancel")
                      .map((a) => (
                        <Button key={a} variant={a === "approve" || a === "send" || a === "submit" ? "default" : "outline"} disabled={act.isPending} onClick={() => run(a)}>
                          {ACTION_TEXT[a].label}
                        </Button>
                      ))}
                    {actions.includes("cancel") && (
                      <Button variant="outline" disabled={act.isPending} onClick={() => setConfirmCancel(true)}>
                        Cancel order
                      </Button>
                    )}
                  </div>
                  {actions.includes("receive") && (
                    <form
                      className="space-y-3 rounded-lg border p-3"
                      onSubmit={(e) => {
                        e.preventDefault();
                        const problem = validateReceipt(receivedValue, open);
                        setReceiptError(problem);
                        if (problem) return;
                        run("receive", { quantity: receivedValue, ...(lot.trim() ? { lot_code: lot.trim() } : {}), ...(expiry ? { expiry_date: expiry } : {}) });
                      }}
                    >
                      <p className="text-sm font-semibold">Record a receipt</p>
                      <div className="grid gap-3 sm:grid-cols-3">
                        <div className="space-y-1.5">
                          <Label htmlFor={qtyId}>Quantity received</Label>
                          <Input id={qtyId} inputMode="decimal" value={receivedValue} onChange={(e) => setReceived(e.target.value)} aria-invalid={receiptError ? true : undefined} aria-describedby={receiptError ? `${qtyId}-err` : undefined} />
                        </div>
                        <div className="space-y-1.5">
                          <Label htmlFor={lotId}>Lot (lot-tracked products)</Label>
                          <Input id={lotId} maxLength={100} value={lot} onChange={(e) => setLot(e.target.value)} />
                        </div>
                        <div className="space-y-1.5">
                          <Label htmlFor={expiryId}>Lot expiry (optional)</Label>
                          <Input id={expiryId} type="date" value={expiry} onChange={(e) => setExpiry(e.target.value)} />
                        </div>
                      </div>
                      {receiptError && (
                        <p id={`${qtyId}-err`} role="alert" className="text-sm text-destructive">
                          {receiptError}
                        </p>
                      )}
                      <Button type="submit" disabled={act.isPending}>
                        <PackageCheck aria-hidden="true" />
                        Receive
                      </Button>
                    </form>
                  )}
                </div>
              ) : (
                <p className="text-sm text-muted-foreground">
                  {canPurchase || canAdmin ? "No action is available for an order in this status." : "You have read-only access. Ask an owner, admin or buyer to act on this order."}
                </p>
              )}

              <div aria-live="polite">
                {message && (
                  <Alert variant="success">
                    <AlertDescription className="mt-0">{message.text}</AlertDescription>
                  </Alert>
                )}
                {message?.warnings.map((w) => (
                  <Alert key={w} variant="warning" className="mt-2">
                    <AlertDescription className="mt-0">{w}</AlertDescription>
                  </Alert>
                ))}
              </div>
              <ActionError error={act.error} />

              <div className="flex flex-wrap items-center gap-2">
                <Button variant="outline" onClick={() => pdf.mutate()} disabled={pdf.isPending}>
                  <FileDown aria-hidden="true" />
                  {pdf.isPending ? "Preparing..." : "Download PDF"}
                </Button>
              </div>
              <ActionError error={pdf.error} />

              <details className="text-sm">
                <summary className="cursor-pointer font-medium text-primary">History</summary>
                <div className="mt-2">
                  <QueryBoundary query={events} skeleton={<p className="text-muted-foreground">Loading history...</p>}>
                    {(list) =>
                      list.length === 0 ? (
                        <p className="text-muted-foreground">No history yet.</p>
                      ) : (
                        <ol className="space-y-1.5">
                          {list.map((e) => (
                            <li key={e.id}>
                              <span className="font-semibold">{formatDateTime(e.created_at)}</span> - {eventText(e)}
                            </li>
                          ))}
                        </ol>
                      )
                    }
                  </QueryBoundary>
                </div>
              </details>
            </div>
          )}
        </QueryBoundary>

        <ConfirmDialog
          open={confirmCancel}
          onOpenChange={setConfirmCancel}
          title={`Cancel purchase order #${orderId}?`}
          description="The supplier is no longer expected to deliver it and it stops counting as stock on order. This cannot be undone."
          confirmLabel="Cancel order"
          pending={act.isPending}
          onConfirm={() => {
            setConfirmCancel(false);
            run("cancel");
          }}
        />
      </DialogContent>
    </Dialog>
  );
}

function Fact({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="font-medium">{value}</dd>
    </div>
  );
}

// ------------------------------------------------------------------ order tables

function orderColumns(names: Names, onOpen: (id: number) => void, openLabel: string): Column<PurchaseOrder>[] {
  return [
    { key: "id", header: "PO", cell: (o) => `#${o.id}`, sort: (o) => o.id },
    { key: "product", header: "Product", cell: (o) => names.product(o.product_id), sort: (o) => names.product(o.product_id), className: "min-w-40" },
    { key: "supplier", header: "Supplier", cell: (o) => names.supplier(o.supplier_id), sort: (o) => names.supplier(o.supplier_id) },
    { key: "status", header: "Status", cell: (o) => <StatusBadge status={o.status} />, sort: (o) => o.status },
    { key: "qty", header: "Quantity", align: "right", cell: (o) => formatNumber(o.quantity, 2), sort: (o) => num(o.quantity) },
    { key: "recv", header: "Received", align: "right", cell: (o) => formatNumber(o.quantity_received, 2), sort: (o) => num(o.quantity_received) },
    { key: "cost", header: "Unit cost", align: "right", cell: (o) => (o.unit_cost ? formatMoney(o.unit_cost, o.currency) : "—") },
    { key: "ordered", header: "Ordered", cell: (o) => formatDate(o.order_date), sort: (o) => o.order_date },
    { key: "expected", header: "Expected", cell: (o) => formatDate(o.expected_date), sort: (o) => o.expected_date },
    { key: "eta", header: "Supplier ETA", cell: (o) => formatDate(o.supplier_eta ?? o.confirmed_date) },
    {
      key: "open",
      header: "Details",
      cell: (o) => (
        <Button size="sm" variant="outline" onClick={() => onOpen(o.id)} aria-label={`${openLabel} purchase order ${o.id}`}>
          {openLabel}
        </Button>
      ),
    },
  ];
}

function OrdersPanel({ orders, names, openOrder }: { orders: PurchaseOrder[]; names: Names; openOrder: (id: number) => void }) {
  const { canPurchase } = usePermissions();
  const filterId = useId();
  const invalidate = useInvalidate();
  const [status, setStatus] = useState<string>("ALL");
  const drafts = useMutation({ mutationFn: () => post<FromRecommendations>("/purchase-orders/from-recommendations", {}), onSuccess: invalidate });
  const rows = filterOrders(orders, status);
  const columns = useMemo(() => orderColumns(names, openOrder, "Open"), [names, openOrder]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="space-y-1.5">
          <Label htmlFor={filterId}>Status</Label>
          <Select id={filterId} value={status} onChange={(e) => setStatus(e.target.value)} className="w-56 max-w-full">
            {PO_STATUS_FILTERS.map((s) => (
              <option key={s} value={s}>
                {s === "ALL" ? "All statuses" : statusLabel(s)}
              </option>
            ))}
          </Select>
        </div>
        {canPurchase && (
          <Button onClick={() => drafts.mutate()} disabled={drafts.isPending} className="h-auto min-h-10 max-w-full whitespace-normal py-2 text-left">
            <FilePlus2 aria-hidden="true" />
            {drafts.isPending ? "Creating drafts..." : "Create drafts from replenishment recommendations"}
          </Button>
        )}
      </div>

      <div aria-live="polite">
        {drafts.data && (
          <Alert variant="success">
            <AlertDescription className="mt-0">
              {drafts.data.created.length} draft(s) created, {drafts.data.skipped.length} skipped
              {drafts.data.skipped.length > 0 ? ` (${[...new Set(drafts.data.skipped.map((s) => s.reason))].slice(0, 3).join("; ")})` : ""}.
            </AlertDescription>
          </Alert>
        )}
      </div>
      <ActionError error={drafts.error} />

      {rows.length === 0 ? (
        <EmptyState
          title={status === "ALL" ? "No purchase orders yet" : `No ${statusLabel(status).toLowerCase()} purchase orders`}
          description={canPurchase ? "Create drafts from the replenishment recommendations, or place orders from the Replenishment page." : "Orders created by your buyers appear here."}
          icon={<ShoppingCart className="size-8" />}
        />
      ) : (
        <DataTable caption="Purchase orders" columns={columns} rows={rows} rowKey={(o) => o.id} maxHeightClass="max-h-[32rem]" />
      )}
    </div>
  );
}

function QueuePanel({ orders, names, openOrder }: { orders: PurchaseOrder[]; names: Names; openOrder: (id: number) => void }) {
  const { canAdmin } = usePermissions();
  const pending = filterOrders(orders, "PENDING_APPROVAL");
  const columns = useMemo(() => orderColumns(names, openOrder, canAdmin ? "Review" : "Open"), [names, openOrder, canAdmin]);
  if (pending.length === 0) {
    return <EmptyState title="Nothing waits for approval" description="Orders above an approval rule's amount appear here once they are submitted." icon={<ShieldCheck className="size-8" />} />;
  }
  return (
    <div className="space-y-3">
      {!canAdmin && (
        <Alert variant="info">
          <AlertDescription className="mt-0">Only an owner or admin can approve or reject these orders.</AlertDescription>
        </Alert>
      )}
      <DataTable caption="Orders waiting for approval" columns={columns} rows={pending} rowKey={(o) => o.id} />
    </div>
  );
}

// ------------------------------------------------------------------ approval rules

function RulesPanel() {
  const { canOwn } = usePermissions();
  const invalidate = useInvalidate();
  const amountId = useId();
  const roleId = useId();
  const sodId = useId();
  const [amount, setAmount] = useState("10000");
  const [role, setRole] = useState("ADMIN");
  const [deleting, setDeleting] = useState<PoRule | null>(null);
  const rules = useQuery({ queryKey: ["purchasing", "rules"], queryFn: () => get<PoRule[]>("/purchase-orders/approval-rules") });
  const settings = useQuery({ queryKey: ["purchasing", "approval-settings"], queryFn: () => get<{ segregation_of_duties: boolean }>("/purchase-orders/approval-settings") });

  const add = useMutation({ mutationFn: () => post("/purchase-orders/approval-rules", { min_amount: amount, required_role: role }), onSuccess: invalidate });
  const toggle = useMutation({ mutationFn: (r: PoRule) => patch(`/purchase-orders/approval-rules/${r.id}`, { is_active: !r.is_active }), onSuccess: invalidate });
  const remove = useMutation({
    mutationFn: (r: PoRule) => del(`/purchase-orders/approval-rules/${r.id}`),
    onSuccess: () => {
      setDeleting(null);
      invalidate();
    },
  });
  const sod = useMutation({ mutationFn: (value: boolean) => put("/purchase-orders/approval-settings", { segregation_of_duties: value }), onSuccess: invalidate });

  const amountValid = Number(amount) >= 0 && amount.trim() !== "" && Number.isFinite(Number(amount));

  return (
    <div className="space-y-4">
      <QueryBoundary query={rules}>
        {(list) =>
          list.length === 0 ? (
            <EmptyState title="No approval rules" description="Without a rule, a submitted order needs no approval and can be sent straight away." icon={<ShieldCheck className="size-8" />} />
          ) : (
            <DataTable
              caption="Approval rules"
              rows={list}
              rowKey={(r) => r.id}
              columns={[
                { key: "min", header: "Orders from (base currency)", align: "right", cell: (r) => formatNumber(r.min_amount, 2), sort: (r) => num(r.min_amount) },
                { key: "role", header: "Needs approval by", cell: (r) => titleCase(r.required_role.toLowerCase()) },
                { key: "active", header: "State", cell: (r) => <Badge variant={r.is_active ? "low" : "default"}>{r.is_active ? "Active" : "Inactive"}</Badge> },
                ...(canOwn
                  ? [
                      {
                        key: "actions",
                        header: "Actions",
                        cell: (r: PoRule) => (
                          <div className="flex gap-2">
                            <Button size="sm" variant="outline" disabled={toggle.isPending} onClick={() => toggle.mutate(r)} aria-label={`${r.is_active ? "Deactivate" : "Activate"} the rule from ${formatNumber(r.min_amount, 2)}`}>
                              {r.is_active ? "Deactivate" : "Activate"}
                            </Button>
                            <Button size="sm" variant="outline" onClick={() => setDeleting(r)} aria-label={`Delete the rule from ${formatNumber(r.min_amount, 2)}`}>
                              Delete
                            </Button>
                          </div>
                        ),
                      },
                    ]
                  : []),
              ]}
            />
          )
        }
      </QueryBoundary>
      <ActionError error={toggle.error ?? remove.error} />

      <QueryBoundary query={settings} skeleton={null}>
        {(s) => (
          <div>
            {canOwn ? (
              <label htmlFor={sodId} className="flex items-center gap-2 text-sm">
                <input id={sodId} type="checkbox" className="size-4 accent-[var(--primary)]" checked={s.segregation_of_duties} disabled={sod.isPending} onChange={(e) => sod.mutate(e.target.checked)} />
                Segregation of duties: the person who created an order cannot approve it
              </label>
            ) : (
              <p className="text-sm text-muted-foreground">Segregation of duties (the creator cannot approve): {s.segregation_of_duties ? "on" : "off"}.</p>
            )}
            <ActionError error={sod.error} />
          </div>
        )}
      </QueryBoundary>

      {canOwn ? (
        <Card>
          <CardHeader>
            <CardTitle>Add a rule</CardTitle>
            <CardDescription>Orders at or above this value need approval by the chosen role.</CardDescription>
          </CardHeader>
          <CardContent>
            <form
              className="flex flex-wrap items-end gap-4"
              onSubmit={(e) => {
                e.preventDefault();
                if (amountValid) add.mutate();
              }}
            >
              <div className="space-y-1.5">
                <Label htmlFor={amountId}>Orders from this value (base currency)</Label>
                <Input id={amountId} inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} aria-invalid={!amountValid || undefined} className="w-56 max-w-full" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor={roleId}>Need approval by</Label>
                <Select id={roleId} value={role} onChange={(e) => setRole(e.target.value)} className="w-40">
                  <option value="ADMIN">Admin</option>
                  <option value="OWNER">Owner</option>
                </Select>
              </div>
              <Button type="submit" disabled={add.isPending || !amountValid}>
                Add rule
              </Button>
            </form>
            <div className="mt-3">
              <ActionError error={add.error} />
            </div>
          </CardContent>
        </Card>
      ) : (
        <Alert variant="info">
          <AlertDescription className="mt-0">Only the account owner changes approval rules.</AlertDescription>
        </Alert>
      )}

      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title="Delete this approval rule?"
        description="Orders at this value will no longer need approval by this role."
        confirmLabel="Delete rule"
        pending={remove.isPending}
        onConfirm={() => deleting && remove.mutate(deleting)}
      />
    </div>
  );
}

// ------------------------------------------------------------------ supplier portal contacts (admin)

function ContactsPanel({ names }: { names: Names }) {
  const invalidate = useInvalidate();
  const supplierId = useId();
  const emailId = useId();
  const nameId = useId();
  const [supplier, setSupplier] = useState("");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [outcome, setOutcome] = useState<ContactInvite | null>(null);
  const [confirm, setConfirm] = useState<{ kind: "deactivate" | "erase"; contact: SupplierContact } | null>(null);

  const contacts = useQuery({ queryKey: ["purchasing", "contacts"], queryFn: () => get<SupplierContact[]>("/supplier-contacts") });
  const invite = useMutation({
    mutationFn: () => post<ContactInvite>("/supplier-contacts", { supplier_id: Number(supplier), email: email.trim(), name: name.trim() || null }),
    onSuccess: (result) => {
      setOutcome(result);
      setEmail("");
      setName("");
      invalidate();
    },
  });
  const resend = useMutation({ mutationFn: (c: SupplierContact) => post<ContactInvite>(`/supplier-contacts/${c.id}/resend`, {}), onSuccess: (r) => { setOutcome(r); invalidate(); } });
  const confirmed = useMutation({
    mutationFn: (c: { kind: "deactivate" | "erase"; contact: SupplierContact }) =>
      c.kind === "erase" ? del(`/supplier-contacts/${c.contact.id}`) : post(`/supplier-contacts/${c.contact.id}/deactivate`, {}),
    onSuccess: () => {
      setConfirm(null);
      invalidate();
    },
  });

  const chosenSupplier = supplier || String(names.suppliers[0]?.id ?? "");
  const canInvite = chosenSupplier !== "" && /^\S+@\S+\.\S+$/.test(email.trim());

  return (
    <div className="space-y-4">
      <QueryBoundary query={contacts}>
        {(list) =>
          list.length === 0 ? (
            <EmptyState title="No supplier portal contacts yet" description="Invite a supplier contact below. They can then confirm orders, give an ETA or propose changes in the supplier portal." icon={<Truck className="size-8" />} />
          ) : (
            <DataTable
              caption="Supplier portal contacts"
              rows={list}
              rowKey={(c) => c.id}
              columns={[
                { key: "email", header: "Email", cell: (c) => c.email, sort: (c) => c.email, className: "min-w-48" },
                { key: "name", header: "Name", cell: (c) => c.name ?? "—" },
                { key: "supplier", header: "Supplier", cell: (c) => names.supplier(c.supplier_id), sort: (c) => names.supplier(c.supplier_id) },
                { key: "state", header: "State", cell: (c) => <Badge variant={contactState(c) === "Active" ? "low" : contactState(c) === "Invited" ? "unknown" : "default"}>{contactState(c)}</Badge>, sort: (c) => contactState(c) },
                { key: "login", header: "Last sign-in", cell: (c) => formatDateTime(c.last_login_at) },
                {
                  key: "actions",
                  header: "Actions",
                  cell: (c) => (
                    <div className="flex flex-wrap gap-2">
                      <Button size="sm" variant="outline" disabled={resend.isPending} onClick={() => resend.mutate(c)} aria-label={`Resend invitation to ${c.email}`}>
                        Resend
                      </Button>
                      {c.is_active && (
                        <Button size="sm" variant="outline" onClick={() => setConfirm({ kind: "deactivate", contact: c })} aria-label={`Deactivate ${c.email}`}>
                          Deactivate
                        </Button>
                      )}
                      <Button size="sm" variant="outline" onClick={() => setConfirm({ kind: "erase", contact: c })} aria-label={`Erase ${c.email}`}>
                        Erase
                      </Button>
                    </div>
                  ),
                },
              ]}
            />
          )
        }
      </QueryBoundary>
      <ActionError error={resend.error ?? confirmed.error} />

      <div aria-live="polite">
        {outcome && (
          <Alert variant={outcome.email_sent ? "success" : "warning"}>
            <AlertDescription className="mt-0">{outcome.email_sent ? `Invitation sent to ${outcome.contact.email}.` : (outcome.warning ?? "The invitation could not be emailed.")}</AlertDescription>
          </Alert>
        )}
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Invite to the supplier portal</CardTitle>
          <CardDescription>The contact receives an email with a link to set a password.</CardDescription>
        </CardHeader>
        <CardContent>
          {names.suppliers.length === 0 ? (
            <p className="text-sm text-muted-foreground">Add suppliers in Data Management first.</p>
          ) : (
            <form
              className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4 lg:items-end"
              onSubmit={(e) => {
                e.preventDefault();
                setSupplier(chosenSupplier);
                if (canInvite) invite.mutate();
              }}
            >
              <div className="space-y-1.5">
                <Label htmlFor={supplierId}>Supplier</Label>
                <Select id={supplierId} value={chosenSupplier} onChange={(e) => setSupplier(e.target.value)}>
                  {names.suppliers.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
                </Select>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor={emailId}>Email</Label>
                <Input id={emailId} type="email" autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor={nameId}>Name (optional)</Label>
                <Input id={nameId} maxLength={200} value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <Button type="submit" disabled={!canInvite || invite.isPending}>
                Send invitation
              </Button>
            </form>
          )}
          <div className="mt-3">
            <ActionError error={invite.error} />
          </div>
        </CardContent>
      </Card>

      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title={confirm?.kind === "erase" ? "Erase this contact?" : "Deactivate this contact?"}
        description={
          confirm?.kind === "erase"
            ? `${confirm.contact.email} is removed from the supplier portal and their personal data is erased. This cannot be undone.`
            : `${confirm?.contact.email ?? "This contact"} is signed out of the supplier portal now and can no longer use it.`
        }
        confirmLabel={confirm?.kind === "erase" ? "Erase contact" : "Deactivate"}
        pending={confirmed.isPending}
        onConfirm={() => confirm && confirmed.mutate(confirm)}
      />
    </div>
  );
}

// ------------------------------------------------------------------ page

export function PurchasingPage() {
  const { canAdmin } = usePermissions();
  const names = useNames();
  const [openId, setOpenId] = useState<number | null>(null);
  const orders = useQuery({ queryKey: ["purchasing", "orders"], queryFn: () => get<PurchaseOrder[]>("/purchase-orders", { limit: 5000 }) });

  return (
    <>
      <PageHeader title="Purchasing" description="Purchase order workflow, approvals and supplier collaboration." />
      <QueryBoundary query={orders}>
        {(list) => {
          const summary = summarizeOrders(list);
          return (
            <div className="space-y-6">
              <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
                <KpiCard label="Drafts" value={formatNumber(summary.drafts)} hint="Not yet submitted" icon={<FilePlus2 />} />
                <KpiCard label="Waiting for approval" value={formatNumber(summary.awaitingApproval)} hint="Submitted above an approval rule" icon={<ClipboardCheck />} />
                <KpiCard label="On order" value={formatNumber(summary.onOrder)} hint="Approved, sent or part-received" icon={<ShoppingCart />} />
                <KpiCard label="Waiting for delivery" value={formatNumber(summary.awaitingReceipt)} hint="Sent to the supplier" icon={<Truck />} />
              </section>
              <Tabs defaultValue="orders">
                <TabsList aria-label="Purchasing sections">
                  <TabsTrigger value="orders">Purchase orders</TabsTrigger>
                  <TabsTrigger value="queue">Approval queue</TabsTrigger>
                  <TabsTrigger value="rules">Approval rules</TabsTrigger>
                  {canAdmin && <TabsTrigger value="contacts">Supplier contacts</TabsTrigger>}
                </TabsList>
                <TabsContent value="orders">
                  <OrdersPanel orders={list} names={names} openOrder={setOpenId} />
                </TabsContent>
                <TabsContent value="queue">
                  <QueuePanel orders={list} names={names} openOrder={setOpenId} />
                </TabsContent>
                <TabsContent value="rules">
                  <RulesPanel />
                </TabsContent>
                {canAdmin && (
                  <TabsContent value="contacts">
                    <ContactsPanel names={names} />
                  </TabsContent>
                )}
              </Tabs>
            </div>
          );
        }}
      </QueryBoundary>
      {openId !== null && <OrderDialog orderId={openId} names={names} onClose={() => setOpenId(null)} />}
    </>
  );
}
