import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [react()],
  build: { outDir: '../dist', emptyOutDir: true },
  // "npm run dev:web" serves the page and forwards API calls to "python -m app".
  server: { proxy: { '/api': 'http://localhost:3000', '/mcp': 'http://localhost:3000' } },
});
