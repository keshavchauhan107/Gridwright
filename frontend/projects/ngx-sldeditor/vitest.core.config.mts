import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

// Framework-agnostic core tests (ported 1:1 from the React original's suite).
// Run from frontend/: `npm run sld:test:core`.
export default defineConfig({
  root: fileURLToPath(new URL('.', import.meta.url)),
  test: {
    include: ['tests/core/**/*.test.ts'],
    environment: 'node',
  },
});
