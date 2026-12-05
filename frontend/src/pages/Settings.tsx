import { useEffect, useMemo, useState } from "react";
import {
  Button, LoadError, Notice, PageHead, SelectField, Switch, TextField, errorText, fieldErrors, useLoad, useToast,
} from "../components/ui";
import { get, patch, post, put } from "../lib/api";
import { COUNTRIES, timeZones } from "../lib/geo";
import { useI18n } from "../lib/i18n";
import { navigate } from "../lib/router";
import { useSession, type Policy } from "../lib/session";
import type { StringKey } from "../lib/strings";
import { OrderTemplatesTab } from "./orders/OrderTemplates";
import { CodesTab, type CodesInfo } from "./CodesSettings";

interface SettingsData {
  company: { id: string; code: string; name: string; country: string; timezone: string; default_language: "en" | "ar"; cost_currency: string };
  features: Record<string, boolean>;
  feature_groups: Record<string, string>;
  presets: { pharma: Record<string, boolean>; general: Record<string, boolean> };
  terminology: Record<string, { en: string; ar: string }>;
  terminology_defaults: Record<string, { en: string; ar: string }>;
  security: Policy;
  security_limits: Record<string, [number, number]>;
  codes: CodesInfo;
}

const TABS = ["company", "features", "codes", "terms", "security", "orders"] as const;
type Tab = (typeof TABS)[number];

function useSaver(onSaved: (d: SettingsData) => void) {
  const { t } = useI18n();
  const toast = useToast();
  const { refresh } = useSession();
  const [busy, setBusy] = useState(false);
  const [errs, setErrs] = useState<Record<string, string>>({});
  const [general, setGeneral] = useState<string | null>(null);
  const run = async (fn: () => Promise<SettingsData>) => {
    setBusy(true); setErrs({}); setGeneral(null);
    try { const d = await fn(); onSaved(d); toast(t("settings.savedToast")); refresh(); }
    catch (e) { setErrs(fieldErrors(e)); setGeneral(errorText(e, t)); }
    finally { setBusy(false); }
  };
  return { busy, errs, general, run };
}

function CompanyTab({ data, onSaved }: { data: SettingsData; onSaved: (d: SettingsData) => void }) {
  const { t, countryName } = useI18n();
  const [f, setF] = useState({ ...data.company });
  const s = useSaver(onSaved);
  const countries = useMemo(() => COUNTRIES.map((c) => ({ value: c, label: countryName(c) })).sort((a, b) => a.label.localeCompare(b.label)), [countryName]);
  const zones = useMemo(() => timeZones().map((z) => ({ value: z, label: z.replace(/_/g, " ") })), []);
  return (
    <form className="panel" onSubmit={(e) => { e.preventDefault(); s.run(() => patch("/api/settings/company", { name: f.name, country: f.country, timezone: f.timezone, default_language: f.default_language, cost_currency: f.cost_currency })); }}>
      <div className="panel-head"><p className="muted">{t("settings.companyLead")}</p></div>
      <div className="panel-body stack" style={{ maxWidth: 640 }}>
        {s.general && <Notice tone="danger">{s.general}</Notice>}
        <div className="grid-2">
          <TextField label={t("companies.form.name")} value={f.name} onChange={(v) => setF({ ...f, name: v })} error={s.errs.name} />
          <TextField label={t("companies.form.code")} value={f.code} onChange={() => {}} disabled dir="ltr" />
        </div>
        <div className="grid-2">
          <SelectField label={t("common.country")} value={f.country} onChange={(v) => setF({ ...f, country: v })} options={countries} />
          <SelectField label={t("common.timezone")} value={f.timezone} onChange={(v) => setF({ ...f, timezone: v })} options={zones} />
        </div>
        <div className="grid-2">
          <SelectField label={t("settings.defaultLanguage")} value={f.default_language} onChange={(v) => setF({ ...f, default_language: v as "en" | "ar" })}
            options={[{ value: "en", label: "English" }, { value: "ar", label: "العربية" }]} />
          {data.features.costs && <TextField label={t("settings.costCurrency")} value={f.cost_currency} dir="ltr" maxLength={3}
            hint={t("settings.costCurrencyHint")} error={s.errs.cost_currency}
            onChange={(v) => setF({ ...f, cost_currency: v.toUpperCase().replace(/[^A-Z]/g, "") })} />}
        </div>
        <div><Button type="submit" variant="primary" busy={s.busy}>{t("common.save")}</Button></div>
      </div>
    </form>
  );
}

