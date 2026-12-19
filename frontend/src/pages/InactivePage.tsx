import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { Spinner } from '../components/Spinner'
import { ColumnFilters, applyFilters } from '../components/TableFilters'
import { useUrlRecord, useUrlNumber, useUrlString } from '../state/useUrlState'
import { SortableTh, useSort } from '../components/Sortable'

const fmt = (n: number) =>
  n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

interface InactiveRow {
  person_id: number
  display_name: string
  companies: string
  hubs: string
  last_paid: string | null
  last_paid_company: string
  days_since_paid: number | null
  added_on: string | null
  /** First payout of their company run after they joined that did not pay them. */
  missed_payout: string | null
  ev_id: string
  rent_charged_through: string | null
  current_balance: number
  arrears_outstanding: number
  reason: string
}

interface ChurnRow {
  person_id: number
  display_name: string
  company: string
  rider_ids: string
  hubs: string
  roster_on: boolean
  last_seen_start: string
  last_seen_end: string
  cycles_missed: number
  appearances: number
  latest_cycle_end: string
  elsewhere: string
  ev_id: string
  current_balance: number
  arrears_outstanding: number
}

interface ChurnResponse {
  companies: { company: string; latest: { start: string; end: string }; previous: { start: string; end: string }[] }[]
  rows: ChurnRow[]
}

export function InactivePage() {
  const [view, setView] = useUrlString('view', 'inactive')
  return (
    <div className="max-w-7xl mx-auto">
      <h1 className="text-2xl font-bold mb-1">Inactive Riders</h1>
      <div className="flex gap-2 mb-4 text-sm">
        {(['inactive', 'churn'] as const).map((v) => (
          <button key={v} onClick={() => setView(v)}
                  className={'px-3 py-1.5 rounded border ' + (view === v ? 'bg-brand text-white border-brand' : '')}>
            {v === 'inactive' ? 'Inactive' : 'Churn'}
          </button>
        ))}
      </div>
      {view === 'churn' ? <ChurnView /> : <InactiveView />}
    </div>
  )
}

function InactiveView() {
  const [rows, setRows] = useState<InactiveRow[]>([])
  const [days, setDays] = useUrlNumber('days', 14)
  const [filters, setFilters] = useUrlRecord('f')
  const [quick, setQuick] = useUrlString('q', 'all')
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setBusy(true); setError(null)
    api.get<InactiveRow[]>(`/inactive?days=${days}`)
      .then(setRows)
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(false))
  }, [days])

  const quickRows = useMemo(() => rows.filter(INACTIVE_QUICK[quick]?.test ?? (() => true)), [rows, quick])
  const filtered = useMemo(() => applyFilters(quickRows, filters), [quickRows, filters])
  const { sorted: visible, sortKey, sortDir, toggleSort } = useSort(filtered, { urlKey: 'sort' })
  const totals = visible.reduce(
    (a, r) => ({
      dues: a.dues + Math.max(0, -r.current_balance),
      arrears: a.arrears + r.arrears_outstanding,
      evs: a.evs + (r.ev_id ? 1 : 0),
    }),
    { dues: 0, arrears: 0, evs: 0 },
  )
  const th = { sortKey, sortDir, onClick: toggleSort }

  return (
    <>
      <p className="text-slate-500 text-sm mb-4">
        Riders we still expect work from (a switched-on id at a company that pays through us, or an open EV)
        who have not been paid by any company in the chosen period. Never-paid riders count once they were
        added before the period began.
      </p>
      <div className="panel p-4 mb-4 flex flex-wrap gap-4 items-end">
        <div>
          <label className="block text-xs font-medium mb-1">Not paid in the last</label>
          <select value={days} onChange={(e) => setDays(parseInt(e.target.value))}
                  className="border rounded px-3 py-2 text-sm">
            <option value={7}>7 days</option>
            <option value={14}>14 days</option>
            <option value={30}>30 days</option>
            <option value={60}>60 days</option>
            <option value={365}>1 year</option>
          </select>
        </div>
        <QuickFilter options={INACTIVE_QUICK} rows={rows} value={quick} onChange={setQuick} />
        {busy && <Spinner />}
      </div>
      <ColumnFilters
        rows={rows}
        columns={[
          { key: 'companies', label: 'Company' },
          { key: 'hubs', label: 'Hub' },
          { key: 'last_paid_company', label: 'Last paid by' },
        ]}
        filters={filters}
        onChange={setFilters}
      />
      <div className="grid grid-cols-4 gap-4 mb-4">
        <Stat label="Inactive riders" value={visible.length.toString()} />
        <Stat label="Holding an EV" value={totals.evs.toString()} bad={totals.evs > 0} />
        <Stat label="Outstanding dues" value={fmt(totals.dues)} />
        <Stat label="EV-rent arrears" value={fmt(totals.arrears)} bad />
      </div>
      {error && <p className="text-red-400 text-sm mb-3">{error}</p>}
      <div className="panel overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-slate-100 text-left">
            <tr>
              <SortableTh tag="person_id" {...th}>Person</SortableTh>
              <SortableTh tag="display_name" {...th}>Name</SortableTh>
              <SortableTh tag="companies" {...th}>Companies</SortableTh>
              <SortableTh tag="hubs" {...th}>Hub</SortableTh>
              <SortableTh tag="last_paid" {...th}>Last paid</SortableTh>
              <SortableTh tag="last_paid_company" {...th}>Last paid by</SortableTh>
              <SortableTh tag="days_since_paid" {...th} right>Days</SortableTh>
              <SortableTh tag="ev_id" {...th}>EV</SortableTh>
              <SortableTh tag="current_balance" {...th} right>Dues</SortableTh>
              <SortableTh tag="arrears_outstanding" {...th} right>EV Arrears</SortableTh>
            </tr>
          </thead>
          <tbody>
            {visible.map((r) => (
              <tr key={r.person_id} className="border-t hover:bg-slate-50" title={r.reason}>
                <Td><Link to={'/persons/' + r.person_id} className="text-brand underline">#{r.person_id}</Link></Td>
                <Td>{r.display_name}</Td>
                <Td className="text-xs">{r.companies || '-'}</Td>
                <Td className="text-xs">{r.hubs || '-'}</Td>
                <Td className="text-xs">
                  {r.last_paid ?? `never (added ${r.added_on ?? '?'})`}
                  {r.missed_payout && <div className="text-amber-500">missed {r.missed_payout}</div>}
                </Td>
                <Td className="text-xs">{r.last_paid_company || '-'}</Td>
                <Td right>{r.days_since_paid ?? '-'}</Td>
                <Td className="text-xs">{r.ev_id || '-'}</Td>
                <Td right className={r.current_balance < 0 ? 'text-red-300 font-medium' : ''}>
                  {fmt(Math.max(0, -r.current_balance))}
                </Td>
                <Td right className={r.arrears_outstanding > 0 ? 'text-red-300 font-medium' : ''}>
                  {fmt(r.arrears_outstanding)}
                </Td>
              </tr>
            ))}
          </tbody>
        </table>
        {visible.length === 0 && !busy && (
          <p className="p-6 text-center text-slate-500 text-sm">Everyone expected was paid in this period.</p>
        )}
      </div>
    </>
  )
}

