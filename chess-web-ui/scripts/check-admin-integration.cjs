// Requires the real gateway (8080) and AI API (5050). Reads a local key without printing it.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { io } = require('socket.io-client');
const publicUrl = process.env.CHESS_TEST_URL;
const api = publicUrl ? `${publicUrl}/api/admin` : 'http://127.0.0.1:8080/api/admin';
const origin = publicUrl || 'http://127.0.0.1:3000';
const clients = [];
let cookie = '';
async function request(route, method = 'GET', body) {
    return fetch(api + route, {
        method, headers: { Origin: origin, ...(cookie ? { Cookie: cookie } : {}),
            ...(body ? { 'Content-Type': 'application/json' } : {}) },
        ...(body ? { body: JSON.stringify(body) } : {}), signal: AbortSignal.timeout(10000),
    });
}
function socket(transport, authorized) {
    return new Promise((resolve, reject) => {
        const client = io(publicUrl || 'http://127.0.0.1:5050', { transports: [transport], reconnection: false,
            extraHeaders: { Origin: origin, ...(authorized ? { Cookie: cookie } : {}) } });
        clients.push(client);
        const timer = setTimeout(() => reject(new Error(`${transport}: timeout`)), 10000);
        client.on('connect_error', error => {
            clearTimeout(timer);
            if (authorized) reject(error); else resolve(client);
        });
        client.on('connect', () => {
            if (!authorized) { clearTimeout(timer); reject(new Error('Anonymous socket accepted')); }
        });
        client.on('training_status', data => {
            clearTimeout(timer);
            try { assert.equal(typeof data.is_training, 'boolean'); resolve(client); }
            catch(error) { reject(error); }
        });
    });
}
(async () => {
    try {
        assert.equal((await request('/models')).status, 401);
        const invalid = await request('/session', 'POST', { token: 'invalid' });
        assert.equal(invalid.status, 401);
        assert.equal(typeof (await invalid.json()).error, 'string');
        await socket('websocket', false);
        const token = fs.readFileSync(path.resolve(__dirname, '../../ai-engine/.admin-token'), 'utf8').trim();
        const login = await request('/session', 'POST', { token });
        assert.equal(login.status, 200);
        const header = login.headers.get('set-cookie');
        assert.ok(header.includes('HttpOnly') && header.includes('SameSite=Strict'));
        cookie = header.split(';')[0];
        for (const route of ['/session', '/strategies', '/training/status', '/training/datasets', '/models', '/benchmarks']) {
            const response = await request(route);
            assert.equal(response.status, 200, route);
            if (!publicUrl) assert.equal(response.headers.get('access-control-allow-origin'), origin, `${route} CORS`);
            await response.json();
        }
        const sockets = await Promise.all([socket('websocket', true), socket('polling', true)]);
        const disconnected = Promise.all(sockets.map(client => new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error('Logout did not disconnect socket')), 10000);
            client.once('disconnect', () => { clearTimeout(timer); resolve(); });
        })));
        assert.equal((await request('/session', 'DELETE')).status, 200);
        cookie = '';
        await disconnected;
        assert.equal((await request('/models')).status, 401);
        console.log('PASS: real gateway login/CORS/cookie, protected REST, anonymous socket rejection, websocket/polling and logout.');
    } finally {
        if (cookie) { await request('/session', 'DELETE').catch(() => {}); }
        clients.forEach(client => client.disconnect());
    }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
