import type { NextConfig } from 'next';

const nextConfig: NextConfig = {
  env: {
    // Shown in the header badge, as in v1.
    NEXT_PUBLIC_APP_VERSION: process.env.NEXT_PUBLIC_APP_VERSION ?? 'v2',
  },
};

export default nextConfig;
