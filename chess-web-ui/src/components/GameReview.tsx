"use client";
import {useEffect,useState} from "react";
import StudyBoard from "./StudyBoard";
import {accuracy,opening,pgn,download,RecordGame} from "../utils/review";
import s from "./Review.module.css";

export default function GameReview({game,offline=false}:{game:RecordGame;offline?:boolean}){
    const {moves}=game;
    const mistakes=moves.map((m,i)=>m.quality?.best && m.quality.best.uci!==m.uci && (m.quality.loss_cp??0)>50 ? i : -1).filter(i=>i>=0);
    const [index,setIndex]=useState(0);
    const [view,setView]=useState<"played"|"best"|"retry"|"before">("played");
    const [hint,setHint]=useState("");
    function go(i:number){setIndex(Math.max(0,Math.min(moves.length-1,i)));setView("played");setHint("");}
    useEffect(()=>{
        function key(e:KeyboardEvent){
            if(e.altKey||e.ctrlKey||e.metaKey)return;
            if(e.key==="ArrowLeft"||e.key==="ArrowRight"){
                e.preventDefault();
                go(index+(e.key==="ArrowLeft"?-1:1));
            }
        }
        window.addEventListener("keydown",key);
        return ()=>window.removeEventListener("keydown",key);
    },[index,moves.length]);
    const move=moves[index];
    if(!move)return null;
    const q=move.quality, best=q?.best;
    const fen=view==="best"?best?.fen:view==="played"?move.fen:move.before_fen;
    const analyzed=moves.filter(m=>m.quality?.white_cp!==undefined).length;
    const pending=moves.filter(m=>m.quality?.category==="pending").length;
    const cp=view==="played"?q?.white_cp:q?.before_cp;
    const next=mistakes.find(i=>i>index)??mistakes[0];
    const retry=view==="retry";
    return <div className={s.review}>
        <div>
            <div className={s.line}><strong>{opening(moves)}</strong><span>{game.result}</span></div>
            {fen&&<StudyBoard fen={fen} flipped={retry?move.color==="black":game.color==="black"}
                lastMove={view==="played"?move.uci:view==="best"?best?.uci:undefined} disabled={!retry}
                onMove={retry?(uci)=>{
                    if(uci===best?.uci){setView("best");setHint("Corect! Ai găsit mutarea recomandată.")}
                    else setHint("Încearcă altă mutare.")
                }:undefined}/>}
            <div className={s.buttons}>
                <button disabled={!index} onClick={()=>go(0)}>Prima</button>
                <button disabled={!index} onClick={()=>go(index-1)}>←</button>
                <span>{index+1} / {moves.length}</span>
                <button disabled={index===moves.length-1} onClick={()=>go(index+1)}>→</button>
                <button onClick={()=>go(moves.length-1)}>Ultima</button>
            </div>
        </div>
        <section>
            <h2>Game Review</h2>
            <div className={s.scores}>{["white","black"].map(color=><div key={color}>
                {color==="white"?"Alb":"Negru"} {color===game.color?"· Tu":""}
                <strong>{accuracy(moves,color)}</strong>
                {moves.filter(m=>m.color===color&&m.quality?.category==="blunder").length} blunder
            </div>)}</div>
            <small>Precizie estimată · {analyzed}/{moves.length} analizate {pending>0&&!offline&&"· analiză în curs"}</small>
            <details><summary>Cum se calculează?</summary>Media valorilor 100 × exp(−pierdere în centipioni / 300). Estimare locală, doar pentru mutările evaluate. Graficul arată avantajul albului în sus și al negrului în jos, limitat la ±5 pioni. Spațiile goale nu au evaluare.</details>
            <div className={s.line}>{view==="played"?"Avantaj după mutare":view==="best"?"Evaluare estimată":"Înainte de mutare"} <b>{retry||cp===undefined?"—":Math.abs(cp)>90000?(cp>0?"Mat alb":"Mat negru"):(cp/100).toFixed(2)}</b></div>
            <div className={s.chart}>{moves.map((m,i)=>{
                const score=m.quality?.white_cp;
                const height=Math.min(50,Math.abs(score??0)/10);
                return <button key={i} title={m.san} aria-label={"Mutarea "+(i+1)+" "+m.san} aria-pressed={i===index} onClick={()=>go(i)}>
                    {score!==undefined&&<i style={{height:Math.max(1,height)+"%",top:(score>=0?50-height:50)+"%",background:score>=0?"#f7f3df":"#222621"}}/>}
                </button>
            })}</div>
            <h3>{Math.floor(index/2)+1}{move.color==="white"?". ":"… "}{retry?"Găsește continuarea":move.san+" · "+(q?.category??"—")}</h3>
            {!retry&&q?.loss_cp!==undefined&&<p>{q.loss_cp>90000?"Schimbare decisivă de mat":"Pierdere estimată: "+(q.loss_cp/100).toFixed(2)+" pioni"}</p>}
            {q?.category==="unavailable"&&<p>Evaluarea Stockfish nu este disponibilă.</p>}
            <div className={s.buttons}>
                <button aria-pressed={view==="before"} onClick={()=>{setHint("");setView("before")}}>Înainte</button>
                <button aria-pressed={view==="played"} onClick={()=>go(index)}>Jucată</button>
                {best&&<button aria-pressed={view==="best"} onClick={()=>setView("best")}>{retry?"Soluție":"Optimă · "+best.san}</button>}
            </div>
            <div className={s.buttons}>
                <button disabled={!mistakes.length} onClick={()=>{go(mistakes.includes(index)&&!retry?index:next);setView("retry")}}>Reîncearcă ({mistakes.length})</button>
                <button disabled={!mistakes.length} onClick={()=>go(next)}>Următoarea greșeală</button>
            </div>
            <p role="status">{hint}</p>
            <div className={s.buttons}><button onClick={()=>download(pgn(game),"game.pgn")}>Export PGN</button>
            <button disabled={!fen} onClick={()=>download(fen!,"position.fen")}>Export FEN</button></div>
        </section>
    </div>
}
