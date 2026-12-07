"use client";

import React from "react";
import { GameType, useChess } from "../context/ChessContext";
import styles from "./MatchStatus.module.css";

export const MatchStatus: React.FC = () => {
    const { moveCount, isGameOver, lastAiMove, isCheck, gameType, pvpMatchId, opponentId, fen, playerColor, isLoading, error, connectionLost } = useChess();

    const myTurn = fen.split(" ")[1] === (playerColor === "white" ? "w" : "b");
    const status = isGameOver ? "Game over" : connectionLost ? "Connection lost — reconnecting…" : isLoading ? (gameType === GameType.AI ? "AI is thinking…" : "Sending move…") : myTurn ? (isCheck ? "Your turn — check!" : "Your turn") : "Waiting for opponent…";

    return (
        <>
        <div className={styles.statusBar} role="status" aria-live="polite">
            <div className={styles.statusItem}>
                <span className={styles.label}>Your moves</span>
                <span className={styles.value}>{moveCount}</span>
            </div>

            {gameType === GameType.AI && lastAiMove && (
                <div className={styles.statusItem}>
                    <span className={styles.label}>AI Move</span>
                    <span className={`${styles.value} ${styles.move}`}>{lastAiMove}</span>
                </div>
            )}

            {gameType === GameType.PVP && (
                <div className={styles.statusItem}>
                    <span className={styles.label}>Match</span>
                    <span className={styles.value}>{pvpMatchId ? `#${pvpMatchId}` : "Live"}{opponentId ? ` vs ${opponentId}` : ""}</span>
                </div>
            )}

            <div className={styles.statusItem}>
                <span className={styles.label}>Status</span>
                <span className={`${styles.value} ${isGameOver ? styles.gameOver : isCheck ? styles.check : styles.active}`}>
                    {status}
                </span>
            </div>
        </div>
        {error && <p role="alert" style={{ color: "#b91c1c", margin: "8px 0", textAlign: "center" }}>{error}</p>}
        </>
    );
};
