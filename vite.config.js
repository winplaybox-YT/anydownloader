import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { execSync } from 'node:child_process';

const builtAt = new Date();
let commit = 'dev';
try { commit = execSync('git rev-parse --short HEAD').toString().trim(); } catch { /* not a git checkout */ }

export default defineConfig({
  plugins: [react(), tailwindcss()],
  define: {
    __APP_VERSION__: JSON.stringify(builtAt.toISOString().slice(0, 10).replace(/-/g, '.')),
    __APP_BUILD__: JSON.stringify(commit),
    __APP_BUILT_AT__: JSON.stringify(builtAt.toISOString()),
  },
  build: {
    rollupOptions: {
      input: './dev.html',
      output: {
        entryFileNames: 'assets/app-[hash].js',
        chunkFileNames: 'assets/[name]-[hash].js',
        assetFileNames: 'assets/style-[hash].[ext]'
      }
    }
  }
});
