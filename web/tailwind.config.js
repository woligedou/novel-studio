/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        canvas: 'var(--canvas)',
        surface: 'var(--surface)',
        'surface-2': 'var(--surface-2)',
        paper: 'var(--paper)',
        ink: 'var(--ink)',
        'ink-2': 'var(--ink-2)',
        muted: 'var(--muted)',
        line: 'var(--line)',
        'line-strong': 'var(--line-strong)',
        primary: 'var(--primary)',
        'primary-hover': 'var(--primary-hover)',
        'primary-soft': 'var(--primary-soft)',
        warn: 'var(--warn)',
        'warn-soft': 'var(--warn-soft)',
        error: 'var(--error)',
        'error-soft': 'var(--error-soft)',
        ok: 'var(--ok)',
        'ok-soft': 'var(--ok-soft)',
      },
      fontFamily: {
        ui: 'var(--font-ui)',
        prose: 'var(--font-prose)',
        mono: 'var(--font-mono)',
      },
      borderRadius: {
        DEFAULT: '6px',
      },
      maxWidth: {
        measure: '46rem',
      },
    },
  },
  plugins: [],
}