function ChurnView() {
  const [data, setData] = useState<ChurnResponse | null>(null)
  const [filters, setFilters] = useUrlRecord('cf')
  const [quick, setQuick] = useUrlString('cq', 'all')
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setBusy(true); setError(null)
    api.get<ChurnResponse>('/inactive/churn')
      .then(setData)
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(false))
  }, [])

  const rows = useMemo(
    () => (data?.rows ?? []).map((r) => ({ ...r, moved: r.elsewhere ? 'Yes' : 'No' })),
    [data],
  )
  const quickRows = useMemo(() => rows.filter(CHURN_QUICK[quick]?.test ?? (() => true)), [rows, quick])
  const filtered = useMemo(() => applyFilters(quickRows, filters), [quickRows, filters])
  const { sorted: visible, sortKey, sortDir, toggleSort } = useSort(filtered, { urlKey: 'csort' })
  const th = { sortKey, sortDir, onClick: toggleSort }

  return (
    <>
      <p className="text-slate-500 text-sm mb-4">
        Riders missing from a company's latest payout who were in at least one of its four payouts before.
        Listed by the payout they last appeared in, newest first; click a heading to sort differently.
        "Paid elsewhere" names the companies whose latest payout they were in.
      </p>
      <div className="panel p-4 mb-4 flex flex-wrap gap-4 items-end">
        <QuickFilter options={CHURN_QUICK} rows={rows} value={quick} onChange={setQuick} />
        {busy && <Spinner />}
      </div>
      {data && data.companies.length > 0 && (
        <div className="flex flex-wrap gap-2 mb-3 text-xs">
          {data.companies.map((c) => (
            <span key={c.company} className="border rounded px-2 py-0.5">
              {c.company} · latest {c.latest.start} → {c.latest.end}
            </span>
          ))}
        </div>
      )}
      <ColumnFilters
        rows={rows}
        columns={[
          { key: 'company', label: 'Company' },
          { key: 'hubs', label: 'Hub' },
          { key: 'last_seen_end', label: 'Last appeared' },
          { key: 'moved', label: 'Paid elsewhere' },
        ]}
        filters={filters}
        onChange={setFilters}
      />
      <div className="grid grid-cols-3 gap-4 mb-4">
        <Stat label="Churned riders" value={visible.length.toString()} />
        <Stat label="Paid elsewhere" value={visible.filter((r) => r.elsewhere).length.toString()} />
        <Stat label="Holding an EV" value={visible.filter((r) => r.ev_id).length.toString()} bad />
      </div>
      {error && <p className="text-red-400 text-sm mb-3">{error}</p>}
      <div className="panel overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-slate-100 text-left">
            <tr>
              <SortableTh tag="person_id" {...th}>Person</SortableTh>
              <SortableTh tag="display_name" {...th}>Name</SortableTh>
              <SortableTh tag="company" {...th}>Company</SortableTh>
              <SortableTh tag="rider_ids" {...th}>Rider ID</SortableTh>
              <SortableTh tag="hubs" {...th}>Hub</SortableTh>
              <SortableTh tag="last_seen_end" {...th}>Last appeared in</SortableTh>
              <SortableTh tag="cycles_missed" {...th} right>Payouts missed</SortableTh>
              <SortableTh tag="appearances" {...th} right>In of last 4</SortableTh>
              <SortableTh tag="elsewhere" {...th}>Paid elsewhere</SortableTh>
              <SortableTh tag="ev_id" {...th}>EV</SortableTh>
              <SortableTh tag="current_balance" {...th} right>Dues</SortableTh>
              <SortableTh tag="arrears_outstanding" {...th} right>EV Arrears</SortableTh>
            </tr>
          </thead>
          <tbody>
            {visible.map((r) => (
              <tr key={r.company + r.person_id} className="border-t hover:bg-slate-50">
                <Td><Link to={'/persons/' + r.person_id} className="text-brand underline">#{r.person_id}</Link></Td>
                <Td>{r.display_name}{!r.roster_on && <span className="text-xs text-slate-500"> · switched off</span>}</Td>
                <Td className="text-xs">{r.company}</Td>
                <Td className="text-xs">{r.rider_ids}</Td>
                <Td className="text-xs">{r.hubs || '-'}</Td>
                <Td className="text-xs">{r.last_seen_start} → {r.last_seen_end}</Td>
                <Td right>{r.cycles_missed}</Td>
                <Td right>{r.appearances}</Td>
                <Td className="text-xs">{r.elsewhere || '-'}</Td>
                <Td className="text-xs">{r.ev_id || '-'}</Td>
                <Td right className={r.current_balance < 0 ? 'text-red-300 font-medium' : ''}>
                  {fmt(Math.max(0, -r.current_balance))}
                </Td>
                <Td right className={r.arrears_outstanding > 0 ? 'text-red-300 font-medium' : ''}>
                  {fmt(r.arrears_outstanding)}
                </Td>
              </tr>
            ))}
          </tbody>
        </table>
        {visible.length === 0 && !busy && (
          <p className="p-6 text-center text-slate-500 text-sm">No churn: everyone from the last four payouts is in the latest one.</p>
        )}
      </div>
    </>
  )
}

