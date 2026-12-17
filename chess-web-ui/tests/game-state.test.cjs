const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, dependencies = {}, globals = {}) {
    const output = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
        compilerOptions: { esModuleInterop: true, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.React },
    }).outputText;
    const exports = {};
    vm.runInNewContext(output, { exports, require: name => dependencies[name], console, ...globals });
    return exports;
}

function identity(stored, guest) {
    const values = new Map(guest ? [['guest_matchmaking_player_id', guest]] : []);
    return load('src/utils/playerIdentity.ts', {}, {
        sessionStorage: { getItem: () => stored },
        localStorage: { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) },
        crypto: { randomUUID: () => 'new-id' },
    }).getPlayerIdentity;
}

test('matchmaking and moves use UUID while keeping the display name', () => {
    const getIdentity = identity(JSON.stringify({ uuid: 'user-123', username: 'Daniel' }));
    assert.equal(getIdentity().playerId, 'user-123');
    assert.equal(getIdentity().playerName, 'Daniel');
});
test('legacy accounts without a UUID use their username', () => {
    assert.equal(identity('{"username":"Daniel"}')().playerId, 'Daniel');
});
test('guests keep the same identity even with corrupt or null saved login', () => {
    for (const stored of ['{invalid', 'null', null]) {
        assert.equal(identity(stored, 'guest-existing')().playerId, 'guest-existing');
        const getIdentity = identity(stored);
        assert.equal(getIdentity().playerId, 'guest-new-id');
        assert.equal(getIdentity().playerId, 'guest-new-id');
    }
});

function provider(api, saved = null) {
    const slots = [];
    let index = 0;
    let effects = [];
    let value;
    const react = {
        createContext: () => ({ Provider: 'provider' }),
        createElement: (_, props) => { value = props.value; },
        useState: initial => {
            const i = index++;
            if (!(i in slots)) slots[i] = initial;
            return [slots[i], next => { slots[i] = typeof next === 'function' ? next(slots[i]) : next; }];
        },
        useRef: initial => {
            const i = index++;
            return slots[i] ||= { current: initial };
        },
        useCallback: callback => callback,
        useEffect: effect => effects.push(effect),
    };
    const module = load('src/context/ChessContext.tsx', {
        react,
        '../api/gameUpdates': { watchGame: () => () => {} },
        '../api/chessApi': { setPlayerColor: async () => true, ...api },
        '../api/statsApi': {},
        '../utils/playerIdentity': { getPlayerIdentity: () => ({ playerId: 'uuid' }) },
    }, { window: { setInterval: () => 1, clearInterval() {} }, sessionStorage: { getItem: key => key === "activeGame" ? saved : null, setItem() {}, removeItem() {} }, localStorage: { getItem: () => null } });
    return {
        render() { index = 0; effects = []; module.ChessProvider({ children: null }); return value; },
        sync() { return effects[0](); },
        restore() { effects[1](); },
    };
}

test('a failed reset preserves the board and active game', async () => {
    const p = provider({ resetBoard: async () => null });
    let state = p.render();
    state.setFen('existing position');
    state.setGameSettings('ai', 'white');
    state = p.render();
    await state.resetGame();
    state = p.render();
    assert.equal(state.fen, 'existing position');
    assert.equal(state.gameStarted, true);
    assert.equal(state.isLoading, false);
});

test('simultaneous moves produce only one request', async () => {
    let resolve;
    let requests = 0;
    const p = provider({ makeMove: () => { requests++; return new Promise(done => { resolve = done; }); } });
    p.render().setGameSettings('ai', 'white');
    const state = p.render();
    const first = state.makePlayerMove('e2', 'e4');
    assert.equal(await state.makePlayerMove('d2', 'd4'), false);
    resolve({ board: 'new position' });
    assert.equal(await first, true);
    assert.equal(requests, 1);
});

test('PvP synchronization does not reopen a dismissed result', async () => {
    const p = provider({ getBoard: async () => ({ board: 'final', is_checkmate: true, turn: 'black' }) });
    p.render().setGameSettings('pvp', 'white', undefined, { matchId: 1 });
    p.render();
    const stop = p.sync();
    await new Promise(setImmediate);
    assert.equal(p.render().gameResult, 'win');
    p.render().dismissGameResult();
    stop();
    p.render();
    p.sync();
    await new Promise(setImmediate);
    const state = p.render();
    assert.equal(state.gameResult, null);
    assert.equal(state.isGameOver, true);
    assert.equal(await state.makePlayerMove('e2', 'e4'), false);
});

