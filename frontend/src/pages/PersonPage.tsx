import { FormEvent, useEffect, useRef, useState } from 'react'
import { useLiveReload } from '../hooks/useLive'
import { createPortal } from 'react-dom'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api/client'
import { todayISO } from '../lib/dates'
import { useAuth } from '../auth/AuthContext'
import { Spinner } from '../components/Spinner'
import type { PersonOut, TransactionOut } from '../api/types'
import { ZOMATO_TYPES, companyChoices, isZomato, parseCompanyChoice } from '../lib/companyTypes'

interface RiderRow {
  rider_id: string
  company: string
  person_id: number
  name?: string | null
  hub?: string | null
  vehicle?: string | null
  account_no?: string | null
  ifsc?: string | null
  mob_no?: string | null
  is_active: boolean
  payment_model?: string | null
  salary?: number | null
}

interface CompanyOpt { company_name: string }


function ZomatoIdType({ rider, canEdit, onSaved }: { rider: RiderRow; canEdit: boolean; onSaved: () => void }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [salary, setSalary] = useState(rider.salary != null ? String(rider.salary) : '')
  const current = ZOMATO_TYPES.find((t) => t.value === rider.payment_model)
  const url = '/riders/' + encodeURIComponent(rider.rider_id) + '?company=' + encodeURIComponent(rider.company)

  async function patch(body: Record<string, unknown>) {
    setBusy(true); setErr(null)
    try { await api.patch(url, body); onSaved() }
    catch (e) { setErr(e instanceof Error ? e.message : 'Failed') }
    finally { setBusy(false) }
  }

  if (!canEdit) {
    return <span className="block text-[11px] text-slate-400">{current?.label ?? 'type not set'}</span>
  }
  return (
    <span className="block mt-0.5 text-[11px]">
      <select value={rider.payment_model ?? ''} disabled={busy}
              onChange={(e) => patch({ payment_model: e.target.value })}
              className={'border rounded px-1 py-0.5 text-[11px] ' + (current ? '' : 'border-amber-400 text-amber-300')}>
        <option value="">Type not set</option>
        {ZOMATO_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
      </select>
      {rider.payment_model === 'salary' && (
        <input value={salary} onChange={(e) => setSalary(e.target.value)} type="number" min="0"
               placeholder="₹ / cycle" title="Salary per cycle"
               onBlur={() => { if (salary !== '' && Number(salary) !== rider.salary) patch({ salary: Number(salary) }) }}
               className="ml-1 border rounded px-1 py-0.5 w-20 text-[11px]" />
      )}
      {err && <span className="block text-red-400">{err}</span>}
    </span>
  )
}

interface Backrent {
  applicable: boolean
  handover?: string | null
  from?: string
  to?: string
  days?: number
  amount?: number
}

const fmt = (n: number) => n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

/** One row of the merged activity + ledger feed (GET /app/person/{id}/timeline). */
interface TimelineRow {
  id: number
  source: 'activity' | 'money'
  at: string | null
  email: string | null
  action: string
  action_label: string
  entity_label: string | null
  details: Record<string, unknown> | null
}

const EVENT_COLOR: Record<string, string> = {
  PAYOUT: 'bg-emerald-500/15', RENT: 'bg-orange-500/15', RENT_MISSED: 'bg-red-500/15',
  RENT_RECOVERED: 'bg-blue-500/15', DUES_CARRY: 'bg-yellow-500/15', ADJUSTMENT: 'bg-purple-500/15',
  DEDUCTION_SWITCH: 'bg-emerald-500/15', EV_SWAP: 'bg-indigo-500/15', OPENING: 'bg-slate-100',
}

export function PersonPage() {
  const { id } = useParams<{ id: string }>()
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin' || user?.role === 'creator'
  const isCreator = user?.role === 'creator'
  // Recruiters get the roster/fleet view: no balances, no ledger.
  const seesMoney = user?.role !== 'recruiter'
  const [person, setPerson] = useState<PersonOut | null>(null)
  const [txns, setTxns] = useState<TransactionOut[]>([])
  const [companies, setCompanies] = useState<CompanyOpt[]>([])
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [splitOpen, setSplitOpen] = useState(false)
  const [backrent, setBackrent] = useState<Backrent | null>(null)
  const [brBusy, setBrBusy] = useState(false)
  const [brMsg, setBrMsg] = useState<string | null>(null)

  const load = () => {
    if (!id) return
    setBusy(true); setError(null)
    Promise.all([
      api.get<PersonOut>('/persons/' + id),
      seesMoney ? api.get<TransactionOut[]>('/ledger/' + id) : Promise.resolve([] as TransactionOut[]),
    ]).then(([p, t]) => {
      setPerson(p); setTxns(t)
      if (p.ev?.ev_id && seesMoney) {
        api.get<Backrent>('/evs/' + encodeURIComponent(p.ev.ev_id) + '/backrent')
          .then(setBackrent).catch(() => setBackrent(null))
      } else setBackrent(null)
    })
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(false))
  }

  async function addBackrent() {
    if (!person?.ev?.ev_id) return
    setBrBusy(true); setBrMsg(null)
    try {
      await api.post('/evs/backrent', { ev_id: person.ev.ev_id })
      setBrMsg('Added to arrears'); load()
    } catch (e) { setBrMsg(e instanceof Error ? e.message : 'Failed') }
    finally { setBrBusy(false) }
  }
  useEffect(load, [id])
  // Follow the server: a recruiter may be editing this rider right now.
  useLiveReload(load, ['rider', 'person', 'ev', 'request', 'document'])
  useEffect(() => { api.get<CompanyOpt[]>('/companies').then(setCompanies).catch(() => {}) }, [])

  if (busy && !person) return <Spinner label="Loading…" />
  if (error || !person) return <p className="text-red-400">{error ?? 'Not found'}</p>

  return (
    <div className="max-w-6xl mx-auto">
      <Link to="/riders" className="text-sm text-brand underline">← Back to riders</Link>
      <div className="flex items-start gap-4 mt-2 mb-6">
        <ProfilePhoto personId={person.person_id} name={person.display_name}
                      canEdit={isAdmin || user?.role === 'recruiter'} />
        <div>
          <h1 className="text-2xl font-bold mb-1">
            {person.display_name} <span className="text-slate-400 text-base">#{person.person_id}</span>
          </h1>
          <IdentityLine person={person} canEdit={isAdmin || user?.role === 'recruiter'} onSaved={load} />
        </div>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-5 gap-4 mb-6">
        {/* Everyone sees where the rider stands; only money roles see the ledger behind it. */}
        <Stat label="Current Balance" value={fmt(person.current_balance ?? 0)} bad={(person.current_balance ?? 0) < 0} />
        <Stat label="Arrears Outstanding" value={fmt(person.arrears_outstanding ?? 0)} bad={(person.arrears_outstanding ?? 0) > 0} />
        <Stat label="Total Dues" value={fmt((person.arrears_outstanding ?? 0) - (person.current_balance ?? 0))} bad={((person.arrears_outstanding ?? 0) - (person.current_balance ?? 0)) > 0} />
        <Stat label="Rider IDs" value={person.riders.length.toString()} />
        <Stat label="Open EV"
              value={person.ev?.ev_id ?? '-'}
              linkTo={person.ev ? '/evs/' + encodeURIComponent(person.ev.ev_id) : undefined} />
      </div>

      {person.ev && (
        <div className="panel p-4 mb-6">
          <h3 className="font-semibold mb-2">EV Assignment</h3>
          <dl className="grid grid-cols-2 md:grid-cols-4 text-sm gap-y-1">
            <dt className="text-slate-500">EV ID</dt>
            <dd>
              <Link to={'/evs/' + encodeURIComponent(person.ev.ev_id)}
                    className="text-brand underline">
                {person.ev.ev_id}
              </Link>
            </dd>
            <dt className="text-slate-500">Provider / Model</dt><dd>{person.ev.provider} {person.ev.model}</dd>
            <dt className="text-slate-500">Weekly rate</dt><dd>{fmt(person.ev.weekly_rate)}</dd>
            <dt className="text-slate-500">Handover</dt><dd>{person.ev.handover_date ?? '-'}</dd>
            <dt className="text-slate-500">Rent through</dt><dd>{person.ev.rent_charged_through ?? '-'}</dd>
          </dl>
        </div>
      )}

      {!person.ev && (isAdmin || user?.role === 'recruiter') && (
        <AssignEvHere personId={person.person_id} onAssigned={load} />
      )}

      {isAdmin && backrent?.applicable && (
        <div className="mb-6 rounded border border-amber-300 bg-amber-500/10 p-3 text-sm">
          <div className="font-medium text-amber-200">Backdated handover — un-billed rent</div>
          <p className="text-amber-200 text-xs mt-1">
            EV handed over {backrent.handover}. {backrent.days} un-billed day(s)
            ({backrent.from} → {backrent.to}) — about ₹{fmt(backrent.amount ?? 0)} was
            never charged. Add it to this rider's EV arrears?
          </p>
          <button type="button" onClick={addBackrent} disabled={brBusy}
                  className="mt-2 bg-amber-600 hover:bg-amber-700 text-white px-3 py-1.5 rounded text-xs disabled:opacity-50">
            {brBusy ? '…' : `Add ₹${fmt(backrent.amount ?? 0)} to arrears`}
          </button>
          {brMsg && <span className="ml-2 text-xs">{brMsg}</span>}
        </div>
      )}

      <PersonDocuments personId={person.person_id} />

      {seesMoney && <PersonCod personId={person.person_id} canPay={isAdmin} />}

      <Section title={`EV History (${person.ev_history?.length ?? 0})`}>
        {!person.ev_history?.length ? (
          <p className="text-sm text-slate-500 px-1 py-2">
            This rider has never held an EV.
          </p>
        ) : (
          <table className="w-full text-sm">
            <thead className="bg-slate-100 text-left">
              <tr>
                <Th>EV ID</Th><Th>Provider</Th><Th>Model</Th>
                <Th right>Weekly</Th><Th>Handover</Th><Th>Returned</Th>
                <Th right>Days held</Th><Th>Rent through</Th>
              </tr>
            </thead>
            <tbody>
              {person.ev_history.map((h) => (
                <tr key={h.assignment_id} className={'border-t ' +
                    (h.returned_date === null ? 'bg-amber-500/10' : '')}>
                  <Td>
                    <Link to={'/evs/' + encodeURIComponent(h.ev_id)}
                          className="text-brand underline">{h.ev_id}</Link>
                  </Td>
                  <Td>{h.provider}</Td>
                  <Td>{h.model}</Td>
                  <Td right>{fmt(h.weekly_rate)}</Td>
                  <Td>{h.handover_date ?? '-'}</Td>
                  <Td>
                    {h.returned_date === null
                      ? <span className="text-amber-300 font-medium">open</span>
                      : h.returned_date}
                  </Td>
                  <Td right>{daysHeld(h.handover_date, h.returned_date)}</Td>
                  <Td>{h.rent_charged_through ?? '-'}</Td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>

      {isAdmin && person.riders.length >= 2 && (
        <div className="mb-3 flex justify-end">
          <button onClick={() => setSplitOpen(true)}
                  className="text-xs px-3 py-1.5 rounded bg-slate-200 hover:bg-slate-300">
            Split person…
          </button>
        </div>
      )}

      <Section title={'Rider IDs (' + person.riders.length + ')'}>
        <table className="w-full text-sm">
          <thead className="bg-slate-100 text-left">
            <tr>
              <Th>Rider ID</Th><Th>Company</Th><Th>Name</Th><Th>Hub</Th>
              <Th>Vehicle</Th><Th>Account</Th><Th>IFSC</Th><Th>Phone</Th><Th>Active</Th>
              {isAdmin && <Th>{''}</Th>}
            </tr>
          </thead>
          <tbody>
            {person.riders.map((r) => (
              <RiderRow key={r.rider_id + ':' + r.company} rider={r as RiderRow}
                        companies={companies}
                        isAdmin={isAdmin} onSaved={load} />
            ))}
          </tbody>
        </table>
      </Section>

      {(isAdmin || user?.role === 'recruiter') && (
        <AddAtAnotherCompanyCard personId={person.person_id}
                                 displayName={person.display_name}
                                 existingRiders={person.riders}
                                 companies={companies}
                                 onAdded={load} />
      )}

      {seesMoney && <Section title={'Transactions (' + txns.length + ')'}>
        <table className="w-full text-sm">
          <thead className="bg-slate-100 text-left">
            <tr><Th>ID</Th><Th>Cycle</Th><Th>Event</Th><Th>Rider / Co</Th><Th right>Amount</Th><Th right>Bal After</Th><Th>Days</Th><Th>Remarks</Th>{isCreator && <Th>{''}</Th>}</tr>
          </thead>
          <tbody>
            {txns.map((t) => (
              <TxnRow key={t.id} t={t} isCreator={isCreator} onChanged={load} />
            ))}
          </tbody>
        </table>
        {txns.length === 0 && <p className="p-3 text-slate-500 text-sm">No transactions yet.</p>}
      </Section>}

      <PersonTimeline personId={person.person_id} />

      {isCreator && (
        <DangerZone
          kind="person"
          label={person.display_name}
          deletePath={`/api/creator/persons/${person.person_id}?cascade=true`}
          onDeleted={() => { window.location.href = '/riders' }}
        />
      )}

      {isAdmin && <RentPaidInCashCard personId={person.person_id} onPosted={load} />}
      {isAdmin && <SetLastBilledDayCard personId={person.person_id} onPosted={load} />}
      {isAdmin && <AdjustmentForm personId={person.person_id} onPosted={load} />}
      {isAdmin && <WriteOffArrearsCard personId={person.person_id} onPosted={load} />}
      {user?.role === 'recruiter' && <MoneyRequestCard personId={person.person_id} />}
      <PersonRequests personId={person.person_id} isAdmin={isAdmin} />

      {splitOpen && person && (
        <SplitPersonModal
          person={person}
          onClose={() => setSplitOpen(false)}
          onSplit={(newId) => { setSplitOpen(false); window.location.href = '/persons/' + newId }}
        />
      )}
    </div>
  )
}

/** One axis for everything that happened to this person.
 *
 * The page above already has the EV history and the ledger, each in its own
 * table, each in its own order. That is fine for looking a number up and
 * useless for the question people actually ask — "why was he charged twice" —
 * which is answered by seeing the handover, the rent leg, the correction and
 * the return in the order they occurred. The server interleaves the activity
 * log and the ledger into one stream; this renders it.
 */
function PersonTimeline({ personId }: { personId: number }) {
  const [rows, setRows] = useState<TimelineRow[]>([])
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!open || rows.length) return
    setBusy(true)
    api.get<TimelineRow[]>(`/app/person/${personId}/timeline`, { query: { limit: 200 } })
      .then(setRows)
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(false))
  }, [open, personId, rows.length])

  return (
    <div className="mb-6">
      <button
        onClick={() => setOpen((v) => !v)}
        className="font-semibold mb-2 flex items-center gap-2 hover:text-brand-300"
      >
        <span>{open ? '▾' : '▸'}</span> Timeline
        <span className="text-xs font-normal text-slate-500">
          everything that happened, in order
        </span>
      </button>
      {open && (
        <div className="panel p-3">
          {busy && <p className="text-sm text-slate-500">Loading…</p>}
          {error && <p className="text-sm text-rose-700">{error}</p>}
          {!busy && !error && rows.length === 0 && (
            <p className="text-sm text-slate-500">Nothing recorded yet.</p>
          )}
          <ol className="space-y-0">
            {rows.map((r) => (
              <li key={`${r.source}-${r.id}`} className="flex gap-3 py-1.5 border-t border-edge-soft first:border-0">
                <span className="text-xs text-slate-500 w-32 shrink-0 tabular-nums">
                  {(r.at || '').slice(0, 16).replace('T', ' ')}
                </span>
                <span
                  className={'w-1.5 shrink-0 rounded ' +
                    (r.source === 'money' ? (EVENT_COLOR[r.action] || 'bg-slate-500/30') : 'bg-sky-500/20')}
                />
                <span className="min-w-0">
                  <span className="text-sm">{r.action_label}</span>
                  {r.source === 'money' && r.details ? (
                    <span className="text-sm ml-2 tabular-nums">
                      {fmt(Number(r.details.amount ?? 0))}
                      <span className="text-slate-500"> · {String(r.details.cycle ?? '')}</span>
                    </span>
                  ) : null}
                  {r.entity_label && (
                    <span className="text-xs text-slate-500 ml-2">{r.entity_label}</span>
                  )}
                  {r.email && <span className="text-xs text-slate-500 ml-2">{r.email}</span>}
                </span>
              </li>
            ))}
          </ol>
        </div>
      )}
    </div>
  )
}

function RentPaidInCashCard({ personId, onPosted }: { personId: number; onPosted: () => void }) {
  const [amount, setAmount] = useState('')
  const [paidOn, setPaidOn] = useState(todayISO())
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [tone, setTone] = useState<'ok' | 'err'>('ok')

  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      const r = await api.post<{ applied_to_arrears: number; applied_to_dues?: number; applied_to_rent: number }>(
        '/ledger/rent-payment', { person_id: personId, amount: Number(amount), paid_on: paidOn },
      )
      setTone('ok')
      const parts = []
      if (r.applied_to_arrears) parts.push(`₹${r.applied_to_arrears} against arrears`)
      if (r.applied_to_dues) parts.push(`₹${r.applied_to_dues} against carried dues`)
      if (r.applied_to_rent) parts.push(`₹${r.applied_to_rent} for the current week`)
      setMsg(parts.length ? `Recorded: ${parts.join(', ')}.` : 'Recorded.')
      setAmount(''); onPosted()
    } catch (err) {
      setTone('err'); setMsg(err instanceof Error ? err.message : 'Failed')
    } finally { setBusy(false) }
  }

  return (
    <div className="panel p-4 mt-6 border-l-[3px] border-l-amber-400">
      <h3 className="font-semibold mb-1">Rent paid in cash</h3>
      <p className="text-xs text-slate-500 mb-3">
        Records money the rider handed over outside a payout — the only way rent reaches the books for
        a rider whose company pays him directly. Applied to EV arrears first (including this week's rent
        due), then to the current week. The balance does not move; the receipt is logged under your name.
      </p>
      <form onSubmit={submit} className="flex flex-wrap gap-2 items-end">
        <label className="block text-sm">
          <span className="block text-xs">Amount (₹) *</span>
          <input value={amount} onChange={(e) => setAmount(e.target.value)} type="number" min="1" step="1"
                 className="border rounded px-3 py-1.5 w-32" />
        </label>
        <label className="block text-sm">
          <span className="block text-xs">Paid on</span>
          <input value={paidOn} onChange={(e) => setPaidOn(e.target.value)} type="date" max={todayISO()}
                 className="border rounded px-3 py-1.5" />
        </label>
        <button type="submit" disabled={busy || !(Number(amount) > 0)}
                className="bg-amber-600 hover:bg-amber-500 text-white px-3 py-1.5 rounded disabled:opacity-50">
          {busy ? 'Saving…' : 'Record cash receipt'}
        </button>
        {msg && (
          <span className={'text-xs ' + (tone === 'err' ? 'text-red-400' : 'text-emerald-300')}>{msg}</span>
        )}
      </form>
    </div>
  )
}

