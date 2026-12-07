'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { api } from '@/lib/api';
import UserMenu from '@/components/UserMenu';

interface MemberRow {
  member_id: string;
  name: string;
  status: string;
  savings: number;
  profit: number;
  leaving: boolean;
  retention_pct: number;
  retention_overridden: boolean;
  keep_amount: number;
  kept_in: number;
  loans_taken: number;
  below_threshold: boolean;
  surcharged: boolean;
  surcharge: number;
  retention: number;
  social_due: number;
  social_paid: number;
  admin_due: number;
  admin_paid: number;
  loan_due: number;
  loan_paid: number;
  payout: number;
  opening_savings: number;
  still_owed: number;
  net_opening_position: number;
}

interface Plan {
  cycle: { id: string; year: string; status: string };
  financial_year: { first_month: string; last_month: string };
  new_year: { year: string; start_date: string; end_date: string };
  profit_pool: number;
  bank_balance: number | null;
  members: MemberRow[];
  totals: Record<string, number>;
  warnings: string[];
  can_close: boolean;
}

interface ClosedStatus {
  closed: null | {
    cycle_id: string;
    year: string | null;
    closed_at: string | null;
    entries: number;
    members: number;
    total_payout: number;
  };
}

// Per-member choices: pct = share of their savings plus profit that remains (instead of the standard
// retention); amount = extra kwacha of their payout left in savings.
interface KeepIn {
  pct: Record<string, number>;
  amount: Record<string, number>;
}

// The Chairman's choices are kept in this browser while they work, so a page
// reload or an expired login does not lose them. Cleared once the year is closed.
const DRAFT_KEY = 'yearEndDraft';

interface Draft {
  retentionPct: string;
  surchargePct: string;
  minLoans: string;
  overrides: Record<string, boolean>;
  leaving: string[];
  keepIn: KeepIn;
}

const money = (n: number) =>
  n === 0 ? '–' : n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const monthLabel = (iso: string) =>
  new Date(iso + 'T00:00:00').toLocaleDateString(undefined, { month: 'long', year: 'numeric' });

