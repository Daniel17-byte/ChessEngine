"use client";
import React, { useState, useEffect } from "react";
import styles from "../app/play/Play.module.css";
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
    const {aiMatchId} = useChess();
    const [showNewGameDialog, setShowNewGameDialog] = useState(false);
    const [reviewPly, setReviewPly] = useState<number | null>(null);
    useEffect(() => { setReviewPly(null); }, [gameStarted]);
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
    const status = !gameStarted ? "Choose your next challenge" : isGameOver ? "Game finished" :
        isLoading ? (gameType === "ai" && fen.split(" ")[1] !== (playerColor === "white" ? "w" : "b") ? "AI is thinking…" : "Sending move…") :
        fen.split(" ")[1] === (playerColor === "white" ? "w" : "b") ? "Your turn" : "Opponent’s turn";
    return (
        <main className={styles.workspace}>
            <div className={styles.grid}>
                <section aria-label="Chess game">
                    <div className={styles.player}><span className={styles.avatar}>♟</span><div><strong>{opponent}</strong><small>{gameType === "ai" ? "Computer opponent" : "Live opponent"}</small></div>{materialBadge(-playerAdvantage)}<Quality move={latestFor(playerColor === "white" ? "black" : "white")} /></div>
                    <div className={styles.boardArea}>
                        {gameStarted ? <ChessBoard reviewPosition={reviewing ? {fen: reviewFen!, lastMove: selectedMove?.uci, isCheck: selectedMove?.is_check} : undefined} /> : <div className={styles.empty}>
                            <span aria-hidden="true">♞</span><h2>Your next great move starts here.</h2>
                            <p>Practice with a computer or challenge another player.</p>
                            <button onClick={() => setShowNewGameDialog(true)}>Play a new game</button>
                        </div>}
                    </div>
                    <div className={styles.player}><span className={styles.avatar}>♙</span><div><strong>You</strong><small>{playerColor === "white" ? "White pieces" : "Black pieces"}</small></div>{materialBadge(playerAdvantage)}<Quality move={latestFor(playerColor)} /></div>
                </section>
                <aside className={styles.panel} aria-label="Game controls and move history">
                    <header className={styles.header}><span className={styles.badge}>Chess Engine · Play</span><h1>{gameType === "ai" ? "Play Computer" : "Play Online"}</h1><p role="status" aria-live="polite">{status}</p></header>
                    <div className={styles.actions}>
                        <button className={styles.primary} disabled={isLoading} onClick={() => setShowNewGameDialog(true)}>New game</button>
                        <button onClick={toggleBoardFlip}>⇅ Flip board</button>
                        {gameType === "ai" && <button onClick={() => void undoPlayerMove()} disabled={isLoading || isGameOver || !moves.some(move => move.color === playerColor)} title="Take back your move and the computer reply. Available during an active game.">↶ Undo move</button>}
                    </div>
                    {gameStarted && <MatchStatus />}
                    {gameStarted && gameType === "ai" && aiOpponent === "model" && <ModelSelector matchId={aiMatchId} disabled={isLoading} onName={setModelName} />}
                    <section className={styles.history} aria-label="Move history"><h2>Moves</h2>
                        <div className={styles.reviewControls} aria-label="Navigare prin istoricul mutărilor">
                            <button aria-label="Poziția inițială" disabled={!moves.length} onClick={() => setReviewPly(0)}>⏮</button>
                            <button aria-label="Mutarea anterioară" disabled={!moves.length || reviewPly === 0} onClick={() => setReviewPly(Math.max(0, (reviewPly ?? moves.length) - 1))}>◀</button>
                            <button aria-label="Mutarea următoare" disabled={reviewPly === null || reviewPly >= moves.length} onClick={() => setReviewPly(Math.min(moves.length, (reviewPly ?? moves.length) + 1))}>▶</button>
                            <button onClick={() => setReviewPly(null)} disabled={!reviewing}>Live ⏭</button>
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
            <GameOverModal onNewGame={() => setShowNewGameDialog(true)} />
        </main>
    );
}
