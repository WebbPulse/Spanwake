import { reactConfig } from '@webbpulse/eslint-config/react';

export default reactConfig({
  project: ['./tsconfig.app.json', './tsconfig.node.json'],
  tsconfigRootDir: import.meta.dirname,
  prettier: true,
});
