"use client";
import React, { useState } from "react";
import styles from "../app/play/Play.module.css";
import ChessBoard from "./ChessBoard";
import NewGameDialog from "./NewGameDialog";
import { GameOverModal } from "./GameOverModal";
import { MatchStatus } from "./MatchStatus";
import { useChess } from "../context/ChessContext";
import { materialBalance } from "../utils/material";

export default function PlayContent() {
    const { toggleBoardFlip, gameType, playerColor, aiOpponent, isGameOver, gameStarted,
        isLoading, moves, undoPlayerMove, opponentId, fen } = useChess();
    const [showNewGameDialog, setShowNewGameDialog] = useState(false);
    const playerAdvantage = materialBalance(fen) * (playerColor === "white" ? 1 : -1);
    const materialBadge = (advantage: number) => gameStarted && advantage > 0 ? (
        <span className={styles.material} aria-label={`Material advantage: ${advantage} points`}
            title="Material advantage · Pawn 1 · Knight/Bishop 3 · Rook 5 · Queen 9">
            +{advantage}
        </span>
    ) : null;
    const opponent = gameType === "ai" ? (aiOpponent === "model" ? "Danibot" : "Stockfish") : opponentId || "Opponent";
    const status = !gameStarted ? "Choose your next challenge" : isGameOver ? "Game finished" :
        isLoading ? (gameType === "ai" ? "AI is thinking…" : "Sending move…") :
        fen.split(" ")[1] === (playerColor === "white" ? "w" : "b") ? "Your turn" : "Opponent’s turn";
    return (
        <main className={styles.workspace}>
            <div className={styles.grid}>
                <section aria-label="Chess game">
                    <div className={styles.player}><span className={styles.avatar}>♟</span><div><strong>{opponent}</strong><small>{gameType === "ai" ? "Computer opponent" : "Live opponent"}</small></div>{materialBadge(-playerAdvantage)}</div>
                    <div className={styles.boardArea}>
                        {gameStarted ? <ChessBoard /> : <div className={styles.empty}>
                            <span aria-hidden="true">♞</span><h2>Your next great move starts here.</h2>
                            <p>Practice with a computer or challenge another player.</p>
                            <button onClick={() => setShowNewGameDialog(true)}>Play a new game</button>
                        </div>}
                    </div>
                    <div className={styles.player}><span className={styles.avatar}>♙</span><div><strong>You</strong><small>{playerColor === "white" ? "White pieces" : "Black pieces"}</small></div>{materialBadge(playerAdvantage)}</div>
                </section>
                <aside className={styles.panel} aria-label="Game controls and move history">
                    <header className={styles.header}><span className={styles.badge}>Chess Engine · Play</span><h1>{gameType === "ai" ? "Play Computer" : "Play Online"}</h1><p role="status" aria-live="polite">{status}</p></header>
                    <div className={styles.actions}>
                        <button className={styles.primary} disabled={isLoading} onClick={() => setShowNewGameDialog(true)}>New game</button>
                        <button onClick={toggleBoardFlip}>⇅ Flip board</button>
                        {gameType === "ai" && <button onClick={() => void undoPlayerMove()} disabled={isLoading || isGameOver || !moves.some(move => move.color === playerColor)} title="Take back your move and the computer reply. Available during an active game.">↶ Undo move</button>}
                    </div>
                    {gameStarted && <MatchStatus />}
                    <section className={styles.history} aria-label="Move history"><h2>Moves</h2>
                        {moves.length === 0 && <p className={styles.hint}>Moves appear here as you play. The latest move is highlighted on the board.</p>}
                        {moves.filter((_, index) => index % 2 === 0).map((move, index) => <div className={styles.moveRow} key={index}><span>{index + 1}.</span><b>{move.san}</b><b>{moves[index * 2 + 1]?.san || ""}</b></div>)}
                        {gameType === "ai" && <p className={styles.hint}>Try a different idea with Undo during a game. Completed results stay final.</p>}
                    </section>
                </aside>
            </div>
            <NewGameDialog isOpen={showNewGameDialog} onClose={() => setShowNewGameDialog(false)} />
            <GameOverModal onNewGame={() => setShowNewGameDialog(true)} />
        </main>
    );
}
