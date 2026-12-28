'use strict';
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');

const files = {
  'index.html': 'text/html',
  'tokens.css': 'text/css',
  'navigation.css': 'text/css',
  'style.css': 'text/css',
  'install.js': 'application/javascript',
  'screens/search.png': 'image/png',
  'screens/runtime.png': 'image/png',
  'screens/project-setup.png': 'image/png',
};

async function serveHomepage(route) {
  const url = new URL(route.request().url());
  const prefix = '/joongi-skills/';
  if (!['https://pages.example', 'http://preview.local'].includes(url.origin)) return route.abort();
  const name = url.pathname.slice(prefix.length) || 'index.html';
  if (!url.pathname.startsWith(prefix) || !Object.hasOwn(files, name))
    return route.fulfill({ status: 404, body: '' });
  return route.fulfill({
    contentType: files[name],
    body: readFileSync(resolve(__dirname, '../../site', name)),
  });
}

module.exports = { serveHomepage };
