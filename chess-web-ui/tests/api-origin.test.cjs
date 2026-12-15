const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
function load(file, requests) {
    const exports = {};
    const socket = { on() {}, disconnect() {} };
    vm.runInNewContext(ts.transpileModule(fs.readFileSync(`src/api/${file}.ts`, 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS },
    }).outputText, {
        exports, process: { env: {} }, console, AbortSignal, Headers,
        window: { location: { protocol: 'http:', hostname: '192.168.1.166', port: '13000' } },
        require: () => ({ io: url => { requests.push(url); return socket; } }),
        fetch: async url => { requests.push(url); return { ok: true, text: async () => JSON.stringify({authorized: false}), json: async () => ({}) }; },
    });
    return exports;
}
test('browser API calls stay on the public origin at any host or port', async () => {
    const calls = [];
    await load('authApi', calls).getAllUsers();
    await load('chessApi', calls).getBoard();
    await load('adminApi', calls).adminSession('GET');
    assert.deepEqual(calls, ['/api/users', '/api/game/get_board', '/api/admin/session']);
});
test('training socket uses the current public origin without a backend port', () => {
    const calls = [];
    load('adminApi', calls).connectTrainingSocket(() => {})();
    assert.deepEqual(calls, [undefined]);
});
