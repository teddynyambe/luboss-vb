'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { api } from '@/lib/api';
import UserMenu from '@/components/UserMenu';

interface PastYear {
  cycle_id: string;
  year: string;
  first_month: string;
  last_month: string;
}

interface MonthRow {
  month: string;
  savings_added: number | null;
  savings_balance: number;
  profit_share: number;
  profit_to_date: number;
}

interface YearReport {
  year: string;
  first_month: string;
  last_month: string;
  profit_brought_forward: number;
  months: MonthRow[];
  year_end: null | {
    savings: number;
    profit: number;
    surcharge: number;
    fund_dues_paid: number;
    loans_paid: number;
    payout: number;
    opening_balance: number;
  };
}

const money = (n: number) => n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const monthLabel = (iso: string) =>
  new Date(iso.substring(0, 10) + 'T00:00:00').toLocaleDateString('en-US', { month: 'long', year: 'numeric' });

export default function PreviousYearsPage() {
  const [years, setYears] = useState<PastYear[] | null>(null);
  const [cycleId, setCycleId] = useState('');
  const [report, setReport] = useState<YearReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadYear = async (id: string) => {
    setCycleId(id);
    setLoading(true);
    setError(null);
    const res = await api.get<YearReport>(`/api/member/reports/my-year?cycle_id=${id}`);
    if (res.data) setReport(res.data);
    else {
      setReport(null);
      setError(res.error || 'Could not load that year.');
    }
    setLoading(false);
  };

  useEffect(() => {
    api.get<{ years: PastYear[] }>('/api/member/reports/past-years').then((res) => {
      if (res.data) {
        setYears(res.data.years);
        if (res.data.years.length > 0) loadYear(res.data.years[0].cycle_id);
      } else {
        setYears([]);
        setError(res.error || 'Could not load the list of previous years.');
      }
    });
  }, []);

  const selected = years?.find((y) => y.cycle_id === cycleId);
  const groupReportLink = (month: string) =>
    selected
      ? `/dashboard/member/reports?year=${encodeURIComponent(selected.year)}&from=${selected.first_month.substring(0, 7)}&to=${selected.last_month.substring(0, 7)}&month=${month.substring(0, 7)}`
      : '#';
  const th = 'p-3 text-right font-semibold text-blue-900 whitespace-nowrap';
  const td = 'p-3 text-right text-blue-900 whitespace-nowrap tabular-nums';

  return (
    <div className="min-h-screen bg-gradient-to-br from-blue-50 via-blue-100 to-blue-200">
      <nav className="fixed top-0 left-0 right-0 z-50 bg-white shadow-lg border-b-2 border-blue-200">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
          <div className="flex justify-between items-center h-16">
            <div className="flex items-center space-x-3">
              <Link href="/dashboard/member" className="text-blue-600 hover:text-blue-800 font-medium">
                ← Back
              </Link>
              <h1 className="text-lg font-bold text-blue-900">Previous Years</h1>
            </div>
            <div className="flex items-center gap-3">
              {years && years.length > 0 && (
                <select
                  value={cycleId}
                  onChange={(e) => loadYear(e.target.value)}
                  aria-label="Year"
                  className="px-3 py-1.5 border-2 border-blue-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                >
                  {years.map((y) => (
                    <option key={y.cycle_id} value={y.cycle_id}>
                      Year {y.year}
                    </option>
                  ))}
                </select>
              )}
              <UserMenu />
            </div>
          </div>
        </div>
      </nav>

      <main className="max-w-7xl mx-auto py-4 px-4 sm:px-6 lg:px-8 pt-20 space-y-6">
        {error && <div className="card border-2 border-red-300 bg-red-50 text-red-800">{error}</div>}
        {years && years.length === 0 && !error && (
          <div className="card text-blue-800">No year has been closed yet. Closed years will appear here.</div>
        )}
        {loading && <div className="card text-blue-700">Loading…</div>}

        {report && selected && !loading && (
          <>
            <div className="card flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-xl font-bold text-blue-900">Year {report.year}</h2>
                <p className="text-sm text-blue-700">
                  {monthLabel(report.first_month)} to {monthLabel(report.last_month)}
                </p>
              </div>
              <Link
                href={groupReportLink(report.last_month)}
                className="px-4 py-2 rounded-lg bg-blue-600 text-white font-semibold hover:bg-blue-700"
              >
                Group report for this year
              </Link>
            </div>

            {report.year_end && (
              <div className="card">
                <h3 className="font-bold text-blue-900 mb-3">Year end</h3>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm">
                  {[
                    ['Savings at year end', report.year_end.savings],
                    ['Profit for the year', report.year_end.profit],
                    ['Surcharge', report.year_end.surcharge],
                    ['Fund dues paid', report.year_end.fund_dues_paid],
                    ['Loans paid from savings', report.year_end.loans_paid],
                    ['Cash payout', report.year_end.payout],
                    ['Opening balance, new year', report.year_end.opening_balance],
                  ].map(([label, value]) => (
                    <div key={label as string} className="rounded-lg bg-blue-50 border border-blue-200 p-3">
                      <p className="text-blue-700">{label}</p>
                      <p className="font-bold text-blue-900 text-base">K{money(value as number)}</p>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div className="card overflow-x-auto">
              <h3 className="font-bold text-blue-900 mb-3">My savings, month by month</h3>
              <table className="w-full border-collapse text-sm">
                <thead>
                  <tr className="bg-blue-100 border-b-2 border-blue-300">
                    <th className="p-3 text-left font-semibold text-blue-900">Month</th>
                    <th className={th}>Savings added</th>
                    <th className={th}>Savings balance</th>
                    <th className={th}>Profit share</th>
                    <th className={th}>Profit to date</th>
                    <th className={th}>Group report</th>
                  </tr>
                </thead>
                <tbody>
                  {report.profit_brought_forward > 0 && (
                    <tr className="bg-white">
                      <td className="p-3 text-blue-800 italic">Profit brought forward</td>
                      <td className={td}></td>
                      <td className={td}></td>
                      <td className={td}></td>
                      <td className={td}>{money(report.profit_brought_forward)}</td>
                      <td className={td}></td>
                    </tr>
                  )}
                  {report.months.map((m, i) => (
                    <tr key={m.month} className={i % 2 === 0 ? 'bg-white' : 'bg-blue-50'}>
                      <td className="p-3 text-blue-900 font-medium whitespace-nowrap">{monthLabel(m.month)}</td>
                      <td className={td}>{m.savings_added === null ? 'Opening' : money(m.savings_added)}</td>
                      <td className={td}>{money(m.savings_balance)}</td>
                      <td className={td}>{money(m.profit_share)}</td>
                      <td className={td}>{money(m.profit_to_date)}</td>
                      <td className={td}>
                        <Link href={groupReportLink(m.month)} className="text-blue-600 underline hover:text-blue-800">
                          View
                        </Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </main>
    </div>
  );
}
