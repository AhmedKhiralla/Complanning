/* Company settings › Production orders › Lots: how stock lots are picked onto orders. */
import { useState } from "react";
import { LuPlus, LuTrash2 } from "react-icons/lu";
import { TypeBadge } from "../../components/master";
import { Button, LoadError, Notice, SelectField, Switch, errorText, useLoad, useToast } from "../../components/ui";
import { NumInput } from "../../components/numinput";
import { del, get, post } from "../../lib/api";
import { useI18n } from "../../lib/i18n";
import { nameOf, type ItemRow, type ItemType } from "../../lib/types";

interface Rule {
  id: string | null; item_type: "raw_material" | "packaging" | null; item_id?: string | null; code?: string; name_en?: string;
  name_ar?: string | null; type?: ItemType; mix_suppliers: boolean; max_shipments: number | null; notes: string | null;
}

function RuleRow({ rule, readOnly, onSave, onRemove, label }: {
  rule: Rule; readOnly: boolean; label: React.ReactNode; onSave: (r: Rule) => Promise<void>; onRemove?: () => Promise<void>;
}) {
  const { t } = useI18n();
  const [mix, setMix] = useState(rule.mix_suppliers);
  const [max, setMax] = useState(rule.max_shipments ? String(rule.max_shipments) : "");
  const [busy, setBusy] = useState(false);
  const dirty = mix !== rule.mix_suppliers || (max || null) !== (rule.max_shipments ? String(rule.max_shipments) : null);
  return (
    <div className="lr-row">
      <div className="lr-label">{label}</div>
      <div className="row" style={{ gap: 8 }}>
        <Switch label={t("lr.mix")} checked={mix} disabled={readOnly} onChange={setMix} />
        <span className="small">{mix ? t("lr.mixYes") : t("lr.mixNo")}</span>
      </div>
      <label className="row small" style={{ gap: 8 }}>{t("lr.max")}
        <NumInput value={max} disabled={readOnly} placeholder={t("lr.noLimit")} style={{ width: 110 }} aria-label={t("lr.max")}
          onChange={(e) => setMax(e.target.value.replace(/\D/g, "").slice(0, 2))} /></label>
      <div className="row" style={{ gap: 6, justifyContent: "flex-end" }}>
        {!readOnly && dirty && <Button size="sm" variant="primary" busy={busy} onClick={async () => {
          setBusy(true);
          try { await onSave({ ...rule, mix_suppliers: mix, max_shipments: max ? Number(max) : null }); } finally { setBusy(false); }
        }}>{t("common.save")}</Button>}
        {!readOnly && onRemove && <button type="button" className="icon-btn" aria-label={t("common.remove")} onClick={onRemove}><LuTrash2 /></button>}
      </div>
    </div>
  );
}

export function LotRulesTab({ readOnly }: { readOnly: boolean }) {
  const { t, lang } = useI18n();
  const toast = useToast();
  const data = useLoad(() => get<{ types: Rule[]; items: Rule[] }>("/api/order-lot-rules"));
  const items = useLoad(() => get<{ items: ItemRow[] }>("/api/items"));
  const [pick, setPick] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const save = async (r: Rule) => {
    setErr(null);
    try {
      await post("/api/order-lot-rules", r.item_id ? { item_id: r.item_id, mix_suppliers: r.mix_suppliers, max_shipments: r.max_shipments }
        : { item_type: r.item_type, mix_suppliers: r.mix_suppliers, max_shipments: r.max_shipments });
      toast(t("lr.saved")); data.reload();
    } catch (e) { setErr(errorText(e, t)); }
  };
  if (data.error) return <LoadError error={data.error} onRetry={data.reload} />;
  if (!data.data) return <div className="skeleton" style={{ width: "40%" }} />;
  const taken = new Set(data.data.items.map((r) => r.item_id));
  const choices = (items.data?.items ?? []).filter((i) => (i.type === "raw_material" || i.type === "packaging") && i.active && !taken.has(i.id));
  return (
    <div className="stack">
      <p className="muted" style={{ margin: 0 }}>{t("lr.lead")}</p>
      {err && <Notice tone="danger">{err}</Notice>}
      <section className="panel"><div className="panel-head"><h3>{t("lr.byType")}</h3><p className="small muted">{t("lr.byTypeLead")}</p></div>
        <div className="panel-body stack">
          {data.data.types.map((r) => <RuleRow key={`${r.item_type}-${r.mix_suppliers}-${r.max_shipments}`} rule={r} readOnly={readOnly} onSave={save}
            label={<strong>{t(`type.${r.item_type}` as never)}</strong>} />)}
        </div></section>
      <section className="panel"><div className="panel-head"><h3>{t("lr.byItem")}</h3><p className="small muted">{t("lr.byItemLead")}</p></div>
        <div className="panel-body stack">
          {data.data.items.length === 0 && <p className="small subtle" style={{ margin: 0 }}>{t("lr.noItems")}</p>}
          {data.data.items.map((r) => <RuleRow key={`${r.id}-${r.mix_suppliers}-${r.max_shipments}`} rule={r} readOnly={readOnly} onSave={save}
            onRemove={async () => { await del(`/api/order-lot-rules/${r.id}`); toast(t("lr.removed")); data.reload(); }}
            label={<span><span className="mono-id">{r.code}</span> {r.type && <TypeBadge type={r.type} />}<div className="small muted">{nameOf({ name_en: r.name_en ?? "", name_ar: r.name_ar ?? null }, lang)}</div></span>} />)}
          {!readOnly && <div className="row wrap" style={{ gap: 8, alignItems: "flex-end" }}>
            <div style={{ minWidth: 320 }}><SelectField label={t("lr.addItem")} value={pick} onChange={setPick}
              options={[{ value: "", label: "—" }, ...choices.map((i) => ({ value: i.id, label: `${i.code} · ${nameOf(i, lang)}` }))]} /></div>
            <Button icon={<LuPlus />} disabled={!pick} onClick={async () => {
              const ty = choices.find((i) => i.id === pick)?.type;
              const base = data.data!.types.find((x) => x.item_type === ty);
              await save({ id: null, item_type: null, item_id: pick, mix_suppliers: base?.mix_suppliers ?? true, max_shipments: base?.max_shipments ?? null, notes: null });
              setPick("");
            }}>{t("lr.add")}</Button>
          </div>}
        </div></section>
      <Notice>{t("lr.how")}</Notice>
    </div>
  );
}