function SetLastBilledDayCard({ personId, onPosted }: { personId: number; onPosted: () => void }) {
  const [through, setThrough] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [tone, setTone] = useState<'ok' | 'err'>('ok')

  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      const r = await api.post<{
        rent_charged_through: string; previous: string | null; days_waived: number; ev_id: string
      }>(`/persons/${personId}/rent-meter`, { through, reason })
      setTone('ok')
      setMsg(
        `Rent meter → ${r.rent_charged_through}` +
        (r.previous ? ` (was ${r.previous})` : '') +
        ` · ${r.days_waived} day${r.days_waived === 1 ? '' : 's'} marked accounted for on ${r.ev_id}`,
      )
      setThrough(''); setReason(''); onPosted()
    } catch (err) {
      setTone('err'); setMsg(err instanceof Error ? err.message : 'Failed')
    } finally { setBusy(false) }
  }

  return (
    <div className="panel p-4 mt-6 border-l-[3px] border-l-emerald-400">
      <h3 className="font-semibold mb-1">Set Last Billed Day</h3>
      <p className="text-xs text-slate-500 mb-3">
        Moves the EV rent meter forward to this date. Every day up to it that nothing has
        billed yet is marked accounted for (no money recorded, nothing added to arrears), so
        the next cycle will not catch those days up and the unbilled-days sweep will not raise
        them. Use it when rent for those days was settled outside the system or is not owed.
        Forward only — to bill again from an earlier day use the write-off card below.
      </p>
      <form onSubmit={submit} className="flex flex-wrap gap-2 items-end">
        <label className="block text-sm">
          <span className="block text-xs">Billed through *</span>
          <input value={through} onChange={(e) => setThrough(e.target.value)}
                 type="date" max={todayISO()} className="border rounded px-3 py-1.5" />
        </label>
        <label className="block text-sm flex-1 min-w-[200px]">
          <span className="block text-xs">Reason *</span>
          <input value={reason} onChange={(e) => setReason(e.target.value)}
                 placeholder="e.g. paid in cash to owner on 3 Sep, ref# 12345"
                 className="w-full border rounded px-3 py-1.5" />
        </label>
        <button type="submit" disabled={busy || !through || !reason.trim()}
                className="bg-emerald-600 hover:bg-emerald-500 text-white px-3 py-1.5 rounded disabled:opacity-50">
          {busy ? 'Saving…' : 'Set last billed day'}
        </button>
        {msg && (
          <span className={'text-xs ' + (tone === 'err' ? 'text-red-400' : 'text-emerald-300')}>
            {msg}
          </span>
        )}
      </form>
    </div>
  )
}

