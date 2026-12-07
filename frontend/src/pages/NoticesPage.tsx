import { FormEvent, useEffect, useMemo, useRef, useState } from 'react'
import { Navigate } from 'react-router-dom'
import { api } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useApi } from '../hooks/useApi'
import { Spinner } from '../components/Spinner'
import { useUrlString } from '../state/useUrlState'
import { todayISO } from '../lib/dates'

/** Notices for the field — what recruiters see in the app's Notices screen.
 *
 *  Gaps: "this company / store needs N riders", to the recruiters of that zone.
 *  The fill count moves on its own as riders are onboarded there.
 *  Rate cards: what a company (or one store) pays, as lines plus notes and,
 *  optionally, the company's own card as a picture or PDF. Posting a new card
 *  is a new version from its effective date; the old one stays on record. */

type Company = { company_name: string; is_active: boolean }
type Hub = { company: string; hub: string; zone: string | null }
type Gap = {
  id: number; company: string; hub: string | null; zone: string; riders_needed: number
  filled: number; remaining: number; joining_bonus: number | null; note: string | null
  closes_on: string | null; state: 'open' | 'filled' | 'expired' | 'closed'; created_at: string; created_by: string | null
}
type Line = { label: string; amount: number | null; unit: string | null; note: string | null }
type Card = {
  id: number; company: string; hub: string | null; effective_from: string; lines: Line[]
  notes: string | null; has_file: boolean; file_name: string | null; created_at: string; created_by: string | null
}

const STATE_TONE: Record<Gap['state'], string> = {
  open: 'text-emerald-300', filled: 'text-sky-300', expired: 'text-slate-500', closed: 'text-slate-500',
}
const rupees = (n: number | null | undefined) =>
  n == null ? '' : '₹' + n.toLocaleString(undefined, { maximumFractionDigits: 2 })

export function NoticesPage() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin' || user?.role === 'creator'
  const [tab, setTab] = useUrlString('tab', 'gaps')
  const companies = useApi<Company[]>('/companies')
  const hubs = useApi<Hub[]>('/hubs')
  if (!isAdmin) return <Navigate to="/" replace />
  const cos = (companies.data ?? []).filter((c) => c.is_active).map((c) => c.company_name).sort()
  const hubsOf = (co: string) => (hubs.data ?? []).filter((h) => h.company === co).sort((a, b) => a.hub.localeCompare(b.hub))

  return (
    <div className="max-w-6xl mx-auto">
      <h1 className="text-2xl font-bold mb-1">Gaps &amp; rate cards</h1>
      <p className="text-slate-500 text-sm mb-5">
        What recruiters see under <b>Notices</b> in the app. Gaps go to the recruiters of that zone; rate cards to everyone.
      </p>
      <div className="flex gap-2 mb-5">
        {([['gaps', 'Rider gaps'], ['cards', 'Rate cards']] as const).map(([k, label]) => (
          <button key={k} onClick={() => setTab(k)}
                  className={'text-sm px-3 py-1.5 rounded ' + (tab === k ? 'bg-brand text-white' : 'bg-slate-200 hover:bg-slate-300')}>
            {label}
          </button>
        ))}
      </div>
      {tab === 'gaps'
        ? <GapsTab companies={cos} hubsOf={hubsOf} />
        : <CardsTab companies={cos} hubsOf={hubsOf} />}
    </div>
  )
}

// ── gaps ─────────────────────────────────────────────────────────────────────

