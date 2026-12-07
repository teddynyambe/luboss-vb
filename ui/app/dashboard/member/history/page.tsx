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
  proofs: MonthProof[];
}

interface LoanRepayment {
  date: string;
  principal: number;
  interest: number;
  total: number;
  how: string;
  in_year: boolean;
}

interface LoanRow {
  loan_id: string;
  date: string;
  taken_this_year: boolean;
  amount: number;
  interest_rate: number;
  interest_charged: number;
  total_due: number;
  repayments: LoanRepayment[];
  paid_principal: number;
  paid_interest: number;
  paid_total: number;
  outstanding_at_year_end: number;
}

interface MonthProof {
  id: string;
  amount: number;
  reference: string | null;
  status: string;
  files: string[];
}

interface YearReport {
  year: string;
  first_month: string;
  last_month: string;
  profit_brought_forward: number;
  months: MonthRow[];
  loans: LoanRow[];
  loan_summary: {
    loans_taken: number;
    borrowed: number;
    interest_charged: number;
    repaid_principal: number;
    repaid_interest: number;
    repaid_total: number;
    outstanding_at_year_end: number;
  };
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
const dayLabel = (iso: string) =>
  new Date(iso.substring(0, 10) + 'T00:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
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
  // Proof of payment shown in a pop-up window on this page.
  const [proof, setProof] = useState<null | { filename: string; title: string; url: string | null; error: string | null }>(null);
  const openProof = async (filename: string, title: string) => {
    setProof({ filename, title, url: null, error: null });
    try {
      const url = await api.getFileBlob(`/api/treasurer/deposits/proof/${encodeURIComponent(filename)}`);
      setProof((p) => (p && p.filename === filename ? { ...p, url } : p));
    } catch {
      setProof((p) =>
        p && p.filename === filename
          ? { ...p, error: 'That proof of payment could not be opened. The file may no longer be on the server.' }
          : p
      );
    }
  };
  const closeProof = () => {
    if (proof?.url) URL.revokeObjectURL(proof.url);
    setProof(null);
  };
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
                    <th className={th} title="The whole deposit for the month: savings together with any fund contributions, penalties and loan repayment paid with it.">Proof of payment</th>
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
                      <td className="p-3 text-right text-blue-900">
                        {m.proofs.length === 0 ? (
                          <span className="text-blue-400">None</span>
                        ) : (
                          m.proofs.map((p) => (
                            <div key={p.id} className="whitespace-nowrap">
                              <span className="tabular-nums">Deposit K{money(p.amount)}</span>{' '}
                              {p.files.length === 0 ? (
                                <span className="text-blue-600" title="The Treasurer recorded this deposit without an uploaded file.">(no file)</span>
                              ) : (
                                p.files.map((f, n) => (
                                  <button
                                    key={f}
                                    onClick={() => openProof(f, `${monthLabel(m.month)}: deposit K${money(p.amount)}`)}
                                    className="ml-2 text-blue-600 underline hover:text-blue-800"
                                  >
                                    {p.files.length > 1 ? `View ${n + 1}` : 'View'}
                                  </button>
                                ))
                              )}
                            </div>
                          ))
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="card">
              <h3 className="font-bold text-blue-900 mb-3">My loans</h3>
              {report.loans.length === 0 ? (
                <p className="text-sm text-blue-700">You took no loans and made no loan repayments in this year.</p>
              ) : (
                <>
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm mb-5">
                    <div className="rounded-lg bg-blue-50 border border-blue-200 p-3">
                      <p className="text-blue-700">Loans taken</p>
                      <p className="font-bold text-blue-900 text-base">{report.loan_summary.loans_taken}</p>
                    </div>
                    {[
                      ['Borrowed', report.loan_summary.borrowed],
                      ['Interest charged', report.loan_summary.interest_charged],
                      ['Repaid in the year', report.loan_summary.repaid_total],
                      ['of which principal', report.loan_summary.repaid_principal],
                      ['of which interest', report.loan_summary.repaid_interest],
                      ['Still owed at year end', report.loan_summary.outstanding_at_year_end],
                    ].map(([label, value]) => (
                      <div key={label as string} className="rounded-lg bg-blue-50 border border-blue-200 p-3">
                        <p className="text-blue-700">{label}</p>
                        <p className="font-bold text-blue-900 text-base">K{money(value as number)}</p>
                      </div>
                    ))}
                  </div>

                  <div className="space-y-5">
                    {report.loans.map((loan, i) => (
                      <div key={loan.loan_id} className="rounded-lg border-2 border-blue-200 overflow-x-auto">
                        <div className="bg-blue-100 px-3 py-2 flex flex-wrap items-center justify-between gap-2">
                          <p className="font-semibold text-blue-900">
                            Loan {i + 1}: K{money(loan.amount)} received on {dayLabel(loan.date)}
                            {!loan.taken_this_year && <span className="ml-2 text-xs font-normal text-blue-700">(taken in an earlier year)</span>}
                          </p>
                          <p className={`text-sm font-semibold ${loan.outstanding_at_year_end > 0 ? 'text-red-700' : 'text-green-700'}`}>
                            {loan.outstanding_at_year_end > 0 ? `K${money(loan.outstanding_at_year_end)} still owed at year end` : 'Fully repaid'}
                          </p>
                        </div>
                        <table className="w-full border-collapse text-sm">
                          <thead>
                            <tr className="border-b border-blue-200">
                              <th className="p-3 text-left font-semibold text-blue-900">Date</th>
                              <th className="p-3 text-left font-semibold text-blue-900">What happened</th>
                              <th className={th}>Loan received</th>
                              <th className={th}>Principal repaid</th>
                              <th className={th}>Interest paid</th>
                              <th className={th}>Total paid</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr className="bg-white">
                              <td className="p-3 text-blue-900 whitespace-nowrap">{dayLabel(loan.date)}</td>
                              <td className="p-3 text-blue-900">
                                Loan received. Interest of K{money(loan.interest_charged)} ({loan.interest_rate}%) charged, so K{money(loan.total_due)} to repay in all.
                              </td>
                              <td className={`${td} font-semibold`}>{money(loan.amount)}</td>
                              <td className={td}></td>
                              <td className={td}></td>
                              <td className={td}></td>
                            </tr>
                            {loan.repayments.map((r, j) => (
                              <tr key={j} className="bg-blue-50">
                                <td className="p-3 text-blue-900 whitespace-nowrap">{dayLabel(r.date)}</td>
                                <td className="p-3 text-blue-900">
                                  {r.how}
                                  {!r.in_year && <span className="ml-2 text-xs text-blue-700">(outside this year)</span>}
                                </td>
                                <td className={td}></td>
                                <td className={td}>{money(r.principal)}</td>
                                <td className={td}>{money(r.interest)}</td>
                                <td className={`${td} font-semibold`}>{money(r.total)}</td>
                              </tr>
                            ))}
                            {loan.repayments.length === 0 && (
                              <tr className="bg-blue-50">
                                <td className="p-3 text-blue-700 italic" colSpan={6}>No repayments recorded.</td>
                              </tr>
                            )}
                            <tr className="border-t-2 border-blue-200 font-semibold">
                              <td className="p-3 text-blue-900" colSpan={2}>Paid by the end of the year</td>
                              <td className={td}></td>
                              <td className={td}>{money(loan.paid_principal)}</td>
                              <td className={td}>{money(loan.paid_interest)}</td>
                              <td className={td}>{money(loan.paid_total)}</td>
                            </tr>
                          </tbody>
                        </table>
                      </div>
                    ))}
                  </div>
                </>
              )}
            </div>
          </>
        )}
      </main>

      {proof && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
          onClick={closeProof}
          role="dialog"
          aria-modal="true"
          aria-label="Proof of payment"
        >
          <div
            className="bg-white rounded-xl shadow-2xl w-full max-w-4xl max-h-[90vh] flex flex-col"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-4 px-5 py-3 border-b-2 border-blue-200">
              <div>
                <h3 className="font-bold text-blue-900">Proof of payment</h3>
                <p className="text-sm text-blue-700">{proof.title}</p>
              </div>
              <div className="flex items-center gap-3">
                {proof.url && (
                  <a href={proof.url} download={proof.filename} className="text-sm text-blue-600 underline hover:text-blue-800">
                    Download
                  </a>
                )}
                <button onClick={closeProof} className="px-3 py-1.5 rounded-lg bg-blue-600 text-white font-semibold hover:bg-blue-700">
                  Close
                </button>
              </div>
            </div>
            <div className="flex-1 overflow-auto p-4 bg-blue-50 min-h-[300px] flex items-center justify-center">
              {proof.error ? (
                <p className="text-red-700">{proof.error}</p>
              ) : !proof.url ? (
                <p className="text-blue-700">Loading…</p>
              ) : proof.filename.toLowerCase().endsWith('.pdf') ? (
                <iframe src={proof.url} title="Proof of payment" className="w-full h-[75vh] bg-white rounded" />
              ) : (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={proof.url} alt="Proof of payment" className="max-w-full max-h-[75vh] object-contain rounded" />
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