function WriteOffArrearsCard({ personId, onPosted }: { personId: number; onPosted: () => void }) {
  const [amount, setAmount] = useState('')
  const [reason, setReason] = useState('')
  const [chargeFrom, setChargeFrom] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  async function submit(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      const body: Record<string, unknown> = { reason }
      if (amount) body.amount = Number(amount)
      if (chargeFrom) body.charge_rent_from = chargeFrom
      const r = await api.post<{ written_off: number; rent_charged_through: string | null }>(
        `/persons/${personId}/arrears/write-off`, body)
      setMsg(`Done — ₹${r.written_off.toLocaleString('en-IN')} written off` +
        (r.rent_charged_through ? `; rent counts from ${chargeFrom}` : ''))
      setAmount(''); setReason(''); setChargeFrom(''); onPosted()
    } catch (err) { setMsg(err instanceof Error ? err.message : 'Failed') }
    finally { setBusy(false) }
  }
  return (
    <div className="panel p-4 mt-6 border-l-[3px] border-l-amber-400/80">
      <h3 className="font-semibold mb-1">Write Off EV Arrears</h3>
      <p className="text-xs text-slate-500 mb-3">
        For rent that should never have been charged (e.g. company-sponsored EV). Shrinks the
        arrears with an audited RENT_REVERSAL entry and waives the matching missed days — it
        does NOT count as collected money. Optionally reset when rent starts counting.
      </p>
      <form onSubmit={submit} className="grid sm:grid-cols-3 gap-2 text-sm items-end">
        <label className="block">
          <span className="block text-xs text-slate-500">Amount ₹ (blank = all)</span>
          <input value={amount} onChange={(e) => setAmount(e.target.value)}
                 type="number" min="0" step="0.01" className="w-full border rounded px-2 py-1.5" />
        </label>
        <label className="block sm:col-span-2">
          <span className="block text-xs text-slate-500">Reason (required)</span>
          <input value={reason} onChange={(e) => setReason(e.target.value)}
                 placeholder="e.g. BlueDart-sponsored EV — rent not chargeable"
                 className="w-full border rounded px-2 py-1.5" />
        </label>
        <label className="block">
          <span className="block text-xs text-slate-500">Charge rent from (optional)</span>
          <input value={chargeFrom} onChange={(e) => setChargeFrom(e.target.value)}
                 type="date" className="w-full border rounded px-2 py-1.5" />
        </label>
        <div className="sm:col-span-2 flex items-center gap-3">
          <button type="submit" disabled={busy || !reason} className="btn-primary">
            {busy ? '…' : 'Write off'}
          </button>
          {msg && <span className="text-xs text-slate-500">{msg}</span>}
        </div>
      </form>
    </div>
  )
}

/** Aadhaar / PAN numbers under the name — small, and editable in place by
 *  admins and recruiters. Numbers only; there are no scans in the system. */
function IdentityLine({ person, canEdit, onSaved }: { person: PersonOut; canEdit: boolean; onSaved: () => void }) {
  const [editing, setEditing] = useState(false)
  const [aadhaar, setAadhaar] = useState(person.aadhaar_no ?? '')
  const [pan, setPan] = useState(person.pan_no ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { setAadhaar(person.aadhaar_no ?? ''); setPan(person.pan_no ?? '') }, [person.aadhaar_no, person.pan_no])
  const fmtAadhaar = (v: string) => v.replace(/(\d{4})(?=\d)/g, '$1 ')

  async function save(e: FormEvent) {
    e.preventDefault(); setBusy(true); setError(null)
    try {
      await api.patch(`/persons/${person.person_id}/identity`, { aadhaar_no: aadhaar, pan_no: pan })
      setEditing(false); onSaved()
    } catch (err) { setError(err instanceof Error ? err.message : 'Failed') }
    finally { setBusy(false) }
  }

  if (editing) {
    return (
      <form onSubmit={save} className="flex flex-wrap items-end gap-2 text-sm mt-1">
        <label className="block">
          <span className="block text-[11px] text-slate-500">Aadhaar</span>
          <input value={aadhaar} onChange={(e) => setAadhaar(e.target.value)} inputMode="numeric"
                 placeholder="1234 5678 9012" className="border rounded px-2 py-1 w-40 font-mono" />
        </label>
        <label className="block">
          <span className="block text-[11px] text-slate-500">PAN</span>
          <input value={pan} onChange={(e) => setPan(e.target.value.toUpperCase())}
                 placeholder="ABCDE1234F" maxLength={10} className="border rounded px-2 py-1 w-32 font-mono uppercase" />
        </label>
        <button type="submit" disabled={busy} className="btn-primary !py-1">{busy ? '…' : 'Save'}</button>
        <button type="button" onClick={() => { setEditing(false); setError(null) }} className="btn-ghost !py-1">Cancel</button>
        {error && <span className="text-xs text-red-400 w-full">{error}</span>}
      </form>
    )
  }
  return (
    <p className="text-slate-500 text-xs mt-0.5 flex flex-wrap items-center gap-x-3">
      <span>Aadhaar <span className="font-mono text-slate-300">{person.aadhaar_no ? fmtAadhaar(person.aadhaar_no) : '—'}</span></span>
      <span>PAN <span className="font-mono text-slate-300">{person.pan_no ?? '—'}</span></span>
      {canEdit && (
        <button type="button" onClick={() => setEditing(true)} className="text-brand underline">
          {person.aadhaar_no || person.pan_no ? 'edit' : 'add'}
        </button>
      )}
    </p>
  )
}

/** The rider's picture: the latest 'photo' document, or initials. Admins and
 *  recruiters can upload / replace it from here; old photos stay on file. */
function ProfilePhoto({ personId, name, canEdit }: { personId: number; name: string; canEdit: boolean }) {
  const [version, setVersion] = useState(0)
  const [missing, setMissing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const initials = name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]?.toUpperCase()).join('')
  const src = `/api/persons/${personId}/photo?v=${version}`

  async function onPick(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setBusy(true); setError(null)
    try {
      const form = new FormData()
      form.set('file', file)
      form.set('doc_type', 'photo')
      await api.postForm(`/persons/${personId}/documents`, form)
      setMissing(false); setVersion((v) => v + 1); setOpen(false)
    } catch (err) { setError(err instanceof Error ? err.message : 'Upload failed') }
    finally { setBusy(false) }
  }
  // No photo yet: the tile itself is the upload button. With a photo: it opens.
  const onTileClick = () => {
    if (missing) { if (canEdit) fileRef.current?.click() }
    else setOpen(true)
  }

  return (
    <div className="shrink-0 flex flex-col items-center gap-1">
      <button type="button" onClick={onTileClick} disabled={busy}
              title={missing ? (canEdit ? 'Add a photo' : name) : 'View photo'}
              className={'h-24 w-24 rounded-2xl overflow-hidden bg-brand-500/15 ring-1 ring-white/10 grid place-items-center ' +
                         'transition hover:ring-brand-400/60 focus:outline-none focus:ring-2 focus:ring-brand-400 ' +
                         (missing && !canEdit ? 'cursor-default' : 'cursor-pointer')}>
        {busy ? (
          <span className="text-xs text-slate-400">Uploading…</span>
        ) : missing ? (
          <span className="flex flex-col items-center gap-0.5 select-none">
            <span className="text-2xl font-semibold text-brand-300">{initials || '?'}</span>
            {canEdit && <span className="text-[10px] text-slate-500">add photo</span>}
          </span>
        ) : (
          <img src={src} alt={name} className="h-full w-full object-cover" onError={() => setMissing(true)} />
        )}
      </button>
      <input ref={fileRef} type="file" accept="image/jpeg,image/png,image/webp" className="hidden"
             onChange={onPick} disabled={busy} />
      {error && <span className="text-[11px] text-red-400 max-w-[8rem] text-center">{error}</span>}

      {open && !missing && createPortal(
        <div className="fixed inset-0 z-[100] bg-black/80 backdrop-blur-sm flex items-center justify-center p-6"
             onClick={() => setOpen(false)}>
          <div className="max-w-[90vw] max-h-[90vh] flex flex-col items-center gap-3" onClick={(e) => e.stopPropagation()}>
            <img src={src} alt={name} className="max-h-[75vh] max-w-full rounded-xl shadow-2xl object-contain" />
            <div className="flex items-center gap-3">
              <span className="text-sm text-slate-300">{name}</span>
              {canEdit && (
                <button type="button" onClick={() => fileRef.current?.click()} disabled={busy} className="btn-primary !py-1.5">
                  {busy ? 'Uploading…' : 'Upload a new photo'}
                </button>
              )}
              <button type="button" onClick={() => setOpen(false)} className="btn-ghost !py-1.5">Close</button>
            </div>
          </div>
        </div>,
        document.body,
      )}
    </div>
  )
}

