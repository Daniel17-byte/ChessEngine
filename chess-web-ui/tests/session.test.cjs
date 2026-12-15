const {test} = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const ts = require("typescript");
const source = ts.transpileModule(fs.readFileSync("src/api/authApi.ts", "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
}).outputText;
function api(fetch, dispatchEvent = () => {}) {
    const exports = {};
    vm.runInNewContext(source, { exports, process: { env: {} }, Headers, Event, fetch, window: { dispatchEvent } });
    return exports;
}

test("concurrent protected requests rotate once and retry once", async () => {
    let refreshes = 0, calls = 0;
    const client = api(async (url, opts) => {
        assert.equal(opts.credentials, "include");
        assert.equal(opts.headers.get("X-Chess-Request"), "1");
        if (url === "/api/users/refresh") {
            refreshes++;
            return new Response(null, {status: 200});
        }
        calls++;
        return new Response(null, {status: refreshes ? 200 : 401});
    });
    const results = await Promise.all([1, 2].map(() => client.accountFetch("/api/stats/win/alice", {method:"POST"})));
    assert.equal(refreshes, 1);
    assert.equal(calls, 4);
    assert.ok(results.every(r => r.ok));
});

test("expired refresh ends the session without a retry loop", async () => {
    let calls = 0, ended = 0;
    const client = api(async () => {calls++; return new Response(null, {status:401});}, () => ended++);
    assert.equal(await client.getCurrentUser(), null);
    assert.equal(calls, 3);
    assert.equal(ended, 1);
});

test("forbidden request is not retried", async () => {
    let calls = 0;
    const client = api(async () => {calls++; return new Response(null, {status:403});});
    assert.equal((await client.accountFetch("/api/users")).status, 403);
    assert.equal(calls, 1);
});
