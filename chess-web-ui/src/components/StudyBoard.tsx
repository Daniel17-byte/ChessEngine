"use client";
import React, {useEffect,useState} from 'react';
import styles from '../styles/Study.module.css';
const symbols: Record<string,string>={K:'♚',Q:'♛',R:'♜',B:'♝',N:'♞',P:'♟',k:'♚',q:'♛',r:'♜',b:'♝',n:'♞',p:'♟'};
export default function StudyBoard({fen,flipped=false,disabled=false,lastMove,onMove}:{fen:string;flipped?:boolean;disabled?:boolean;lastMove?:string;onMove?:(move:string)=>void}){
 const [selected,setSelected]=useState<string|null>(null);
 const [promotion,setPromotion]=useState('q');
 useEffect(()=>setSelected(null),[fen,flipped,disabled]);
 const pieces:Record<string,string>={};
 fen.split(' ')[0].split('/').forEach((row,r)=>{let file=0;for(const c of row){if(/[1-8]/.test(c))file+=Number(c);else{pieces['abcdefgh'[file]+(8-r)]=c;file++;}}});
 const squares=Array.from({length:64},(_,i)=>'abcdefgh'[i%8]+(8-Math.floor(i/8)));
 if(flipped)squares.reverse();
 const click=(square:string)=>{
  if(disabled||!onMove)return;
  const piece=pieces[square];const white=fen.split(' ')[1]==='w';
  if(piece&&((piece===piece.toUpperCase())===white)){setSelected(square===selected?null:square);return;}
  if(selected){const pawn=pieces[selected]?.toLowerCase()==='p';onMove(selected+square+(pawn&&['1','8'].includes(square[1])?promotion:''));setSelected(null);}
 };
 return <div><div className={styles.board} aria-label="Tablă de șah">{squares.map(square=><button type="button" key={square} aria-label={`${square}${pieces[square]?' '+pieces[square]:''}`} aria-pressed={selected===square} disabled={disabled||!onMove} onClick={()=>click(square)} className={`${styles.square} ${(square.charCodeAt(0)+Number(square[1]))%2?styles.light:styles.dark} ${lastMove&&(square===lastMove.slice(0,2)||square===lastMove.slice(2,4))?styles.last:''}`}><span className={pieces[square]===pieces[square]?.toUpperCase()?styles.white:styles.black}>{symbols[pieces[square]]}</span><small>{square}</small></button>)}</div>{onMove&&<label className={styles.promotion}>Promovare pion <select value={promotion} onChange={e=>setPromotion(e.target.value)}><option value="q">Damă</option><option value="r">Turn</option><option value="b">Nebun</option><option value="n">Cal</option></select></label>}</div>;
}
