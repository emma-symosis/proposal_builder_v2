import NextAuth from 'next-auth';
import Google from 'next-auth/providers/google';

// Google sign-in restricted to @symosis.com, as in v1.
export const { handlers, signIn, signOut, auth } = NextAuth({
  providers: [
    Google({
      clientId: process.env.AUTH_GOOGLE_ID!,
      clientSecret: process.env.AUTH_GOOGLE_SECRET!,
    }),
  ],
  callbacks: {
    signIn({ profile }) {
      if (!profile?.email) return false;
      return profile.email.endsWith('@symosis.com');
    },
  },
  pages: { signIn: '/login', error: '/login' },
  // Local development without Google sign-in: the library still needs a secret to start,
  // but nothing is signed with it because sign-in is skipped. Production sets AUTH_SECRET.
  secret: process.env.AUTH_SECRET ?? (process.env.AUTH_GOOGLE_ID ? undefined : 'local-development-only'),
});

/** True when Google sign-in is configured. Without it (local development) sign-in is skipped, as in v1. */
export const authEnabled = () => Boolean(process.env.AUTH_GOOGLE_ID);
