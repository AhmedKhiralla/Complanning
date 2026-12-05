// Company settings → Codes: let Complanning number items and machines, and keep the customer's own codes beside them.
import { useState } from "react";
import { LuArrowRight, LuTriangleAlert } from "react-icons/lu";
import { Badge, Button, Confirm, Notice, SelectField, Sheet, Switch, errorText, fieldErrors, useToast } from "../components/ui";
import { get, post, put } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { StringKey } from "../lib/strings";

type Group = "items" | "resources";
export interface CodesInfo {
  settings: { enabled: boolean; separator: string; digits: number; items: Record<string, string>; resources: Record<string, string> };
  next: Record<Group, Record<string, number>>;
  examples: Record<Group, Record<string, string>>;
  counts: { items: number; resources: number; items_with_customer: number; resources_with_customer: number; to_convert: number };
}
interface ConvertRow { group: Group; id: string; type: string; code: string; customer_code: string | null; name: string; new_code: string; new_customer_code: string; old_code_lost: boolean }

const SEPARATORS = [{ value: "-", label: "RM-00001" }, { value: ".", label: "RM.00001" }, { value: "/", label: "RM/00001" }, { value: "_", label: "RM_00001" }, { value: "", label: "RM00001" }];

export function CodesTab<T extends { codes: CodesInfo }>({ data, onSaved }: { data: T; onSaved: (d: T) => void }) {
  const { t, tx } = useI18n();
  const toast = useToast();
  const { refresh } = useSession();
  const c = data.codes;
  const [f, setF] = useState({ ...c.settings, items: { ...c.settings.items }, resources: { ...c.settings.resources } });
  const [next, setNext] = useState<Record<Group, Record<string, string>>>({
    items: Object.fromEntries(Object.entries(c.next.items).map(([k, v]) => [k, String(v)])),
    resources: Object.fromEntries(Object.entries(c.next.resources).map(([k, v]) => [k, String(v)])),
  });
  const [busy, setBusy] = useState(false);
  const [errs, setErrs] = useState<Record<string, string>>({});
  const [general, setGeneral] = useState<string | null>(null);
  const [preview, setPreview] = useState<{ rows: ConvertRow[]; count: number } | null>(null);
  const [confirming, setConfirming] = useState(false);

  const example = (g: Group, k: string) => `${f[g][k] || "?"}${f.separator}${String(Number(next[g][k]) || 1).padStart(f.digits, "0")}`;
  const save = async () => {
    setBusy(true); setErrs({}); setGeneral(null);
    try {
      const body = { ...f, next: { items: Object.fromEntries(Object.entries(next.items).map(([k, v]) => [k, Number(v)])),
        resources: Object.fromEntries(Object.entries(next.resources).map(([k, v]) => [k, Number(v)])) } };
      const d = await put<T>("/api/settings/codes", body);
      onSaved(d); toast(t("settings.savedToast")); refresh();
    } catch (e) { setErrs(fieldErrors(e)); setGeneral(errorText(e, t)); } finally { setBusy(false); }
  };
  const openPreview = async () => {
    setBusy(true); setGeneral(null);
    try { setPreview(await post("/api/settings/codes/convert")); } catch (e) { setGeneral(errorText(e, t)); } finally { setBusy(false); }
  };
  const convert = async () => {
    const r = await post<{ count: number }>("/api/settings/codes/convert?commit=1");
    toast(t("codes.converted", { n: r.count }));
    setPreview(null); setConfirming(false);
    onSaved(await get<T>("/api/settings"));     // counts and next numbers are current again
    refresh();
  };

  const table = (g: Group) => (
    <section className="panel">
      <div className="panel-head"><h3>{t(g === "items" ? "codes.items" : "codes.machines")}</h3></div>
      <div className="table-wrap">
        <table className="table codes-table">
          <thead><tr><th>{t("codes.type")}</th><th>{t("codes.prefix")}</th><th>{t("codes.next")}</th><th>{t("codes.nextCode")}</th></tr></thead>
          <tbody>
            {Object.keys(f[g]).map((k) => (
              <tr key={k}>
                <td>{tx((g === "items" ? `type.${k}` : `res.${k}`) as StringKey, k)}</td>
                <td>
                  <input className="input mono-id" dir="ltr" maxLength={6} value={f[g][k]} aria-label={t("codes.prefix")} aria-invalid={!!errs[`${g}.${k}`]}
                    onChange={(e) => setF({ ...f, [g]: { ...f[g], [k]: e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, "") } })} />
                  {errs[`${g}.${k}`] && <div className="field-error">{errs[`${g}.${k}`]}</div>}
                </td>
                <td>
                  <input className="input" type="number" min={1} dir="ltr" value={next[g][k]} aria-label={t("codes.next")} aria-invalid={!!errs[`next.${g}.${k}`]}
                    onChange={(e) => setNext({ ...next, [g]: { ...next[g], [k]: e.target.value } })} />
                  {errs[`next.${g}.${k}`] && <div className="field-error">{errs[`next.${g}.${k}`]}</div>}
                </td>
                <td><code className="code-chip">{example(g, k)}</code></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );

  return (
    <div className="stack">
      <p className="muted">{t("codes.lead")}</p>
      {general && <Notice tone="danger">{general}</Notice>}
      <section className="panel">
        <div className="panel-body stack">
          <div className="feature">
            <div className="text">
              <strong>{t("codes.enable")}</strong>
              <p className="muted small">{t("codes.enableHint")}</p>
            </div>
            <Switch label={t("codes.enable")} checked={f.enabled} onChange={(v) => setF({ ...f, enabled: v })} />
          </div>
          <div className="grid-2" style={{ maxWidth: 520 }}>
            <SelectField label={t("codes.separator")} value={f.separator} onChange={(v) => setF({ ...f, separator: v })} options={SEPARATORS} error={errs.separator} />
            <SelectField label={t("codes.digits")} value={String(f.digits)} onChange={(v) => setF({ ...f, digits: Number(v) })} error={errs.digits}
              options={[3, 4, 5, 6, 7, 8].map((n) => ({ value: String(n), label: t("codes.digitsN", { n }) }))} />
          </div>
          <p className="muted small">{t("codes.counts", { i: c.counts.items_with_customer, n: c.counts.items, m: c.counts.resources_with_customer, r: c.counts.resources })}</p>
        </div>
      </section>
      {c.settings.enabled && c.counts.to_convert > 0 && (
        <Notice tone="warn">
          <div className="codes-convert">
            <span>{t("codes.toConvert", { n: c.counts.to_convert })}</span>
            <Button busy={busy} onClick={openPreview}>{t("codes.convert")}</Button>
          </div>
        </Notice>
      )}
      <div className="grid-2" style={{ alignItems: "start" }}>{table("items")}{table("resources")}</div>
      <div><Button variant="primary" busy={busy} onClick={save}>{t("common.save")}</Button></div>

      {preview && (
        <Sheet wide title={t("codes.previewTitle")} lead={t("codes.previewLead")} onClose={() => setPreview(null)}
          footer={<>
            <Button onClick={() => setPreview(null)}>{t("common.cancel")}</Button>
            <Button variant="primary" disabled={!preview.count} onClick={() => setConfirming(true)}>{t("codes.convertN", { n: preview.count })}</Button>
          </>}>
          {preview.rows.some((r) => r.old_code_lost) && <Notice tone="warn">{t("codes.lostNote")}</Notice>}
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>{t("codes.now")}</th><th /><th>{t("codes.newCode")}</th><th>{t("codes.customer")}</th><th>{t("common.name")}</th></tr></thead>
              <tbody>
                {preview.rows.map((r) => (
                  <tr key={r.id} className={r.old_code_lost ? "ai-line warn" : ""}>
                    <td className="mono-id">{r.code}</td>
                    <td aria-hidden><LuArrowRight className="flip-rtl" /></td>
                    <td className="mono-id"><b>{r.new_code}</b></td>
                    <td className="mono-id">{r.new_customer_code}{r.old_code_lost && <> <Badge tone="warn"><LuTriangleAlert /> {t("codes.lost")}</Badge></>}</td>
                    <td>{r.name}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Sheet>
      )}
      {confirming && preview && (
        <Confirm title={t("codes.confirmTitle")} body={t("codes.confirmBody", { n: preview.count })} confirmLabel={t("codes.convertN", { n: preview.count })}
          onConfirm={convert} onClose={() => setConfirming(false)} />
      )}
    </div>
  );
}