test('PvP sends the matchmaking identity with the move', async () => {
    let sent;
    const p = provider({ makeMove: async (move, context) => {
        sent = { move, ...context };
        return { board: 'updated' };
    } });
    p.render().setGameSettings('pvp', 'white', undefined, { matchId: 42 });
    assert.equal(await p.render().makePlayerMove('e2', 'e4'), true);
    assert.equal(sent.playerId, 'uuid');
    assert.equal(sent.matchId, 42);
    assert.equal(sent.move, 'e2e4');
});

test('undo restores the server position and history and is unavailable in PvP', async () => {
    let calls = 0;
    const p = provider({ undoMove: async () => { calls++; return { board: 'restored', moves: [], last_move: null, is_check: false }; } });
    let state = p.render();
    state.setGameSettings('ai', 'white');
    state = p.render();
    await state.undoPlayerMove();
    state = p.render();
    assert.equal(state.fen, 'restored');
    assert.equal(state.moves.length, 0);
    state.setGameSettings('pvp', 'white');
    state = p.render();
    await state.undoPlayerMove();
    assert.equal(calls, 1);
});

test('failed undo preserves position and exposes the error', async () => {
    const p = provider({ undoMove: async () => { throw new Error('Connection interrupted'); } });
    let state = p.render();
    state.setGameSettings('ai', 'white');
    state.setFen('current');
    state = p.render();
    await state.undoPlayerMove();
    state = p.render();
    assert.equal(state.fen, 'current');
    assert.match(state.error, /Connection interrupted|Could not undo/);
});

test('accepted player move is visible while the separate AI reply is pending', async () => {
    let reply;
    const p = provider({
        makeMove: async (_, context) => {
            assert.equal(context.deferAi, true);
            return {board:'human position', moves:[{uci:'e2e4'}], ai_pending:true};
        },
        requestAiReply: () => new Promise(resolve => {reply=resolve;}),
    });
    p.render().setGameSettings('ai','white');
    const pending = p.render().makePlayerMove('e2','e4');
    await new Promise(setImmediate);
    assert.equal(p.render().fen,'human position');
    assert.equal(p.render().moves.length,1);
    assert.equal(p.render().isLoading,true);
    reply({board:'AI position',moves:[{uci:'e2e4'},{uci:'e7e5'}],ai_move:'e7e5'});
    assert.equal(await pending,true);
    assert.equal(p.render().fen,'AI position');
    assert.equal(p.render().isLoading,false);
});

test('reload resumes the pending AI move only for the original player', async () => {
    let calls = 0;
    const saved = owner => JSON.stringify({ owner, type: 'ai', color: 'white', options: { aiMatchId: 'ai-one' } });
    const other = provider({}, saved('different'));
    other.render();
    other.restore();
    assert.equal(other.render().gameStarted, false);
    const p = provider({
        getBoard: async () => calls ? { board: 'answered' } : { board: 'pending', ai_pending: true },
        requestAiReply: async ({matchId}) => {
            assert.equal(matchId, 'ai-one');
            calls++;
            return {};
        },
    }, saved('uuid'));
    p.render();
    p.restore();
    assert.equal(p.render().gameStarted, true);
    p.sync();
    await new Promise(setImmediate);
    assert.equal(p.render().fen, 'answered');
    assert.equal(calls, 1);
});

test('reading privacy preferences does not create an identifier', () => {
    const current = identity(null);
    assert.equal(current(false).playerId, '');
    assert.equal(current().playerId, 'guest-new-id');
    assert.equal(current(false).playerId, 'guest-new-id');
});

test('review storage requires opt-in and withdrawal only clears this profile', () => {
    const values = new Map([['reviews:other','[]'], ['reviews:me','[{"id":"old"}]']]);
    const api = load('src/utils/review.ts', {}, {localStorage:{
        getItem:key=>values.get(key), setItem:(key,v)=>values.set(key,v), removeItem:key=>values.delete(key)
    }});
    assert.equal(api.recent('me').length, 0);
    api.saveReviews('me', [{id:'new'}]);
    assert.equal(values.get('reviews:me'), '[{"id":"old"}]');
    api.setHistoryPreference('me',true);
    api.saveReviews('me', Array.from({length:12},(_,id)=>({id})));
    assert.equal(api.recent('me').length,10);
    api.setHistoryPreference('me',false);
    api.saveReviews('me', [{id:'late'}]);
    assert.equal(values.has('reviews:me'),false);
    assert.equal(values.has('reviewOptIn:me'),false);
    assert.equal(values.has('reviews:other'),true);
});
