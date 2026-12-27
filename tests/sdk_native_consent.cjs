'use strict';
const assert = require('node:assert/strict');
const { mkdtempSync, rmSync, existsSync, readFileSync } = require('node:fs');
const { join, resolve } = require('node:path');
const { tmpdir } = require('node:os');
const { Client } = require('@modelcontextprotocol/sdk/client/index.js');
const { StdioClientTransport } = require('@modelcontextprotocol/sdk/client/stdio.js');
const { ElicitRequestSchema } = require('@modelcontextprotocol/sdk/types.js');
const modern = require('@modelcontextprotocol/client');
const { StdioClientTransport: ModernStdio } = require('@modelcontextprotocol/client/stdio');
const directory = mkdtempSync(join(tmpdir(), 'joongi-native-consent-'));
async function main() {
  for (const v2 of [true, false])
    for (const bridged of [false, true])
      for (const action of ['accept', 'decline', 'cancel', 'defer']) {
        const state = join(directory, `${v2}-${bridged}-${action}`);
        const Host = v2 ? modern.Client : Client;
        const client = new Host(
          { name: 'host-form-test', version: '1' },
          {
            capabilities: { elicitation: { form: {} } },
            ...(v2 ? { versionNegotiation: { mode: { pin: '2026-07-28' } } } : {}),
          },
        );
        let forms = 0;
        client.setRequestHandler(
          v2 ? 'elicitation/create' : ElicitRequestSchema,
          async (request) => {
            forms++;
            const params = request.params ?? request;
            assert.equal(params.mode, 'form');
            assert.equal(params.requestedSchema.properties.request_0.default, false);
            assert(!JSON.stringify(request).includes('fake-sdk-credential'));
            if (action === 'defer') return { action: 'accept', content: {} };
            return action === 'accept' ? { action, content: { request_0: true } } : { action };
          },
        );
        const Transport = v2 ? ModernStdio : StdioClientTransport;
        const transport = new Transport({
          command: process.env.PYTHON || 'python3',
          args: [
            '-B',
            '-m',
            'tests.fixtures.approval_sdk',
            state,
            ...(bridged ? ['--bridge'] : []),
          ],
          cwd: resolve(__dirname, '..'),
          env: { ...process.env },
          stderr: 'inherit',
        });
        try {
          await client.connect(transport);
          if (v2) assert.equal(client.getProtocolEra(), 'modern');
          await client.listTools();
          const result = await client.callTool({
            name: 'protected__echo',
            arguments: { message: 'synthetic native consent' },
          });
          assert.equal(
            forms,
            1,
            'v2=' + v2 + ' bridge=' + bridged + ' result=' + JSON.stringify(result),
          );
          assert(
            !existsSync(join(state, 'browser-opened')),
            'A supported host must not open an approval browser',
          );
          const saved = await client.callTool({
            name: 'hub_call',
            arguments: {
              name: 'hub_secret',
              arguments: { action: 'request', kind: 'api_key', alias: 'billing', lifetime: 'once' },
            },
          });
          assert.equal(forms, 2);
          assert(!JSON.stringify(saved).includes('fake-sdk-credential'));
          assert.equal(
            JSON.parse(saved.content[0].text).status,
            action === 'accept' ? 'approved' : action === 'defer' ? 'pending' : 'denied',
          );
          assert(!existsSync(join(state, 'browser-opened')));
          if (action === 'accept') {
            assert.equal(result.structuredContent.data, 'synthetic native consent');
            assert.equal(
              readFileSync(join(state, 'executed.jsonl'), 'utf8').trim().split('\n').length,
              1,
            );
          } else {
            assert.equal(result.isError, false);
            assert.equal(result.structuredContent.execution, 'not_started');
            assert.equal(
              result.structuredContent.status,
              action === 'defer' ? 'approval_required' : 'denied',
            );
            assert.equal(
              result.structuredContent.host_consent,
              action === 'defer' ? 'not_selected' : action,
            );
            assert(
              !existsSync(join(state, 'executed.jsonl')),
              'Declined/cancelled tool must not execute',
            );
            if (action === 'defer') {
              const fallback = await client.callTool({
                name: 'hub_approval_request',
                arguments: { approval_id: result.structuredContent.approval_id },
              });
              assert.equal(fallback.isError, undefined);
              assert(
                existsSync(join(state, 'browser-opened')),
                'An explicit owner request must still open the fallback inbox',
              );
            }
          }
        } finally {
          await client.close();
        }
      }
  console.log(
    'Official SDK native consent (2025 and 2026): pure stdio and local HTTP bridge; accept executes once, decline/cancel never execute, no browser or credential disclosure.',
  );
}
main()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(() => rmSync(directory, { recursive: true, force: true }));
