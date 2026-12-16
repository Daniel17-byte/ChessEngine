"use client";
import Link from "next/link";
import React, { useState, useEffect } from "react";
import styles from "../app/play/Play.module.css";
import {accountFetch} from "../api/authApi";
import GameReview from "./GameReview";
import MatchChat from "./MatchChat";
import {getPlayerIdentity} from "../utils/playerIdentity";
import {recent,RecordGame} from "../utils/review";
import {useBoardSound} from "./useBoardSound";
import ui from "./Review.module.css";
import ChessBoard from "./ChessBoard";
import ModelSelector from "./ModelSelector";
import NewGameDialog from "./NewGameDialog";
import { GameOverModal } from "./GameOverModal";
import { MatchStatus } from "./MatchStatus";
import { useChess } from "../context/ChessContext";
import { MoveEntry } from "../api/chessApi";
import { materialBalance } from "../utils/material";

const qualityLabels = {pending: "Analiză…", book: "📖 Mutare de manual", blunder: "?? Blunder", good: "✓ Mutare bună", brilliant: "!! Brilliant", average: "○ Average", unavailable: "Analiză indisponibilă"};
function Quality({ move }: { move?: MoveEntry }) {
    const quality = move?.quality;
    if (!quality) return null;
    return <span className={styles.quality} data-quality={quality.category}
        title={quality.category === "book" ? "Deschidere din repertoriul local" : `Estimare Stockfish${quality.loss_cp !== undefined ? ` · Pierdere: ${(quality.loss_cp / 100).toFixed(2)} pioni` : ""}`}>
        {qualityLabels[quality.category]}
    </span>;
}

