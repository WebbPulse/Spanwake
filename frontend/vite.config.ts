import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import {
  describeViolations,
  findStylesheetViolations,
} from './src/themeGuard.ts';

/**
 * Fails the build when a stylesheet other than theme.css hard-codes a colour,
 * font, font size or radius.
 *
 * @returns The Vite plugin.
 */
function themeTokenGuard(): Plugin {
  return {
    name: 'spanwake-theme-tokens',
    enforce: 'pre',
    transform(code, id) {
      const file = id.split('?')[0] ?? id;
      if (!file.endsWith('.css') || file.endsWith('/theme.css')) {
        return null;
      }
      const violations = findStylesheetViolations(code);
      if (violations.length > 0) {
        this.error(describeViolations(file, violations));
      }
      return null;
    },
  };
}

export default defineConfig({
  plugins: [themeTokenGuard(), react()],
  server: { port: 5173, host: true },
});
