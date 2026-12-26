import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  // Font responses must be served from this origin under the appliance CSP.
  build: { assetsInlineLimit: path => path.endsWith('.woff2') ? false : undefined },
  server: {
    port: 3000,
    host: '127.0.0.1',
    proxy: {
      '/api': {
        target: process.env.FACTORIX_BACKEND_TARGET || 'http://127.0.0.1:8080',
        changeOrigin: true,
      },
      // The live stream (lib/liveStream.ts) connects to `/stream`; without this entry the dev server
      // never delivers pushes and every page falls back to polling.
      '/stream': {
        target: process.env.FACTORIX_WS_TARGET || 'ws://127.0.0.1:8080',
        ws: true,
      },
    },
  },
});
