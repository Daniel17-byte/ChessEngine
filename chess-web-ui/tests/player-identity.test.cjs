const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const { webcrypto } = require('node:crypto');
const code = ts.transpileModule(fs.readFileSync('src/utils/playerIdentity.ts', 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText;
function identity(storage, user = null) {
    const exports = {};
    vm.runInNewContext(code, { exports, localStorage: storage,
        sessionStorage: { getItem: () => JSON.stringify(user) },
        crypto: { getRandomValues: bytes => webcrypto.getRandomValues(bytes) } });
    return exports.getPlayerIdentity;
}
test('guest identity works on HTTP without randomUUID and persists across reload', () => {
    const values = new Map();
    const storage = { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) };
    const first = identity(storage)();
    assert.match(first.playerId, /^guest-[a-f0-9]{32}$/);
    assert.equal(identity(storage)().playerId, first.playerId);
});
test('blocked storage keeps a stable identity within the tab', () => {
    const getIdentity = identity({ getItem() { throw Error('blocked'); }, setItem() { throw Error('blocked'); } });
    assert.equal(getIdentity().playerId, getIdentity().playerId);
});
test('authenticated players keep their account identity', () => {
    assert.equal(identity({}, { uuid: 'account-id', username: 'Dani' })().playerId, 'account-id');
});
