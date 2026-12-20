import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { Spinner } from '../components/Spinner'
import { ColumnFilters, applyFilters } from '../components/TableFilters'
import { useUrlRecord, useUrlString } from '../state/useUrlState'
import { SortableTh, useSort } from '../components/Sortable'

const rs = (n: number) =>
  '₹' + n.toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 2 })

interface ReferralRow {
  id: number
  new_person_id: number
  new_name: string
  referrer_person_id: number
  referrer_name: string
  company: string
  created_on: string
  created_by: string
  status: string
  rule: string
  weeks_paid: number
  weeks_elapsed: number | null
  weeks_qualifying: number | null
  last_paid_cycle_end: string | null
  paid_out: number
  due_now: number
  still_possible: number
}

interface ReferrerRow {
  referrer_person_id: number
  referrer_name: string
  referrals: number
  paid_out: number
  due_now: number
  still_possible: number
}

interface MoneyResponse {
  totals: {
    referrals: number
    open: number
    completed: number
    void: number
    paid_out: number
    due_now: number
    still_possible: number
    ledger_paid: number
  }
  referrers: ReferrerRow[]
  referrals: ReferralRow[]
}

const QUICK: Record<string, { label: string; test: (r: ReferralRow) => boolean }> = {
  all: { label: 'All', test: () => true },
  due: { label: 'Due now', test: (r) => r.due_now > 0 },
  open: { label: 'Open', test: (r) => r.status === 'open' || r.status === 'paying' },
  paid: { label: 'Paid in full', test: (r) => r.status === 'paid' },
  void: { label: 'Cancelled / closed', test: (r) => r.status === 'void' || r.status === 'closed' },
}

