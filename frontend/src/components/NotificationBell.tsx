import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { useApi } from '../hooks/useApi'

/** The office's bell: riders and EVs added (from the app or the console).
 *
 *  The count is what arrived since this user last opened the list; read state
 *  lives on the server (`users.seen_activity_id`) so it follows them between
 *  browsers. It refreshes with the console's live poll, so a rider onboarded
 *  on a phone rings it within seconds. Admins and creators only. */

type FeedItem = {
  id: number; at: string | null; who: string; action: string; action_label: string
  entity_type: string | null; entity_id: string | null; entity_label: string | null
  person_id: number | null; unread: boolean
}
type Feed = { items: FeedItem[]; unread: number; seen_id: number }

function when(at: string | null): string {
  if (!at) return ''
  const t = new Date(at.replace(' ', 'T') + (at.endsWith('Z') ? '' : 'Z'))
  const mins = Math.round((Date.now() - t.getTime()) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins} min ago`
  if (mins < 24 * 60) return `${Math.round(mins / 60)} h ago`
  return t.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
}

function line(i: FeedItem): string {
  const what = i.entity_label || i.entity_id || ''
  switch (i.action) {
    case 'rider.create': return `added rider ${what}${i.entity_id ? ` (${i.entity_id.replace('@', ' at ')})` : ''}`
    case 'rider.link': return `added another id for ${what}${i.entity_id ? ` (${i.entity_id.replace('@', ' at ')})` : ''}`
    case 'ev.create': return `added EV ${i.entity_id ?? ''}${i.entity_label ? ` (${i.entity_label})` : ''}`
    case 'ev.assign': return `handed over EV ${i.entity_id ?? ''}`
    default: return `${i.action_label.toLowerCase()} ${what}`
  }
}

export function NotificationBell() {
  const feed = useApi<Feed>('/activity/feed', [], { silent401: true })
  const [open, setOpen] = useState(false)
  const [local, setLocal] = useState<Feed | null>(null)
  const box = useRef<HTMLDivElement>(null)
  const data = local ?? feed.data
  useEffect(() => { setLocal(null) }, [feed.data])

  useEffect(() => {
    if (!open) return
    const close = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [open])

  async function toggle() {
    const next = !open
    setOpen(next)
    const top = data?.items[0]?.id ?? 0
    if (next && data && data.unread > 0 && top > data.seen_id) {
      try {
        await api.post('/activity/feed/seen', { up_to: top })
        // Keep the dots on this opening so the new ones are still visible;
        // the count goes to zero.
        setLocal({ ...data, unread: 0, seen_id: top })
      } catch { /* the next poll will try again */ }
    }
  }

  const unread = data?.unread ?? 0
  return (
    <div className="relative" ref={box}>
      <button onClick={() => void toggle()} title="Riders and EVs added"
              className="relative h-7 w-7 grid place-items-center rounded-lg text-slate-500 hover:text-slate-800 border border-edge hover:border-edge-strong">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M6 8a6 6 0 1 1 12 0c0 7 3 9 3 9H3s3-2 3-9" /><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
        </svg>
        {unread > 0 && (
          <span className="absolute -top-1.5 -right-1.5 min-w-[16px] h-4 px-1 rounded-full bg-red-500 text-white text-[10px] font-bold grid place-items-center">
            {unread > 99 ? '99+' : unread}
          </span>
        )}
      </button>
      {open && (
        <div className="panel-pop absolute right-0 mt-2 w-[22rem] max-h-[70vh] overflow-y-auto z-50 text-sm">
          <div className="px-3 py-2 border-b font-semibold text-xs text-slate-500">Riders and EVs added</div>
          {!data?.items.length && <p className="px-3 py-4 text-slate-500 text-xs">Nothing yet.</p>}
          {data?.items.map((i) => {
            const to = i.person_id ? `/persons/${i.person_id}` : i.entity_type === 'ev' && i.entity_id ? `/evs/${encodeURIComponent(i.entity_id)}` : null
            const body = (
              <div className={'px-3 py-2 border-b border-edge-soft/40 ' + (i.unread ? 'bg-brand-500/10' : '')}>
                <div className="flex items-start gap-2">
                  {i.unread && <span className="mt-1.5 h-2 w-2 rounded-full bg-brand-400 shrink-0" />}
                  <div className="min-w-0">
                    <div><b>{i.who}</b> {line(i)}</div>
                    <div className="text-[11px] text-slate-500">{when(i.at)}</div>
                  </div>
                </div>
              </div>
            )
            return to
              ? <Link key={i.id} to={to} onClick={() => setOpen(false)} className="block hover:bg-white/[0.03]">{body}</Link>
              : <div key={i.id}>{body}</div>
          })}
        </div>
      )}
    </div>
  )
}
