import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import {
  describeViolations,
  findStylesheetViolations,
} from './src/themeGuard.ts';
import {
  describeContrastViolations,
  findContrastViolations,
} from './src/themeContrast.ts';

/**
 * Fails the build when a stylesheet other than theme.css hard-codes a colour,
 * font, font size or radius, or when theme.css gives a chart or severity
 * colour too little contrast against the page.
 *
 * @returns The Vite plugin.
 */
function themeTokenGuard(): Plugin {
  return {
    name: 'spanwake-theme-tokens',
    enforce: 'pre',
    transform(code, id) {
      const file = id.split('?')[0] ?? id;
      if (file.endsWith('/theme.css')) {
        const contrast = findContrastViolations(code);
        if (contrast.length > 0) {
          this.error(describeContrastViolations(contrast));
        }
        return null;
      }
      if (!file.endsWith('.css')) {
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
