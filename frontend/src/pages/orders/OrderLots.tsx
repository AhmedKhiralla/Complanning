/* The lots picked for each material of a production order: rules, flags and editing by hand on drafts. */
import { useEffect, useState } from "react";
import { LuPlus, LuTriangleAlert, LuTrash2 } from "react-icons/lu";
import { Badge, Button, LoadError, Notice, Sheet, errorText, useLoad, useToast } from "../../components/ui";
import { NumInput } from "../../components/numinput";
import { get, put } from "../../lib/api";
import { useI18n } from "../../lib/i18n";

interface LotRef {
  stock_lot_id: string; lot_no: string | null; qc_number: string | null; supplier: string | null; supplier_lot: string | null;
  status: string | null; expires_on: string | null;
}
interface Pick extends LotRef { id: string; quantity: number; picked_by: "auto" | "user"; free: number }
interface Cand extends LotRef { quantity: number; free: number; usable: boolean }
interface Line {
  item_id: string; code: string; name: string; uom: string; need: number; emptied: boolean;
  rule: { mix_suppliers: boolean; max_shipments: number | null; source: "item" | "type" | "default" };
  picks: Pick[]; flags: { kind: string; text: string }[]; candidates: Cand[];
}
interface LotsData { order: { id: string; number: string; status: string; kind: string }; editable: boolean; start: string | null; lines: Line[] }

export const lotName = (l: { qc_number: string | null; lot_no: string | null }) =>
  [l.lot_no, l.qc_number].filter(Boolean).join(" · ") || "—";

export function OrderLotsSheet({ orderId, canPlan, onClose, onChanged }: { orderId: string; canPlan: boolean; onClose: () => void; onChanged: () => void }) {
  const { t, date } = useI18n();
  const data = useLoad(() => get<LotsData>(`/api/orders/${orderId}/lots`), [orderId]);
  const d = data.data;
  const issues = d ? d.lines.reduce((a, l) => a + l.flags.length, 0) : 0;
  return (
    <Sheet wide title={t("lots.title", { n: d?.order.number ?? "" })} onClose={onClose}
      lead={d ? (d.start ? t("lots.lead", { d: date(d.start, "UTC") }) : undefined) : undefined}
      footer={<Button onClick={onClose}>{t("common.close")}</Button>}>
      {data.error ? <LoadError error={data.error} onRetry={data.reload} /> : !d ? <div className="skeleton" style={{ height: 120 }} /> : <>
        {!d.editable && <Notice>{t("lots.frozen")}</Notice>}
        {d.lines.length === 0 && <Notice>{t("lots.none")}</Notice>}
        {d.lines.length > 0 && (issues ? <Notice tone="warn">{t("lots.issues", { n: issues })}</Notice> : <Notice tone="ok">{t("lots.allGood")}</Notice>)}
        {d.lines.map((l) => <LotLine key={l.item_id} orderId={orderId} line={l} editable={d.editable && canPlan}
          onSaved={() => { data.reload(); onChanged(); }} />)}
      </>}
    </Sheet>
  );
}

