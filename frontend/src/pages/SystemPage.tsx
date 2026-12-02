import { FormEvent, Fragment, useEffect, useState } from 'react'
import { Navigate } from 'react-router-dom'
import { useUrlString } from '../state/useUrlState'
import { api } from '../api/client'
import { useApi } from '../hooks/useApi'
import { useAuth } from '../auth/AuthContext'
import { Spinner } from '../components/Spinner'

const fmt = (n: number) =>
  n.toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 })

interface Stats {
  db_path: string
  db_size_bytes: number
  db_size_mb: number
  table_counts: Record<string, number>
  last_cycle_end: string | null
  last_audit_at: string | null
}

interface AuditRow {
  id: number
  at: string | null
  email: string | null
  role: string | null
  method: string
  path: string
  status_code: number | null
  duration_ms: number | null
  body_excerpt: string | null
  ip: string | null
}

type Tab = 'stats' | 'audit' | 'crashes' | 'evmodels' | 'merge' | 'delete'

/** The two halves of this page, and who may see each.
 *
 * An admin who cannot see what happened cannot do their job, so the read-only
 * half — stats, the audit log, the EV model catalogue — now opens to admins,
 * matching `require_admin` on those routes. The half that rewrites or erases
 * history stays with the creator: force merge, hard delete, and the raw
 * database download, all of which the server still guards with
 * `require_creator`. The gate here only spares an admin a 403 they can do
 * nothing about; it is not the security boundary.
 */
const CREATOR_TABS = new Set<Tab>(['merge', 'delete'])

export function SystemPage() {
  const { user } = useAuth()
  const [tab, setTab] = useUrlString('tab', 'stats') as [Tab, (v: Tab) => void]
  const isCreator = user?.role === 'creator'
  const isAdmin = isCreator || user?.role === 'admin'

  if (!isAdmin) {
    // Nobody below admin is told this page (or the creator role) exists.
    return <Navigate to="/" replace />
  }

  const tabs = ([
    ['stats',    'Stats & Backup'],
    ['audit',    'Audit Log'],
    ['crashes',  'App crashes'],
    ['evmodels', 'EV Models'],
    ['merge',    'Force Merge'],
    ['delete',   'Hard Delete'],
  ] as [Tab, string][]).filter(([k]) => isCreator || !CREATOR_TABS.has(k))

  // A bookmarked ?tab=delete must not leave an admin on a blank page.
  const active: Tab = tabs.some(([k]) => k === tab) ? tab : 'stats'

  return (
    <div className="max-w-7xl mx-auto">
      <h1 className="text-2xl font-bold mb-1">System Control</h1>
      <p className="text-slate-500 text-sm mb-6">
        {isCreator
          ? 'Creator-only super-powers — every action you take here is recorded in the audit log automatically.'
          : 'The system’s own numbers, and a record of every write anyone has made. Everything you do here is itself recorded.'}
      </p>

      <div className="flex flex-wrap gap-2 mb-4">
        {tabs.map(([k, label]) => (
          <button key={k} onClick={() => setTab(k)}
                  className={'text-sm px-3 py-1.5 rounded ' +
                    (active === k ? 'bg-purple-600 text-white' : 'bg-slate-200 hover:bg-slate-300')}>
            {label}
          </button>
        ))}
      </div>

      {active === 'stats'    && <StatsTab canDownloadBackup={isCreator} />}
      {active === 'audit'    && <AuditTab />}
      {active === 'crashes'  && <CrashesTab />}
      {active === 'evmodels' && <EvModelsTab />}
      {active === 'merge'    && <ForceMergeTab />}
      {active === 'delete'   && <HardDeleteTab />}
    </div>
  )
}

interface CrashRow {
  id: number; at: string | null; version: string | null; device: string | null
  android: string | null; kind: string; email: string | null; trail: string | null; detail: string | null
}

/** What the recruiter app sends when it crashes: version, phone, who was
 *  signed in, the last screens they touched and the stack trace. */