function GapsTab({ companies, hubsOf }: { companies: string[]; hubsOf: (c: string) => Hub[] }) {
  const gaps = useApi<Gap[]>('/notices/vacancies')
  const [showOld, setShowOld] = useState(false)
  const [company, setCompany] = useState('')
  const [hub, setHub] = useState('')
  const [zone, setZone] = useState('')
  const [needed, setNeeded] = useState('')
  const [bonus, setBonus] = useState('')
  const [note, setNote] = useState('')
  const [closes, setCloses] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const storeZone = hubsOf(company).find((h) => h.hub === hub)?.zone ?? null

  async function post(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      await api.post('/notices/vacancies', {
        company, hub: hub || undefined, zone: zone || undefined, riders_needed: Number(needed),
        joining_bonus: bonus ? Number(bonus) : undefined, note: note.trim() || undefined, closes_on: closes || undefined,
      })
      setMsg({ ok: true, text: `Posted: ${company}${hub ? ' · ' + hub : ''} needs ${needed}.` })
      setNeeded(''); setBonus(''); setNote(''); setCloses('')
      gaps.reload()
    } catch (err) { setMsg({ ok: false, text: err instanceof Error ? err.message : 'Failed' }) }
    finally { setBusy(false) }
  }

  async function patch(g: Gap, body: Record<string, unknown>) {
    try { await api.patch(`/notices/vacancies/${g.id}`, body); gaps.reload() }
    catch (err) { window.alert(err instanceof Error ? err.message : 'Failed') }
  }

  const list = (gaps.data ?? []).filter((g) => showOld || g.state === 'open' || g.state === 'filled')

  return (
    <>
      <form onSubmit={post} className="panel p-4 mb-6 grid grid-cols-2 md:grid-cols-6 gap-3 items-end text-sm">
        <label className="md:col-span-2">
          <span className="block text-xs text-slate-500">Company *</span>
          <select value={company} onChange={(e) => { setCompany(e.target.value); setHub('') }} className="w-full border rounded px-2 py-1.5" required>
            <option value="">Pick…</option>
            {companies.map((c) => <option key={c}>{c}</option>)}
          </select>
        </label>
        <label className="md:col-span-2">
          <span className="block text-xs text-slate-500">Store / hub</span>
          <select value={hub} onChange={(e) => setHub(e.target.value)} className="w-full border rounded px-2 py-1.5" disabled={!company}>
            <option value="">{hubsOf(company).length ? 'Any store (whole company)' : 'No stores — whole company'}</option>
            {hubsOf(company).map((h) => <option key={h.hub} value={h.hub}>{h.hub}{h.zone ? ` (${h.zone})` : ''}</option>)}
          </select>
        </label>
        <label>
          <span className="block text-xs text-slate-500">Zone {hub && storeZone ? '' : '*'}</span>
          {hub && storeZone
            ? <span className="block py-1.5">{storeZone} <span className="text-xs text-slate-500">(from the store)</span></span>
            : (
              <select value={zone} onChange={(e) => setZone(e.target.value)} className="w-full border rounded px-2 py-1.5" required={!hub}>
                <option value="">Pick…</option>
                {['North', 'South', 'Misc', 'All'].map((z) => <option key={z}>{z}</option>)}
              </select>
            )}
        </label>
        <label>
          <span className="block text-xs text-slate-500">Riders needed *</span>
          <input type="number" min={1} value={needed} onChange={(e) => setNeeded(e.target.value)} className="w-full border rounded px-2 py-1.5" required />
        </label>
        <label>
          <span className="block text-xs text-slate-500">Joining bonus ₹ (optional)</span>
          <input type="number" min={0} value={bonus} onChange={(e) => setBonus(e.target.value)} className="w-full border rounded px-2 py-1.5" />
        </label>
        <label>
          <span className="block text-xs text-slate-500">Closes on (optional)</span>
          <input type="date" min={todayISO()} value={closes} onChange={(e) => setCloses(e.target.value)} className="w-full border rounded px-2 py-1.5" />
        </label>
        <label className="md:col-span-3">
          <span className="block text-xs text-slate-500">Note (optional)</span>
          <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={300} placeholder="e.g. night shift, EV riders preferred"
                 className="w-full border rounded px-2 py-1.5" />
        </label>
        <button type="submit" disabled={busy} className="bg-brand text-white px-3 py-1.5 rounded disabled:opacity-50">
          {busy ? 'Posting…' : 'Post gap'}
        </button>
        {msg && <p className={'col-span-full text-xs ' + (msg.ok ? 'text-emerald-300' : 'text-red-400')}>{msg.text}</p>}
      </form>

      <div className="flex items-center justify-between mb-2">
        <h3 className="font-semibold">Posted gaps</h3>
        <label className="text-xs text-slate-500"><input type="checkbox" checked={showOld} onChange={(e) => setShowOld(e.target.checked)} /> show closed &amp; expired</label>
      </div>
      {gaps.loading && !gaps.data ? <Spinner /> : !list.length ? (
        <p className="text-sm text-slate-500">No gaps posted.</p>
      ) : (
        <div className="panel overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-slate-100 text-left text-xs">
              <tr>
                <th className="px-3 py-2">Company · store</th><th className="px-3 py-2">Zone</th>
                <th className="px-3 py-2">Filled</th><th className="px-3 py-2">Bonus</th>
                <th className="px-3 py-2">Note</th><th className="px-3 py-2">Posted</th><th className="px-3 py-2">State</th><th />
              </tr>
            </thead>
            <tbody>
              {list.map((g) => (
                <tr key={g.id} className="border-t">
                  <td className="px-3 py-2 font-medium">{g.company}{g.hub ? ` · ${g.hub}` : ''}</td>
                  <td className="px-3 py-2">{g.zone}</td>
                  <td className="px-3 py-2 min-w-[9rem]">
                    <div className="text-xs">{g.filled} of {g.riders_needed}{g.remaining ? ` · ${g.remaining} more` : ''}</div>
                    <div className="h-1.5 bg-slate-700/40 rounded mt-1">
                      <div className="h-1.5 bg-emerald-500 rounded" style={{ width: `${Math.round((100 * g.filled) / g.riders_needed)}%` }} />
                    </div>
                  </td>
                  <td className="px-3 py-2">{rupees(g.joining_bonus)}</td>
                  <td className="px-3 py-2 text-xs text-slate-400">{g.note}{g.closes_on ? ` · closes ${g.closes_on}` : ''}</td>
                  <td className="px-3 py-2 text-xs text-slate-500">{g.created_at.slice(0, 10)}</td>
                  <td className={'px-3 py-2 text-xs ' + STATE_TONE[g.state]}>{g.state}</td>
                  <td className="px-3 py-2 text-xs whitespace-nowrap">
                    <button className="text-brand underline mr-2" onClick={() => {
                      const v = window.prompt('Riders needed', String(g.riders_needed))
                      if (v && Number(v) > 0) void patch(g, { riders_needed: Number(v) })
                    }}>Edit</button>
                    {g.state === 'closed'
                      ? <button className="text-brand underline" onClick={() => void patch(g, { status: 'open' })}>Reopen</button>
                      : <button className="text-red-400/80 underline" onClick={() => void patch(g, { status: 'closed' })}>Close</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  )
}

// ── rate cards ───────────────────────────────────────────────────────────────

const blankLine = (): Line => ({ label: '', amount: null, unit: 'per order', note: null })

function CardsTab({ companies, hubsOf }: { companies: string[]; hubsOf: (c: string) => Hub[] }) {
  const [history, setHistory] = useState(false)
  const cards = useApi<Card[]>(`/notices/rate-cards${history ? '?history=1' : ''}`, [history])
  const [company, setCompany] = useState('')
  const [hub, setHub] = useState('')
  const [eff, setEff] = useState(todayISO())
  const [lines, setLines] = useState<Line[]>([blankLine()])
  const [notes, setNotes] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  // Picking a company/store that already has a card starts from that card.
  const current = useMemo(
    () => (cards.data ?? []).find((c) => c.company === company && (c.hub ?? '') === hub),
    [cards.data, company, hub],
  )
  // Keyed on the card id, so a live refetch of the list doesn't wipe edits in progress.
  const currentRef = useRef(current)
  currentRef.current = current
  const currentId = current?.id ?? null
  useEffect(() => {
    const c = currentRef.current
    if (c) { setLines(c.lines.length ? c.lines.map((l) => ({ ...l })) : [blankLine()]); setNotes(c.notes ?? '') }
    else { setLines([blankLine()]); setNotes('') }
  }, [currentId, company, hub])

  const setLine = (i: number, patch: Partial<Line>) => setLines(lines.map((l, j) => (j === i ? { ...l, ...patch } : l)))

  async function post(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      const body = {
        company, hub: hub || undefined, effective_from: eff,
        lines: lines.filter((l) => l.label.trim()).map((l) => ({ ...l, amount: l.amount === null || Number.isNaN(l.amount) ? null : l.amount })),
        notes: notes.trim() || undefined,
      }
      const c = await api.post<Card>('/notices/rate-cards', body)
      if (file) {
        const fd = new FormData(); fd.set('file', file)
        await api.postForm(`/notices/rate-cards/${c.id}/file`, fd)
      }
      setMsg({ ok: true, text: `Saved ${company}${hub ? ' · ' + hub : ''}, in force from ${eff}.` })
      setFile(null); if (fileRef.current) fileRef.current.value = ''
      cards.reload()
    } catch (err) { setMsg({ ok: false, text: err instanceof Error ? err.message : 'Failed' }) }
    finally { setBusy(false) }
  }

  return (
    <>
      <form onSubmit={post} className="panel p-4 mb-6 text-sm">
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 items-end mb-3">
          <label>
            <span className="block text-xs text-slate-500">Company *</span>
            <select value={company} onChange={(e) => { setCompany(e.target.value); setHub('') }} className="w-full border rounded px-2 py-1.5" required>
              <option value="">Pick…</option>
              {companies.map((c) => <option key={c}>{c}</option>)}
            </select>
          </label>
          <label>
            <span className="block text-xs text-slate-500">Store (only if it pays differently)</span>
            <select value={hub} onChange={(e) => setHub(e.target.value)} className="w-full border rounded px-2 py-1.5" disabled={!company}>
              <option value="">Whole company</option>
              {hubsOf(company).map((h) => <option key={h.hub} value={h.hub}>{h.hub}</option>)}
            </select>
          </label>
          <label>
            <span className="block text-xs text-slate-500">In force from</span>
            <input type="date" value={eff} onChange={(e) => setEff(e.target.value)} className="w-full border rounded px-2 py-1.5" required />
          </label>
          <div className="text-xs text-slate-500">{current ? `Editing a copy of the card from ${current.effective_from}. Saving posts a new version.` : company ? 'No card yet for this one.' : ''}</div>
        </div>

        <table className="w-full text-sm mb-2">
          <thead className="text-left text-xs text-slate-500">
            <tr><th className="py-1 pr-2">What</th><th className="pr-2 w-28">₹</th><th className="pr-2 w-36">Per</th><th className="pr-2">Condition / note</th><th className="w-8" /></tr>
          </thead>
          <tbody>
            {lines.map((l, i) => (
              <tr key={i}>
                <td className="pr-2 py-1"><input value={l.label} onChange={(e) => setLine(i, { label: e.target.value })} placeholder="Per order / Weekly incentive / Rain bonus" className="w-full border rounded px-2 py-1" /></td>
                <td className="pr-2"><input type="number" min={0} step="0.5" value={l.amount ?? ''} onChange={(e) => setLine(i, { amount: e.target.value === '' ? null : Number(e.target.value) })} className="w-full border rounded px-2 py-1" /></td>
                <td className="pr-2">
                  <input list="rate-units" value={l.unit ?? ''} onChange={(e) => setLine(i, { unit: e.target.value || null })} className="w-full border rounded px-2 py-1" />
                </td>
                <td className="pr-2"><input value={l.note ?? ''} onChange={(e) => setLine(i, { note: e.target.value || null })} placeholder="e.g. at 150+ orders a week" className="w-full border rounded px-2 py-1" /></td>
                <td><button type="button" onClick={() => setLines(lines.length > 1 ? lines.filter((_, j) => j !== i) : [blankLine()])} className="text-slate-500 hover:text-red-400" title="Remove line">✕</button></td>
              </tr>
            ))}
          </tbody>
        </table>
        <datalist id="rate-units">
          {['per order', 'per day', 'per week', 'per month', 'per km', 'per hour', 'one time'].map((u) => <option key={u} value={u} />)}
        </datalist>
        <button type="button" onClick={() => setLines([...lines, blankLine()])} className="text-xs text-brand underline mb-3">+ Add a line</button>

        <div className="grid md:grid-cols-2 gap-3 items-end">
          <label>
            <span className="block text-xs text-slate-500">Notes (optional)</span>
            <textarea value={notes} onChange={(e) => setNotes(e.target.value)} rows={2} maxLength={1000}
                      placeholder="Anything that doesn't fit a line: payout day, deductions, slab rules…" className="w-full border rounded px-2 py-1.5" />
          </label>
          <label>
            <span className="block text-xs text-slate-500">Company's own card — picture or PDF (optional)</span>
            <input ref={fileRef} type="file" accept="image/jpeg,image/png,image/webp,application/pdf"
                   onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="block text-xs mt-1" />
          </label>
        </div>
        <div className="flex items-center gap-3 mt-3">
          <button type="submit" disabled={busy || !company} className="bg-brand text-white px-3 py-1.5 rounded disabled:opacity-50">
            {busy ? 'Saving…' : 'Save rate card'}
          </button>
          {msg && <span className={'text-xs ' + (msg.ok ? 'text-emerald-300' : 'text-red-400')}>{msg.text}</span>}
        </div>
      </form>

      <div className="flex items-center justify-between mb-2">
        <h3 className="font-semibold">{history ? 'Every version' : 'In force today (and upcoming)'}</h3>
        <label className="text-xs text-slate-500"><input type="checkbox" checked={history} onChange={(e) => setHistory(e.target.checked)} /> show every version</label>
      </div>
      {cards.loading && !cards.data ? <Spinner /> : !(cards.data ?? []).length ? (
        <p className="text-sm text-slate-500">No rate cards yet.</p>
      ) : (
        <div className="grid md:grid-cols-2 gap-3">
          {(cards.data ?? []).map((c) => (
            <div key={c.id} className="panel p-3 text-sm">
              <div className="flex items-baseline justify-between gap-2">
                <div className="font-semibold">{c.company}{c.hub ? ` · ${c.hub}` : ''}</div>
                <div className="text-xs text-slate-500">from {c.effective_from}</div>
              </div>
              <ul className="mt-2 space-y-0.5">
                {c.lines.map((l, i) => (
                  <li key={i} className="flex gap-2">
                    <span className="flex-1">{l.label}{l.note ? <span className="text-xs text-slate-500"> — {l.note}</span> : null}</span>
                    <span className="font-medium whitespace-nowrap">{rupees(l.amount)}{l.unit ? <span className="text-xs text-slate-500"> {l.unit}</span> : null}</span>
                  </li>
                ))}
              </ul>
              {c.notes && <p className="text-xs text-slate-400 mt-2 whitespace-pre-wrap">{c.notes}</p>}
              {c.has_file && (
                <a href={`/api/notices/rate-cards/${c.id}/file`} target="_blank" rel="noreferrer" className="text-xs text-brand underline mt-2 inline-block">
                  Company's card{c.file_name ? ` (${c.file_name})` : ''}
                </a>
              )}
            </div>
          ))}
        </div>
      )}
    </>
  )
}