function LotLine({ orderId, line, editable, onSaved }: { orderId: string; line: Line; editable: boolean; onSaved: () => void }) {
  const { t, qty, date } = useI18n();
  const toast = useToast();
  const [edit, setEdit] = useState(false);
  const [rows, setRows] = useState<{ stock_lot_id: string; quantity: string }[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setRows(line.picks.map((p) => ({ stock_lot_id: p.stock_lot_id, quantity: String(p.quantity) }))); }, [line]);
  const got = line.picks.reduce((a, p) => a + p.quantity, 0);
  const rule = `${line.rule.mix_suppliers ? t("lots.rule.anySupplier") : t("lots.rule.oneSupplier")} · ${
    line.rule.max_shipments === 1 ? t("lots.rule.max1") : line.rule.max_shipments ? t("lots.rule.max", { n: line.rule.max_shipments }) : t("lots.rule.noMax")}`;
  const cand = (id: string) => line.candidates.find((c) => c.stock_lot_id === id);
  const editSum = rows.reduce((a, r) => a + (Number(r.quantity) || 0), 0);
  const save = async (picks: { stock_lot_id: string; quantity: number }[]) => {
    setBusy(true); setErr(null);
    try { await put(`/api/orders/${orderId}/lots`, { item_id: line.item_id, picks }); toast(t("lots.saved")); setEdit(false); onSaved(); }
    catch (e) { setErr(errorText(e, t)); } finally { setBusy(false); }
  };
  return (
    <section className={`panel lot-line${line.flags.length ? " has-issues" : ""}`}>
      <div className="panel-head lot-head">
        <div>
          <h3><span className="mono-id">{line.code}</span> <span className="lot-name">{line.name}</span></h3>
          <div className="small muted">{t("lots.need", { q: qty(line.need), u: line.uom, got: qty(got) })} · <span title={t(`lots.src.${line.rule.source}` as never)}>{rule}</span></div>
        </div>
        {editable && !edit && <Button size="sm" onClick={() => setEdit(true)}>{t("lots.change")}</Button>}
      </div>
      <div className="panel-body stack" style={{ gap: 10 }}>
        {line.flags.length > 0 && <ul className="lot-flags">{line.flags.map((f, i) => (
          <li key={i} className={f.kind === "short" || f.kind === "no_lots" || f.kind === "expired" || f.kind === "status" ? "danger" : "warn"}>
            <LuTriangleAlert aria-hidden /> {f.text}</li>))}</ul>}
        {!edit ? (
          line.picks.length ? <div className="table-wrap"><table className="table lot-table">
            <thead><tr><th>{t("lots.lot")}</th><th>{t("lots.supplier")}</th><th>{t("lots.expires")}</th><th className="num">{t("lots.qty")}</th><th /></tr></thead>
            <tbody>{line.picks.map((p) => <tr key={p.id}>
              <td className="mono-id" dir="ltr" style={{ textAlign: "start" }}>{lotName(p)}</td>
              <td className="small">{p.supplier ?? <span className="subtle">—</span>}{p.supplier_lot && <span className="subtle"> · {p.supplier_lot}</span>}</td>
              <td className="small num">{date(p.expires_on, "UTC")}{p.status && p.status !== "released" && <> <Badge tone="warn">{t(`stock.st.${p.status}` as never)}</Badge></>}</td>
              <td className="num">{qty(p.quantity)} <span className="subtle small">{line.uom}</span></td>
              <td className="small subtle">{p.picked_by === "user" ? t("lots.byHand") : t("lots.auto")}</td>
            </tr>)}</tbody>
          </table></div> : line.emptied ? <p className="small subtle" style={{ margin: 0 }}>{t("lots.emptied")}</p> : null
        ) : (
          <div className="stack" style={{ gap: 8 }}>
            {err && <Notice tone="danger">{err}</Notice>}
            {rows.map((r, i) => {
              const c = cand(r.stock_lot_id);
              return (
                <div key={i} className="lot-edit-row">
                  <select className="select" value={r.stock_lot_id} aria-label={t("lots.lot")}
                    onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, stock_lot_id: e.target.value } : x)))}>
                    {line.candidates.map((c2) => (
                      <option key={c2.stock_lot_id} value={c2.stock_lot_id} disabled={rows.some((x, j) => j !== i && x.stock_lot_id === c2.stock_lot_id)}>
                        {lotName(c2)}{c2.supplier ? ` · ${c2.supplier}` : ""} · {t("lots.free", { q: qty(c2.free), u: line.uom })}
                        {c2.expires_on ? ` · ${date(c2.expires_on, "UTC")}` : ""}{c2.usable ? "" : ` · ${t("lots.notUsable")}`}
                      </option>))}
                  </select>
                  <NumInput value={r.quantity} aria-label={t("lots.qty")} onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, quantity: e.target.value } : x)))} />
                  <span className="small subtle">{line.uom}{c && Number(r.quantity) > c.free ? <span className="text-danger"> · {t("lots.tooMuch")}</span> : ""}</span>
                  <button type="button" className="icon-btn" aria-label={t("common.remove")} onClick={() => setRows(rows.filter((_, j) => j !== i))}><LuTrash2 /></button>
                </div>
              );
            })}
            <div className="row wrap" style={{ gap: 8 }}>
              <Button size="sm" icon={<LuPlus />} disabled={rows.length >= line.candidates.length}
                onClick={() => {
                  const next = line.candidates.find((c) => c.usable && c.free > 0 && !rows.some((r) => r.stock_lot_id === c.stock_lot_id))
                    ?? line.candidates.find((c) => !rows.some((r) => r.stock_lot_id === c.stock_lot_id));
                  if (next) setRows([...rows, { stock_lot_id: next.stock_lot_id, quantity: String(Math.max(0, Math.min(next.free, line.need - editSum))) }]);
                }}>{t("lots.add")}</Button>
              <span className="small muted grow">{t("lots.total", { q: qty(editSum), u: line.uom, need: qty(line.need) })}</span>
              <Button size="sm" onClick={() => { setEdit(false); setErr(null); setRows(line.picks.map((p) => ({ stock_lot_id: p.stock_lot_id, quantity: String(p.quantity) }))); }}>{t("common.cancel")}</Button>
              <Button size="sm" variant="primary" busy={busy}
                onClick={() => save(rows.filter((r) => Number(r.quantity) > 0).map((r) => ({ stock_lot_id: r.stock_lot_id, quantity: Number(r.quantity) })))}>{t("common.save")}</Button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