function CrashesTab() {
  const { data, loading, error } = useApi<CrashRow[]>('/app/crashes?limit=100')
  const [openId, setOpenId] = useState<number | null>(null)
  if (loading && !data) return <Spinner />
  if (!data) return <p className="text-red-400">Couldn't load crash reports{error ? `: ${error}` : '.'}</p>
  if (!data.length) return <p className="text-slate-500 text-sm">No crash reports from the app.</p>
  return (
    <div className="panel overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="bg-slate-100 text-left text-xs">
          <tr><th className="px-3 py-2">When</th><th className="px-3 py-2">Who</th><th className="px-3 py-2">App</th>
            <th className="px-3 py-2">Phone</th><th className="px-3 py-2">What</th></tr>
        </thead>
        <tbody>
          {data.map((c) => (
            <Fragment key={c.id}>
              <tr className="border-t cursor-pointer hover:bg-slate-50" onClick={() => setOpenId(openId === c.id ? null : c.id)}>
                <td className="px-3 py-2 whitespace-nowrap">{c.at}</td>
                <td className="px-3 py-2">{c.email ?? '—'}</td>
                <td className="px-3 py-2">{c.version ?? '—'}</td>
                <td className="px-3 py-2 text-xs">{c.device ?? '—'}{c.android ? ` · Android ${c.android}` : ''}</td>
                <td className="px-3 py-2 text-xs">{c.kind} · {(c.detail ?? '').split('\n')[0].slice(0, 120)}</td>
              </tr>
              {openId === c.id && (
                <tr className="border-t bg-slate-50">
                  <td colSpan={5} className="px-3 py-2">
                    {c.trail && <pre className="text-[11px] whitespace-pre-wrap mb-2 text-slate-500">{c.trail}</pre>}
                    <pre className="text-[11px] whitespace-pre-wrap">{c.detail}</pre>
                  </td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function StatsTab({ canDownloadBackup }: { canDownloadBackup: boolean }) {
  const { data: stats, loading: busy, error } = useApi<Stats>('/creator/system/stats')
  if (busy && !stats) return <Spinner />
  if (!stats) return <p className="text-red-400">Couldn't load stats{error ? `: ${error}` : '.'}</p>
  return (
    <div className="grid md:grid-cols-2 gap-4">
      <div className="panel p-4">
        <h2 className="font-semibold mb-3">Database</h2>
        <dl className="grid grid-cols-2 gap-y-1 text-sm">
          <dt className="text-slate-500">Path</dt>
          <dd className="text-xs break-all">{stats.db_path}</dd>
          <dt className="text-slate-500">Size</dt><dd>{stats.db_size_mb} MB</dd>
          <dt className="text-slate-500">Last cycle</dt><dd>{stats.last_cycle_end ?? '-'}</dd>
          <dt className="text-slate-500">Last audit</dt><dd>{stats.last_audit_at ?? '-'}</dd>
        </dl>
        {/* The raw database is every rider's identity and bank details in one
            file — the download stays with the creator even though the stats
            beside it do not. */}
        {canDownloadBackup && (
          <a href="/api/creator/system/backup" download
             className="mt-4 inline-block bg-purple-600 hover:bg-purple-500 text-white px-3 py-1.5 rounded text-sm">
            ⬇ Download backup
          </a>
        )}
      </div>
      <div className="panel p-4 overflow-x-auto">
        <h2 className="font-semibold mb-3">Table sizes</h2>
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs">
            <tr><th className="px-2 py-1">Table</th><th className="px-2 py-1 text-right">Rows</th></tr>
          </thead>
          <tbody>
            {Object.entries(stats.table_counts)
              .sort((a, b) => b[1] - a[1])
              .map(([t, n]) => (
                <tr key={t} className="border-t">
                  <td className="px-2 py-1">{t}</td>
                  <td className="px-2 py-1 text-right">{fmt(n)}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function AuditTab() {
  const [rows, setRows] = useState<AuditRow[]>([])
  const [email, setEmail] = useState('')
  const [method, setMethod] = useState('')
  const [busy, setBusy] = useState(true)

  const reload = () => {
    setBusy(true)
    const p = new URLSearchParams({ limit: '300' })
    if (email) p.set('email', email)
    if (method) p.set('method', method)
    api.get<AuditRow[]>('/creator/audit-log?' + p)
      .then(setRows)
      .catch(() => setRows([]))          // was: no catch -> unhandled rejection, stale rows
      .finally(() => setBusy(false))
  }
   
  useEffect(reload, [email, method])

  return (
    <div>
      <div className="panel p-3 mb-3 flex flex-wrap gap-3">
        <label className="text-sm">
          <span className="block text-xs text-slate-500">Email</span>
          <input value={email} onChange={(e) => setEmail(e.target.value)}
                 placeholder="any" className="border rounded px-2 py-1 text-sm" />
        </label>
        <label className="text-sm">
          <span className="block text-xs text-slate-500">Method</span>
          <select value={method} onChange={(e) => setMethod(e.target.value)}
                  className="border rounded px-2 py-1 text-sm">
            <option value="">all</option>
            <option>POST</option><option>PATCH</option>
            <option>DELETE</option><option>PUT</option>
          </select>
        </label>
        <button onClick={reload}
                className="text-sm bg-slate-200 hover:bg-slate-300 px-3 py-1 rounded self-end">
          Refresh
        </button>
      </div>
      {busy && <Spinner />}
      <div className="panel overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-100 text-left">
            <tr>
              <th className="px-2 py-1">When</th>
              <th className="px-2 py-1">Who</th>
              <th className="px-2 py-1">Method</th>
              <th className="px-2 py-1">Path</th>
              <th className="px-2 py-1">Status</th>
              <th className="px-2 py-1">ms</th>
              <th className="px-2 py-1">Body excerpt</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="border-t hover:bg-slate-50">
                <td className="px-2 py-1 whitespace-nowrap">{r.at ?? ''}</td>
                <td className="px-2 py-1">
                  {r.email ?? <span className="text-slate-400">anon</span>}
                  {r.role && <span className="ml-1 text-[10px] text-slate-400">({r.role})</span>}
                </td>
                <td className="px-2 py-1 font-mono">{r.method}</td>
                <td className="px-2 py-1 font-mono text-[11px] break-all">{r.path}</td>
                <td className={'px-2 py-1 font-mono ' +
                  ((r.status_code ?? 0) >= 400 ? 'text-red-400' : 'text-slate-600')}>
                  {r.status_code}
                </td>
                <td className="px-2 py-1 text-right">{r.duration_ms ?? ''}</td>
                <td className="px-2 py-1 text-[11px] text-slate-500 break-all"
                    style={{ maxWidth: 320 }}>
                  {r.body_excerpt}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {rows.length === 0 && !busy && (
          <p className="p-4 text-center text-slate-500 text-sm">No audit events yet.</p>
        )}
      </div>
    </div>
  )
}

function EvModelsTab() {
  interface Model {
    model_id: number; provider: string; model_name: string; weekly_rate: number
    /** What this model's EV IDs start with (Raft Blue: CBICEVD). Blank = unknown. */
    id_prefix?: string | null
    /** Retired models keep their units and their rate but are no longer offered
     *  when adding a vehicle, in the console or in the recruiter app. */
    is_active?: boolean
    /** What the PROVIDER invoices us per week. Blank means the same as the
     *  rider's rate — which is what it was for every model until Raft's W38
     *  bill showed 1,225 against a rider rate of 1,295. */
    provider_rate?: number | null
  }
  const [models, setModels] = useState<Model[]>([])
  const [busy, setBusy] = useState(true)
  const [form, setForm] = useState({ provider: '', model_name: '', weekly_rate: '' })
  const [err, setErr] = useState<string | null>(null)
  const fail = (e: unknown) => setErr(e instanceof Error ? e.message : 'Failed')

  const reload = () => {
    setBusy(true)
    api.get<Model[]>('/evs/models')
      .then(setModels)
      .catch((e: unknown) => setErr(e instanceof Error ? e.message : 'Failed to load models'))
      .finally(() => setBusy(false))
  }
   
  useEffect(reload, [])

  async function add() {
    setErr(null)
    const rate = parseFloat(form.weekly_rate)
    if (!form.provider || !form.model_name || !Number.isFinite(rate) || rate <= 0) {
      setErr('Provider, model and a positive weekly rate are required.')
      return
    }
    try {
      await api.post('/creator/ev-models', {
        provider: form.provider, model_name: form.model_name, weekly_rate: rate,
      })
      setForm({ provider: '', model_name: '', weekly_rate: '' })
      reload()
    } catch (e) { fail(e) }
  }
  async function edit(m: Model, field: 'weekly_rate' | 'model_name' | 'provider' | 'id_prefix' | 'provider_rate', value: string | number | null) {
    setErr(null)
    if ((field === 'weekly_rate' || field === 'provider_rate') && value !== null &&
        !(typeof value === 'number' && Number.isFinite(value) && value > 0)) {
      setErr('A rate must be a positive number (leave the provider rate blank to mean "same").')
      reload()                       // snap the input back to the saved value
      return
    }
    const next: Model = { ...m, [field]: value }
    try {
      // A rejected PATCH used to be ignored: the row kept showing the typed
      // value while the server still had the old one.
      // Only the field that changed. The endpoint patches what it is sent,
      // so nothing here can clear id_prefix or un-retire a model by omission.
      await api.patch('/creator/ev-models/' + m.model_id, { [field]: next[field] })
    } catch (e) { fail(e) }
    reload()
  }
  async function setActive(m: Model, active: boolean) {
    setErr(null)
    try {
      await api.patch('/creator/ev-models/' + m.model_id, { is_active: active })
    } catch (e) { fail(e) }
    reload()
  }
  async function del(model_id: number) {
    if (!confirm('Delete this EV model? Existing EVs using it will block deletion.')) return
    setErr(null)
    try {
      await api.delete('/creator/ev-models/' + model_id)
    } catch (e) { fail(e) }
    reload()
  }

  return (
    <div>
      <div className="panel p-3 mb-3 flex flex-wrap gap-2 items-end">
        <Field label="Provider" v={form.provider} on={(v) => setForm({ ...form, provider: v })} />
        <Field label="Model name" v={form.model_name} on={(v) => setForm({ ...form, model_name: v })} />
        <Field label="Weekly rate" v={form.weekly_rate} on={(v) => setForm({ ...form, weekly_rate: v })} type="number" />
        <button onClick={add}
                disabled={!form.provider || !form.model_name || !form.weekly_rate}
                className="text-sm bg-purple-600 hover:bg-purple-500 text-white px-3 py-1.5 rounded disabled:opacity-50">
          Add model
        </button>
      </div>
      {busy && <Spinner />}
      <div className="panel overflow-x-auto">
        {err && <p role="alert" className="text-sm text-rose-400 mb-2">{err}</p>}
        <table className="w-full text-sm">
          <thead className="bg-slate-100 text-left">
            <tr>
              <th className="px-3 py-2 text-xs">ID</th>
              <th className="px-3 py-2 text-xs">Provider</th>
              <th className="px-3 py-2 text-xs">Model</th>
              <th className="px-3 py-2 text-xs" title="What the rider is charged per week">Rider pays</th>
              <th className="px-3 py-2 text-xs" title="What the provider invoices us per week. Blank = the same.">Provider charges</th>
              <th className="px-3 py-2 text-xs" title="What this model's EV IDs start with">ID starts</th>
              <th className="px-3 py-2 text-xs">Offered</th>
              <th className="px-3 py-2 text-xs">{''}</th>
            </tr>
          </thead>
          <tbody>
            {models.map((m) => (
              // key includes the saved values so a rejected edit re-mounts the
              // uncontrolled inputs with what the server actually has.
              <tr key={`${m.model_id}:${m.provider}:${m.model_name}:${m.weekly_rate}:${m.provider_rate}:${m.id_prefix}:${m.is_active}`}
                  className={'border-t' + (m.is_active === false ? ' opacity-60' : '')}>
                <td className="px-3 py-2 text-xs">{m.model_id}</td>
                <td className="px-3 py-2">
                  <input defaultValue={m.provider}
                         onBlur={(e) => e.target.value !== m.provider && edit(m, 'provider', e.target.value)}
                         className="border rounded px-2 py-0.5 text-sm" />
                </td>
                <td className="px-3 py-2">
                  <input defaultValue={m.model_name}
                         onBlur={(e) => e.target.value !== m.model_name && edit(m, 'model_name', e.target.value)}
                         className="border rounded px-2 py-0.5 text-sm" />
                </td>
                <td className="px-3 py-2">
                  <input type="number" defaultValue={m.weekly_rate}
                         onBlur={(e) => parseFloat(e.target.value) !== m.weekly_rate &&
                                        edit(m, 'weekly_rate', parseFloat(e.target.value))}
                         className="border rounded px-2 py-0.5 text-sm w-24" />
                </td>
                <td className="px-3 py-2">
                  <input type="number" defaultValue={m.provider_rate ?? ''} placeholder="same"
                         onBlur={(e) => {
                           const raw = e.target.value.trim()
                           const next = raw === '' ? null : parseFloat(raw)
                           if (next !== (m.provider_rate ?? null)) edit(m, 'provider_rate', next)
                         }}
                         className="border rounded px-2 py-0.5 text-sm w-24" />
                </td>
                <td className="px-3 py-2">
                  <input defaultValue={m.id_prefix ?? ''} placeholder="e.g. CBICEVD"
                         onBlur={(e) => e.target.value !== (m.id_prefix ?? '') &&
                                        edit(m, 'id_prefix', e.target.value)}
                         className="border rounded px-2 py-0.5 text-sm w-28 font-mono" />
                </td>
                <td className="px-3 py-2">
                  {m.is_active === false
                    ? <button onClick={() => setActive(m, true)}
                              className="text-xs text-slate-400 underline"
                              title="Offer this model again when adding a vehicle">retired</button>
                    : <button onClick={() => setActive(m, false)}
                              className="text-xs text-emerald-300 underline"
                              title="Stop offering it — existing units keep their rate">yes</button>}
                </td>
                <td className="px-3 py-2">
                  <button onClick={() => del(m.model_id)}
                          className="text-xs text-red-400 underline">delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function ForceMergeTab() {
  const [primary, setPrimary] = useState('')
  const [secondary, setSecondary] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null)

  async function go(e: FormEvent) {
    e.preventDefault(); setBusy(true); setMsg(null)
    try {
      await api.post('/creator/force-merge', {
        primary_person_id: parseInt(primary),
        secondary_person_id: parseInt(secondary),
      })
      setMsg({ tone: 'ok', text: `Merged #${secondary} into #${primary}.` })
      setPrimary(''); setSecondary('')
    } catch (e) {
      setMsg({ tone: 'err', text: e instanceof Error ? e.message : 'Failed' })
    } finally { setBusy(false) }
  }

  return (
    <form onSubmit={go} className="panel p-4 max-w-xl">
      <p className="text-xs text-amber-300 mb-3">
        ⚠ Bypasses the regular merge's open-EV check. Secondary's open
        assignment is closed as of today before the move.
      </p>
      <div className="grid grid-cols-2 gap-2 mb-3">
        <Field label="Primary Person ID" v={primary} on={setPrimary} type="number" />
        <Field label="Secondary Person ID" v={secondary} on={setSecondary} type="number" />
      </div>
      <button type="submit" disabled={busy || !primary || !secondary || primary === secondary}
              className="bg-purple-600 hover:bg-purple-500 text-white px-3 py-1.5 rounded disabled:opacity-50">
        {busy ? '…' : 'Force merge'}
      </button>
      {msg && <p className={'text-xs mt-2 ' + (msg.tone === 'err' ? 'text-red-400' : 'text-emerald-300')}>{msg.text}</p>}
    </form>
  )
}

function HardDeleteTab() {
  return (
    <div className="grid md:grid-cols-3 gap-4">
      <DeleteCard
        title="Person"
        prompt="Person ID"
        path="/persons/"
        warning="Cascade-purges rider_master rows, transactions, balances, ev_arrears, ev_assignments, COD holds, payment_lines, status_tracking. Irreversible." />
      <DeleteCard
        title="EV unit"
        prompt="EV ID"
        path="/evs/"
        warning="Drops the unit + every assignment and maintenance window. Open ev_assignments are deleted with no return-date adjustment." />
      <DeleteCard
        title="Company"
        prompt="Company name"
        path="/companies/"
        force
        warning="Drops parser config. With force=true also drops every transaction, COD hold, and rider_master row in that company." />
    </div>
  )
}

function DeleteCard({ title, prompt, path, warning, force }:
  { title: string; prompt: string; path: string; warning: string; force?: boolean }) {
  const [value, setValue] = useState('')
  const [useForce, setUseForce] = useState(false)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null)

  async function go() {
    if (!confirm(`Hard-delete ${title} "${value}"? This cannot be undone.`)) return
    setBusy(true); setMsg(null)
    try {
      await api.delete('/creator' + path + encodeURIComponent(value),
                       force && useForce ? { query: { force: true } } : {})
      setMsg({ tone: 'ok', text: `Deleted.` })
      setValue('')
    } catch (e) {
      setMsg({ tone: 'err', text: e instanceof Error ? e.message : 'Failed' })
    } finally { setBusy(false) }
  }

  return (
    <div className="panel p-4 border-l-[3px] border-l-red-400">
      <h3 className="font-semibold text-sm mb-1">{title}</h3>
      <p className="text-[11px] text-amber-300 mb-2">{warning}</p>
      <input value={value} onChange={(e) => setValue(e.target.value)}
             placeholder={prompt}
             className="w-full border rounded px-2 py-1 text-sm mb-2" />
      {force && (
        <label className="flex items-center gap-1 text-xs text-slate-600 mb-2">
          <input type="checkbox" checked={useForce} onChange={(e) => setUseForce(e.target.checked)} />
          force (drop all child rows too)
        </label>
      )}
      <button onClick={go} disabled={!value || busy}
              className="bg-red-600 hover:bg-red-500 text-white text-sm px-3 py-1.5 rounded disabled:opacity-50">
        {busy ? '…' : 'Hard delete'}
      </button>
      {msg && <p className={'text-xs mt-2 ' + (msg.tone === 'err' ? 'text-red-400' : 'text-emerald-300')}>{msg.text}</p>}
    </div>
  )
}

function Field({ label, v, on, type = 'text' }:
  { label: string; v: string; on: (v: string) => void; type?: string }) {
  return <label className="text-sm">
    <span className="block text-xs text-slate-600">{label}</span>
    <input type={type} value={v} onChange={(e) => on(e.target.value)}
           className="border rounded px-2 py-1 text-sm w-40" />
  </label>
}
