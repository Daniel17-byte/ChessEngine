"use client";
import {useEffect,useState} from 'react';
import {studyRequest} from '../api/studyApi';
import styles from '../styles/Study.module.css';
export type LiveSide = {modelId:string; strategy:string; rating:number};
type Model = {id:string;name:string;difficulty:string;available:boolean};
export default function LiveSetup({busy,onStart}:{busy:boolean;onStart:(white:LiveSide,black:LiveSide)=>void}) {
 const [models,setModels]=useState<Model[]>([]);
 const [white,setWhite]=useState<LiveSide>({modelId:'miguelV2_best.pth',strategy:'model',rating:1200});
 const [black,setBlack]=useState<LiveSide>({modelId:'stockfish',strategy:'model',rating:1200});
 const [error,setError]=useState('');
 useEffect(()=>{let cancelled=false;studyRequest<{models:Model[];defaultModel:string}>('live/options')
  .then(data=>{if(!cancelled){setModels(data.models);setWhite(old=>({...old,modelId:data.defaultModel}));}})
  .catch(e=>{if(!cancelled)setError(String(e));});return()=>{cancelled=true;};},[]);
 const valid=(side:LiveSide)=>side.modelId==='stockfish'||models.some(m=>m.id===side.modelId&&m.available);
 const side=(title:string,value:LiveSide,set:(value:LiveSide)=>void)=><fieldset className={styles.liveSide} disabled={busy}>
  <legend>{title}</legend><label>Adversar<select aria-label={`Adversar ${title}`} value={value.modelId} onChange={e=>set({...value,modelId:e.target.value})}>
   {models.map(m=><option key={m.id} value={m.id} disabled={!m.available}>{m.name} — {m.difficulty}{m.available?'':' (indisponibil)'}</option>)}
   <option value="stockfish">Stockfish</option></select></label>
  {value.modelId==='stockfish'?<label>Nivel Stockfish<select aria-label={`Nivel Stockfish ${title}`} value={value.rating} onChange={e=>set({...value,rating:Number(e.target.value)})}>
   {Array.from({length:25},(_,i)=>800+i*100).map(n=><option key={n} value={n}>{n} Elo solicitat</option>)}
  </select></label>:<label>Strategie<select aria-label={`Strategie ${title}`} value={value.strategy} onChange={e=>set({...value,strategy:e.target.value})}>
   <option value="model">Model</option><option value="mcts">MCTS</option></select></label>}
 </fieldset>;
 return <><div className={styles.liveSetup}>{side('Albe',white,setWhite)}{side('Negre',black,setBlack)}</div>
 <div className={styles.controls}><button disabled={busy||!models.length||!valid(white)||!valid(black)} className={styles.primary} onClick={()=>onStart(white,black)}>{busy?'Se pornește…':'Pornește partida AI'}</button>
 <button disabled={busy} onClick={()=>{setWhite(black);setBlack(white);}}>⇄ Inversează culorile</button></div>
 {error&&<p role="alert" className={styles.error}>{error}</p>}
 <p>Model sau MCTS se configurează separat pentru fiecare AI. La Stockfish, „~” indică un nivel aproximativ. MCTS poate calcula mai mult timp între mutări.</p></>;
}
