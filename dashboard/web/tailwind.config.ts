import type { Config } from 'tailwindcss';

export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        canvas: '#131314',
        surface: '#1E1F20',
        panel: '#1A1C1E',
        hairline: '#282A2D',
        ink: '#E3E5E8',
        muted: '#8E9299',
        quantGreen: '#34D399',
        quantAmber: '#F59E0B',
        quantRed: '#F87171',
        quantCyan: '#38BDF8',
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', '-apple-system', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
    },
  },
  plugins: [],
} satisfies Config;
