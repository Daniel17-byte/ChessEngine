"use client";
import {useEffect,useState} from 'react';
import {studyRequest} from '../api/studyApi';
import OpeningSelector, {defaultOpening, OpeningSettings} from './OpeningSelector';
import styles from '../styles/Study.module.css';
export type LiveSide = OpeningSettings & {modelId:string; strategy:string; rating:number};
type Model = {id:string;name:string;difficulty:string;available:boolean};
export default function LiveSetup({busy,onStart}:{busy:boolean;onStart:(white:LiveSide,black:LiveSide)=>void}) {
 const [openings,setOpenings]=useState<Record<string,string>>({});
 const [models,setModels]=useState<Model[]>([]);
 const [white,setWhite]=useState<LiveSide>({...defaultOpening,modelId:'miguelV2_best.pth',strategy:'model',rating:2000});
 const [black,setBlack]=useState<LiveSide>({...defaultOpening,modelId:'stockfish',strategy:'model',rating:2000});
 const [ratings,setRatings]=useState<number[]>([]);
 const [error,setError]=useState('');
 useEffect(()=>{let cancelled=false;studyRequest<{openings:Record<string,string>;models:Model[];defaultModel:string;stockfish:{ratings:number[];default:number}|null}>('live/options')
  .then(data=>{if(!cancelled){setOpenings(data.openings||{});setModels(data.models);setRatings(data.stockfish?.ratings||[]);setWhite(old=>({...old,modelId:data.defaultModel,rating:data.stockfish?.default||2000}));setBlack(old=>({...old,rating:data.stockfish?.default||2000}));}})
  .catch(e=>{if(!cancelled)setError(String(e));});return()=>{cancelled=true;};},[]);
 const valid=(side:LiveSide)=>(side.modelId==='stockfish'?ratings.includes(side.rating):models.some(m=>m.id===side.modelId&&m.available));
 const side=(title:string,value:LiveSide,set:(value:LiveSide)=>void)=><fieldset className={styles.liveSide} disabled={busy}>
  <legend>{title}</legend><label>Adversar<select aria-label={`Adversar ${title}`} value={value.modelId} onChange={e=>set({...value,modelId:e.target.value})}>
   {models.map(m=><option key={m.id} value={m.id} disabled={!m.available}>{m.name} — {m.difficulty}{m.available?'':' (indisponibil)'}</option>)}
   <option value="stockfish" disabled={!ratings.length}>Stockfish</option></select></label>
  {value.modelId==='stockfish'?<label>Nivel Stockfish<select aria-label={`Nivel Stockfish ${title}`} value={value.rating} onChange={e=>set({...value,rating:Number(e.target.value)})}>
   {ratings.map(n=><option key={n} value={n}>{n} UCI Elo</option>)}
  </select></label>:<label>Strategie<select aria-label={`Strategie ${title}`} value={value.strategy} onChange={e=>set({...value,strategy:e.target.value})}>
   <option value="model">Model Search · Alpha-Beta</option>
            <option value="pure_model">Model pur · fără căutare</option>
            <option value="tactical">Model tactic · rapid</option>
            <option value="mcts">MCTS</option>
            <option value="hybrid">Hibrid · MCTS + Alpha-Beta</option></select></label>}
  {value.modelId!=='stockfish' && value.strategy!=='pure_model' && <OpeningSelector side={title} options={openings} value={value} onChange={v=>set({...value,...v})}/>}
 </fieldset>;
 return <><div className={styles.liveSetup}>{side('Albe',white,setWhite)}{side('Negre',black,setBlack)}</div>
 <div className={styles.controls}><button disabled={busy||!models.length||!valid(white)||!valid(black)} className={styles.primary} onClick={()=>onStart(white,black)}>{busy?'Se pornește…':'Pornește partida AI'}</button>
 <button disabled={busy} onClick={()=>{setWhite(black);setBlack(white);}}>⇄ Inversează culorile</button></div>
 {error&&<p role="alert" className={styles.error}>{error}</p>}
 <p>Model sau MCTS se configurează separat pentru fiecare AI. Stockfish folosește ținte UCI Elo acceptate de motor, nu ratinguri FIDE/Chess.com garantate. MCTS poate calcula mai mult timp între mutări.</p></>;
}
