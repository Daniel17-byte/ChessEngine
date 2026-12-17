const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const ts = require("typescript");
const React = require("react");
const {renderToStaticMarkup} = require("react-dom/server");

const source = fs.readFileSync("src/components/BenchmarkSuite.tsx","utf8");
const mod = {};
const compiled = ts.transpileModule(source, {compilerOptions:{
    module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022
}}).outputText;
new Function("exports","require",compiled)(mod, name => name.endsWith(".css") ? {default:{}} :
    name.includes("adminApi") ? {benchmarkReportUrl:id=>"/report/"+id} : require(name));
function run(id,acpl,previous) {
    return {strategy:"positions-v1",id,previous,status:"completed",started_at:"2026-12-17T10:00:00Z",
        config:{suite:"quick",total:25,model:"miguelV2_best.pth",mode:"model",depth:5,judge:14},
        metrics:{categories:{},weights:"abc",judgeName:"Stockfish",nodes:20,simulations:0,
            done:25,acpl,best:20,blunders:1,missedMate:0,meanMs:123,p95:200,over:0}};
}
function render(runs) {
    return renderToStaticMarkup(React.createElement(mod.default,{data:{models:[],runs}}));
}
test("a stopped test cannot replace the last completed result or its comparison",()=>{
    const html=render([{...run("stop",80),status:"stopped"},run("new",15,"prior"),run("prior",20)]);
    assert.match(html,/25.0% lower mean loss/);
    assert.match(html,/-5 cp · better/);
    assert.match(html,/2 comparable runs/);
});
test("no fabricated gain for a first run or zero denominator",()=>{
    assert.match(render([run("first",0)]),/First completed run/);
    const html=render([run("new",2,"old"),run("old",0)]);
    assert.match(html,/\+2 cp · worse/);
    assert.doesNotMatch(html,/NaN|Infinity/);
});
