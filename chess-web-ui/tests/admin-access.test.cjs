const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');

test('an older session check cannot undo administrator login', async () => {
    const slots = []; let index = 0, effect, resolveCheck;
    const React = {
        Fragment: 'fragment',
        createElement: (type, props, ...children) => ({ type, props: props || {}, children }),
        useState: initial => {
            const i = index++;
            if (!(i in slots)) slots[i] = initial;
            return [slots[i], value => { slots[i] = value; }];
        },
        useRef: initial => {
            const i = index++;
            return slots[i] ||= { current: initial };
        },
        useEffect: callback => { effect = callback; },
    };
    const module = { exports: {} };
    const output = ts.transpileModule(fs.readFileSync('src/components/AdminAccess.tsx', 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText;
    vm.runInNewContext(output, { exports: module.exports, console,
        setInterval: () => 1, clearInterval: () => {},
        require: name => name === 'react' ? React : name === 'react/jsx-runtime' ? {
            Fragment: 'fragment', jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }),
        } : name === './Layout' ? { Layout: 'layout' } : {
            adminSession: method => method === 'GET'
                ? new Promise(resolve => { resolveCheck = resolve; })
                : Promise.resolve({ authorized: true }),
        },
    });
    const render = () => { index = 0; return module.exports.default({ children: 'dashboard' }); };
    const before = render();
    const cleanup = effect();
    await before.props.children.props.onSubmit({ preventDefault() {} });
    resolveCheck({ authorized: false, configured: true });
    await new Promise(resolve => setImmediate(resolve));
    const after = render();
    assert.equal(after.type, 'fragment');
    assert.ok(after.props.children.includes('dashboard'));
    cleanup();
});
