import { defineConfig } from 'vite';

export default defineConfig({
  build: { outDir: 'dist/client' },
  server: {
    host: '0.0.0.0',
    allowedHosts: ['terminal.local'],
    proxy: { '/api': { target: process.env.UNICOMPUTE_API_ORIGIN || 'http://127.0.0.1:8000' } }
  }
});
