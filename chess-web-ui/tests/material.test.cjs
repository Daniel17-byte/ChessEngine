const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const exportsObject = {};
vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/utils/material.ts', 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText, { exports: exportsObject });
const { materialBalance } = exportsObject;
const initial = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';

test('material counts the net advantage, including equal trades', () => {
    assert.equal(materialBalance(initial), 0);
    assert.equal(materialBalance(initial.replace('pppppppp', 'ppp1pppp')), 1);
    assert.equal(materialBalance(initial.replace('PPPPPPPP', 'PPP1PPPP')), -1);
    assert.equal(materialBalance(initial.replace('pppppppp', 'ppp1pppp').replace('PPPPPPPP', 'PPP1PPPP')), 0);
    assert.equal(materialBalance('4k3/8/8/8/8/8/3n4/3RK3 b - - 0 1'), 2);
});

test('promotions count current pieces and undo restores the original balance', () => {
    assert.equal(materialBalance(initial.replace('PPPPPPPP', 'QPPPPPPP')), 8);
    assert.equal(materialBalance(initial), 0);
    assert.equal(materialBalance(''), 0);
    assert.equal(materialBalance('4k3/8/8/8/8/8/8/4K3 w - - 0 1'), 0);
});
