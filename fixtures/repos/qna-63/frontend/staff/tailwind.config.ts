import type { Config } from 'tailwindcss';

// Semantic tokens backed by the CSS variables in src/index.css.
const token = (name: string) => `rgb(var(--${name}) / <alpha-value>)`;

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      fontFamily: {
        sans: ['-apple-system', 'BlinkMacSystemFont', '"Segoe UI"', 'Roboto', 'Helvetica', 'Arial', 'sans-serif'],
      },
      colors: {
        canvas: token('canvas'),
        chrome: token('chrome'),
        surface: { DEFAULT: token('surface'), muted: token('surface-muted') },
        field: token('field'),
        fg: { DEFAULT: token('fg'), muted: token('fg-muted'), subtle: token('fg-subtle') },
        line: { DEFAULT: token('line'), strong: token('line-strong') },
        accent: {
          DEFAULT: token('accent'),
          hover: token('accent-hover'),
          fg: token('accent-fg'),
          text: token('accent-text'),
          soft: token('accent-soft'),
        },
        focus: token('focus'),
        success: { DEFAULT: token('success'), text: token('success-text'), soft: token('success-soft') },
        warning: { DEFAULT: token('warning'), text: token('warning-text'), soft: token('warning-soft') },
        danger: {
          DEFAULT: token('danger'),
          hover: token('danger-hover'),
          fg: token('danger-fg'),
          text: token('danger-text'),
          soft: token('danger-soft'),
        },
        ai: { DEFAULT: token('ai'), text: token('ai-text'), soft: token('ai-soft') },
      },
      boxShadow: {
        card: '0 1px 2px rgb(var(--shadow) / 0.06), 0 4px 16px -4px rgb(var(--shadow) / 0.10)',
      },
    },
  },
  plugins: [],
} satisfies Config;
