'use client';

import { signIn } from 'next-auth/react';
import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';

// Same layout as v1's sign-in page; the feature list describes v2.
const FEATURES = [
  { icon: '📄', text: 'Reads the RFP the way it was written: section numbers, tables, addenda and Q&A, with the newest document winning' },
  { icon: '🗂️', text: 'Your proposal follows the RFP’s own outline and order, with a requirements checklist built in' },
  { icon: '🚦', text: 'Checks the pass/fail must-haves first, so you decide whether to bid before anything is written' },
  { icon: '📏', text: 'Right-sized: word budgets set from the page limit, not guessed' },
  { icon: '🔒', text: 'Company facts filled in from approved records, never typed by the AI; gaps are flagged, never invented' },
  { icon: '✅', text: 'A separate reviewer grades every requirement, and you get a to-do list for the last 20%' },
];

function LoginForm() {
  const params = useSearchParams();
  const callbackUrl = params.get('callbackUrl') ?? '/';
  const error = params.get('error');

  return (
    <div className="w-full max-w-4xl flex flex-col lg:flex-row gap-8 items-center">
      <div className="flex-1 text-white">
        <div className="mb-6">
          <p className="text-3xl font-black tracking-[0.3em] text-white mb-1">SYMOSIS</p>
          <p className="text-xs font-bold text-blue-300 tracking-[0.25em] mb-4">SECURITY</p>
          <h1 className="text-2xl font-bold text-white mb-2">Proposal Builder</h1>
          <p className="text-blue-200 text-sm leading-relaxed">
            Internal tool for Symosis partners. Turn an RFP into a compliant, right-sized proposal draft, with the AI doing 80% of
            the work and your team the last 20%.
          </p>
        </div>
        <ul className="space-y-3">
          {FEATURES.map((f) => (
            <li key={f.text} className="flex items-start gap-3 text-sm text-blue-100">
              <span className="text-lg leading-none mt-0.5">{f.icon}</span>
              <span>{f.text}</span>
            </li>
          ))}
        </ul>
        <p className="mt-6 text-xs text-blue-400">Restricted to @symosis.com accounts · Internal use only · Confidential</p>
      </div>

      <div className="bg-white rounded-2xl shadow-2xl p-10 w-full max-w-sm text-center shrink-0">
        <div className="mb-6">
          <p className="text-2xl font-black tracking-[0.3em] text-[#0D1B2A] mb-1">SYMOSIS</p>
          <p className="text-xs font-bold text-[#1B3A6B] tracking-[0.25em]">SECURITY</p>
        </div>
        <div className="h-0.5 bg-[#1B3A6B] rounded mb-6" />
        <h2 className="text-lg font-bold text-gray-900 mb-1">Sign in to continue</h2>
        <p className="text-sm text-gray-500 mb-6">Use your Symosis Google account to access the Proposal Builder.</p>
        {error && (
          <div className="mb-5 p-3 bg-red-50 border border-red-200 rounded-xl text-sm text-red-700">
            {error === 'AccessDenied' ? 'Access denied. Only @symosis.com accounts are permitted.' : `Authentication error: ${error}`}
          </div>
        )}
        <button
          onClick={() => signIn('google', { callbackUrl })}
          className="w-full flex items-center justify-center gap-3 px-6 py-3.5 bg-white border-2 border-gray-200 rounded-xl text-gray-700 font-semibold hover:bg-gray-50 hover:border-gray-300 transition shadow-sm text-sm"
        >
          <GoogleIcon />
          Sign in with Google SSO
        </button>
        <p className="text-xs text-gray-400 mt-5">@symosis.com accounts only</p>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <div className="min-h-screen bg-[#0D1B2A] flex items-center justify-center px-6 py-10">
      <div className="w-full flex flex-col items-center">
        <Suspense fallback={<div className="bg-white rounded-2xl p-10 text-center text-gray-400">Loading...</div>}>
          <LoginForm />
        </Suspense>
        <p className="text-center text-xs text-blue-900 mt-8">Symosis Security LLC &nbsp;·&nbsp; Internal Tool &nbsp;·&nbsp; Confidential</p>
        {process.env.NEXT_PUBLIC_APP_VERSION && (
          <p className="text-center text-xs text-blue-800 mt-1.5 font-mono">{process.env.NEXT_PUBLIC_APP_VERSION}</p>
        )}
      </div>
    </div>
  );
}

function GoogleIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" fill="none">
      <path fill="#4285F4" d="M16.51 8H8.98v3h4.3c-.18 1-.74 1.48-1.6 2.04v2.01h2.6a7.8 7.8 0 0 0 2.38-5.88c0-.57-.05-.66-.15-1.18z" />
      <path fill="#34A853" d="m8.98 17 2.6-.02a7.82 7.82 0 0 0 5.27-4.48l-2.6-2.01c-.72.48-1.64.77-2.67.77-2.05 0-3.8-1.38-4.42-3.24H4.22v2.08A8 8 0 0 0 8.98 17z" />
      <path fill="#FBBC05" d="M4.56 8.02A4.88 4.88 0 0 1 4.3 6.5c0-.53.1-1.04.26-1.52V2.9H2.22a8 8 0 0 0 0 7.2l2.34-2.08z" />
      <path fill="#EA4335" d="M8.98 3.02c1.17 0 2.22.4 3.05 1.19l2.27-2.27A8 8 0 0 0 2.22 2.9l2.34 2.08a4.77 4.77 0 0 1 4.42-1.96z" />
    </svg>
  );
}
