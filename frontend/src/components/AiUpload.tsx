// Bulk upload of master data in any layout: AI proposes the column mapping, Complanning applies and checks it.
import { useState } from "react";
import { LuFileUp, LuRefreshCw, LuSparkles, LuTriangleAlert } from "react-icons/lu";
import { ApiError, post, qs } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { Badge, Button, Notice, Sheet, errorText, useToast } from "./ui";

export type AiEntity = "items" | "machines" | "demand" | "stock" | "boms";
type Cell = string | number | null;
interface Target { header: string; required: boolean; kind: string; hint: string; allowed: string[] | null; virtual?: boolean }
interface Mapping {
  sheet: string; header_row: number; columns: Record<string, string | null>; constants: Record<string, Cell>;
  values: Record<string, Record<string, string>>; months_across: Record<string, string> | null; date_order: string | null; notes: string[];
}
interface Change { column: string; from: string; to: string; how: string; rows: number }
interface Summary {
  rows: number; create: number; update: number; remove?: number; products?: number; warnings?: number; error_count: number; committed: boolean;
  missing: string[]; errors: { row: number; code: string | null; problems: string[] }[];
}
interface Result {
  entity: AiEntity; mapping: Mapping; targets: Target[]; source_headers: string[]; summary: Summary; changes: Change[]; fuzzy: number;
  preview: { row: number; values: Cell[] }[]; sheets_meta: { name: string; rows: number; cols: number }[];
  sheets?: { name: string; rows: Cell[][] }[]; source?: { filename: string; model: string; table: boolean };
}

const ACCEPT = ".xlsx,.xlsm,.csv,.tsv,.txt,.docx,.pdf,.png,.jpg,.jpeg,.webp";

function letter(i: number) {
  let s = "";
  for (i += 1; i; i = Math.floor((i - 1) / 26)) s = String.fromCharCode(65 + ((i - 1) % 26)) + s;
  return s;
}

