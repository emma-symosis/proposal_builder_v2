import { auth } from '@/auth';
import { NextResponse } from 'next/server';

// Same gate as v1: every page and API call needs a signed-in @symosis.com user, except
// when Google sign-in isn't configured (local development).
export default auth((req) => {
  if (!process.env.AUTH_GOOGLE_ID) return NextResponse.next();
  if (req.nextUrl.pathname.startsWith('/api/auth')) return NextResponse.next();
  if (!req.auth) {
    if (req.nextUrl.pathname.startsWith('/api/')) {
      return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
    }
    const loginUrl = new URL('/login', req.nextUrl.origin);
    loginUrl.searchParams.set('callbackUrl', req.nextUrl.pathname);
    return NextResponse.redirect(loginUrl);
  }
});

export const config = {
  matcher: ['/((?!_next/static|_next/image|favicon\\.ico|login|api/auth).*)'],
};
