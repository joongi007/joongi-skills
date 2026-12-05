import globals from 'globals';

export default [
  {
    files: ['**/*.{js,cjs,mjs}'],
    rules: {
      'no-dupe-args': 'error',
      'no-dupe-keys': 'error',
      'no-undef': 'error',
      'no-unreachable': 'error',
      'no-unused-vars': ['error', { args: 'none', caughtErrors: 'none' }],
    },
  },
  {
    files: ['scripts/**/*.mjs', 'tests/**/*.{cjs,mjs}'],
    languageOptions: { globals: { ...globals.node, ...globals.browser } },
  },
  {
    files: ['frontend/**/*.js', 'joongi_hub/static/**/*.js', 'site/**/*.js'],
    languageOptions: { globals: globals.browser },
  },
  {
    files: ['joongi_hub/static/app-relay.js'],
    languageOptions: { globals: { __JOONGI_SOURCE__: 'readonly' } },
  },
];
