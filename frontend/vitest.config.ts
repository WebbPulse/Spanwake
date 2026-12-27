import react from '@vitejs/plugin-react';
import { defineAppTestConfig } from '@webbpulse/vitest-config';

export default defineAppTestConfig({ plugins: [react()] });