function FeaturesTab({ data, onSaved }: { data: SettingsData; onSaved: (d: SettingsData) => void }) {
  const { t, tx } = useI18n();
  const [f, setF] = useState({ ...data.features });
  const s = useSaver(onSaved);
  const dirty = Object.keys(f).some((k) => f[k] !== data.features[k]);
  const groups = ["materials", "quality", "production", "costs", "assistant"];
  return (
    <div className="stack">
      <div className="row wrap">
        <p className="muted" style={{ flex: "1 1 320px" }}>{t("settings.features.lead")}</p>
        <Button size="sm" onClick={() => setF({ ...data.presets.pharma })}>{t("settings.features.pharma")}</Button>
        <Button size="sm" onClick={() => setF({ ...data.presets.general })}>{t("settings.features.general")}</Button>
      </div>
      {s.general && <Notice tone="danger">{s.general}</Notice>}
      {groups.map((g) => (
        <section className="panel" key={g} aria-labelledby={`fg-${g}`}>
          <div className="panel-head"><h3 id={`fg-${g}`}>{tx(`settings.group.${g}`, g)}</h3></div>
          {Object.keys(f).filter((k) => data.feature_groups[k] === g).map((k) => (
            <div className="feature" key={k}>
              <div className="text"><strong>{tx(`feature.${k}`, k)}</strong><span>{tx(`feature.${k}.d`, "")}</span></div>
              <Switch label={tx(`feature.${k}`, k)} checked={f[k]} onChange={(v) => setF({ ...f, [k]: v })} />
            </div>
          ))}
          {g === "assistant" && <AssistantConnection />}
        </section>
      ))}
      <div className="row">
        <Button variant="primary" busy={s.busy} disabled={!dirty} onClick={() => s.run(() => put("/api/settings/features", { features: f }))}>{t("common.save")}</Button>
        {dirty && <Button variant="ghost" onClick={() => setF({ ...data.features })}>{t("common.cancel")}</Button>}
      </div>
    </div>
  );
}

function AssistantConnection() {
  const { t, qty } = useI18n();
  const status = useLoad(() => get<{ configured: boolean; model: string; base_url?: string | null }>("/api/assistant/status"));
  const usage = useLoad(() => get<{ days: { questions: number; prompt_tokens: number; completion_tokens: number }[] }>("/api/assistant/usage"));
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const st = status.data;
  const totals = (usage.data?.days ?? []).reduce((a, d) => ({ q: a.q + Number(d.questions), tk: a.tk + Number(d.prompt_tokens) + Number(d.completion_tokens) }), { q: 0, tk: 0 });
  return (
    <div className="panel-body stack" style={{ gap: 10, borderTop: "1px solid var(--line)" }}>
      <div><strong>{t("ai.settings.title")}</strong><p className="small muted" style={{ margin: "2px 0 0" }}>{t("ai.settings.lead")}</p></div>
      {st && !st.configured ? <Notice tone="warn">{t("ai.settings.notConfigured")}</Notice> : st && <>
        <div className="row wrap" style={{ gap: 12 }}>
          <span className="small mono-id">{t("ai.settings.model", { model: st.model })}</span>
          {st.base_url && <span className="small mono-id subtle" dir="ltr">{st.base_url}</span>}
          <Button size="sm" busy={busy} onClick={async () => {
            setBusy(true); setResult(null);
            try { const r = await post<{ ms: number }>("/api/assistant/test"); setResult({ ok: true, text: t("ai.settings.ok", { ms: r.ms }) }); }
            catch (e) { setResult({ ok: false, text: errorText(e, t) }); }
            finally { setBusy(false); }
          }}>{t("ai.settings.test")}</Button>
          {usage.data && <span className="small subtle">{t("ai.settings.usage", { q: qty(totals.q, 0), tk: qty(totals.tk, 0) })}</span>}
        </div>
        {result && <Notice tone={result.ok ? "ok" : "danger"}>{result.text}</Notice>}
      </>}
    </div>
  );
}

function TermsTab({ data, onSaved }: { data: SettingsData; onSaved: (d: SettingsData) => void }) {
  const { t, tx } = useI18n();
  const keys = Object.keys(data.terminology_defaults);
  const initial = () => Object.fromEntries(keys.map((k) => [k, {
    en: data.terminology[k].en === data.terminology_defaults[k].en ? "" : data.terminology[k].en,
    ar: data.terminology[k].ar === data.terminology_defaults[k].ar ? "" : data.terminology[k].ar,
  }]));
  const [f, setF] = useState<Record<string, { en: string; ar: string }>>(initial);
  useEffect(() => { setF(initial()); }, [data]); // eslint-disable-line react-hooks/exhaustive-deps
  const s = useSaver(onSaved);
  return (
    <div className="stack">
      <p className="muted">{t("settings.terms.lead")}</p>
      {s.general && <Notice tone="danger">{s.general}</Notice>}
      <div className="panel table-wrap">
        <table className="table">
          <thead><tr><th>{t("settings.terms.term")}</th><th>English</th><th>العربية</th></tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k}>
                <td className="cell-main">{tx(`term.${k}`, k)}</td>
                <td><input className="input" dir="ltr" lang="en" placeholder={data.terminology_defaults[k].en} value={f[k].en} maxLength={60}
                  aria-label={`${tx(`term.${k}`, k)} — English`} onChange={(e) => setF({ ...f, [k]: { ...f[k], en: e.target.value } })} /></td>
                <td><input className="input" dir="rtl" lang="ar" placeholder={data.terminology_defaults[k].ar} value={f[k].ar} maxLength={60}
                  aria-label={`${tx(`term.${k}`, k)} — العربية`} onChange={(e) => setF({ ...f, [k]: { ...f[k], ar: e.target.value } })} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div><Button variant="primary" busy={s.busy} onClick={() => s.run(() => put("/api/settings/terminology", { terminology: f }))}>{t("common.save")}</Button></div>
    </div>
  );
}

