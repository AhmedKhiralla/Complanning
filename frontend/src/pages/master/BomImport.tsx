import { useRef, useState } from "react";
import { LuFileUp, LuRefreshCw, LuSparkles, LuTriangleAlert } from "react-icons/lu";
import { Button, Notice, Sheet, errorText, useToast } from "../../components/ui";
import { ApiError, post } from "../../lib/api";
import { useI18n } from "../../lib/i18n";
import { navigate } from "../../lib/router";
import { NumInput } from "../../components/numinput";

type Level = "error" | "warn" | "info";
interface Issue { level: Level; kind: string; text: string }
interface Cand { id: string; code: string; name_en: string; name_ar?: string | null; type: string; uom: string; score?: number | null }
interface Line {
  n: number; text_name: string; text_code: string | null; text_qty: number | null; text_unit: string | null; percent: number | null;
  function: string | null; text_notes: string | null; item_id: string | null; how: string | null; score: number | null;
  quantity: number | null; uom_id: string | null; item: Cand | null; candidates: Cand[]; issues: Issue[];
}
interface Review {
  source: { filename: string; kind: string; pages: number; model: string } | null; notes: string[];
  product: { text_name: string | null; text_code: string | null; item_id: string | null; how: string | null; score: number | null; item: Cand | null; candidates: Cand[] };
  batch: { text_size: number | null; text_unit: string | null; size: number | null; uom_id: string | null; yield_pct: number | null };
  lines: Line[]; issues: Issue[]; removed: { item: Cand; quantity: number; uom: string }[];
  errors: number; warnings: number; active_version: number | null; draft_version: number | null;
  uoms: { id: string; code: string; dimension: string }[];
}

const ACCEPT = ".xlsx,.xlsm,.csv,.txt,.docx,.pdf,.png,.jpg,.jpeg,.webp";