type Quick<T> = Record<string, { label: string; test: (r: T) => boolean }>

const INACTIVE_QUICK: Quick<InactiveRow> = {
  all: { label: 'All', test: () => true },
  ev: { label: 'EV holders', test: (r) => !!r.ev_id },
  bike: { label: 'No EV', test: (r) => !r.ev_id },
  new: { label: 'New (never paid)', test: (r) => !r.last_paid },
  missed: { label: 'Missed first payout', test: (r) => !r.last_paid && !!r.missed_payout },
  owing: { label: 'Owing money', test: (r) => r.current_balance < 0 || r.arrears_outstanding > 0 },
}

const CHURN_QUICK: Quick<ChurnRow> = {
  all: { label: 'All', test: () => true },
  ev: { label: 'EV holders', test: (r) => !!r.ev_id },
  gone: { label: 'Not paid anywhere', test: (r) => !r.elsewhere },
  moved: { label: 'Paid elsewhere', test: (r) => !!r.elsewhere },
  recent: { label: 'Missed only the latest', test: (r) => r.cycles_missed === 1 },
}

/** A row of chips: All / EV holders / New …, each with its count. */
function QuickFilter<T>({ options, rows, value, onChange }:
  { options: Quick<T>; rows: T[]; value: string; onChange: (v: string) => void }) {
  return (
    <div>
      <label className="block text-xs font-medium mb-1">Show</label>
      <div className="flex flex-wrap gap-1">
        {Object.entries(options).map(([k, o]) => (
          <button key={k} onClick={() => onChange(k)}
                  className={'px-2.5 py-1.5 rounded border text-xs ' + (value === k ? 'bg-brand text-white border-brand' : '')}>
            {o.label} <span className="opacity-70">{rows.filter(o.test).length}</span>
          </button>
        ))}
      </div>
    </div>
  )
}

function Stat({ label, value, bad }: { label: string; value: string; bad?: boolean }) {
  return <div className="panel p-3">
    <p className="text-xs text-slate-500">{label}</p>
    <p className={'text-lg font-semibold ' + (bad ? 'text-red-400' : '')}>{value}</p>
  </div>
}
function Td({ children, right, className = '' }: { children: React.ReactNode; right?: boolean; className?: string }) {
  return <td className={'px-3 py-2 ' + (right ? 'text-right ' : '') + className}>{children}</td>
}
