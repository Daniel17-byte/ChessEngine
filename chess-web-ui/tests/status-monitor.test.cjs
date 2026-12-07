const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');

function harness() {
    const exports = {};
    const timers = new Map();
    let next = 0, socket, disconnected = false;
    const requests = [], values = [], available = [];
    vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/utils/statusMonitor.ts', 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS },
    }).outputText, {
        exports,
        setTimeout: callback => { timers.set(++next, callback); return next; },
        clearTimeout: id => timers.delete(id),
    });
    const stop = exports.monitorStatus(
        () => new Promise((resolve, reject) => requests.push({ resolve, reject })),
        receive => { socket = receive; return () => { disconnected = true; }; },
        value => values.push(value), value => available.push(value),
    );
    return { stop, requests, values, available, timers,
        socket: value => socket(value), disconnected: () => disconnected,
        tick: () => { const [id, callback] = timers.entries().next().value; timers.delete(id); callback(); },
    };
}
const flush = () => new Promise(resolve => setImmediate(resolve));

test('a late REST reply cannot overwrite a newer socket event', async () => {
    const h = harness();
    h.socket('running');
    h.requests[0].resolve('idle');
    await flush();
    assert.deepEqual(h.values, ['running']);
    assert.deepEqual(h.available, [true]);
    h.stop();
});

test('polls never overlap and recover after an unavailable status', async () => {
    const h = harness();
    assert.equal(h.timers.size, 0);
    h.requests[0].resolve(null);
    await flush();
    assert.deepEqual(h.available, [false]);
    h.tick();
    assert.equal(h.timers.size, 0);
    h.requests[1].resolve('completed');
    await flush();
    assert.deepEqual(h.available, [false, true]);
    assert.deepEqual(h.values, ['completed']);
    h.stop();
});

test('cleanup ignores pending replies and socket callbacks', async () => {
    const h = harness();
    h.stop();
    h.socket('running');
    h.requests[0].resolve('idle');
    await flush();
    assert.deepEqual(h.values, []);
    assert.equal(h.timers.size, 0);
    assert.equal(h.disconnected(), true);
});

test('rejected requests schedule a retry without clearing displayed data', async () => {
    const h = harness();
    h.requests[0].resolve('running');
    await flush();
    h.tick();
    h.requests[1].reject(new Error('offline'));
    await flush();
    assert.deepEqual(h.values, ['running']);
    assert.deepEqual(h.available, [true, false]);
    assert.equal(h.timers.size, 1);
    h.stop();
});