/** Money → Referrals: the bonuses we have paid, what is due, what is still to come. */
export function ReferralsPage() {
  const [data, setData] = useState<MoneyResponse | null>(null)
  const [view, setView] = useUrlString('view', 'referrals')
  const [quick, setQuick] = useUrlString('q', 'all')
  const [filters, setFilters] = useUrlRecord('f')
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [confirming, setConfirming] = useState<number | null>(null)
  const [cancelling, setCancelling] = useState<number | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const load = () => {
    setBusy(true); setError(null)
    return api.get<MoneyResponse>('/referrals/money')
      .then(setData)
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(false))
  }
  useEffect(() => { void load() }, [])

  async function cancelReferral(r: ReferralRow) {
    setCancelling(r.id); setError(null); setNotice(null)
    try {
      await api.post(`/referrals/${r.id}/void`, {})
      setNotice(`Cancelled the referral of ${r.new_name} by ${r.referrer_name}. Nothing more will be paid on it` +
        (r.paid_out > 0 ? `; the ${rs(r.paid_out)} already paid stays.` : '.'))
      setConfirming(null)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not cancel the referral')
    } finally { setCancelling(null) }
  }

  const rows = useMemo(() => data?.referrals ?? [], [data])
  const quickRows = useMemo(() => rows.filter(QUICK[quick]?.test ?? (() => true)), [rows, quick])
  const filtered = useMemo(() => applyFilters(quickRows, filters), [quickRows, filters])
  const { sorted: visible, sortKey, sortDir, toggleSort } = useSort(filtered, { urlKey: 'sort' })
  const people = useMemo(() => data?.referrers ?? [], [data])
  const byWho = useSort(people, { urlKey: 'psort' })
  const th = { sortKey, sortDir, onClick: toggleSort }
  const pth = { sortKey: byWho.sortKey, sortDir: byWho.sortDir, onClick: byWho.toggleSort }
  const t = data?.totals
  const mismatch = t && Math.abs(t.paid_out - t.ledger_paid) >= 1

  return (
    <div className="max-w-7xl mx-auto">
      <h1 className="text-2xl font-bold mb-1">Referrals</h1>
      <p className="text-slate-500 text-sm mb-4">
        The referrer gets ₹250 for each week (Monday–Sunday) the new rider earns ₹4,000 or more, for any
        four such weeks — ₹1,000 at most. "Due now" is earned but not yet paid; it goes out with the
        referrer's next payout. "Still possible" is what is left if the new rider keeps earning.
      </p>

      {error && <p className="text-red-400 text-sm mb-3">{error}</p>}
      {notice && <p className="text-emerald-500 text-sm mb-3">{notice}</p>}
      {busy && <Spinner />}

      {t && (
        <div className="grid grid-cols-2 md:grid-cols-5 gap-3 mb-2">
          <Stat label="Referrals" value={`${t.referrals}`} sub={`${t.open} open · ${t.completed} paid in full · ${t.void} cancelled`} />
          <Stat label="Paid out" value={rs(t.paid_out)} />
          <Stat label="Due now" value={rs(t.due_now)} bad={t.due_now > 0} />
          <Stat label="Still possible" value={rs(t.still_possible)} />
          <Stat label="Most we could still pay" value={rs(t.due_now + t.still_possible)} />
        </div>
      )}
      {mismatch && t && (
        <p className="text-xs text-amber-500 mb-3">
          The ledger shows {rs(t.ledger_paid)} in referral-bonus adjustments against {rs(t.paid_out)} recorded
          on the referrals — a bonus was posted or reversed by hand. Check Transactions for "Referral bonus".
        </p>
      )}

      <div className="flex gap-2 my-4 text-sm">
        {([['referrals', 'Each referral'], ['referrers', 'By referrer']] as const).map(([v, label]) => (
          <button key={v} onClick={() => setView(v)}
                  className={'px-3 py-1.5 rounded border ' + (view === v ? 'bg-brand text-white border-brand' : '')}>
            {label}
          </button>
        ))}
      </div>

      {view === 'referrers' ? (
        <div className="panel overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-slate-100 text-left">
              <tr>
                <SortableTh tag="referrer_name" {...pth}>Referrer</SortableTh>
                <SortableTh tag="referrals" {...pth} right>Referrals</SortableTh>
                <SortableTh tag="paid_out" {...pth} right>Paid out</SortableTh>
                <SortableTh tag="due_now" {...pth} right>Due now</SortableTh>
                <SortableTh tag="still_possible" {...pth} right>Still possible</SortableTh>
              </tr>
            </thead>
            <tbody>
              {byWho.sorted.map((r) => (
                <tr key={r.referrer_person_id} className="border-t hover:bg-slate-50">
                  <Td><Link to={'/persons/' + r.referrer_person_id} className="text-brand underline">{r.referrer_name}</Link></Td>
                  <Td right>{r.referrals}</Td>
                  <Td right>{rs(r.paid_out)}</Td>
                  <Td right className={r.due_now > 0 ? 'text-amber-500 font-medium' : ''}>{rs(r.due_now)}</Td>
                  <Td right>{rs(r.still_possible)}</Td>
                </tr>
              ))}
            </tbody>
          </table>
          {people.length === 0 && !busy && <p className="p-6 text-center text-slate-500 text-sm">No referrals yet.</p>}
        </div>
      ) : (
        <>
          <div className="panel p-4 mb-4 flex flex-wrap gap-4 items-end">
            <div>
              <label className="block text-xs font-medium mb-1">Show</label>
              <div className="flex flex-wrap gap-1">
                {Object.entries(QUICK).map(([k, o]) => (
                  <button key={k} onClick={() => setQuick(k)}
                          className={'px-2.5 py-1.5 rounded border text-xs ' + (quick === k ? 'bg-brand text-white border-brand' : '')}>
                    {o.label} <span className="opacity-70">{rows.filter(o.test).length}</span>
                  </button>
                ))}
              </div>
            </div>
          </div>
          <ColumnFilters
            rows={rows}
            columns={[
              { key: 'company', label: 'Company' },
              { key: 'created_by', label: 'Recorded by' },
              { key: 'status', label: 'Status' },
            ]}
            filters={filters}
            onChange={setFilters}
          />
          <div className="panel overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-slate-100 text-left">
                <tr>
                  <SortableTh tag="new_name" {...th}>New rider</SortableTh>
                  <SortableTh tag="referrer_name" {...th}>Referred by</SortableTh>
                  <SortableTh tag="company" {...th}>Company</SortableTh>
                  <SortableTh tag="created_on" {...th}>Recorded</SortableTh>
                  <SortableTh tag="status" {...th}>Status</SortableTh>
                  <SortableTh tag="weeks_qualifying" {...th} right>Weeks ₹4,000+</SortableTh>
                  <SortableTh tag="weeks_paid" {...th} right>Paid weeks</SortableTh>
                  <SortableTh tag="paid_out" {...th} right>Paid out</SortableTh>
                  <SortableTh tag="due_now" {...th} right>Due now</SortableTh>
                  <SortableTh tag="still_possible" {...th} right>Still possible</SortableTh>
                  <th className="px-3 py-2" />
                </tr>
              </thead>
              <tbody>
                {visible.map((r) => (
                  <tr key={r.id} className="border-t hover:bg-slate-50" title={r.rule}>
                    <Td><Link to={'/persons/' + r.new_person_id} className="text-brand underline">{r.new_name}</Link></Td>
                    <Td><Link to={'/persons/' + r.referrer_person_id} className="text-brand underline">{r.referrer_name}</Link></Td>
                    <Td className="text-xs">{r.company || '-'}</Td>
                    <Td className="text-xs">{r.created_on}{r.created_by && <div className="text-slate-500">{r.created_by}</div>}</Td>
                    <Td className="text-xs">{r.status === 'void' ? 'cancelled' : r.status}{r.rule.startsWith('Old') && <div className="text-slate-500">old rule</div>}</Td>
                    <Td right>{r.weeks_qualifying ?? '-'}{r.weeks_elapsed != null && <span className="text-xs text-slate-500"> / {r.weeks_elapsed}</span>}</Td>
                    <Td right>{r.weeks_paid}</Td>
                    <Td right>{rs(r.paid_out)}</Td>
                    <Td right className={r.due_now > 0 ? 'text-amber-500 font-medium' : ''}>{rs(r.due_now)}</Td>
                    <Td right>{rs(r.still_possible)}</Td>
                    <Td className="text-xs whitespace-nowrap">
                      {(r.status === 'open' || r.status === 'paying') && (
                        confirming === r.id ? (
                          <span className="flex gap-1 items-center">
                            <span className="text-slate-500">Cancel{r.due_now > 0 ? ` (${rs(r.due_now)} due won't be paid)` : ''}?</span>
                            <button onClick={() => void cancelReferral(r)} disabled={cancelling === r.id}
                                    className="px-2 py-1 rounded bg-red-600 text-white disabled:opacity-50">
                              {cancelling === r.id ? '…' : 'Yes, cancel'}
                            </button>
                            <button onClick={() => setConfirming(null)} className="px-2 py-1 rounded border">No</button>
                          </span>
                        ) : (
                          <button onClick={() => { setConfirming(r.id); setNotice(null) }}
                                  className="px-2 py-1 rounded border text-red-500">
                            Cancel
                          </button>
                        )
                      )}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </table>
            {visible.length === 0 && !busy && <p className="p-6 text-center text-slate-500 text-sm">No referrals match.</p>}
          </div>
        </>
      )}
    </div>
  )
}

function Stat({ label, value, sub, bad }: { label: string; value: string; sub?: string; bad?: boolean }) {
  return <div className="panel p-3">
    <p className="text-xs text-slate-500">{label}</p>
    <p className={'text-lg font-semibold ' + (bad ? 'text-amber-500' : '')}>{value}</p>
    {sub && <p className="text-[11px] text-slate-500">{sub}</p>}
  </div>
}
function Td({ children, right, className = '' }: { children: React.ReactNode; right?: boolean; className?: string }) {
  return <td className={'px-3 py-2 ' + (right ? 'text-right ' : '') + className}>{children}</td>
}