export function AiUpload({ entity, siteId, onClose, onDone }: { entity: AiEntity; siteId?: string; onClose: () => void; onDone: () => void }) {
  const { t } = useI18n();
  const toast = useToast();
  const [file, setFile] = useState<File | null>(null);
  const [r, setR] = useState<Result | null>(null);
  const [sheets, setSheets] = useState<{ name: string; rows: Cell[][] }[]>([]);
  const [source, setSource] = useState<Result["source"]>();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);

  const read = async () => {
    if (!file) return;
    setBusy(true); setErr(null);
    try {
      const res = await fetch("/api/ai-import/table/read" + qs({ entity, site_id: siteId, filename: file.name }), {
        method: "POST", body: file, credentials: "same-origin",
        headers: { "X-Requested-With": "complanning", "Content-Type": "application/octet-stream" },
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new ApiError(res.status, data?.error?.code ?? "server_error", data?.error?.message ?? res.statusText);
      setSheets(data.sheets); setSource(data.source); setR(data); setDirty(false);
    } catch (e) { setErr(errorText(e, t)); } finally { setBusy(false); }
  };
  const state = () => ({ entity, site_id: siteId ?? null, sheets, mapping: r!.mapping });
  const check = async () => {
    setBusy(true); setErr(null);
    try { setR(await post<Result>("/api/ai-import/table/check", state())); setDirty(false); }
    catch (e) { setErr(errorText(e, t)); } finally { setBusy(false); }
  };
  const commit = async () => {
    setBusy(true); setErr(null);
    try {
      const s = await post<Summary>("/api/ai-import/table/commit", state());
      toast(t("aiu.done", { n: s.rows }));
      onDone(); onClose();
    } catch (e) { setErr(errorText(e, t)); } finally { setBusy(false); }
  };
  const setMap = (fn: (m: Mapping) => Mapping) => { setR((x) => x && { ...x, mapping: fn(x.mapping) }); setDirty(true); };

  const s = r?.summary;
  const blocked = !s || s.error_count > 0 || s.missing.length > 0 || s.rows === 0;
  const sheet = sheets.find((x) => x.name === r?.mapping.sheet) ?? sheets[0];
  const width = sheet ? Math.max(0, ...sheet.rows.slice(0, 50).map((row) => row.length)) : 0;
  const colOpts = Array.from({ length: width }, (_, i) => ({ value: letter(i), label: `${letter(i)} · ${r?.source_headers[i] || "—"}` }));
  const errRows = new Set(s?.errors.map((e) => e.row) ?? []);
  const footer = !r ? (
    <>
      <Button onClick={onClose}>{t("common.cancel")}</Button>
      <Button variant="primary" icon={<LuSparkles />} disabled={!file || busy} onClick={read}>{busy ? t("ai.bom.reading") : t("ai.bom.read")}</Button>
    </>
  ) : (
    <>
      <Button onClick={() => { setR(null); setFile(null); setErr(null); }}>{t("ai.bom.again")}</Button>
      <Button icon={<LuRefreshCw />} disabled={busy} onClick={check}>{t("ai.bom.recheck")}</Button>
      <Button variant="primary" disabled={busy || dirty || blocked} onClick={commit}>
        {entity === "boms" ? t("aiu.commitBoms", { n: s?.products ?? 0 }) : t("aiu.commit", { n: s?.rows ?? 0 })}
      </Button>
    </>
  );

  return (
    <Sheet wide={r ? "x" : true} title={t(`aiu.title.${entity}` as never)} lead={t("aiu.lead")} onClose={onClose} footer={footer}>
      {err && <Notice tone="danger">{err}</Notice>}
      {!r ? (
        <label className={`ai-drop ${file ? "has" : ""}`} onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => { e.preventDefault(); const f = e.dataTransfer.files[0]; if (f) setFile(f); }}>
          <LuFileUp size={28} />
          <b>{file ? file.name : t("ai.bom.drop")}</b>
          <span>{t("aiu.types")}</span>
          {entity === "stock" && <span className="small">{t("aiu.stockNote")}</span>}
          <input type="file" accept={ACCEPT} hidden onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          {busy && <span className="ai-reading">{t("ai.bom.reading")}</span>}
        </label>
      ) : (
        <div className="ai-review">
          {source && <p className="muted small">{t("ai.bom.source", { file: source.filename, model: source.model })}</p>}
          <div className={`ai-summary ${blocked ? "error" : r.fuzzy ? "warn" : "ok"}`}>
            {blocked && <LuTriangleAlert />}
            <span>{entity === "boms" ? t("aiu.sumBoms", { p: s!.products ?? 0, n: s!.rows }) : t("aiu.sum", { n: s!.rows, c: s!.create, u: s!.update })}</span>
            {s!.error_count > 0 && <Badge tone="danger">{t("io.errors", { n: s!.error_count })}</Badge>}
            {r.fuzzy > 0 && <Badge tone="warn">{t("aiu.fuzzy", { n: r.fuzzy })}</Badge>}
            {!!s!.remove && <Badge tone="warn">{t("io.willRemove", { n: s!.remove })}</Badge>}
            {dirty && <span className="muted"> · {t("aiu.dirty")}</span>}
          </div>
          {s!.missing.length > 0 && <Notice tone="danger">{t("aiu.missing", { cols: s!.missing.join(", ") })}</Notice>}
          {r.mapping.notes.length > 0 && (
            <Notice tone="info"><b>{t("ai.bom.aiNotes")}</b><ul className="plain">{r.mapping.notes.map((n, k) => <li key={k}>{n}</li>)}</ul></Notice>
          )}

          {source?.table && (
            <div className="aiu-where">
              {sheets.length > 1 && (
                <label className="ai-field">{t("aiu.sheet")}
                  <select className="input" value={r.mapping.sheet} onChange={(e) => setMap((m) => ({ ...m, sheet: e.target.value }))}>
                    {r.sheets_meta.map((x) => <option key={x.name} value={x.name}>{x.name} ({x.rows})</option>)}
                  </select>
                </label>
              )}
              <label className="ai-field narrow">{t("aiu.headerRow")}
                <input className="input" type="number" min={1} value={r.mapping.header_row}
                  onChange={(e) => setMap((m) => ({ ...m, header_row: Math.max(1, Number(e.target.value) || 1) }))} />
              </label>
            </div>
          )}

          <h3 className="aiu-h">{t("aiu.mapping")}</h3>
          <div className="table-wrap">
            <table className="table aiu-map">
              <thead><tr><th>{t("aiu.ourCol")}</th><th>{t("aiu.fileCol")}</th><th>{t("aiu.fixed")}</th></tr></thead>
              <tbody>
                {r.targets.map((tg) => {
                  const col = r.mapping.columns[tg.header] ?? "";
                  const konst = r.mapping.constants[tg.header];
                  const across = entity === "demand" && r.mapping.months_across && (tg.header === "Quantity" || tg.header === "Month (YYYY-MM)");
                  const miss = s!.missing.includes(tg.header);
                  return (
                    <tr key={tg.header} className={miss ? "ai-line error" : ""}>
                      <td><b>{tg.header}</b>{tg.required && <span className="req"> *</span>}{tg.hint && <div className="muted small">{tg.hint}</div>}</td>
                      <td>
                        {across ? <span className="small">{t("aiu.across", { cols: Object.entries(r.mapping.months_across!).map(([c, m]) => `${c}→${m}`).join(", ") })}</span> : (
                          <select className="input" value={col} disabled={!source?.table}
                            onChange={(e) => setMap((m) => ({ ...m, columns: { ...m.columns, [tg.header]: e.target.value || null } }))}>
                            <option value="">{t("aiu.notInFile")}</option>
                            {colOpts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                          </select>
                        )}
                      </td>
                      <td>
                        {tg.allowed ? (
                          <select className="input" value={konst == null ? "" : String(konst)} disabled={!!col}
                            onChange={(e) => setMap((m) => ({ ...m, constants: { ...m.constants, [tg.header]: e.target.value || null } }))}>
                            <option value="">—</option>
                            {tg.allowed.map((a) => <option key={a} value={a}>{a}</option>)}
                          </select>
                        ) : (
                          <input className="input" value={konst == null ? "" : String(konst)} disabled={!!col}
                            onChange={(e) => setMap((m) => ({ ...m, constants: { ...m.constants, [tg.header]: e.target.value || null } }))} />
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {r.changes.length > 0 && (
            <>
              <h3 className="aiu-h">{t("aiu.changes")}</h3>
              <p className="muted small">{t("aiu.changesLead")}</p>
              <div className="table-wrap">
                <table className="table aiu-changes">
                  <thead><tr><th>{t("aiu.column")}</th><th>{t("aiu.inFile")}</th><th>{t("aiu.becomes")}</th><th>{t("aiu.how")}</th><th className="num">{t("aiu.rowsCol")}</th></tr></thead>
                  <tbody>
                    {r.changes.map((c, k) => (
                      <tr key={k} className={c.how === "none" ? "ai-line error" : c.how === "fuzzy" ? "ai-line warn" : ""}>
                        <td>{c.column}</td><td>{c.from}</td>
                        <td>
                          {["fuzzy", "ai", "none", "user"].includes(c.how) ? (
                            <input className="input" defaultValue={c.how === "fuzzy" ? c.to.split(" · ")[0] : c.to} aria-label={t("aiu.becomes")}
                              placeholder={c.how === "none" ? t("aiu.typeCode") : undefined}
                              onBlur={(e) => {
                                const v = e.target.value.trim();
                                const col = c.column;
                                if (v && v !== c.to) setMap((m) => ({ ...m, values: { ...m.values, [col]: { ...(m.values[col] ?? {}), [c.from]: v } } }));
                              }} />
                          ) : c.to}
                        </td>
                        <td><span className={`ai-how ${c.how}`}>{t(`aiu.how.${c.how}` as never)}</span></td>
                        <td className="num">{c.rows}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {s!.errors.length > 0 && (
            <>
              <h3 className="aiu-h">{t("aiu.problems")}</h3>
              <ul className="ai-issues">
                {s!.errors.map((e) => (
                  <li key={e.row + (e.code ?? "")} className="ai-issue error"><b>{t("io.row", { n: e.row })}</b>{e.code ? ` · ${e.code}` : ""}: {e.problems.join(" ")}</li>
                ))}
              </ul>
            </>
          )}

          <h3 className="aiu-h">{t("aiu.preview")}</h3>
          <div className="table-wrap aiu-preview">
            <table className="table">
              <thead><tr><th>{t("aiu.srcRow")}</th>{r.targets.map((tg) => <th key={tg.header}>{tg.header}</th>)}</tr></thead>
              <tbody>
                {r.preview.map((p, k) => (
                  <tr key={k} className={errRows.has(p.row) ? "ai-line error" : ""}>
                    <td className="num muted">{p.row}</td>
                    {p.values.map((v, i) => <td key={i}>{v == null ? "" : String(v)}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Sheet>
  );
}
