import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { workspaceFor, workspaceUrl, workspacesFor } from './workspaces'
import emblem from '../assets/qwikserve-emblem.png'
import { useApi } from '../hooks/useApi'
import { NotificationBell } from './NotificationBell'

/** The command bar: brand mark · workspace switcher · ⌘K · identity.
 *  Fixed, glass, and the only chrome above the content. */
export function TopBar({ onOpenPalette }: { onOpenPalette: () => void }) {
  const { user, logout } = useAuth()
  const { pathname, search } = useLocation()
  const navigate = useNavigate()
  const active = workspaceFor(pathname, user?.role)
  const isAdmin = user?.role === 'admin' || user?.role === 'creator'
  // Open money requests from recruiters — admins get a count on Money.
  const reqs = useApi<{ open: number }>(isAdmin ? '/requests/summary' : null, [isAdmin], { silent401: true })
  const openReqs = reqs.data?.open ?? 0
  const isCreator = user?.role === 'creator'
  // The public demo copy announces itself; the real deployment never sets this.
  const health = useApi<{ status: string; demo: boolean }>('/health', [], { silent401: true })
  const isDemo = health.data?.demo === true

  return (
    <header className="glass-bar fixed top-0 inset-x-0 z-40 h-14 flex items-center gap-4 px-4">
      <Link to="/" className="flex items-center gap-2.5 shrink-0 group">
        <img
          src={emblem}
          alt="QwikServe"
          className="h-8 w-auto drop-shadow-[0_0_10px_rgba(220,38,38,0.45)]
                     transition-transform group-hover:scale-105"
        />
        <span className="font-display font-semibold tracking-tight text-white text-[15px]
                         hidden md:block">
          QwikServe
        </span>
      </Link>
      {isDemo && (
        <span
          title="This is a public demo with generated sample data. Nothing here is real, and it resets weekly."
          className="shrink-0 rounded-full px-2.5 py-0.5 text-[11px] font-semibold tracking-wide
                     bg-amber-400/15 text-amber-200 border border-amber-400/30 select-none"
        >
          DEMO · sample data
        </span>
      )}

      {/* Workspace switcher — the app's spine. */}
      <nav className="flex items-center gap-0.5 mx-auto rounded-xl p-1
                      bg-white/[0.03] border border-edge">
        {workspacesFor(user?.role).map((ws) => {
          const isActive = ws.key === active.key
          // Live URL for the workspace you're in (its memory effect runs
          // after render); stored last-visited URL for the others.
          const href = isActive ? pathname + search : workspaceUrl(ws)
          return (
            <button
              key={ws.key}
              onClick={() => navigate(href)}
              aria-current={isActive ? 'page' : undefined}
              className={
                'relative px-3 py-1.5 rounded-lg text-[13px] font-medium transition-all duration-150 ' +
                (isActive
                  ? 'text-white bg-gradient-to-b from-brand-500/30 to-brand-500/10 ' +
                    'shadow-[inset_0_1px_0_rgba(255,255,255,0.08),0_0_0_1px_rgba(139,92,246,0.35),0_0_14px_-4px_rgba(139,92,246,0.6)]'
                  : 'text-slate-500 hover:text-slate-800 hover:bg-white/[0.05]')
              }
            >
              {ws.label}
              {ws.key === 'money' && openReqs > 0 && (
                <span
                  title={`${openReqs} open request${openReqs === 1 ? '' : 's'} from recruiters`}
                  className="absolute -top-1.5 -right-1.5 min-w-[18px] h-[18px] px-1 rounded-full grid
                             place-items-center text-[10px] font-bold bg-amber-400 text-slate-900"
                >
                  {openReqs}
                </span>
              )}
            </button>
          )
        })}
      </nav>

      <div className="flex items-center gap-2.5 shrink-0">
        <button
          onClick={onOpenPalette}
          className="flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12px]
                     text-slate-500 bg-white/[0.03] border border-edge
                     hover:text-slate-800 hover:border-edge-strong transition-all"
          title="Jump anywhere (Ctrl+K)"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor"
               strokeWidth="2.4" strokeLinecap="round">
            <circle cx="11" cy="11" r="7" />
            <path d="m20 20-3.5-3.5" />
          </svg>
          <span className="hidden lg:block">Jump to…</span>
          <kbd className="hidden lg:block font-mono text-[10px] px-1 py-px rounded
                          bg-white/[0.06] border border-edge">
            ⌘K
          </kbd>
        </button>
        {isAdmin && <NotificationBell />}
        <div className="h-5 w-px bg-edge hidden sm:block" />
        <div className="hidden sm:flex items-center gap-2">
          <Link
            to="/settings"
            className={
              'h-7 w-7 rounded-full grid place-items-center text-[11px] font-bold uppercase ' +
              'hover:ring-2 transition-shadow ' +
              (isCreator
                ? 'bg-fuchsia-500/20 text-fuchsia-300 ring-1 ring-fuchsia-400/30'
                : 'bg-brand-500/20 text-brand-300 ring-1 ring-brand-400/30')
            }
            title={`${user?.name || user?.email} · ${user?.role} — account settings`}
          >
            {((user?.name || user?.email) ?? '?')[0]}
          </Link>
          <button
            onClick={logout}
            className="text-[11px] text-slate-500 hover:text-slate-800 transition-colors"
          >
            Log out
          </button>
        </div>
      </div>
    </header>
  )
}