export default function PlayContent() {
    const { toggleBoardFlip, gameType, playerColor, aiOpponent, isGameOver, gameStarted,
        isLoading, moves, undoPlayerMove, opponentId, fen } = useChess();
    const [modelName,setModelName] = useState("Miguel V2");
    const {aiMatchId,pvpMatchId,evaluation,setEvaluation} = useChess();
    const [palettes,setPalettes]=useState<Record<string,{dark:string;light:string}>>({});
    useEffect(()=>{
        if(!sessionStorage.getItem("user"))return;
        let active=true;
        void accountFetch("/api/payments/me").then(async r=>{
            if(r.ok&&(await r.json()).premium){
                const result=await accountFetch("/api/payments/themes");
                if(result.ok){
                    const colors=await result.json();
                    if(active)setPalettes(colors);
                }
            }
        }).catch(()=>{});
        return ()=>{active=false};
    },[]);
    const [theme,setTheme]=useState("green");
    const [outline,setOutline]=useState(false);
    const [sound,setSound]=useState(true);
    const [focus,setFocus]=useState(false);
    const [review,setReview]=useState(false);
    const [storageError,setStorageError]=useState(false);
    const [fullscreenError,setFullscreenError]=useState(false);
    const workspace=React.useRef<HTMLElement>(null);
    useBoardSound(moves,sound);
    useEffect(()=>{
        if(new URLSearchParams(location.search).has("new"))setShowNewGameDialog(true);
    },[]);
    useEffect(()=>{
        if(!isGameOver)setReview(false);
    },[isGameOver]);
    useEffect(()=>{
        const escape=(event:KeyboardEvent)=>{if(event.key==="Escape")setFocus(false)};
        window.addEventListener("keydown",escape);
        return ()=>window.removeEventListener("keydown",escape);
    },[]);
    const [showNewGameDialog, setShowNewGameDialog] = useState(false);
    const [reviewPly, setReviewPly] = useState<number | null>(null);
    useEffect(() => { setReviewPly(null); }, [gameStarted,aiMatchId,pvpMatchId]);
    useEffect(() => { if (!moves.length || (reviewPly !== null && reviewPly > moves.length)) setReviewPly(null); }, [moves.length, reviewPly]);
    const selectedMove = reviewPly && reviewPly > 0 ? moves[reviewPly - 1] : undefined;
    const reviewFen = reviewPly === 0 ? moves[0]?.before_fen : selectedMove?.fen;
    const reviewing = reviewPly !== null && Boolean(reviewFen);
    const displayedMoves = reviewing ? moves.slice(0, reviewPly ?? 0) : moves;
    const latestFor = (color: string) => displayedMoves.filter(move => move.color === color).at(-1);
    const playerAdvantage = materialBalance(reviewing ? reviewFen! : fen) * (playerColor === "white" ? 1 : -1);
    const materialBadge = (advantage: number) => gameStarted && advantage > 0 ? (
        <span className={styles.material} aria-label={`Material advantage: ${advantage} points`}
            title="Material advantage · Pawn 1 · Knight/Bishop 3 · Rook 5 · Queen 9">
            +{advantage}
        </span>
    ) : null;
    const opponent = gameType === "ai" ? (aiOpponent === "model" ? modelName : "Stockfish") : opponentId || "Opponent";
    const final=moves.at(-1);
    const id=String(gameType==="ai"?aiMatchId??"":pvpMatchId??"");
    const result=final?.san.endsWith("#")?(final.color==="white"?"1-0":"0-1"):"1/2-1/2";
    const game:RecordGame={id,moves,opponent,color:playerColor,result,date:Date.now()};
    useEffect(()=>{
        if(!isGameOver||!moves.length||!id)return;
        const owner=getPlayerIdentity().playerId;
        const previous=recent(owner);
        const record={...game,date:previous.find(g=>g.id===id)?.date??Date.now()};
        try{
            localStorage.setItem("reviews:"+owner,JSON.stringify([record,...previous.filter(g=>g.id!==id)].slice(0,10)));
            setStorageError(false);
        }catch{setStorageError(true)}
    },[id,isGameOver,moves,opponent,playerColor]);
    const cp=(reviewing?selectedMove:final)?.quality?.white_cp;
    if(review&&isGameOver)return <main className={styles.workspace}>
        <div className={ui.buttons}><button onClick={()=>setReview(false)}>← Înapoi la partidă</button></div>
        <GameReview game={game}/>
    </main>;
    const status = reviewing ? "Istoric · "+reviewPly+" / "+moves.length : !gameStarted ? "Choose your next challenge" : isGameOver ? "Game finished" :
        isLoading ? (gameType === "ai" && fen.split(" ")[1] !== (playerColor === "white" ? "w" : "b") ? "AI is thinking…" : "Sending move…") :
        fen.split(" ")[1] === (playerColor === "white" ? "w" : "b") ? "Your turn" : "Opponent’s turn";
    return (
        <main ref={workspace} style={{"--board-dark":palettes[theme]?.dark,"--board-light":palettes[theme]?.light} as React.CSSProperties} data-theme={theme} data-pieces={outline?"outline":"solid"} className={styles.workspace+" "+(focus?styles.focus:"")}>
            {gameStarted&&<div className={ui.tools}>
                <button aria-pressed={focus} onClick={()=>setFocus(!focus)}>{focus?"Ieși din Focus":"Focus"}</button>
                <button onClick={async()=>{try{if(document.fullscreenElement)await document.exitFullscreen();else await workspace.current?.requestFullscreen();setFullscreenError(false)}catch{setFullscreenError(true)}}}>⛶ Fullscreen</button>
                {fullscreenError&&<span>Fullscreen indisponibil</span>}
                {!focus&&<>
                    <select aria-label="Tema tablei" value={theme} onChange={e=>setTheme(e.target.value)}><option value="green">Clasic</option><option value="ocean">Ocean</option><option value="wood">Lemn</option>{Object.keys(palettes).map(name=><option key={name}>{name}</option>)}</select>
                    <button aria-pressed={outline} onClick={()=>setOutline(!outline)}>Piese · {outline?"Contur":"Pline"}</button>
                    <button aria-pressed={sound} onClick={()=>setSound(!sound)}>Sunet {sound?"pornit":"oprit"}</button>
                    {gameType==="ai"&&<button aria-pressed={evaluation} onClick={()=>setEvaluation(!evaluation)}>Evaluare</button>}
                    <small>Click dreapta pentru marcaj · trage pentru săgeată</small>
                </>}
            </div>}
            <div className={styles.grid}>
                <section aria-label="Chess game">
                    <div className={styles.player}><span className={styles.avatar}>♟</span><div><strong>{opponent}</strong><small>{gameType === "ai" ? "Computer opponent" : "Live opponent"}</small></div>{materialBadge(-playerAdvantage)}<Quality move={latestFor(playerColor === "white" ? "black" : "white")} /></div>
                    {evaluation&&gameType==="ai"&&gameStarted&&<div className={styles.eval} aria-label="Avantaj alb">
                        <div style={{width:cp===undefined?"0%":(50+48*Math.tanh(cp/450))+"%"}}/>
                        <b>{cp===undefined?"Fără evaluare":Math.abs(cp)>90000?(cp>0?"Mat pentru alb":"Mat pentru negru"):"Alb "+(cp>=0?"+":"")+(cp/100).toFixed(2)}</b>
                    </div>}
                    <div className={styles.boardArea}>
                        {gameStarted ? <ChessBoard outlinePieces={outline} reviewPosition={reviewing ? {fen: reviewFen!, lastMove: selectedMove?.uci, isCheck: selectedMove?.is_check} : undefined} /> : <div className={styles.empty}>
                            <span aria-hidden="true">♞</span><h2>Your next great move starts here.</h2>
                            <p>Practice with a computer or challenge another player.</p>
                            <button onClick={() => setShowNewGameDialog(true)}>Play a new game</button>
                            <Link href="/progress">Partidă cotată · Glicko-2 →</Link>
                        </div>}
                    </div>
                    <div className={styles.player}><span className={styles.avatar}>♙</span><div><strong>You</strong><small>{playerColor === "white" ? "White pieces" : "Black pieces"}</small></div>{materialBadge(playerAdvantage)}<Quality move={latestFor(playerColor)} /></div>
                </section>
                <aside className={styles.panel} aria-label="Game controls and move history">
                    <header className={styles.header}><span className={styles.badge}>Chess Engine · Play</span><h1>{gameType === "ai" ? "Play Computer" : "Play Online"}</h1><p role="status" aria-live="polite">{status}</p></header>
                    <div className={styles.actions}>
                        {isGameOver&&<button className={styles.primary} onClick={()=>setReview(true)}>Game Review</button>}
                        <button className={styles.primary} disabled={isLoading} onClick={() => setShowNewGameDialog(true)}>New game</button>
                        <button onClick={toggleBoardFlip}>⇅ Flip board</button>
                        {gameType === "ai" && <button onClick={() => void undoPlayerMove()} disabled={isLoading || isGameOver || !moves.some(move => move.color === playerColor)} title="Take back your move and the computer reply. Available during an active game.">↶ Undo move</button>}
                    </div>
                    {storageError&&<p role="alert">Istoricul local nu a putut fi salvat. Exportă PGN din Game Review.</p>}
                    {gameStarted && <MatchStatus />}
                    {gameStarted&&gameType==="pvp"&&pvpMatchId!==null&&<MatchChat key={pvpMatchId} id={pvpMatchId}/>}
                    {gameStarted && gameType === "ai" && aiOpponent === "model" && <ModelSelector matchId={aiMatchId} disabled={isLoading} onName={setModelName} />}
                    <section className={styles.history} aria-label="Move history"><h2>Moves</h2>
                        <div className={styles.reviewControls} aria-label="Navigare prin istoricul mutărilor">
                            <button aria-label="Poziția inițială" disabled={!moves.length} onClick={() => setReviewPly(0)}>⏮</button>
                            <button aria-label="Mutarea anterioară" disabled={!moves.length || reviewPly === 0} onClick={() => setReviewPly(Math.max(0, (reviewPly ?? moves.length) - 1))}>◀</button>
                            <button aria-label="Mutarea următoare" disabled={reviewPly === null || reviewPly >= moves.length} onClick={() => setReviewPly(Math.min(moves.length, (reviewPly ?? moves.length) + 1))}>▶</button>
                            <button onClick={() => setReviewPly(null)} disabled={!reviewing}>{isGameOver?"Final ⏭":"Live ⏭"}</button>
                        </div>
                        {reviewing && <p role="status" className={styles.hint}>Istoric · {reviewPly}/{moves.length} · Tabla este doar pentru vizualizare.</p>}
                        <p className={styles.hint}>Etichete estimate de Stockfish. „Brilliant” indică un posibil sacrificiu puternic; „manual” folosește un repertoriu local restrâns.</p>
                        {moves.length === 0 && <p className={styles.hint}>Moves appear here as you play. The latest move is highlighted on the board.</p>}
                        {moves.filter((_, index) => index % 2 === 0).map((move, index) => <div className={styles.moveRow} key={index}><span>{index + 1}.</span>{[move, moves[index * 2 + 1]].map((entry, side) => entry ? <button key={side} className={styles.historyMove} aria-pressed={reviewing && reviewPly === index * 2 + side + 1} onClick={() => setReviewPly(index * 2 + side + 1)}><b>{entry.san}</b><Quality move={entry} /></button> : <span key={side} />)}</div>)}
                        {gameType === "ai" && <p className={styles.hint}>Try a different idea with Undo during a game. Completed results stay final.</p>}
                    </section>
                </aside>
            </div>
            <NewGameDialog isOpen={showNewGameDialog} onClose={() => setShowNewGameDialog(false)} />
            <GameOverModal onReview={()=>setReview(true)} onNewGame={() => setShowNewGameDialog(true)} />
        </main>
    );
}
