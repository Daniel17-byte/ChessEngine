const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const ts=require('typescript');
const React=require('react');

test('history navigation shows recorded positions and returns to live',()=>{
 let states=[],cursor=0;
 const fakeReact={...React,useRef:()=>({current:null}),useState(initial){const i=cursor++; if(!(i in states))states[i]=initial;return [states[i],value=>{states[i]=typeof value==='function'?value(states[i]):value;}];},useEffect(){}};
 const moves=[{uci:'e2e4',san:'e4',color:'white',before_fen:'initial',fen:'after-white'}, {uci:'e7e5',san:'e5',color:'black',before_fen:'after-white',fen:'after-black'}];
 const context={moves,fen:'after-black',playerColor:'white',gameType:'ai',gameStarted:true};
 function Board(){}
 const out={};
 const code=ts.transpileModule(fs.readFileSync('src/components/PlayWorkspace.tsx','utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,esModuleInterop:false,jsx:ts.JsxEmit.React}}).outputText;
 vm.runInNewContext(code,{exports:out,require(name){
  if(name==='react')return {...fakeReact,default:fakeReact};
  if(name.includes('ChessContext'))return {useChess:()=>context};
  if(name.includes('material'))return {materialBalance:()=>0};
  if(name.endsWith('.css'))return {default:{}};
  if(name==='./useBoardSound')return {useBoardSound() {}};
  if(name==='./ChessBoard')return {default:Board};
  return {default:()=>null,GameOverModal:()=>null,MatchStatus:()=>null};
 }});
 function render(){cursor=0;return out.default();}
 function all(tree){if(!tree||typeof tree!=='object')return [];return [tree,...React.Children.toArray(tree.props?.children).flatMap(all)];}
 let elements=all(render());
 assert.equal(elements.find(x=>x.type===Board).props.reviewPosition,undefined);
 elements.find(x=>x.props['aria-label']==='Mutarea anterioară').props.onClick();
 elements=all(render());
 assert.equal(elements.find(x=>x.type===Board).props.reviewPosition.fen,'after-white');
 elements.find(x=>x.props['aria-label']==='Poziția inițială').props.onClick();
 elements=all(render());
 assert.equal(elements.find(x=>x.type===Board).props.reviewPosition.fen,'initial');
 assert.equal(elements.find(x=>x.props['aria-label']==='Mutarea anterioară').props.disabled,true);
 elements.find(x=>x.type==='button'&&x.props.children==='Live ⏭').props.onClick();
 assert.equal(all(render()).find(x=>x.type===Board).props.reviewPosition,undefined);
});

test('review reports only evaluated positions and exports a valid result',()=>{
 const out={};
 const code=ts.transpileModule(fs.readFileSync('src/utils/review.ts','utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
 vm.runInNewContext(code,{exports:out});
 const moves=[{color:'white',san:'e4',quality:{loss_cp:0}},{color:'black',san:'c5',quality:{category:'pending'}},{color:'white',san:'Nf3',quality:{loss_cp:300}}];
 assert.equal(out.accuracy(moves,'black'),'—');
 assert.equal(out.accuracy(moves,'white'),'68.4%');
 assert.equal(out.opening(moves),'Siciliană');
 const pgn=out.pgn({opponent:'Miguel',color:'white',date:0,result:'*',moves});
 assert.match(pgn,/\[Black "Miguel"\]/);
 assert.match(pgn,/1\. e4 c5 2\. Nf3 \*/);
});