function SecurityTab({ data, onSaved }: { data: SettingsData; onSaved: (d: SettingsData) => void }) {
  const { t } = useI18n();
  const [f, setF] = useState<Policy>({ ...data.security });
  const s = useSaver(onSaved);
  const num = (k: keyof Policy, hint?: StringKey) => {
    const [lo, hi] = data.security_limits[k];
    return (
      <TextField key={k} label={t(`sec.${k}` as StringKey)} type="number" inputMode="numeric" min={lo} max={hi}
        value={String(f[k])} onChange={(v) => setF({ ...f, [k]: v === "" ? 0 : Number(v) })}
        hint={(hint ? t(hint) + " " : "") + t("sec.range", { lo, hi })} error={s.errs[k]} />
    );
  };
  const flag = (k: keyof Policy) => (
    <div className="feature" key={k} style={{ padding: "10px 0" }}>
      <div className="text"><strong style={{ fontWeight: 500 }}>{t(`sec.${k}` as StringKey)}</strong></div>
      <Switch label={t(`sec.${k}` as StringKey)} checked={f[k] as boolean} onChange={(v) => setF({ ...f, [k]: v })} />
    </div>
  );
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); s.run(() => put("/api/settings/security", f)); }}>
      <p className="muted">{t("settings.security.lead")}</p>
      {s.general && <Notice tone="danger">{s.general}</Notice>}
      <div className="grid-2" style={{ alignItems: "start" }}>
        <section className="panel" aria-labelledby="sec-pw">
          <div className="panel-head"><h3 id="sec-pw">{t("settings.security.passwords")}</h3></div>
          <div className="panel-body stack">
            {num("min_length")}
            <div>{flag("require_upper")}{flag("require_lower")}{flag("require_digit")}{flag("require_symbol")}</div>
            {num("expiry_days", "sec.expiry_days.h")}
            {num("history")}
          </div>
        </section>
        <section className="panel" aria-labelledby="sec-si">
          <div className="panel-head"><h3 id="sec-si">{t("settings.security.signin")}</h3></div>
          <div className="panel-body stack">
            {num("max_failed_attempts")}
            {num("lockout_minutes")}
            {num("session_timeout_minutes")}
          </div>
        </section>
      </div>
      <div><Button type="submit" variant="primary" busy={s.busy}>{t("common.save")}</Button></div>
    </form>
  );
}

export function Settings() {
  const { t, tx } = useI18n();
  const { me } = useSession();
  const { data, error, reload, setData } = useLoad(() => get<SettingsData>("/api/settings"));
  const initialTab = new URLSearchParams(window.location.search).get("tab") as Tab | null;
  const [tab, setTabState] = useState<Tab>(initialTab && TABS.includes(initialTab) ? initialTab : "company");
  const setTab = (x: Tab) => { setTabState(x); navigate(`/settings?tab=${x}`, true); };
  const labels: Record<Tab, StringKey> = { company: "settings.tab.company", features: "settings.tab.features", codes: "settings.tab.codes", terms: "settings.tab.terms", security: "settings.tab.security", orders: "settings.tab.orders" };
  return (
    <>
      <PageHead title={t("settings.title")} lead={t("settings.lead", { company: me?.tenant?.name ?? "" })} />
      <div className="tabs" role="tablist">
        {TABS.map((x) => (
          <button key={x} type="button" role="tab" className="tab" aria-selected={tab === x} onClick={() => setTab(x)}>{tx(labels[x], x)}</button>
        ))}
      </div>
      {error ? <div className="panel"><LoadError error={error} onRetry={reload} /></div> : !data ? (
        <div className="panel"><div className="panel-body"><div className="skeleton" style={{ width: "40%" }} /></div></div>
      ) : (
        <div role="tabpanel">
          {tab === "company" && <CompanyTab data={data} onSaved={setData} />}
          {tab === "features" && <FeaturesTab key={JSON.stringify(data.features)} data={data} onSaved={setData} />}
          {tab === "codes" && <CodesTab key={JSON.stringify(data.codes)} data={data} onSaved={setData} />}
          {tab === "terms" && <TermsTab data={data} onSaved={setData} />}
          {tab === "security" && <SecurityTab key={JSON.stringify(data.security)} data={data} onSaved={setData} />}
          {tab === "orders" && <OrderTemplatesTab />}
        </div>
      )}
    </>
  );
}
