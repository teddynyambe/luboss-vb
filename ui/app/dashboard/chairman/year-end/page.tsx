'use client';

import { useCallback, useEffect, useState } from 'react';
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
  keep_pct: number;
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

// What each member leaves in the group: a percentage of their payout, or a kwacha amount.
interface KeepIn {
  pct: Record<string, number>;
  amount: Record<string, number>;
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

  const params = useCallback(
    (ov: Record<string, boolean>, lv: string[], ki: KeepIn) => ({
      retention_pct: Number(retentionPct) || 0,
      surcharge_pct: Number(surchargePct) || 0,
      min_loans: Number(minLoans) || 0,
      surcharge_overrides: ov,
      leaving_member_ids: lv,
      keep_in_pct: ki.pct,
      keep_in_amount: ki.amount,
    }),
    [retentionPct, surchargePct, minLoans],
  );

  const loadStatus = useCallback(async () => {
    const res = await api.get<ClosedStatus>('/api/chairman/year-end/status');
    if (res.data) setStatus(res.data);
  }, []);

  const loadPreview = useCallback(
    async (ov: Record<string, boolean>, lv: string[], ki: KeepIn) => {
      setLoading(true);
      setError(null);
      const res = await api.post<Plan>('/api/chairman/year-end/preview', params(ov, lv, ki));
      if (res.data) setPlan(res.data);
      else {
        setPlan(null);
        setError(res.error || 'Could not load the year-end figures.');
      }
      setLoading(false);
    },
    [params],
  );

  useEffect(() => {
    loadStatus();
    loadPreview({}, [], { pct: {}, amount: {} });
    // Loaded once on open; "Recalculate" reloads after the settings are changed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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

  // A member keeps in either a percentage of their payout or a kwacha amount;
  // entering one clears the other.
  const changeKeepIn = (row: MemberRow, kind: 'pct' | 'amount', value: string) => {
    let n = Math.max(0, Number(value) || 0);
    if (kind === 'pct') n = Math.min(100, n);
    if (n === (kind === 'pct' ? row.keep_pct : row.keep_amount)) return;
    const next = { pct: { ...keepIn.pct }, amount: { ...keepIn.amount } };
    delete next.pct[row.member_id];
    delete next.amount[row.member_id];
    if (n > 0) next[kind][row.member_id] = n;
    const stay = n > 0 ? leaving.filter((id) => id !== row.member_id) : leaving;
    setKeepIn(next);
    setLeaving(stay);
    loadPreview(overrides, stay, next);
  };

  const downloadCsv = () => {
    if (!plan) return;
    const cols: [string, keyof MemberRow][] = [
      ['Member', 'name'], ['Leaving', 'leaving'], ['% of payout remaining', 'keep_pct'], ['Amount asked to keep in', 'keep_amount'], ['Amount kept in', 'kept_in'], ['Savings', 'savings'], ['Profit', 'profit'], ['Loans taken', 'loans_taken'],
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
      { ...params(overrides, leaving, keepIn), cycle_id: plan.cycle.id, reason, expected_total_payout: plan.totals.payout },
    );
    setBusy(false);
    if (res.data) {
      setConfirmOpen(false);
      setConfirmText('');
      setReason('');
      setOverrides({});
      setLeaving([]);
      setKeepIn({ pct: {}, amount: {} });
      setPlan(null);
      setNotice(
        `Year ${res.data.closed_year} is closed and ${res.data.new_year} is open. ` +
          `${res.data.members} members were processed.`,
      );
      loadStatus();
    } else {
      setError(res.error || 'The year could not be closed. Nothing was posted.');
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
                  Retention, % of profit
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
                    <th className={th} title="Percentage of what is payable to the member that is paid out in cash. The rest remains in the group as opening balance. Changing this sets Remains % to the difference, and the other way round.">Payout %</th>
                    <th className={th} title="Percentage of the member's payout they want to leave in the group. That part stays in savings as opening balance and the rest is paid out. 0 = paid out in full, 100 = no payout. Dues and loans are deducted first.">Remains %</th>
                    <th className={th} title="Kwacha amount of the member's payout they want to leave in the group, instead of a percentage. If it is more than their payout, the whole payout is kept in.">Remains K</th>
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
                        // Share of what is payable (after retention, dues and loans) that
                        // actually remains, whichever way it was entered.
                        const payable = m.payout + m.kept_in;
                        const remainsNow = payable > 0 ? Math.round((m.kept_in / payable) * 1000) / 10 : 0;
                        const shown = side === 'remains' ? remainsNow : Math.round((100 - remainsNow) * 10) / 10;
                        return (
                          <td key={side} className={td}>
                            <input
                              key={`${m.member_id}-${side}-${m.keep_pct}-${m.keep_amount}`}
                              type="number"
                              min="0"
                              max="100"
                              step="1"
                              defaultValue={m.keep_pct > 0 ? (side === 'remains' ? m.keep_pct : 100 - m.keep_pct) : ''}
                              placeholder={String(shown)}
                              onBlur={(e) => {
                                // An untouched empty box changes nothing (it only shows the current split).
                                if (e.target.value === '' && m.keep_pct === 0) return;
                                const typed = e.target.value === '' ? (side === 'remains' ? 0 : 100) : Number(e.target.value) || 0;
                                changeKeepIn(m, 'pct', String(side === 'remains' ? typed : 100 - typed));
                              }}
                              onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); }}
                              disabled={loading || m.leaving}
                              aria-label={side === 'remains' ? `Percentage of ${m.name}'s payout that remains in the group` : `Percentage of ${m.name}'s payout paid in cash`}
                              className="w-16 px-2 py-1 border-2 border-blue-300 rounded text-right"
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
