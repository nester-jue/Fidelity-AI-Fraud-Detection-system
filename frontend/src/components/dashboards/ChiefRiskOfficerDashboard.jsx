/**
 * Fidelity Life Assurance — Chief Risk Officer (CRO) Executive Risk Dashboard.
 *
 * Strategic, enterprise-wide, READ-ONLY oversight for `chief_risk_officer`.
 * Reuses the existing api client + existing authorized read-only CRO endpoints
 * (`/cro-dashboard/*`, backend-enforced). No new role, no duplicate APIs, no
 * charting dependency (custom SVG, matching ExecutiveDashboard). Fidelity red
 * + white, professional typography, responsive. Loading / error / empty
 * states; honest unavailable-data. No fabricated figures. No modification
 * actions; no claim approval / evidence / investigation / user admin.
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ShieldAlert, AlertTriangle, Activity, FileText, ShieldCheck, Brain,
  TrendingUp, TrendingDown, Layers, Scale, BarChart3, Bell, RefreshCw,
  GitBranch, Wallet, Users, Building2, Gauge, ListChecks, ChevronRight,
} from 'lucide-react';
import { api } from '../../api/apiClient.js';

const RED = '#C8102E';
const RED_DARK = '#8B0000';

function fmtNum(n) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
  return Number(n).toLocaleString();
}
function fmtMoney(n, cur = 'ZWL') {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return 'Unavailable';
  return `${cur} ${Number(n).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
}

// ── KPI card (optional drill-down navigation when permitted) ───────────────
function Kpi({ icon: Icon, label, value, sub, accent, onClick }) {
  const clickable = typeof onClick === 'function';
  return (
    <button
      type="button"
      onClick={clickable ? onClick : undefined}
      className={`text-left bg-white border border-gray-200 rounded-xl p-5 shadow-sm transition ${clickable ? 'hover:border-fidelity-red hover:shadow-md cursor-pointer' : 'cursor-default'}`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-[11px] font-semibold uppercase tracking-wide text-gray-500">{label}</div>
          <div className="mt-1 text-2xl font-bold text-gray-900 leading-tight break-words">{value}</div>
          {sub && <div className="mt-1 text-xs text-gray-500">{sub}</div>}
        </div>
        <span className="shrink-0 w-10 h-10 rounded-lg flex items-center justify-center" style={{ backgroundColor: '#FCEBED', color: accent || RED }}>
          {Icon ? <Icon size={18} /> : null}
        </span>
      </div>
      {clickable && <div className="mt-2 text-[11px] text-fidelity-red inline-flex items-center gap-1">View records <ChevronRight size={12} /></div>}
    </button>
  );
}

// ── Bar list (horizontal) ──────────────────────────────────────────────────
function BarList({ items, labelKey = 'label', valueKey = 'value', emptyMsg = 'No records.' }) {
  const data = (items || []).filter(Boolean);
  if (!data.length) return <p className="text-sm text-gray-500 py-6 text-center">{emptyMsg}</p>;
  const max = Math.max(...data.map((d) => Number(d[valueKey]) || 0), 1);
  return (
    <div className="space-y-2">
      {data.map((d, i) => {
        const v = Number(d[valueKey]) || 0;
        return (
          <div key={d[labelKey] || i}>
            <div className="flex justify-between text-xs mb-1">
              <span className="text-gray-700 truncate pr-2">{d[labelKey]}</span>
              <span className="font-semibold text-gray-900">{fmtNum(v)}</span>
            </div>
            <div className="h-2 rounded bg-gray-100 overflow-hidden">
              <div className="h-full rounded" style={{ width: `${Math.round((v / max) * 100)}%`, backgroundColor: RED }} />
            </div>
          </div>
        );
      })}
    </div>
  );
}

// ── Simple time-series area/line chart (custom SVG) ────────────────────────
function TrendChart({ data, valueKey, label, emptyMsg = 'No trend data.' }) {
  const rows = (data || []).filter(Boolean);
  if (!rows.length) return <p className="text-sm text-gray-500 py-8 text-center">{emptyMsg}</p>;
  const W = 560, H = 200, pad = 28;
  const vals = rows.map((r) => Number(r[valueKey]) || 0);
  const max = Math.max(...vals, 1);
  const n = rows.length;
  const x = (i) => pad + (n <= 1 ? 0 : (i * (W - pad * 2)) / (n - 1));
  const y = (v) => H - pad - (v / max) * (H - pad * 2);
  const pts = rows.map((r, i) => `${x(i).toFixed(1)},${y(Number(r[valueKey]) || 0).toFixed(1)}`).join(' ');
  const area = `${pad},${H - pad} ${pts} ${x(n - 1).toFixed(1)},${H - pad}`;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-[200px]" role="img" aria-label={label || 'trend'}>
      <polygon points={area} fill="rgba(200,16,46,0.08)" />
      <polyline points={pts} fill="none" stroke={RED} strokeWidth="2" />
      {rows.map((r, i) => <circle key={i} cx={x(i)} cy={y(Number(r[valueKey]) || 0)} r="2.5" fill={RED_DARK} />)}
      {n > 0 && <text x={pad} y={H - 6} fontSize="9" fill="#6b7280">{rows[0].period}</text>}
      {n > 1 && <text x={W - pad} y={H - 6} fontSize="9" fill="#6b7280" textAnchor="end">{rows[n - 1].period}</text>}
      <text x={pad} y={12} fontSize="9" fill="#6b7280">max {fmtNum(max)}</text>
    </svg>
  );
}

// ── Donut for risk distribution ────────────────────────────────────────────
function Donut({ dist }) {
  const order = ['Critical', 'High', 'Medium', 'Low'];
  const colors = { Critical: '#8B0000', High: '#C8102E', Medium: '#E08A1E', Low: '#2F855A' };
  const entries = order.map((k) => [k, dist?.[k] || 0]);
  const total = entries.reduce((a, [, v]) => a + v, 0);
  if (!total) return <p className="text-sm text-gray-500 py-6 text-center">No risk assessments recorded.</p>;
  let acc = 0; const R = 70, C = 80, r = 46;
  const arcs = entries.filter(([, v]) => v > 0).map(([k, v]) => {
    const frac = v / total; const start = acc; acc += frac;
    const a0 = start * 2 * Math.PI - Math.PI / 2, a1 = acc * 2 * Math.PI - Math.PI / 2;
    const large = frac > 0.5 ? 1 : 0;
    const p0 = [C + R * Math.cos(a0), C + R * Math.sin(a0)], p1 = [C + R * Math.cos(a1), C + R * Math.sin(a1)];
    return <path key={k} d={`M ${C} ${C} L ${p0[0]} ${p0[1]} A ${R} ${R} 0 ${large} 1 ${p1[0]} ${p1[1]} Z`} fill={colors[k]} />;
  });
  return (
    <div className="flex items-center gap-6">
      <svg viewBox="0 0 160 160" className="w-36 h-36 shrink-0"><circle cx={C} cy={C} r={R} fill="#f3f4f6" />{arcs}<circle cx={C} cy={C} r={r} fill="#fff" /><text x={C} y={C + 4} textAnchor="middle" fontSize="14" fontWeight="700" fill="#111">{total}</text></svg>
      <ul className="text-xs space-y-1">
        {entries.map(([k, v]) => <li key={k} className="flex items-center gap-2"><span className="w-3 h-3 rounded-sm" style={{ backgroundColor: colors[k] }} />{k}: <b>{v}</b></li>)}
      </ul>
    </div>
  );
}

function Section({ title, icon: Icon, children, right }) {
  return (
    <section className="bg-white border border-gray-200 rounded-xl shadow-sm p-5">
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-base font-bold text-fidelity-red inline-flex items-center gap-2">{Icon ? <Icon size={17} /> : null}{title}</h2>
        {right}
      </div>
      {children}
    </section>
  );
}

const SEV_COLOR = { critical: '#8B0000', high: '#C8102E', medium: '#E08A1E', informational: '#2F855A' };

function AlertList({ alerts, emptyMsg }) {
  const list = alerts || [];
  if (!list.length) return <p className="text-sm text-gray-500 py-3">{emptyMsg || 'No alerts.'}</p>;
  return (
    <ul className="space-y-2">
      {list.slice(0, 8).map((a, i) => (
        <li key={i} className="rounded-lg border border-gray-200 p-3">
          <div className="flex items-start justify-between gap-2">
            <span className="text-sm font-medium text-gray-900">{a.alert_title}</span>
            <span className="text-[10px] uppercase font-semibold px-2 py-0.5 rounded" style={{ backgroundColor: '#FCEBED', color: SEV_COLOR[a.severity] || RED }}>{a.severity}</span>
          </div>
          <div className="text-[11px] text-gray-500 mt-1">Source: {a.source} · {a.date_generated || 'n/a'} · status {a.current_status || 'n/a'}{a.relevant_record_reference ? ` · ${a.relevant_record_reference}` : ''}</div>
        </li>
      ))}
    </ul>
  );
}

export default function ChiefRiskOfficerDashboard({ user, onNavigate }) {
  const [months, setMonths] = useState(12);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    setLoading(true); setError('');
    try {
      const payload = await api.apiCall(`/cro-dashboard/?months=${months}`);
      setData(payload);
    } catch (e) {
      setError(e?.message || 'Unable to load CRO risk data.');
      setData(null);
    } finally { setLoading(false); }
  }, [months]);

  useEffect(() => { load(); }, [load]);

  const A = data?.A_enterprise_risk_overview || {};
  const B = data?.B_fraud_risk_intelligence || {};
  const C = data?.C_financial_risk_exposure || {};
  const D = data?.D_investigation_oversight || {};
  const E = data?.E_compliance_governance || {};
  const F = data?.F_enterprise_risk_analytics || {};
  const G = data?.G_risk_alerts_centre || {};
  const dist = B.fraud_risk_distribution || A.risk_category_breakdown || {};
  const go = (tab) => (typeof onNavigate === 'function' ? onNavigate(tab) : undefined);

  const riskByProduct = useMemo(() => (B.fraud_patterns_by_product || []).map((x) => ({ label: x.product, value: x.count })), [B]);
  const exposureByProduct = useMemo(() => (C.exposure_by_insurance_product || []).map((x) => ({ label: x.product, value: x.amount })), [C]);

  return (
    <div className="min-h-full bg-white text-gray-900">
      {/* Header */}
      <div className="bg-white border-b-4 rounded-t-xl px-6 py-5" style={{ borderColor: RED }}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="text-[11px] font-semibold uppercase tracking-[0.18em]" style={{ color: RED }}>Fidelity Life Assurance · Chief Risk Officer</div>
            <h1 className="text-2xl font-bold mt-1" style={{ color: RED }}>Executive Risk Dashboard</h1>
            <p className="text-sm text-gray-500 mt-1">Strategic, enterprise-wide, read-only oversight of fraud exposure, claims risk, investigations, compliance and emerging risks.</p>
          </div>
          <div className="flex items-center gap-2">
            <label className="text-xs text-gray-500">Trend window</label>
            <select value={months} onChange={(e) => setMonths(Number(e.target.value))} className="text-sm border border-gray-300 rounded-lg px-2 py-1.5 bg-white">
              {[3, 6, 12, 24, 36].map((m) => <option key={m} value={m}>{m} months</option>)}
            </select>
            <button type="button" onClick={load} className="inline-flex items-center gap-1 text-sm border border-gray-300 rounded-lg px-3 py-1.5 hover:border-fidelity-red"><RefreshCw size={14} /> Refresh</button>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap gap-2 text-[11px]">
          <span className="px-2 py-0.5 rounded bg-gray-100 text-gray-600 inline-flex items-center gap-1"><ShieldCheck size={11} /> Read-only oversight</span>
          <span className="px-2 py-0.5 rounded" style={{ backgroundColor: '#FCEBED', color: RED }}>No claim / evidence / investigation / user admin</span>
          <span className="px-2 py-0.5 rounded bg-gray-100 text-gray-600">Suspected ≠ predicted ≠ confirmed ≠ recovered</span>
        </div>
      </div>

      {/* Loading / error / empty */}
      {loading && <div className="p-8 text-center text-gray-500 text-sm">Loading enterprise risk data…</div>}
      {!loading && error && (
        <div className="m-5 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700">
          <b>Unable to load CRO dashboard.</b> {error} <button onClick={load} className="underline ml-2">Retry</button>
        </div>
      )}
      {!loading && !error && !data && <div className="p-8 text-center text-gray-500 text-sm">No data available.</div>}

      {!loading && !error && data && (
        <div className="p-5 space-y-5 bg-gray-50">
          {/* A. Enterprise Risk Overview */}
          <section>
            <h2 className="text-base font-bold mb-3 inline-flex items-center gap-2" style={{ color: RED }}><Gauge size={17} /> Enterprise Risk Overview</h2>
            <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-4 gap-4">
              <Kpi icon={Layers} label="Total claims received" value={fmtNum(A.total_claims_received)} onClick={() => go('high-risk')} />
              <Kpi icon={Activity} label="Claims under review" value={fmtNum(A.total_claims_under_review)} onClick={() => go('high-risk')} />
              <Kpi icon={AlertTriangle} label="High-risk claims" value={fmtNum(A.total_high_risk_claims)} onClick={() => go('high-risk')} />
              <Kpi icon={AlertTriangle} label="Medium-risk claims" value={fmtNum(A.total_medium_risk_claims)} onClick={() => go('high-risk')} />
              <Kpi icon={ShieldCheck} label="Low-risk claims" value={fmtNum(A.total_low_risk_claims)} onClick={() => go('high-risk')} />
              <Kpi icon={Brain} label="Suspected fraud cases" value={fmtNum(A.total_suspected_fraud_cases)} sub="Not confirmed" onClick={() => go('emerging-patterns')} />
              <Kpi icon={ShieldAlert} label="Confirmed fraud cases" value={fmtNum(A.total_confirmed_fraud_cases)} sub="Investigation-confirmed" onClick={() => go('emerging-patterns')} />
              <Kpi icon={Wallet} label="Estimated fraud exposure" value={A.overall_estimated_fraud_exposure?.available ? fmtMoney(A.overall_estimated_fraud_exposure.value, A.overall_estimated_fraud_exposure.currency) : 'Unavailable'} sub="Predicted, not confirmed loss" onClick={() => go('fraud-risk-exposure')} />
            </div>
          </section>

          {/* B + F. Fraud Risk Intelligence + Analytics */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
            <Section title="Fraud risk distribution" icon={BarChart3}><Donut dist={dist} /></Section>
            <Section title="Claims by risk level" icon={Layers}>
              <BarList items={[{ label: 'Critical', value: dist.Critical || 0 }, { label: 'High', value: dist.High || 0 }, { label: 'Medium', value: dist.Medium || 0 }, { label: 'Low', value: dist.Low || 0 }]} />
              <div className="mt-3 text-xs text-gray-500">Assessed claims: {fmtNum(B.ai_risk_scores?.assessed_claims)} · avg score {B.ai_risk_scores?.average_risk_score ?? '—'} · max {B.ai_risk_scores?.max_risk_score ?? '—'}</div>
            </Section>
            <Section title="Fraud patterns by product" icon={Building2}><BarList items={riskByProduct} emptyMsg="No product patterns recorded." /></Section>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
            <Section title="Fraud trends over time" icon={TrendingUp}><TrendChart data={F.fraud_trends_over_time} valueKey="claims_received" label="Claims received" /></Section>
            <Section title="High-risk claims over time" icon={TrendingUp}><TrendChart data={F.high_risk_claims_over_time} valueKey="high_risk_claims" label="High-risk claims" /></Section>
          </div>

          {/* High-risk claims requiring attention */}
          <Section title="High-risk claims requiring attention" icon={AlertTriangle}>
            {(B.high_risk_claims_requiring_attention || []).length === 0 ? <p className="text-sm text-gray-500">No high-risk claims recorded.</p> : (
              <div className="overflow-x-auto"><table className="w-full text-sm">
                <thead><tr className="text-left text-[11px] uppercase text-gray-500 border-b"><th className="py-2">Claim</th><th>Product</th><th>Risk</th><th>Score</th><th>Amount</th><th>Status</th></tr></thead>
                <tbody>{(B.high_risk_claims_requiring_attention || []).slice(0, 10).map((h, i) => (
                  <tr key={i} className="border-b border-gray-100"><td className="py-2 font-medium">{h.claim_id || '—'}</td><td>{h.claim_type || '—'}</td><td style={{ color: RED }}>{h.risk_category}</td><td>{h.risk_score}</td><td>{fmtMoney(h.amount)}</td><td>{h.status}</td></tr>
                ))}</tbody>
              </table></div>
            )}
          </Section>

          {/* C. Financial Risk Exposure */}
          <Section title="Financial risk exposure" icon={Wallet}>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-4">
              <Kpi icon={Wallet} label="Estimated fraudulent exposure" value={C.estimated_fraudulent_claim_exposure?.available ? fmtMoney(C.estimated_fraudulent_claim_exposure.value, C.estimated_fraudulent_claim_exposure.currency) : 'Unavailable'} sub="Predicted" />
              <Kpi icon={ShieldAlert} label="Confirmed fraud losses" value={C.confirmed_fraud_losses?.available ? fmtMoney(C.confirmed_fraud_losses.value) : 'Unavailable'} sub="Confirmed" />
              <Kpi icon={Wallet} label="Suspected fraud amount" value={C.suspected_fraud_amount?.available ? fmtMoney(C.suspected_fraud_amount.value) : 'Unavailable'} sub="Not confirmed" />
              <Kpi icon={TrendingDown} label="Outstanding exposure" value={C.outstanding_exposure?.available ? fmtMoney(C.outstanding_exposure.value) : 'Unavailable'} sub={C.outstanding_exposure?.basis} />
            </div>
            <div className="text-xs rounded-lg bg-red-50 text-red-700 px-3 py-2 mb-4"><b>Recovered amounts:</b> {C.recovered_amounts?.reason || (C.recovered_amounts?.available ? fmtMoney(C.recovered_amounts.value) : 'Unavailable')}</div>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
              <div><h3 className="text-xs font-semibold text-gray-500 mb-2">Exposure by insurance product</h3><BarList items={exposureByProduct} emptyMsg="No exposure recorded." /></div>
              <div><h3 className="text-xs font-semibold text-gray-500 mb-2">Monthly confirmed-fraud trend</h3><TrendChart data={C.monthly_financial_exposure_trends} valueKey="confirmed_fraud_amount" label="Confirmed fraud amount" /></div>
            </div>
          </Section>

          {/* D. Investigation Oversight */}
          <Section title="Investigation oversight" icon={GitBranch}>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-4">
              <Kpi icon={GitBranch} label="Total investigations" value={fmtNum(D.total_investigations)} />
              <Kpi icon={Activity} label="Open" value={fmtNum(D.open_investigations)} />
              <Kpi icon={Activity} label="In progress" value={fmtNum(D.investigations_in_progress)} />
              <Kpi icon={ShieldCheck} label="Completed" value={fmtNum(D.completed_investigations)} />
              <Kpi icon={ShieldAlert} label="High-risk claims" value={fmtNum(D.investigations_involving_high_risk_claims)} />
              <Kpi icon={TrendingDown} label="Overdue" value={D.overdue_investigations?.available ? fmtNum(D.overdue_investigations.value) : 'Unavailable'} sub={D.overdue_investigations?.reason} />
            </div>
            <h3 className="text-xs font-semibold text-gray-500 mb-2">Investigation resolution trends</h3>
            <TrendChart data={D.investigation_resolution_trends} valueKey="completed" label="Resolution trend" emptyMsg="No resolution trend data." />
            <p className="text-[11px] text-gray-400 mt-2">{D.note}</p>
          </Section>

          {/* E. Compliance & Governance */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
            <Section title="Compliance & governance" icon={Scale}>
              <div className="space-y-2 text-sm">
                <div className="flex justify-between"><span className="text-gray-600">Outstanding compliance exceptions</span><b>{fmtNum(E.outstanding_compliance_exceptions)}</b></div>
                <div className="flex justify-between"><span className="text-gray-600">Unresolved control issues</span><b>{fmtNum(E.unresolved_control_issues)}</b></div>
                <div className="flex justify-between"><span className="text-gray-600">Compliance-related alerts</span><b>{fmtNum(E.compliance_related_alerts)}</b></div>
                <div className="flex justify-between"><span className="text-gray-600">Missing documentation</span><b>{fmtNum(E.compliance_summary?.claims_missing_documentation)}</b></div>
              </div>
            </Section>
            <Section title="Risk-related audit indicators" icon={ListChecks}>
              {(E.risk_related_audit_indicators || []).length === 0 ? <p className="text-sm text-gray-500">No risk audit indicators.</p> : (
                <ul className="text-xs space-y-1">{(E.risk_related_audit_indicators || []).slice(0, 6).map((a, i) => <li key={i}><b>{a.action}</b> · {a.target}</li>)}</ul>
              )}
            </Section>
            <Section title="Compliance reporting summaries" icon={FileText}>
              {(E.compliance_reporting_summaries || []).length === 0 ? <p className="text-sm text-gray-500">No compliance reports.</p> : (
                <ul className="text-xs space-y-1">{(E.compliance_reporting_summaries || []).slice(0, 6).map((r, i) => <li key={i}><b>{r.report_type}</b> · {r.title}</li>)}</ul>
              )}
            </Section>
          </div>

          {/* Emerging fraud indicators */}
          <Section title="Emerging fraud indicators" icon={Brain}>
            <BarList items={(B.emerging_fraud_indicators || []).map((x) => ({ label: x.indicator, value: x.count }))} emptyMsg="No recorded fraud indicators." />
          </Section>

          {/* G. Risk Alerts Centre */}
          <Section title="Risk alerts centre" icon={Bell}>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
              <div><h3 className="text-xs font-semibold mb-2" style={{ color: '#8B0000' }}>Critical ({(G.critical || []).length})</h3><AlertList alerts={G.critical} /></div>
              <div><h3 className="text-xs font-semibold mb-2" style={{ color: RED }}>High ({(G.high || []).length})</h3><AlertList alerts={G.high} /></div>
              <div><h3 className="text-xs font-semibold mb-2" style={{ color: '#E08A1E' }}>Medium ({(G.medium || []).length})</h3><AlertList alerts={G.medium} /></div>
              <div><h3 className="text-xs font-semibold mb-2" style={{ color: '#2F855A' }}>Informational ({(G.informational || []).length})</h3><AlertList alerts={G.informational} /></div>
            </div>
            <p className="text-[11px] text-gray-400 mt-3">{G.note}</p>
          </Section>

          {/* Investigation summaries */}
          <Section title="Recent investigation summaries" icon={Users}>
            {(D.investigation_summaries || []).length === 0 ? <p className="text-sm text-gray-500">No investigations recorded.</p> : (
              <div className="overflow-x-auto"><table className="w-full text-sm">
                <thead><tr className="text-left text-[11px] uppercase text-gray-500 border-b"><th className="py-2">Claim</th><th>Status</th><th>Outcome</th><th>Opened</th><th>High-risk</th></tr></thead>
                <tbody>{(D.investigation_summaries || []).slice(0, 10).map((inv, i) => (
                  <tr key={i} className="border-b border-gray-100"><td className="py-2">{inv.claim_ref || '—'}</td><td>{inv.status}</td><td>{inv.outcome || '—'}</td><td>{inv.opened_at || '—'}</td><td>{inv.high_risk_claim ? 'Yes' : 'No'}</td></tr>
                ))}</tbody>
              </table></div>
            )}
          </Section>

          <p className="text-[11px] text-gray-400">{data.data_note}</p>
        </div>
      )}
    </div>
  );
}
