'use client';

import { signOut, useSession } from 'next-auth/react';
import Link from 'next/link';
import { useState } from 'react';
import { DeadlineBadge } from './ui';
import { HelpModal } from './HelpModal';

/** The same navy top bar as v1: logo, title, version badge, deadline, links, user. */
export function Header({ deadline, showNew = false }: { deadline?: string; showNew?: boolean }) {
  const { data: session } = useSession();
  const [help, setHelp] = useState(false);

  return (
    <>
      <header className="bg-[#1B3A6B] text-white px-6 py-3.5 flex items-center justify-between shadow sticky top-0 z-30">
        <div className="flex items-center gap-3">
          <Link href="/" className="flex items-center gap-3">
            <div className="w-8 h-8 bg-white/20 rounded-lg flex items-center justify-center font-bold text-sm">S</div>
            <span className="font-bold text-lg tracking-tight">Symosis Proposal Builder</span>
          </Link>
          {process.env.NEXT_PUBLIC_APP_VERSION && (
            <span className="px-1.5 py-0.5 rounded text-[10px] font-mono font-medium bg-white/10 text-blue-200/80 tracking-tight">
              {process.env.NEXT_PUBLIC_APP_VERSION}
            </span>
          )}
          {deadline && <DeadlineBadge deadline={deadline} dark />}
        </div>
        <div className="flex items-center gap-3">
          <button onClick={() => setHelp(true)} className="text-sm text-blue-200 hover:text-white transition flex items-center gap-1.5">
            ? How it works
          </button>
          <Link href="/library" className="text-sm text-amber-200 hover:text-white transition flex items-center gap-1.5">
            🧩 Content Library
          </Link>
          {showNew && (
            <Link href="/" className="text-sm text-blue-200 hover:text-white transition">
              ← New proposal
            </Link>
          )}
          {session?.user && (
            <div className="flex items-center gap-2 pl-3 border-l border-white/20">
              {session.user.image && (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={session.user.image} alt="" className="w-7 h-7 rounded-full ring-2 ring-white/30" />
              )}
              <span className="text-xs text-blue-200 hidden sm:block">{session.user.email}</span>
              <button onClick={() => signOut()} className="text-xs text-blue-300 hover:text-white px-2 py-1 rounded hover:bg-white/10 transition">
                Sign out
              </button>
            </div>
          )}
        </div>
      </header>
      {help && <HelpModal onClose={() => setHelp(false)} />}
    </>
  );
}