/** Hand this rider an EV without leaving their page: any unit nobody holds
 *  (spare or returned), or add a brand-new unit and hand it over in one go. */
function AssignEvHere({ personId, onAssigned }: { personId: number; onAssigned: () => void }) {
  const [mode, setMode] = useState<'spare' | 'new'>('spare')
  const [spares, setSpares] = useState<{ ev_id: string; provider: string; model: string; weekly_rate: number; status: string }[]>([])
  const [models, setModels] = useState<{ provider: string; model_name: string; weekly_rate: number }[]>([])
  const [evId, setEvId] = useState('')
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  const [handover, setHandover] = useState(todayISO())
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [tone, setTone] = useState<'ok' | 'err'>('ok')

  useEffect(() => {
    // Every unit without a rider — spare or returned — A→Z by EV ID.
    api.get<typeof spares>('/evs')
      .then((r) => setSpares(
        r.filter((u) => u.status !== 'in_use')
         .sort((a, b) => a.ev_id.localeCompare(b.ev_id, undefined, { numeric: true, sensitivity: 'base' })),
      ))
      .catch(() => {})
    api.get<typeof models>('/evs/models')
      .then((r) => setModels([...r].sort((a, b) =>
        a.provider.localeCompare(b.provider) || a.model_name.localeCompare(b.model_name))))
      .catch(() => {})
  }, [])
  const providers = Array.from(new Set(models.map((m) => m.provider)))
  const modelsFor = (p: string) => models.filter((m) => m.provider === p)

  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      if (mode === 'spare') {
        await api.post('/evs/assign', { ev_id: evId, person_id: personId, handover_date: handover || undefined })
      } else {
        await api.post('/evs', { ev_id: evId.trim(), provider, model, person_id: personId, handover_date: handover || undefined })
      }
      setTone('ok'); setMsg(`${evId} handed over.`); onAssigned()
    } catch (err) { setTone('err'); setMsg(err instanceof Error ? err.message : 'Failed') }
    finally { setBusy(false) }
  }
  const ok = mode === 'spare' ? !!evId : !!evId.trim() && !!provider && !!model

  return (
    <div className="panel p-4 mb-6">
      <div className="flex items-center justify-between mb-2">
        <h3 className="font-semibold">Assign an EV</h3>
        <div className="flex gap-1 text-xs">
          {(['spare', 'new'] as const).map((m) => (
            <button key={m} type="button" onClick={() => { setMode(m); setEvId(''); setMsg(null) }}
                    className={'px-2 py-1 rounded ' + (mode === m ? 'bg-brand-500/20 text-white' : 'text-slate-500 hover:text-slate-800')}>
              {m === 'spare' ? `Idle units (${spares.length})` : 'New unit'}
            </button>
          ))}
        </div>
      </div>
      <form onSubmit={submit} className="flex flex-wrap gap-2 items-end text-sm">
        {mode === 'spare' ? (
          <label className="block">
            <span className="block text-xs">EV not in use *</span>
            <select value={evId} onChange={(e) => setEvId(e.target.value)} className="border rounded px-3 py-1.5 min-w-[260px]">
              <option value="">{spares.length ? 'Pick a unit…' : 'Every unit is in use'}</option>
              {spares.map((u) => (
                <option key={u.ev_id} value={u.ev_id}>
                  {u.ev_id} — {u.provider} {u.model} · ₹{fmt(u.weekly_rate)}/wk{u.status === 'returned' ? ' (returned)' : ''}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <>
            <label className="block">
              <span className="block text-xs">EV ID *</span>
              <input value={evId} onChange={(e) => setEvId(e.target.value)} className="border rounded px-3 py-1.5 w-40" />
            </label>
            <label className="block">
              <span className="block text-xs">Provider *</span>
              <select value={provider} onChange={(e) => { setProvider(e.target.value); setModel('') }} className="border rounded px-3 py-1.5">
                <option value="">—</option>
                {providers.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>
            </label>
            <label className="block">
              <span className="block text-xs">Model *</span>
              <select value={model} onChange={(e) => setModel(e.target.value)} className="border rounded px-3 py-1.5" disabled={!provider}>
                <option value="">—</option>
                {modelsFor(provider).map((m) => <option key={m.model_name} value={m.model_name}>{m.model_name} · ₹{fmt(m.weekly_rate)}/wk</option>)}
              </select>
            </label>
          </>
        )}
        <label className="block">
          <span className="block text-xs">Handover date</span>
          <input type="date" value={handover} onChange={(e) => setHandover(e.target.value)} className="border rounded px-3 py-1.5" />
        </label>
        <button type="submit" disabled={busy || !ok} className="btn-primary">
          {busy ? '…' : mode === 'spare' ? 'Hand over' : 'Add & hand over'}
        </button>
        {msg && <span className={'text-xs ' + (tone === 'err' ? 'text-red-400' : 'text-emerald-300')}>{msg}</span>}
      </form>
      <p className="text-xs text-slate-500 mt-2">
        Any unit nobody currently holds is listed — spares and returned ones alike. Rent starts the day after the handover date; a backdated handover gets a back-rent prompt for admins.
      </p>
    </div>
  )
}

/** Recruiters cannot post money. They ask, and an admin approves on the
 *  Requests page — this is the "ask" form. */
function MoneyRequestCard({ personId }: { personId: number }) {
  const [direction, setDirection] = useState<'credit' | 'debit'>('credit')
  const [amount, setAmount] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [tone, setTone] = useState<'ok' | 'err'>('ok')

  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      const amt = parseFloat(amount)
      if (!amt || amt <= 0 || isNaN(amt)) throw new Error('Amount must be positive.')
      if (reason.trim().length < 3) throw new Error('Say why — the admin reads this.')
      await api.post('/requests', { person_id: personId, direction, amount: amt, reason: reason.trim() })
      setTone('ok'); setMsg('Sent to the admins. You will see it under My Requests.')
      setAmount(''); setReason('')
      window.dispatchEvent(new CustomEvent('money-request-created'))
    } catch (err) {
      setTone('err'); setMsg(err instanceof Error ? err.message : 'Failed')
    } finally { setBusy(false) }
  }
  return (
    <div className="panel p-4 mt-6 border-l-[3px] border-l-amber-400/80">
      <h3 className="font-semibold mb-1">Request a credit or deduction</h3>
      <p className="text-xs text-slate-500 mb-3">
        You can't change money yourself. Describe what should happen and why; an admin approves or
        rejects it, and only then does the rider's ledger change.
      </p>
      <form onSubmit={submit} className="flex flex-wrap gap-2 items-end">
        <label className="block text-sm">
          <span className="block text-xs">Type</span>
          <select value={direction} onChange={(e) => setDirection(e.target.value as 'credit' | 'debit')}
                  className="border rounded px-3 py-1.5">
            <option value="credit">Add money (credit)</option>
            <option value="debit">Deduct money (debit)</option>
          </select>
        </label>
        <label className="block text-sm">
          <span className="block text-xs">Amount ₹ *</span>
          <input value={amount} onChange={(e) => setAmount(e.target.value)} type="number" step="0.01" min="0"
                 className="border rounded px-3 py-1.5 w-32" />
        </label>
        <label className="block text-sm flex-1 min-w-[220px]">
          <span className="block text-xs">Why *</span>
          <input value={reason} onChange={(e) => setReason(e.target.value)}
                 placeholder="e.g. lost charger, recovered from rider in cash"
                 className="w-full border rounded px-3 py-1.5" />
        </label>
        <button type="submit" disabled={busy || !amount || reason.trim().length < 3}
                className="bg-amber-500 hover:bg-amber-400 text-slate-900 font-semibold px-3 py-1.5 rounded disabled:opacity-50">
          {busy ? 'Sending…' : 'Send request'}
        </button>
        {msg && (
          <span className={'text-xs ' + (tone === 'err' ? 'text-red-400' : 'text-emerald-300')}>{msg}</span>
        )}
      </form>
    </div>
  )
}

interface DocRow {
  id: number
  doc_type: string
  filename: string
  content_type: string | null
  uploaded_by: string | null
  uploaded_at: string | null
}

const DOC_LABEL: Record<string, string> = {
  aadhaar: 'Aadhaar', pan: 'PAN', bank_proof: 'Passbook / cheque', driving_licence: 'Driving licence',
  agreement: 'Agreement', other: 'Other',
}

/** Aadhaar, PAN, passbook and the rest, as links — newest of each kind first,
 *  older uploads of the same kind under it. Opens in a new tab. */
function PersonDocuments({ personId }: { personId: number }) {
  const [docs, setDocs] = useState<DocRow[] | null>(null)
  const load = () => {
    api.get<DocRow[]>(`/persons/${personId}/documents`).then(setDocs).catch(() => setDocs([]))
  }
  useEffect(load, [personId])
  useLiveReload(load, ['document', 'person'])
  const shown = (docs ?? []).filter((d) => d.doc_type !== 'photo')
  const order = ['aadhaar', 'pan', 'bank_proof', 'driving_licence', 'agreement', 'other']
  const kinds = [...new Set(shown.map((d) => d.doc_type))].sort((a, b) => order.indexOf(a) - order.indexOf(b))
  return (
    <Section title={`Documents (${shown.length})`}>
      {docs === null ? (
        <p className="text-sm text-slate-500 px-3 py-2">Loading…</p>
      ) : !shown.length ? (
        <p className="text-sm text-slate-500 px-3 py-2">No Aadhaar, PAN or bank photo uploaded yet.</p>
      ) : (
        <ul className="text-sm divide-y divide-edge-soft/40">
          {kinds.map((k) => shown.filter((d) => d.doc_type === k).map((d, i) => (
            <li key={d.id} className="px-3 py-2 flex flex-wrap items-baseline gap-x-3">
              <span className={'w-40 ' + (i ? 'text-slate-500' : 'font-medium')}>{i ? '' : (DOC_LABEL[k] ?? k)}</span>
              <a href={`/api/documents/${d.id}/download`} target="_blank" rel="noreferrer" className="text-brand underline">
                {i ? 'older copy' : 'Open'}
              </a>
              <span className="text-xs text-slate-500">
                {d.uploaded_at?.slice(0, 16) ?? ''}{d.uploaded_by ? ` · ${d.uploaded_by}` : ''}
              </span>
            </li>
          )))}
        </ul>
      )}
    </Section>
  )
}

interface CodEntryRow {
  id: number
  cycle_start: string
  cycle_end: string
  company: string
  rider_id: string | null
  order_number: string | null
  amount: number
  cod_paid?: number
  pending?: number
  cleared_at: string | null
}
interface CodPaymentRow {
  id: number
  amount: number
  paid_on: string
  note: string | null
  created_by: string | null
}

/** The COD this rider holds, on their own page: every entry with what is paid
 *  and what is left, the collections recorded so far, and — for admins — a
 *  form to record cash handed over, all of it or part. A part payment goes to
 *  the oldest cycle first (``POST /cod/pay``); the COD page does the same from
 *  the list of everybody. */
function PersonCod({ personId, canPay }: { personId: number; canPay: boolean }) {
  const [entries, setEntries] = useState<CodEntryRow[] | null>(null)
  const [loadErr, setLoadErr] = useState<string | null>(null)
  const [payments, setPayments] = useState<CodPaymentRow[]>([])
  const [showCleared, setShowCleared] = useState(false)
  const [amount, setAmount] = useState('')
  const [paidOn, setPaidOn] = useState(todayISO())
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [tone, setTone] = useState<'ok' | 'err'>('ok')

  function load() {
    // A failure is shown, not swallowed: an empty section and a server that
    // could not answer (say, one not restarted since the COD migration) must
    // not look the same.
    api.get<CodEntryRow[]>(`/cod/${personId}/entries`)
      .then((r) => { setEntries(r); setLoadErr(null) })
      .catch((e) => { setEntries([]); setLoadErr(e instanceof Error ? e.message : 'Could not load COD') })
    api.get<CodPaymentRow[]>(`/cod/${personId}/payments`).then(setPayments).catch(() => setPayments([]))
  }
  useEffect(load, [personId])
  useLiveReload(load, ['cod', 'person'])

  if (entries === null) {
    return <Section title="COD"><p className="text-sm text-slate-500 px-3 py-2">Loading…</p></Section>
  }
  if (loadErr) {
    return (
      <Section title="COD">
        <p className="text-sm text-red-400 px-3 py-2">
          Could not load this rider's COD: {loadErr}. If the server was just updated, restart it so
          the COD part-payment migration runs.
        </p>
      </Section>
    )
  }
  const left = (e: CodEntryRow) => (e.cleared_at ? 0 : (e.pending ?? e.amount))
  const open = entries.filter((e) => !e.cleared_at && left(e) > 0)
  const owed = open.reduce((a, e) => a + left(e), 0)
  if (entries.length === 0) {
    return <Section title="COD"><p className="text-sm text-slate-500 px-3 py-2">No COD has ever been held against this rider.</p></Section>
  }
  const shown = showCleared ? entries : open

  async function pay(e: FormEvent) {
    e.preventDefault(); setMsg(null)
    const amt = parseFloat(amount)
    if (!Number.isFinite(amt) || amt <= 0) { setTone('err'); setMsg('Enter the amount collected.'); return }
    if (amt > owed + 0.001) { setTone('err'); setMsg(`That is more than the ₹${fmt(owed)} still owed.`); return }
    setBusy(true)
    try {
      const r = await api.post<{ cod_still_owed: number; entries_cleared: number }>('/cod/pay', {
        person_id: personId, amount: amt, paid_on: paidOn, note: note.trim() || undefined,
      })
      setTone('ok')
      setMsg(r.cod_still_owed > 0
        ? `Recorded ₹${fmt(amt)}. ₹${fmt(r.cod_still_owed)} still owed.`
        : `Recorded ₹${fmt(amt)}. COD fully paid.`)
      setAmount(''); setNote('')
      load()
    } catch (err) {
      setTone('err'); setMsg(err instanceof Error ? err.message : 'Failed')
    } finally { setBusy(false) }
  }

  return (
    <div className="mb-6">
      <div className="flex items-baseline justify-between mb-2">
        <h3 className="font-semibold">
          COD{' '}
          <span className={owed > 0 ? 'text-red-300' : 'text-emerald-300'}>
            {owed > 0 ? `₹${fmt(owed)} owed` : 'nothing owed'}
          </span>
          <span className="text-slate-500 text-sm font-normal"> · {open.length} open of {entries.length}</span>
        </h3>
        {entries.length > open.length && (
          <button type="button" onClick={() => setShowCleared(!showCleared)}
                  className="text-xs text-brand underline">
            {showCleared ? 'Hide cleared' : 'Show cleared'}
          </button>
        )}
      </div>
      <div className="panel overflow-x-auto">
        {shown.length === 0 ? (
          <p className="text-sm text-slate-500 px-3 py-2">All COD on this rider is paid.</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="bg-slate-100 text-left">
              <tr>
                <Th>Cycle</Th><Th>Company</Th><Th>Rider ID</Th><Th>Order #</Th>
                <Th right>Amount</Th><Th right>Paid</Th><Th right>Left</Th><Th>Status</Th>
              </tr>
            </thead>
            <tbody>
              {shown.map((e) => (
                <tr key={e.id} className="border-t">
                  <Td className="text-xs">{e.cycle_start} → {e.cycle_end}</Td>
                  <Td>{e.company}</Td>
                  <Td>{e.rider_id ?? '-'}</Td>
                  <Td>{e.order_number ?? '-'}</Td>
                  <Td right>{fmt(e.amount)}</Td>
                  <Td right>{(e.cod_paid ?? 0) > 0 ? fmt(e.cod_paid ?? 0) : '-'}</Td>
                  <Td right className={left(e) > 0 ? 'text-red-300 font-medium' : ''}>
                    {left(e) > 0 ? fmt(left(e)) : '-'}
                  </Td>
                  <Td className="text-xs">
                    {e.cleared_at ? `cleared ${e.cleared_at}` : (e.cod_paid ?? 0) > 0 ? 'part paid' : 'pending'}
                  </Td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {payments.length > 0 && (
          <div className="border-t px-3 py-2 text-xs text-slate-400">
            <span className="font-medium text-slate-300">Collected: </span>
            {payments.map((p, i) => (
              <span key={p.id}>
                {i > 0 && ' · '}₹{fmt(p.amount)} on {p.paid_on}
                {p.note ? ` (${p.note})` : ''}
              </span>
            ))}
          </div>
        )}
        {canPay && owed > 0 && (
          <form onSubmit={pay} className="border-t px-3 py-3 flex flex-wrap gap-2 items-end">
            <label className="block text-sm">
              <span className="block text-xs">Collected ₹ *</span>
              <input value={amount} onChange={(e) => setAmount(e.target.value)} type="number" step="0.01" min="0"
                     max={owed} placeholder={fmt(owed)} className="border rounded px-3 py-1.5 w-36" />
            </label>
            <button type="button" onClick={() => setAmount(String(owed))}
                    className="text-xs text-brand underline pb-2">all of it</button>
            <label className="block text-sm">
              <span className="block text-xs">On</span>
              <input type="date" value={paidOn} max={todayISO()} onChange={(e) => setPaidOn(e.target.value)}
                     className="border rounded px-3 py-1.5" />
            </label>
            <label className="block text-sm flex-1 min-w-[180px]">
              <span className="block text-xs">Note</span>
              <input value={note} onChange={(e) => setNote(e.target.value)}
                     placeholder="e.g. cash at the store, rest next week"
                     className="w-full border rounded px-3 py-1.5" />
            </label>
            <button type="submit" disabled={busy || !amount}
                    className="bg-brand text-white px-3 py-1.5 rounded disabled:opacity-50">
              {busy ? 'Recording…' : 'Record payment'}
            </button>
            {msg && <span className={'text-xs ' + (tone === 'err' ? 'text-red-400' : 'text-emerald-300')}>{msg}</span>}
            <p className="w-full text-xs text-slate-500">
              Part payments are fine — the money goes to the oldest cycle first and the rest stays owed.
            </p>
          </form>
        )}
      </div>
    </div>
  )
}

/** Requests filed on this rider. Recruiters see their own; admins see all,
 *  with a link to act on the open ones. */
function PersonRequests({ personId, isAdmin }: { personId: number; isAdmin: boolean }) {
  const [rows, setRows] = useState<{ id: number; direction: string; amount: number; reason: string; status: string; created_by: string; created_at: string }[]>([])
  useEffect(() => {
    let active = true
    const load = () =>
      api.get<typeof rows>('/requests?person_id=' + personId + '&limit=20')
        .then((r) => { if (active) setRows(r) }).catch(() => {})
    load()
    window.addEventListener('money-request-created', load)
    return () => { active = false; window.removeEventListener('money-request-created', load) }
  }, [personId])
  if (!rows.length) return null
  const open = rows.filter((r) => r.status === 'open').length
  return (
    <div className="panel p-4 mt-6">
      <div className="flex items-center justify-between mb-2">
        <h3 className="font-semibold">Money requests ({rows.length})</h3>
        {isAdmin && open > 0 && (
          <Link to="/requests" className="text-xs underline text-brand">{open} open — review</Link>
        )}
      </div>
      <ul className="text-sm divide-y divide-slate-100">
        {rows.map((r) => (
          <li key={r.id} className="py-1.5 flex flex-wrap gap-x-3 items-baseline">
            <span className={r.direction === 'credit' ? 'text-emerald-300' : 'text-rose-300'}>
              {r.direction === 'credit' ? 'Add' : 'Deduct'} ₹{fmt(r.amount)}
            </span>
            <span className="text-slate-500 flex-1">{r.reason}</span>
            <span className={'pill ' + (r.status === 'open' ? 'bg-amber-400/15 text-amber-200' : r.status === 'approved' ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/15 text-rose-300')}>{r.status}</span>
            <span className="text-xs text-slate-400">{r.created_by} · {r.created_at}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function AdjustmentForm({ personId, onPosted }: { personId: number; onPosted: () => void }) {
  const [amount, setAmount] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      const amt = parseFloat(amount)
      if (!amt || isNaN(amt)) throw new Error('Amount must be a non-zero number')
      const r = await api.post<{ new_balance: number }>('/ledger/adjustments',
                                                       { person_id: personId, amount: amt, reason })
      setMsg('Posted. New balance: ' + fmt(r.new_balance))
      setAmount(''); setReason(''); onPosted()
    } catch (err) { setMsg(err instanceof Error ? err.message : 'Failed') }
    finally { setBusy(false) }
  }
  return (
    <div className="panel p-4 mt-6">
      <h3 className="font-semibold mb-2">Post Manual Adjustment</h3>
      <p className="text-xs text-slate-500 mb-3">Positive = credit (reduces dues). Negative = debit (adds dues / penalty).</p>
      <form onSubmit={submit} className="flex flex-wrap gap-2 items-end">
        <label className="block text-sm">
          <span className="block text-xs">Amount</span>
          <input value={amount} onChange={(e) => setAmount(e.target.value)} type="number" step="0.01" className="border rounded px-3 py-1.5 w-36" />
        </label>
        <label className="block text-sm flex-1 min-w-[200px]">
          <span className="block text-xs">Reason *</span>
          <input value={reason} onChange={(e) => setReason(e.target.value)} className="w-full border rounded px-3 py-1.5" />
        </label>
        <button type="submit" disabled={busy || !reason || !amount}
                className="bg-brand hover:bg-brand-700 text-white px-3 py-1.5 rounded disabled:opacity-50">
          {busy ? 'Posting…' : 'Post'}
        </button>
        {msg && <span className="text-xs">{msg}</span>}
      </form>
    </div>
  )
}

function daysHeld(handover: string | null, returned: string | null): string {
  if (!handover) return '-'
  const from = new Date(handover + 'T00:00:00')
  const to = returned ? new Date(returned + 'T00:00:00') : new Date()
  const d = Math.round((to.getTime() - from.getTime()) / 86400000)
  return d >= 0 ? String(d) : '-'
}

function Stat({ label, value, bad, linkTo }:
  { label: string; value: string; bad?: boolean; linkTo?: string }) {
  const inner = (
    <p className={'text-lg font-semibold ' + (bad ? 'text-red-400' : '')
                   + (linkTo ? ' text-brand underline hover:opacity-80' : '')}>
      {value}
    </p>
  )
  return <div className="panel p-3">
    <p className="text-xs text-slate-500">{label}</p>
    {linkTo ? <Link to={linkTo}>{inner}</Link> : inner}
  </div>
}
function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return <div className="mb-6">
    <h3 className="font-semibold mb-2">{title}</h3>
    <div className="panel overflow-x-auto">{children}</div>
  </div>
}
function Th({ children, right }: { children: React.ReactNode; right?: boolean }) {
  return <th className={'px-3 py-2 font-medium text-xs ' + (right ? 'text-right' : '')}>{children}</th>
}
function Td({ children, right, className = '' }: { children: React.ReactNode; right?: boolean; className?: string }) {
  return <td className={'px-3 py-2 ' + (right ? 'text-right ' : '') + className}>{children}</td>
}

function RiderRow({
  rider, companies, isAdmin, onSaved,
}: {
  rider: RiderRow; companies: CompanyOpt[]; isAdmin: boolean; onSaved: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [confirmDel, setConfirmDel] = useState(false)
  const initial = () => ({
    new_rider_id: rider.rider_id,
    new_company: rider.company,
    name: rider.name ?? '',
    hub: rider.hub ?? '',
    vehicle: rider.vehicle ?? '',
    account_no: rider.account_no ?? '', mob_no: rider.mob_no ?? '',
    ifsc: rider.ifsc ?? '',
  })
  const [form, setForm] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  function reset() { setForm(initial()); setErr(null); setEditing(false) }

  /** Switch this rider id off (or back on).
   *
   * A person keeps an id at every company they have ever worked for, and the
   * payout engine charges EV rent to anybody holding a vehicle who still has
   * an ACTIVE id at the company being processed — see the absent-rider loop
   * in domain/engine.py. So a rider who did one week at Jiffy in March and
   * has been on Myntra ever since shows up owing a week's rent every time
   * Jiffy runs. Switching the Jiffy id off is the fix, and it is reversible:
   * the id, its transactions and its arrears all stay put.
   */
  async function toggleActive() {
    setBusy(true); setErr(null)
    try {
      await api.patch(
        '/riders/' + encodeURIComponent(rider.rider_id) +
        '?company=' + encodeURIComponent(rider.company),
        { is_active: !rider.is_active },
      )
      onSaved()
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed')
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    setBusy(true); setErr(null)
    try {
      await api.delete(
        '/riders/' + encodeURIComponent(rider.rider_id) +
        '?company=' + encodeURIComponent(rider.company),
      )
      onSaved()
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Delete failed')
      setBusy(false); setConfirmDel(false)
    }
  }

  async function save() {
    setBusy(true); setErr(null)
    try {
      // Edge case: the existing row has no rider_id (placeholder situation).
      // PATCH /riders/{rider_id} won't match an empty path segment, so use
      // /riders/rename-rider-id to set the rider_id first, then PATCH the rest.
      let currentRid = rider.rider_id
      if (!currentRid && form.new_rider_id) {
        await api.post('/riders/rename-rider-id', {
          person_id: rider.person_id,
          company: rider.company,
          new_rider_id: form.new_rider_id,
          current_rider_id: '',
        })
        currentRid = form.new_rider_id
      }
      if (!currentRid) {
        throw new Error('Type a Rider ID before saving (or leave blank to auto-assign elsewhere).')
      }
      const url = '/riders/' + encodeURIComponent(currentRid) +
                  '?company=' + encodeURIComponent(rider.company)
      const body: Record<string, string | undefined> = {
        name: form.name, hub: form.hub, vehicle: form.vehicle,
        account_no: form.account_no, ifsc: form.ifsc, mob_no: form.mob_no,
      }
      if (form.new_rider_id && form.new_rider_id !== currentRid)
        body.new_rider_id = form.new_rider_id
      if (form.new_company && form.new_company !== rider.company)
        body.new_company = form.new_company
      await api.patch(url, body)
      setEditing(false); onSaved()
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed')
    } finally {
      setBusy(false)
    }
  }

  if (!editing) {
    return (
      <tr className="border-t">
        <Td>{rider.rider_id}</Td>
        <Td>
          {rider.company}
          {isZomato(rider.company) && <ZomatoIdType rider={rider} canEdit={isAdmin} onSaved={onSaved} />}
        </Td>
        <Td>{rider.name}</Td>
        <Td>{rider.hub ?? '-'}</Td>
        <Td>{rider.vehicle ?? '-'}</Td>
        <Td>{rider.account_no ?? '-'}</Td>
        <Td>{rider.ifsc ?? '-'}</Td>
        <Td>{rider.mob_no ?? '-'}</Td>
        <Td>
          {rider.is_active
            ? <span className="text-emerald-300">yes</span>
            : <span className="text-slate-500" title="No rent is charged at this company for this id">off</span>}
        </Td>
        {isAdmin && (
          <Td>
            {confirmDel ? (
              <span className="text-xs whitespace-nowrap">
                <span className="text-red-300 mr-1.5">Delete {rider.rider_id}?</span>
                <button onClick={remove} disabled={busy}
                        className="text-red-300 underline hover:opacity-80 mr-1.5 disabled:opacity-50">
                  {busy ? '…' : 'Yes, delete'}
                </button>
                <button onClick={() => setConfirmDel(false)} disabled={busy}
                        className="text-slate-400 underline hover:opacity-80">
                  Cancel
                </button>
                {err && <span className="block text-red-400 mt-0.5">{err}</span>}
              </span>
            ) : (
              <span className="text-xs whitespace-nowrap">
                <button onClick={() => setEditing(true)}
                        className="text-brand underline hover:opacity-80 mr-2">
                  Edit
                </button>
                <button onClick={toggleActive} disabled={busy}
                        title={rider.is_active
                          ? 'Stop charging EV rent at this company for this id'
                          : 'Charge and pay at this company again'}
                        className="text-brand underline hover:opacity-80 mr-2 disabled:opacity-50">
                  {busy ? '…' : rider.is_active ? 'Switch off' : 'Switch on'}
                </button>
                <button onClick={() => setConfirmDel(true)}
                        className="text-red-400/70 underline hover:text-red-300">
                  Delete
                </button>
              </span>
            )}
          </Td>
        )}
      </tr>
    )
  }
  return (
    <tr className="border-t bg-amber-500/10">
      <Td><Cell v={form.new_rider_id}
                on={(v) => setForm({ ...form, new_rider_id: v })} /></Td>
      <Td>
        <select value={form.new_company}
                onChange={(e) => setForm({ ...form, new_company: e.target.value })}
                className="border rounded px-1 py-0.5 text-xs">
          {companies.map((c) =>
            <option key={c.company_name} value={c.company_name}>{c.company_name}</option>)}
        </select>
      </Td>
      <Td><Cell v={form.name} on={(v) => setForm({ ...form, name: v })} /></Td>
      <Td><Cell v={form.hub} on={(v) => setForm({ ...form, hub: v })} /></Td>
      <Td>
        <select value={form.vehicle}
                onChange={(e) => setForm({ ...form, vehicle: e.target.value })}
                className="border rounded px-1 py-0.5 text-xs">
          {['', 'EV', 'BIKE', 'OTHER'].map((o) =>
            <option key={o} value={o}>{o || '-'}</option>)}
        </select>
      </Td>
      <Td><Cell v={form.account_no} on={(v) => setForm({ ...form, account_no: v })} /></Td>
      <Td><Cell v={form.ifsc}
                on={(v) => setForm({ ...form, ifsc: v.toUpperCase() })}
                placeholder="auto-CAPS" /></Td>
      <Td><Cell v={form.mob_no} on={(v) => setForm({ ...form, mob_no: v })} /></Td>
      <Td>{rider.is_active ? 'yes' : 'no'}</Td>
      <Td>
        <div className="flex flex-col gap-1">
          <button onClick={save} disabled={busy}
                  className="text-xs bg-brand text-white px-2 py-0.5 rounded disabled:opacity-50">
            {busy ? '…' : 'Save'}
          </button>
          <button onClick={reset} disabled={busy}
                  className="text-xs text-slate-600 underline">Cancel</button>
          {err && <span className="text-xs text-red-400">{err}</span>}
        </div>
      </Td>
    </tr>
  )
}

function AddAtAnotherCompanyCard({
  personId, displayName, existingRiders, companies, onAdded,
}: {
  personId: number; displayName: string; existingRiders: PersonOut['riders'];
  companies: CompanyOpt[]; onAdded: () => void
}) {
  const [open, setOpen] = useState(false)
  // Show every active company — a rider can legitimately have a second
  // rider_id at a company they're already on (split worker codes, replaced ID,
  // etc.). The (rider_id, company) PK on rider_master still prevents duplicates.
  const allCompanies = companies.map((c) => c.company_name)
  const usedSet = new Set(existingRiders.map((r) => r.company))
  // The person's details travel with them: prefill bank account, IFSC and
  // phone from the row they already have (the server does the same for
  // anything left blank), and say where they came from.
  const source = existingRiders.find((r) => r.is_active) ?? existingRiders[0]
  const empty = {
    company: '', rider_id: '',
    hub: source?.hub ?? '', vehicle: '',
    account_no: source?.account_no ?? '', ifsc: source?.ifsc ?? '', mob_no: source?.mob_no ?? '',
  }
  const [form, setForm] = useState(empty)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [tone, setTone] = useState<'ok' | 'err'>('ok')
  const prefilled = source && (source.account_no || source.ifsc || source.mob_no)
    ? [source.mob_no && 'phone', source.account_no && 'account', source.ifsc && 'IFSC'].filter(Boolean).join(', ')
    : ''

  async function submit(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      const r = await api.post<{ rider_id: string; copied_from: { from: string; fields: string[] } | null }>('/riders', {
        ...form,
        ...parseCompanyChoice(form.company),
        name: displayName,
        person_id: personId,
      })
      const copied = r.copied_from
        ? ` · ${r.copied_from.fields.map((f) => ({ account_no: 'account', ifsc: 'IFSC', mob_no: 'phone' }[f] ?? f)).join(', ')} copied from ${r.copied_from.from}`
        : ''
      setTone('ok'); setMsg(`Added at ${form.company} (rider_id=${r.rider_id})${copied}`)
      setForm({ ...empty, company: '' })
      onAdded()
    } catch (err) {
      setTone('err'); setMsg(err instanceof Error ? err.message : 'Failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="panel p-4 mb-6">
      <div className="flex items-center justify-between">
        <h3 className="font-semibold">Add to another company</h3>
        <button onClick={() => setOpen(!open)}
                className="text-sm text-brand underline">{open ? 'Close' : 'Open'}</button>
      </div>
      {open && (
        <form onSubmit={submit} className="grid grid-cols-2 gap-2 mt-3 text-sm">
          <label className="block">
            <span className="block text-xs text-slate-600">Company *</span>
            <select value={form.company}
                    onChange={(e) => setForm({ ...form, company: e.target.value })}
                    className="w-full border rounded px-2 py-1">
              <option value="">(pick one)</option>
              {companyChoices(allCompanies).map((c) => (
                <option key={c} value={c}>
                  {c}{usedSet.has(parseCompanyChoice(c).company) ? ' — already added (new rider_id will create a second row)' : ''}
                </option>
              ))}
            </select>
          </label>
          <Field label="Rider ID (optional)" v={form.rider_id}
                 on={(v) => setForm({ ...form, rider_id: v })} />
          <Field label="Hub" v={form.hub} on={(v) => setForm({ ...form, hub: v })} />
          <FieldSelect label="Vehicle" v={form.vehicle}
                       on={(v) => setForm({ ...form, vehicle: v })}
                       options={['', 'EV', 'BIKE', 'OTHER']} />
          <Field label="Account #" v={form.account_no}
                 on={(v) => setForm({ ...form, account_no: v })} />
          <Field label="IFSC" v={form.ifsc}
                 on={(v) => setForm({ ...form, ifsc: v.toUpperCase() })} />
          <Field label="Phone" v={form.mob_no}
                 on={(v) => setForm({ ...form, mob_no: v })} />
          {prefilled && source && (
            <p className="col-span-2 text-xs text-slate-500 -mt-1">
              {prefilled} filled in from {source.rider_id}@{source.company} — edit if this company uses different details.
            </p>
          )}
          <div className="col-span-2 flex gap-2 items-center mt-1">
            <button type="submit" disabled={busy || !form.company}
                    className="bg-brand hover:bg-brand-700 text-white px-3 py-1.5 rounded disabled:opacity-50">
              {busy ? '…' : 'Add'}
            </button>
            {msg && <span className={'text-xs ' + (tone === 'err' ? 'text-red-400' : 'text-emerald-300')}>{msg}</span>}
          </div>
          {form.company && usedSet.has(parseCompanyChoice(form.company).company) && (
            <p className="col-span-2 text-xs text-amber-300">
              This person already has a rider_id at {form.company}. Type a
              different rider_id below to add a second one — leaving it blank
              will fail because the placeholder collides with the existing row.
            </p>
          )}
        </form>
      )}
    </div>
  )
}

function Field({ label, v, on }: { label: string; v: string; on: (v: string) => void }) {
  return <label className="block">
    <span className="block text-xs text-slate-600">{label}</span>
    <input value={v} onChange={(e) => on(e.target.value)}
           className="w-full border rounded px-2 py-1" />
  </label>
}
function FieldSelect({ label, v, on, options }:
  { label: string; v: string; on: (v: string) => void; options: string[] }) {
  return <label className="block">
    <span className="block text-xs text-slate-600">{label}</span>
    <select value={v} onChange={(e) => on(e.target.value)}
            className="w-full border rounded px-2 py-1">
      {options.map((o) => <option key={o} value={o}>{o || '(none)'}</option>)}
    </select>
  </label>
}

function SplitPersonModal({ person, onClose, onSplit }:
  { person: PersonOut; onClose: () => void; onSplit: (newPersonId: number) => void }) {
  const [moveSet, setMoveSet] = useState<Set<string>>(new Set())
  const [newName, setNewName] = useState(person.display_name + ' (split)')
  const [moveOpenEv, setMoveOpenEv] = useState(false)
  const [balFrac, setBalFrac] = useState(0)
  const [arrFrac, setArrFrac] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const keyOf = (r: { rider_id: string; company: string }) => r.rider_id + '|' + r.company
  const stayCount = person.riders.length - moveSet.size
  const canSubmit = moveSet.size > 0 && stayCount > 0 && newName.trim().length > 0

  async function submit() {
    setBusy(true); setError(null)
    try {
      const rider_ids = person.riders
        .filter((r) => moveSet.has(keyOf(r)))
        .map((r) => ({ rider_id: r.rider_id, company: r.company }))
      const r = await api.post<{ new_person_id: number }>(
        '/persons/' + person.person_id + '/split',
        {
          rider_ids,
          new_display_name: newName.trim(),
          transfer_open_ev: moveOpenEv,
          transfer_balance_fraction: balFrac,
          transfer_arrears_fraction: arrFrac,
        },
      )
      onSplit(r.new_person_id)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 bg-black/60 backdrop-blur-[2px] flex items-center justify-center p-4 z-50">
      <div className="panel-pop w-full max-w-2xl max-h-[90vh] flex flex-col">
        <div className="px-5 py-3 border-b flex items-center justify-between">
          <div>
            <h3 className="font-semibold">Split {person.display_name} into two people</h3>
            <p className="text-xs text-slate-500">
              Pick the rider IDs that should move to a new person. Their
              transactions and COD holds follow automatically.
            </p>
          </div>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-700">✕</button>
        </div>
        <div className="px-5 py-3 overflow-y-auto space-y-3">
          <table className="w-full text-xs">
            <thead className="bg-slate-50 text-left">
              <tr>
                <th className="px-2 py-1">Move?</th>
                <th className="px-2 py-1">Rider ID</th>
                <th className="px-2 py-1">Company</th>
                <th className="px-2 py-1">Name</th>
                <th className="px-2 py-1">Hub</th>
                <th className="px-2 py-1">Account</th>
              </tr>
            </thead>
            <tbody>
              {person.riders.map((r) => {
                const k = keyOf(r)
                return (
                  <tr key={k} className={'border-t ' + (moveSet.has(k) ? 'bg-amber-500/10' : '')}>
                    <td className="px-2 py-1">
                      <input type="checkbox" checked={moveSet.has(k)}
                             onChange={(e) => {
                               const s = new Set(moveSet)
                               if (e.target.checked) s.add(k); else s.delete(k)
                               setMoveSet(s)
                             }} />
                    </td>
                    <td className="px-2 py-1">{r.rider_id}</td>
                    <td className="px-2 py-1">{r.company}</td>
                    <td className="px-2 py-1">{r.name}</td>
                    <td className="px-2 py-1">{r.hub ?? '-'}</td>
                    <td className="px-2 py-1">{r.account_no ?? '-'}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          <p className="text-xs text-slate-500">
            Moving {moveSet.size}; keeping {stayCount} on {person.display_name}.
          </p>

          <div className="border-t pt-3 space-y-2">
            <label className="block text-sm">
              <span className="block text-xs text-slate-600">New person's display name</span>
              <input value={newName} onChange={(e) => setNewName(e.target.value)}
                     className="w-full border rounded px-2 py-1" />
            </label>
            {person.ev && (
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={moveOpenEv}
                       onChange={(e) => setMoveOpenEv(e.target.checked)} />
                Move the open EV ({person.ev.ev_id}) to the new person
              </label>
            )}
            <div className="grid grid-cols-2 gap-2 text-sm">
              <label className="block">
                <span className="block text-xs text-slate-600">Transfer balance (fraction 0–1)</span>
                <input type="number" step="0.05" min="0" max="1"
                       value={balFrac}
                       onChange={(e) => setBalFrac(parseFloat(e.target.value) || 0)}
                       className="w-full border rounded px-2 py-1" />
              </label>
              <label className="block">
                <span className="block text-xs text-slate-600">Transfer arrears (fraction 0–1)</span>
                <input type="number" step="0.05" min="0" max="1"
                       value={arrFrac}
                       onChange={(e) => setArrFrac(parseFloat(e.target.value) || 0)}
                       className="w-full border rounded px-2 py-1" />
              </label>
            </div>
            <p className="text-xs text-slate-500">
              0 = the source keeps everything. 1 = it all moves to the new person.
              Useful when the two halves were never the same human and the
              ledger needs to follow one of them.
            </p>
          </div>

          {error && <p className="text-red-400 text-xs">{error}</p>}
        </div>
        <div className="px-5 py-3 border-t flex justify-end gap-2">
          <button onClick={onClose} disabled={busy}
                  className="text-sm px-3 py-1.5 rounded bg-slate-200 hover:bg-slate-300">Cancel</button>
          <button onClick={submit} disabled={!canSubmit || busy}
                  className="text-sm px-3 py-1.5 rounded bg-brand text-white hover:bg-brand-700 disabled:opacity-50">
            {busy ? 'Splitting…' : 'Create new person'}
          </button>
        </div>
      </div>
    </div>
  )
}

function Cell({ v, on, placeholder }: { v: string; on: (v: string) => void; placeholder?: string }) {
  return <input value={v} onChange={(e) => on(e.target.value)} placeholder={placeholder}
                className="border rounded px-1 py-0.5 text-xs w-full" />
}

function TxnRow({ t, isCreator, onChanged }:
  { t: TransactionOut; isCreator: boolean; onChanged: () => void }) {
  const [editing, setEditing] = useState(false)
  const [amount, setAmount] = useState(t.amount.toString())
  const [remarks, setRemarks] = useState(t.remarks ?? '')
  const [busy, setBusy] = useState(false)

  const [err, setErr] = useState<string | null>(null)

  async function save() {
    const amt = parseFloat(amount)
    if (!Number.isFinite(amt)) { setErr('Amount must be a number.'); return }
    setBusy(true); setErr(null)
    try {
      await api.patch('/creator/transactions/' + t.id, { amount: amt, remarks })
      setEditing(false); onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed')   // was: try/finally with no catch
    } finally { setBusy(false) }
  }
  async function voidIt() {
    if (!confirm('Void transaction #' + t.id + '? Balance will be recomputed.')) return
    setBusy(true); setErr(null)
    try {
      await api.delete('/creator/transactions/' + t.id)
      onChanged()
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed')
    } finally { setBusy(false) }
  }

  if (editing) {
    return (
      <tr className="border-t bg-amber-500/10">
        <Td>{t.id}</Td>
        <Td className="text-xs">{t.cycle_start} → {t.cycle_end}</Td>
        <Td><span className={'text-xs px-1.5 py-0.5 rounded ' + (EVENT_COLOR[t.event_type] ?? 'bg-slate-100')}>{t.event_type}</span></Td>
        <Td className="text-xs">{(t.rider_id || '-') + ' / ' + (t.company || '-')}</Td>
        <Td right>
          <input type="number" step="0.01" value={amount}
                 onChange={(e) => setAmount(e.target.value)}
                 className="border rounded px-1 py-0.5 text-xs w-24 text-right" />
        </Td>
        <Td right>{fmt(t.balance_after)}</Td>
        <Td>{t.days ?? '-'}</Td>
        <Td>
          <input value={remarks} onChange={(e) => setRemarks(e.target.value)}
                 className="border rounded px-1 py-0.5 text-xs w-full" />
        </Td>
        <Td>
          <div className="flex flex-col gap-1">
            <button onClick={save} disabled={busy}
                    className="text-xs bg-purple-600 text-white px-2 py-0.5 rounded">
              Save
            </button>
            <button onClick={() => setEditing(false)} disabled={busy}
                    className="text-xs text-slate-600 underline">Cancel</button>
            {err && <span role="alert" className="text-[11px] text-rose-400">{err}</span>}
          </div>
        </Td>
      </tr>
    )
  }
  if (err) {
    // Void failed on the non-editing row: surface it inline instead of an alert().
    return (
      <tr className="border-t">
        <td colSpan={9} className="px-3 py-2 text-xs text-rose-400" role="alert">
          #{t.id}: {err} <button className="underline ml-2" onClick={() => setErr(null)}>dismiss</button>
        </td>
      </tr>
    )
  }
  return (
    <tr className="border-t">
      <Td>{t.id}</Td>
      <Td className="text-xs">{t.cycle_start} → {t.cycle_end}</Td>
      <Td><span className={'text-xs px-1.5 py-0.5 rounded ' + (EVENT_COLOR[t.event_type] ?? 'bg-slate-100')}>{t.event_type}</span></Td>
      <Td className="text-xs">{(t.rider_id || '-') + ' / ' + (t.company || '-')}</Td>
      <Td right>{fmt(t.amount)}</Td>
      <Td right>{fmt(t.balance_after)}</Td>
      <Td>{t.days ?? '-'}</Td>
      <Td className="text-xs">{t.remarks ?? ''}</Td>
      {isCreator && (
        <Td>
          <div className="flex gap-2">
            <button onClick={() => setEditing(true)}
                    className="text-xs text-purple-300 underline">edit</button>
            <button onClick={voidIt}
                    className="text-xs text-red-400 underline">void</button>
          </div>
        </Td>
      )}
    </tr>
  )
}

export function DangerZone({ kind, label, deletePath, onDeleted }:
  { kind: string; label: string; deletePath: string; onDeleted: () => void }) {
  const [confirmText, setConfirmText] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  async function go() {
    if (confirmText !== 'DELETE') return
    if (!confirm(`Hard delete this ${kind} (${label})? Irreversible.`)) return
    setBusy(true); setErr(null)
    try {
      // deletePath is given as a full "/api/..." path by callers.
      await api.delete(deletePath.replace(/^\/api/, ''))
      onDeleted()
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed')
    } finally { setBusy(false) }
  }
  return (
    <div className="mt-8 bg-red-500/10 border border-red-400/30 rounded-lg p-4">
      <h3 className="font-semibold text-red-300 text-sm mb-2">Danger Zone — Creator only</h3>
      <p className="text-xs text-red-300 mb-3">
        Hard-delete this {kind}. Cascades through every ledger row and balance.
        Type <code className="bg-panel px-1 rounded">DELETE</code> below to confirm.
      </p>
      <div className="flex flex-wrap gap-2 items-center">
        <input value={confirmText} onChange={(e) => setConfirmText(e.target.value)}
               placeholder="type DELETE to enable"
               className="border rounded px-2 py-1 text-sm" />
        <button onClick={go} disabled={busy || confirmText !== 'DELETE'}
                className="bg-red-600 hover:bg-red-500 text-white text-sm px-3 py-1.5 rounded disabled:opacity-50">
          {busy ? '…' : `Hard delete ${kind}`}
        </button>
        {err && <span className="text-xs text-red-300">{err}</span>}
      </div>
    </div>
  )
}