export default function YearEndPage() {
  const [retentionPct, setRetentionPct] = useState('10');
  const [surchargePct, setSurchargePct] = useState('5');
  const [minLoans, setMinLoans] = useState('4');
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const [leaving, setLeaving] = useState<string[]>([]);
  const [keepIn, setKeepIn] = useState<KeepIn>({ pct: {}, amount: {} });
  const [plan, setPlan] = useState<Plan | null>(null);
  const [status, setStatus] = useState<ClosedStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmText, setConfirmText] = useState('');
  const [reason, setReason] = useState('');
  const [undoOpen, setUndoOpen] = useState(false);
  const [undoReason, setUndoReason] = useState('');

  const params = (d: Draft) => ({
    retention_pct: Number(d.retentionPct) || 0,
    surcharge_pct: Number(d.surchargePct) || 0,
    min_loans: Number(d.minLoans) || 0,
    surcharge_overrides: d.overrides,
    leaving_member_ids: d.leaving,
    retention_overrides: d.keepIn.pct,
    keep_in_amount: d.keepIn.amount,
  });

  const draftOf = (ov: Record<string, boolean>, lv: string[], ki: KeepIn): Draft => ({
    retentionPct, surchargePct, minLoans, overrides: ov, leaving: lv, keepIn: ki,
  });

  const loadStatus = async () => {
    const res = await api.get<ClosedStatus>('/api/chairman/year-end/status');
    if (res.data) setStatus(res.data);
  };

  const loadDraft = async (d: Draft) => {
    setLoading(true);
    setError(null);
    try {
      localStorage.setItem(DRAFT_KEY, JSON.stringify(d));
    } catch {
      // Saving the draft is a convenience; the page works without it.
    }
    const res = await api.post<Plan>('/api/chairman/year-end/preview', params(d));
    if (res.data) setPlan(res.data);
    else {
      setPlan(null);
      setError(res.error || 'Could not load the year-end figures.');
    }
    setLoading(false);
  };

  const loadPreview = (ov: Record<string, boolean>, lv: string[], ki: KeepIn) => loadDraft(draftOf(ov, lv, ki));

  useEffect(() => {
    let draft: Draft = {
      retentionPct: '10', surchargePct: '5', minLoans: '4',
      overrides: {}, leaving: [], keepIn: { pct: {}, amount: {} },
    };
    try {
      const saved = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null');
      if (saved && saved.keepIn && saved.overrides && Array.isArray(saved.leaving)) {
        draft = { ...draft, ...saved, keepIn: { pct: saved.keepIn.pct || {}, amount: saved.keepIn.amount || {} } };
        const touched = Object.keys(draft.overrides).length + draft.leaving.length
          + Object.keys(draft.keepIn.pct).length + Object.keys(draft.keepIn.amount).length;
        if (touched > 0) setNotice(`Your earlier choices for ${touched} member setting(s) were restored. Use "Reset choices" to start again.`);
      }
    } catch {
      // A damaged draft is ignored.
    }
    setRetentionPct(draft.retentionPct);
    setSurchargePct(draft.surchargePct);
    setMinLoans(draft.minLoans);
    setOverrides(draft.overrides);
    setLeaving(draft.leaving);
    setKeepIn(draft.keepIn);
    loadStatus();
    loadDraft(draft);
    // Loaded once on open; "Recalculate" reloads after the settings are changed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const resetChoices = () => {
    const empty = { pct: {}, amount: {} };
    setOverrides({});
    setLeaving([]);
    setKeepIn(empty);
    setNotice(null);
    loadPreview({}, [], empty);
  };

  const toggleSurcharge = (row: MemberRow) => {
    const next = { ...overrides, [row.member_id]: !row.surcharged };
    if (next[row.member_id] === row.below_threshold) delete next[row.member_id];
    setOverrides(next);
    loadPreview(next, leaving, keepIn);
  };

  const toggleLeaving = (row: MemberRow) => {
    const next = row.leaving ? leaving.filter((id) => id !== row.member_id) : [...leaving, row.member_id];
    const keep = { pct: { ...keepIn.pct }, amount: { ...keepIn.amount } };
    delete keep.pct[row.member_id];
    delete keep.amount[row.member_id];
    setLeaving(next);
    setKeepIn(keep);
    loadPreview(overrides, next, keep);
  };

  // pct: the share of the member's savings plus profit that remains in the group (the standard
  // retention unless changed). amount: extra kwacha of their payout left in savings.
  const changeKeepIn = (row: MemberRow, kind: 'pct' | 'amount', value: string) => {
    let n = Math.max(0, Number(value) || 0);
    if (kind === 'pct') n = Math.min(100, n);
    if (n === (kind === 'pct' ? row.retention_pct : row.keep_amount)) return;
    const next = { pct: { ...keepIn.pct }, amount: { ...keepIn.amount } };
    delete next[kind][row.member_id];
    if (kind === 'pct' ? n !== (Number(retentionPct) || 0) : n > 0) next[kind][row.member_id] = n;
    setKeepIn(next);
    loadPreview(overrides, leaving, next);
  };

  const downloadCsv = () => {
    if (!plan) return;
    const cols: [string, keyof MemberRow][] = [
      ['Member', 'name'], ['Leaving', 'leaving'], ['% of savings and profit remaining', 'retention_pct'], ['Amount asked to keep in', 'keep_amount'], ['Amount kept in', 'kept_in'], ['Savings', 'savings'], ['Profit', 'profit'], ['Loans taken', 'loans_taken'],
      ['Surcharge', 'surcharge'], ['Retention (opening balance)', 'retention'],
      ['Social fund due', 'social_due'], ['Social fund paid', 'social_paid'],
      ['Admin fund due', 'admin_due'], ['Admin fund paid', 'admin_paid'],
      ['Loan + interest due', 'loan_due'], ['Loan paid from savings', 'loan_paid'],
      ['Cash payout', 'payout'], ['Opening savings', 'opening_savings'],
      ['Still owed', 'still_owed'], ['Net opening position', 'net_opening_position'],
    ];
    const lines = [cols.map(([h]) => h).join(',')];
    plan.members.forEach((m) => lines.push(cols.map(([, k]) => JSON.stringify(m[k])).join(',')));
    const url = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/csv' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `year-end-${plan.cycle.year}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const closeYear = async () => {
    if (!plan) return;
    setBusy(true);
    setError(null);
    const res = await api.post<{ closed_year: string; new_year: string; members: number }>(
      '/api/chairman/year-end/close',
      { ...params(draftOf(overrides, leaving, keepIn)), cycle_id: plan.cycle.id, reason, expected_total_payout: plan.totals.payout },
    );
    setBusy(false);
    if (res.data) {
      setConfirmOpen(false);
      setConfirmText('');
      setReason('');
      setOverrides({});
      setLeaving([]);
      setKeepIn({ pct: {}, amount: {} });
      try { localStorage.removeItem(DRAFT_KEY); } catch { /* nothing to clear */ }
      setPlan(null);
      setNotice(
        `Year ${res.data.closed_year} is closed and ${res.data.new_year} is open. ` +
          `${res.data.members} members were processed.`,
      );
      loadStatus();
    } else {
      const expired = /401|unauthor|credential|not authenticated/i.test(res.error || '');
      setError(
        expired
          ? 'Your login had expired, so the year was NOT closed and nothing was posted. Log in again and come back to this page: your choices are saved.'
          : `${res.error || 'The year could not be closed.'} Nothing was posted.`,
      );
      setConfirmOpen(false);
    }
  };

  const undoClose = async () => {
    if (!status?.closed) return;
    setBusy(true);
    setError(null);
    const res = await api.post<{ year: string }>('/api/chairman/year-end/undo', {
      cycle_id: status.closed.cycle_id,
      reason: undoReason,
    });
    setBusy(false);
    setUndoOpen(false);
    if (res.data) {
      setUndoReason('');
      setNotice(`The close of ${res.data.year} was undone. ${res.data.year} is the active year again.`);
      await loadStatus();
      loadPreview({}, [], { pct: {}, amount: {} });
    } else {
      setError(res.error || 'The close could not be undone.');
    }
  };

  const input = 'w-24 px-3 py-2 border-2 border-blue-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-blue-500';
  const th = 'p-2 text-right font-semibold text-blue-900 whitespace-nowrap';
  const td = 'p-2 text-right text-blue-900 whitespace-nowrap tabular-nums';

  return (
    <div className="min-h-screen bg-gradient-to-br from-blue-50 via-blue-100 to-blue-200">
      <nav className="fixed top-0 left-0 right-0 z-50 bg-white shadow-lg border-b-2 border-blue-200">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
          <div className="flex justify-between items-center h-16 md:h-20">
            <div className="flex items-center space-x-3 md:space-x-4">
              <Link href="/dashboard/chairman" className="text-blue-600 hover:text-blue-800 text-base md:text-lg font-medium">
                ← Chairman
              </Link>
              <h1 className="text-lg md:text-2xl font-bold text-blue-900">Year-End Close</h1>
            </div>
            <UserMenu />
          </div>
        </div>
      </nav>

      <main className="max-w-7xl mx-auto py-4 md:py-6 px-4 sm:px-6 lg:px-8 pt-20 md:pt-24 space-y-6">
        {notice && (
          <div className="card border-2 border-green-300 bg-green-50 text-green-900">{notice}</div>
        )}
        {error && <div className="card border-2 border-red-300 bg-red-50 text-red-800">{error}</div>}

        {status?.closed && (
          <div className="card flex flex-wrap items-center justify-between gap-4">
            <div className="text-blue-900">
              <p className="font-bold">Year {status.closed.year} was closed</p>
              <p className="text-sm text-blue-700">
                {status.closed.closed_at ? new Date(status.closed.closed_at).toLocaleString() : ''} ·{' '}
                {status.closed.members} members · cash payout K{money(status.closed.total_payout)}
              </p>
            </div>
            <button
              onClick={() => setUndoOpen(true)}
              className="px-4 py-2 rounded-lg border-2 border-red-300 text-red-700 font-semibold hover:bg-red-50"
            >
              Undo this close
            </button>
          </div>
        )}

        {plan && (
          <>
            <div className="card space-y-4">
              <div>
                <h2 className="text-xl font-bold text-blue-900">
                  Close {plan.cycle.year} and open {plan.new_year.year}
                </h2>
                <p className="text-sm text-blue-700">
                  Financial year {monthLabel(plan.financial_year.first_month)} to{' '}
                  {monthLabel(plan.financial_year.last_month)}. The new year starts{' '}
                  {monthLabel(plan.new_year.start_date)} with the same phases, interest rates and credit ratings.
                </p>
              </div>
              <div className="flex flex-wrap items-end gap-4">
                <label className="text-sm font-semibold text-blue-900">
                  Standard retention, % of savings + profit
                  <input className={`${input} block mt-1`} type="number" min="0" max="100" value={retentionPct} onChange={(e) => setRetentionPct(e.target.value)} />
                </label>
                <label className="text-sm font-semibold text-blue-900">
                  Non-borrowing surcharge, % of profit
                  <input className={`${input} block mt-1`} type="number" min="0" max="100" value={surchargePct} onChange={(e) => setSurchargePct(e.target.value)} />
                </label>
                <label className="text-sm font-semibold text-blue-900">
                  Loans needed to avoid surcharge
                  <input className={`${input} block mt-1`} type="number" min="0" value={minLoans} onChange={(e) => setMinLoans(e.target.value)} />
                </label>
                <button onClick={() => loadPreview(overrides, leaving, keepIn)} disabled={loading} className="px-4 py-2 rounded-lg bg-blue-600 text-white font-semibold hover:bg-blue-700 disabled:opacity-50">
                  {loading ? 'Calculating…' : 'Recalculate'}
                </button>
                <button onClick={resetChoices} disabled={loading} className="px-4 py-2 rounded-lg border-2 border-blue-300 text-blue-800 font-semibold hover:bg-blue-50 disabled:opacity-50">
                  Reset choices
                </button>
                <button onClick={downloadCsv} className="px-4 py-2 rounded-lg border-2 border-blue-300 text-blue-800 font-semibold hover:bg-blue-50">
                  Download CSV
                </button>
              </div>
              {plan.warnings.length > 0 && (
                <ul className="rounded-lg border-2 border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 list-disc list-inside space-y-1">
                  {plan.warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              )}
              <div className="grid grid-cols-2 md:grid-cols-5 gap-3 text-sm">
                {[
                  ['Savings', plan.totals.savings],
                  ['Profit for the year', plan.totals.profit],
                  ['Cash payout', plan.totals.payout],
                  ['Opening balances', plan.totals.opening_savings],
                  ['Still owed by members', plan.totals.still_owed],
                ].map(([label, value]) => (
                  <div key={label as string} className="rounded-lg bg-blue-50 border border-blue-200 p-3">
                    <p className="text-blue-700">{label}</p>
                    <p className="font-bold text-blue-900 text-base">K{money(value as number)}</p>
                  </div>
                ))}
              </div>
            </div>

            <div className="card overflow-x-auto">
              <table className="w-full border-collapse text-sm">
                <thead>
                  <tr className="bg-blue-100 border-b-2 border-blue-300">
                    <th className="p-2 text-left font-semibold text-blue-900">Member</th>
                    <th className={th} title="Tick members who are leaving the group. They are paid out in full, with nothing retained, and their account is disabled when the year is closed.">Leaving</th>
                    <th className={th} title="Percentage of the member's savings plus profit (after any surcharge) that is paid out, before dues and loans come off. The rest remains in the group as their opening balance. Changing this sets Remains % to the difference, and the other way round.">Payout %</th>
                    <th className={th} title="Percentage of the member's savings plus profit (after any surcharge) that remains in the group as their opening balance. The standard figure is the retention set above; change it here for a member who wants a different split.">Remains %</th>
                    <th className={th} title="Extra kwacha of the member's payout they want to leave in the group, on top of the retention. If it is more than their payout, the whole payout is kept in.">Remains K</th>
                    <th className={th}>Savings</th>
                    <th className={th}>Profit</th>
                    <th className={th}>Loans</th>
                    <th className={th}>Surcharge</th>
                    <th className={th}>Retention</th>
                    <th className={th}>Social + admin paid</th>
                    <th className={th}>Loan due</th>
                    <th className={th}>Loan paid</th>
                    <th className={th}>Cash payout</th>
                    <th className={th}>Opening savings</th>
                    <th className={th}>Still owed</th>
                    <th className={th}>Net opening</th>
                  </tr>
                </thead>
                <tbody>
                  {plan.members.map((m, i) => (
                    <tr key={m.member_id} className={i % 2 === 0 ? 'bg-white' : 'bg-blue-50'}>
                      <td className="p-2 text-blue-900 font-medium whitespace-nowrap">
                        {m.name}
                        {m.status !== 'active' && <span className="ml-1 text-xs text-blue-600">({m.status})</span>}
                      </td>
                      <td className={td}>
                        <input type="checkbox" checked={m.leaving} onChange={() => toggleLeaving(m)} disabled={loading || m.status !== 'active'} aria-label={`${m.name} is leaving the group`} />
                      </td>
                      {(['payout', 'remains'] as const).map((side) => {
                        // Split of the member's savings plus profit: what remains in the group and what is paid out.
                        const shown = side === 'remains' ? m.retention_pct : 100 - m.retention_pct;
                        return (
                          <td key={side} className={td}>
                            <input
                              key={`${m.member_id}-${side}-${m.retention_pct}`}
                              type="number"
                              min="0"
                              max="100"
                              step="1"
                              defaultValue={shown}
                              onBlur={(e) => {
                                if (e.target.value === '') { e.target.value = String(shown); return; }
                                const typed = Math.min(100, Math.max(0, Number(e.target.value) || 0));
                                changeKeepIn(m, 'pct', String(side === 'remains' ? typed : 100 - typed));
                              }}
                              onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
                              disabled={loading || m.leaving}
                              aria-label={side === 'remains' ? `Percentage of ${m.name}'s savings and profit that remains in the group` : `Percentage of ${m.name}'s savings and profit paid out`}
                              className={`w-16 px-2 py-1 border-2 rounded text-right ${m.retention_overridden ? 'border-amber-400 bg-amber-50' : 'border-blue-300'}`}
                            />
                          </td>
                        );
                      })}
                      <td className={td}>
                        <input
                          key={`${m.member_id}-amt-${m.keep_amount}`}
                          type="number"
                          min="0"
                          step="0.01"
                          defaultValue={m.keep_amount || ''}
                          placeholder="0.00"
                          onBlur={(e) => changeKeepIn(m, 'amount', e.target.value)}
                          onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
                          disabled={loading || m.leaving}
                          aria-label={`Amount of ${m.name}'s payout kept in the group`}
                          className="w-24 px-2 py-1 border-2 border-blue-300 rounded text-right"
                        />
                      </td>
                      <td className={td}>{money(m.savings)}</td>
                      <td className={td}>{money(m.profit)}</td>
                      <td className={td}>{m.loans_taken}</td>
                      <td className={td}>
                        <label className="inline-flex items-center gap-2 cursor-pointer" title="Tick to apply the non-borrowing surcharge to this member">
                          <input type="checkbox" checked={m.surcharged} onChange={() => toggleSurcharge(m)} disabled={loading} />
                          {money(m.surcharge)}
                        </label>
                      </td>
                      <td className={td}>{money(m.retention)}</td>
                      <td className={td}>{money(m.social_paid + m.admin_paid)}</td>
                      <td className={td}>{money(m.loan_due)}</td>
                      <td className={td}>{money(m.loan_paid)}</td>
                      <td className={`${td} font-semibold`}>{money(m.payout)}</td>
                      <td className={td}>{money(m.opening_savings)}</td>
                      <td className={`${td} ${m.still_owed > 0 ? 'text-red-700' : ''}`}>{money(m.still_owed)}</td>
                      <td className={`${td} font-semibold ${m.net_opening_position < 0 ? 'text-red-700' : ''}`}>
                        {money(m.net_opening_position)}
                      </td>
                    </tr>
                  ))}
                  <tr className="bg-blue-100 border-t-2 border-blue-300 font-bold">
                    <td className="p-2 text-blue-900">TOTAL</td>
                    <td className={td}>{leaving.length > 0 ? leaving.length : ''}</td>
                    <td className={td}></td>
                    <td className={td}></td>
                    <td className={td}>{plan.totals.kept_in > 0 ? money(plan.totals.kept_in) : ''}</td>
                    <td className={td}>{money(plan.totals.savings)}</td>
                    <td className={td}>{money(plan.totals.profit)}</td>
                    <td className={td}></td>
                    <td className={td}>{money(plan.totals.surcharge)}</td>
                    <td className={td}>{money(plan.totals.retention)}</td>
                    <td className={td}>{money(plan.totals.social_paid + plan.totals.admin_paid)}</td>
                    <td className={td}>{money(plan.totals.loan_due)}</td>
                    <td className={td}>{money(plan.totals.loan_paid)}</td>
                    <td className={td}>{money(plan.totals.payout)}</td>
                    <td className={td}>{money(plan.totals.opening_savings)}</td>
                    <td className={td}>{money(plan.totals.still_owed)}</td>
                    <td className={td}>{money(plan.totals.net_opening_position)}</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <div className="card flex flex-wrap items-center justify-between gap-4">
              <p className="text-sm text-blue-800 max-w-3xl">
                Closing posts each member&apos;s profit, pays their dues and loans from what they have, records the cash
                payout, leaves the retention as their opening balance, closes {plan.cycle.year} and opens{' '}
                {plan.new_year.year}. A loan that is not fully covered stays open for the unpaid part.
              </p>
              <button
                onClick={() => setConfirmOpen(true)}
                disabled={!plan.can_close || loading}
                className="px-6 py-3 rounded-lg bg-red-600 text-white font-bold hover:bg-red-700 disabled:opacity-50"
              >
                Close {plan.cycle.year} and open {plan.new_year.year}
              </button>
            </div>
          </>
        )}

        {!plan && !error && !status?.closed && <div className="card text-blue-700">Loading…</div>}
      </main>

      {confirmOpen && plan && (
        <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-xl shadow-xl max-w-lg w-full p-6 space-y-4">
            <h3 className="text-xl font-bold text-blue-900">Close year {plan.cycle.year}?</h3>
            <p className="text-sm text-blue-800">
              This posts a cash payout of <strong>K{money(plan.totals.payout)}</strong> to {plan.members.length}{' '}
              members and opening balances of <strong>K{money(plan.totals.opening_savings)}</strong>.
              {leaving.length > 0 && ` ${leaving.length} member(s) marked as leaving will have their accounts disabled.`}{' '}
              Take a database backup first.
            </p>
            <label className="block text-sm font-semibold text-blue-900">
              Note for the record
              <input className="mt-1 w-full px-3 py-2 border-2 border-blue-300 rounded-lg" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Approved at the December meeting" />
            </label>
            <label className="block text-sm font-semibold text-blue-900">
              Type CLOSE {plan.cycle.year} to confirm
              <input className="mt-1 w-full px-3 py-2 border-2 border-blue-300 rounded-lg" value={confirmText} onChange={(e) => setConfirmText(e.target.value)} />
            </label>
            <div className="flex justify-end gap-3">
              <button onClick={() => setConfirmOpen(false)} className="px-4 py-2 rounded-lg border-2 border-blue-300 text-blue-800 font-semibold">
                Cancel
              </button>
              <button
                onClick={closeYear}
                disabled={busy || reason.trim().length < 5 || confirmText.trim() !== `CLOSE ${plan.cycle.year}`}
                className="px-4 py-2 rounded-lg bg-red-600 text-white font-bold disabled:opacity-50"
              >
                {busy ? 'Closing…' : 'Close the year'}
              </button>
            </div>
          </div>
        </div>
      )}

      {undoOpen && status?.closed && (
        <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-xl shadow-xl max-w-lg w-full p-6 space-y-4">
            <h3 className="text-xl font-bold text-blue-900">Undo the close of {status.closed.year}?</h3>
            <p className="text-sm text-blue-800">
              All year-end postings are reversed, loans it closed are reopened and {status.closed.year} becomes the
              active year again. This is refused once the new year has declarations, loans or postings.
            </p>
            <label className="block text-sm font-semibold text-blue-900">
              Reason
              <input className="mt-1 w-full px-3 py-2 border-2 border-blue-300 rounded-lg" value={undoReason} onChange={(e) => setUndoReason(e.target.value)} />
            </label>
            <div className="flex justify-end gap-3">
              <button onClick={() => setUndoOpen(false)} className="px-4 py-2 rounded-lg border-2 border-blue-300 text-blue-800 font-semibold">
                Cancel
              </button>
              <button onClick={undoClose} disabled={busy || undoReason.trim().length < 5} className="px-4 py-2 rounded-lg bg-red-600 text-white font-bold disabled:opacity-50">
                {busy ? 'Undoing…' : 'Undo the close'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
