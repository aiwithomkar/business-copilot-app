import { fileURLToPath } from 'node:url';
import { defineConfig, loadEnv, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { createSpeechMiddleware } from './server/speechProxy';
import { createCallingMiddleware } from './server/callingProxy';
import { createTelegramMiddleware } from './server/telegramProxy';

export default defineConfig(() => {
  // Backend credentials remain in Node memory. Never expose them through define or VITE_.
  const backendDirectory = fileURLToPath(new URL('..', import.meta.url));
  const environment = loadEnv('', backendDirectory, '');
  const apiKey = environment.OPERATOR_API_KEY || '';
  const speechProxy: Plugin = {
    name: 'kana-local-speech',
    configureServer(server) {
      server.middlewares.use(createSpeechMiddleware({ apiKey, port: server.config.server.port || 5173 }));
      server.middlewares.use(createCallingMiddleware({ apiKey, port: server.config.server.port || 5173 }));
      server.middlewares.use(createTelegramMiddleware({ apiKey, port: server.config.server.port || 5173 }));
    },
    configurePreviewServer(server) {
      server.middlewares.use(createSpeechMiddleware({ apiKey, port: server.config.preview.port || 4173 }));
      server.middlewares.use(createCallingMiddleware({ apiKey, port: server.config.preview.port || 4173 }));
      server.middlewares.use(createTelegramMiddleware({ apiKey, port: server.config.preview.port || 4173 }));
    },
  };
  return {
    plugins: [react(), speechProxy],
    server: { host: '127.0.0.1', port: 5173, strictPort: true },
    preview: { host: '127.0.0.1', port: 4173, strictPort: true },
  };
});
