import type { Config } from 'tailwindcss';

// Same setup as v1: plain Tailwind with the brand colours written inline (#1B3A6B navy,
// #1A1A2E ink, #0D1B2A login background), so screens look and feel the same.
const config: Config = {
  content: ['./app/**/*.{ts,tsx}', './components/**/*.{ts,tsx}'],
  theme: { extend: {} },
  plugins: [],
};

export default config;