async function readDoc(file: File): Promise<Review> {
  const res = await fetch("/api/ai-import/bom/read?filename=" + encodeURIComponent(file.name), {
    method: "POST", body: file, credentials: "same-origin",
    headers: { "X-Requested-With": "complanning", "Content-Type": "application/octet-stream" },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, data?.error?.code ?? "server_error", data?.error?.message ?? res.statusText);
  return data;
}

function worst(issues: Issue[]): Level | null {
  return issues.some((i) => i.level === "error") ? "error" : issues.some((i) => i.level === "warn") ? "warn" : issues.length ? "info" : null;
}

function Chips({ issues }: { issues: Issue[] }) {
  const { t } = useI18n();
  if (!issues.length) return null;
  return (
    <ul className="ai-issues">
      {issues.map((i, k) => (
        <li key={k} className={`ai-issue ${i.level}`}><b>{t(`ai.bom.lvl.${i.level}` as never)}</b> {i.text}</li>
      ))}
    </ul>
  );
}

/** Pick from the candidates the server found; any other item can be typed as a code. */
function ItemSelect({ value, item, candidates, all, onChange, label }: {
  value: string | null; item: Cand | null; candidates: Cand[]; all: Cand[]; onChange: (id: string | null) => void; label: string;
}) {
  const { t, lang } = useI18n();
  const name = (c: Cand) => (lang === "ar" && c.name_ar) || c.name_en;
  const seen = new Set<string>();
  const opts = [...(item ? [item] : []), ...candidates, ...all].filter((c) => !seen.has(c.id) && !!seen.add(c.id));
  return (
    <select className="input" aria-label={label} value={value ?? ""} onChange={(e) => onChange(e.target.value || null)}>
      <option value="">{t("ai.bom.choose")}</option>
      {opts.map((c) => <option key={c.id} value={c.id}>{c.code} · {name(c)}{c.score && c.score < 0.999 ? ` (${Math.round(c.score * 100)}%)` : ""}</option>)}
    </select>
  );
}

export function BomImport({ items, onClose }: { items: Cand[]; onClose: () => void }) {
  const { t, qty } = useI18n();
  const toast = useToast();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [r, setR] = useState<Review | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [dirty, setDirty] = useState(false);

  const run = async (fn: () => Promise<Review>) => {
    setBusy(true); setErr(null);
    try { setR(await fn()); setDirty(false); } catch (e) { setErr(errorText(e, t)); } finally { setBusy(false); }
  };
  const read = () => file && run(() => readDoc(file));
  const check = () => r && run(() => post<Review>("/api/ai-import/bom/check", r));
  const create = async () => {
    if (!r) return;
    setBusy(true); setErr(null);
    try {
      const checked = dirty ? await post<Review>("/api/ai-import/bom/check", r) : r;
      if (checked.errors) { setR(checked); setDirty(false); return; }
      const made = await post<{ item_id: string; version: number; replaced_draft: boolean }>("/api/ai-import/bom/create", checked);
      toast(t(made.replaced_draft ? "ai.bom.replaced" : "ai.bom.created", { v: made.version }));
      onClose();
      navigate(`/master/boms/${made.item_id}`);
    } catch (e) {
      setErr(errorText(e, t));
    } finally { setBusy(false); }
  };
  // Edits keep what the user chose; "how" becomes "user" so the server does not re-match it.
  const setLine = (n: number, patch: Partial<Line>) => {
    setR((x) => x && { ...x, lines: x.lines.map((l) => (l.n === n ? { ...l, ...patch } : l)) });
    setDirty(true);
  };
  const removeLine = (n: number) => { setR((x) => x && { ...x, lines: x.lines.filter((l) => l.n !== n) }); setDirty(true); };
  const produced = items.filter((i) => ["finished", "semi_finished", "wip"].includes(i.type));
  const shown = r ? r.lines.filter((l) => !onlyIssues || l.issues.some((i) => i.level !== "info")) : [];
  const footer = !r ? (
    <>
      <Button onClick={onClose}>{t("common.cancel")}</Button>
      <Button variant="primary" icon={<LuSparkles />} disabled={!file || busy} onClick={read}>{busy ? t("ai.bom.reading") : t("ai.bom.read")}</Button>
    </>
  ) : (
    <>
      <Button onClick={() => { setR(null); setFile(null); setErr(null); }}>{t("ai.bom.again")}</Button>
      <Button icon={<LuRefreshCw />} disabled={busy} onClick={check}>{t("ai.bom.recheck")}</Button>
      <Button variant="primary" disabled={busy || (!dirty && r.errors > 0)} onClick={create}>{t("ai.bom.create")}</Button>
    </>
  );

  return (
    <Sheet wide={r ? "x" : true} title={t("ai.bom.title")} lead={t("ai.bom.lead")} onClose={onClose} footer={footer}>
      {err && <Notice tone="danger">{err}</Notice>}
      {!r ? (
        <label className={`ai-drop ${file ? "has" : ""}`}
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => { e.preventDefault(); const f = e.dataTransfer.files[0]; if (f) setFile(f); }}>
          <LuFileUp size={28} />
          <b>{file ? file.name : t("ai.bom.drop")}</b>
          <span>{t("ai.bom.types")}</span>
          <input ref={input} type="file" accept={ACCEPT} hidden onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          {busy && <span className="ai-reading">{t("ai.bom.reading")}</span>}
        </label>
      ) : (
        <div className="ai-review">
          {r.source && <p className="muted small">{t("ai.bom.source", { file: r.source.filename, model: r.source.model })}</p>}
          <div className={`ai-summary ${r.errors ? "error" : r.warnings ? "warn" : "ok"}`}>
            {r.errors || r.warnings ? <><LuTriangleAlert /> {t("ai.bom.counts", { e: r.errors, w: r.warnings })}</> : t("ai.bom.allGood")}
            {r.active_version && <span className="muted"> · {t("ai.bom.compare", { v: r.active_version })}</span>}
          </div>
          {r.notes.length > 0 && (
            <Notice tone="info"><b>{t("ai.bom.aiNotes")}</b><ul className="plain">{r.notes.map((n, k) => <li key={k}>{n}</li>)}</ul></Notice>
          )}
          <div className={`ai-head ${r.issues.some((i) => i.kind.startsWith("product")) ? "flag" : ""}`}>
            <label className="ai-field wide">
              <span>{t("ai.bom.product")} <em className="doc">{t("ai.bom.inDoc")}: {r.product.text_name ?? r.product.text_code ?? "—"}</em></span>
              <ItemSelect label={t("ai.bom.product")} value={r.product.item_id} item={r.product.item} candidates={r.product.candidates} all={produced}
                onChange={(id) => { setR({ ...r, product: { ...r.product, item_id: id, how: "user" } }); setDirty(true); }} />
            </label>
            <label className="ai-field">
              <span>{t("ai.bom.batchSize")} <em className="doc">{r.batch.text_size ?? "—"} {r.batch.text_unit ?? ""}</em></span>
              <NumInput className="input" value={r.batch.size == null ? "" : String(r.batch.size)}
                onChange={({ target: { value: v } }) => { setR({ ...r, batch: { ...r.batch, size: v === "" ? null : Number(v) } }); setDirty(true); }} />
            </label>
            <label className="ai-field">
              <span>{t("ai.bom.batchUnit")}</span>
              <select className="input" value={r.batch.uom_id ?? ""} onChange={(e) => { setR({ ...r, batch: { ...r.batch, uom_id: e.target.value || null } }); setDirty(true); }}>
                <option value="">{t("ai.bom.choose")}</option>
                {r.uoms.map((u) => <option key={u.id} value={u.id}>{u.code}</option>)}
              </select>
            </label>
            <label className="ai-field narrow">
              <span>{t("ai.bom.yield")}</span>
              <NumInput className="input" value={r.batch.yield_pct == null ? "" : String(r.batch.yield_pct)}
                onChange={({ target: { value: v } }) => { setR({ ...r, batch: { ...r.batch, yield_pct: v === "" ? null : Number(v) } }); setDirty(true); }} />
            </label>
          </div>
          <Chips issues={r.issues} />
          <label className="check small"><input type="checkbox" checked={onlyIssues} onChange={(e) => setOnlyIssues(e.target.checked)} /> {t("ai.bom.onlyIssues")}</label>
          <div className="table-wrap">
            <table className="table ai-lines">
              <thead><tr><th>#</th><th>{t("ai.bom.inDoc")}</th><th>{t("ai.bom.matched")}</th><th className="num">{t("ai.bom.qty")}</th><th>{t("ai.bom.unit")}</th><th /></tr></thead>
              <tbody>
                {shown.map((l) => {
                  const w = worst(l.issues);
                  return (
                    <tr key={l.n} className={`ai-line ${w ?? ""}`}>
                      <td className="num muted">{l.n}</td>
                      <td>
                        <div className="doc-name">{l.text_name}{l.text_code && <span className="mono-id"> · {l.text_code}</span>}</div>
                        <div className="muted small">
                          {l.text_qty != null && <>{qty(l.text_qty, 4)} {l.text_unit ?? ""}</>}
                          {l.percent != null && <> · {qty(l.percent, 3)}%</>}
                          {l.function && <> · {l.function}</>}
                        </div>
                        <Chips issues={l.issues} />
                      </td>
                      <td>
                        <ItemSelect label={t("ai.bom.matched")} value={l.item_id} item={l.item} candidates={l.candidates} all={items}
                          onChange={(id) => setLine(l.n, { item_id: id, how: "user" })} />
                        {l.how && <span className={`ai-how ${l.how}`}>{t(`ai.bom.how.${l.how}` as never)}</span>}
                      </td>
                      <td className="num">
                        <NumInput className="input num" value={l.quantity == null ? "" : String(l.quantity)}
                          onChange={({ target: { value: v } }) => setLine(l.n, { quantity: v === "" ? null : Number(v) })} />
                      </td>
                      <td>
                        <select className="input" value={l.uom_id ?? ""} onChange={(e) => setLine(l.n, { uom_id: e.target.value || null })}>
                          <option value="">{t("ai.bom.choose")}</option>
                          {r.uoms.map((u) => <option key={u.id} value={u.id}>{u.code}</option>)}
                        </select>
                      </td>
                      <td><Button variant="ghost" size="sm" onClick={() => removeLine(l.n)}>{t("common.remove")}</Button></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {r.removed.length > 0 && (
            <div className="ai-removed">
              <b>{t("ai.bom.removedTitle", { v: r.active_version ?? "" })}</b>
              <ul className="plain">{r.removed.map((x) => <li key={x.item.id}><span className="mono-id">{x.item.code}</span> · {x.item.name_en} — {qty(x.quantity, 4)} {x.uom}</li>)}</ul>
            </div>
          )}
        </div>
      )}
    </Sheet>
  );
}
