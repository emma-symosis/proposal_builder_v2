import { auth, authEnabled } from '@/auth';
import { NextRequest, NextResponse } from 'next/server';

/**
 * Passes the browser's requests on to the Python API, adding who the user is.
 *
 * The browser never talks to the Python API directly. This server checks the Google
 * sign-in, then forwards the request with the shared key (PB_API_KEY) and the user's email,
 * which the API records on decisions. Only the API's own routes are forwarded.
 */
const BACKEND = process.env.PB_BACKEND_URL ?? 'http://127.0.0.1:8000';
const ALLOWED_ROOTS = new Set(['runs', 'library', 'steps', 'health', 'config']);

async function forward(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  let email = 'local user';
  if (authEnabled()) {
    const session = await auth();
    if (!session?.user?.email) return NextResponse.json({ detail: 'Not signed in' }, { status: 401 });
    email = session.user.email;
  }
  const { path } = await ctx.params;
  if (!path.length || !ALLOWED_ROOTS.has(path[0]) || path.some((p) => p === '..' || p === '.')) {
    return NextResponse.json({ detail: 'Not found' }, { status: 404 });
  }

  const headers = new Headers({ 'x-pb-user': email });
  const contentType = req.headers.get('content-type');
  if (contentType) headers.set('content-type', contentType);
  if (process.env.PB_API_KEY) headers.set('x-pb-key', process.env.PB_API_KEY);

  let res: Response;
  try {
    res = await fetch(`${BACKEND}/${path.map(encodeURIComponent).join('/')}${req.nextUrl.search}`, {
      method: req.method,
      headers,
      body: req.method === 'GET' || req.method === 'HEAD' ? undefined : await req.arrayBuffer(),
      cache: 'no-store',
    });
  } catch {
    return NextResponse.json(
      { detail: `Can't reach the pipeline API at ${BACKEND}. Is it running? (cd backend && uv run uvicorn proposal_builder.api.app:app)` },
      { status: 502 },
    );
  }

  const out = new Headers();
  for (const h of ['content-type', 'content-disposition']) {
    const v = res.headers.get(h);
    if (v) out.set(h, v);
  }
  return new NextResponse(res.body, { status: res.status, headers: out });
}

export { forward as GET, forward as POST };
