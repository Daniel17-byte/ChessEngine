"use client";

import { watchGame } from "../api/gameUpdates";
import React, { createContext, useContext, useState, useCallback, useEffect, useRef } from "react";
import { getBoard, makeMove, requestAiReply, resetBoard, undoMove, MoveEntry } from "../api/chessApi";
import { recordWin, recordLoss, recordDraw } from "../api/statsApi";

import { getPlayerIdentity } from "../utils/playerIdentity";

export enum GameType {
    AI = "ai",
    PVP = "pvp",
}

export enum PlayerColor {
    WHITE = "white",
    BLACK = "black",
}

export enum AiOpponent {
    DANIBOT = "model",
    STOCKFISH = "stockfish",
}

export type GameResult = "win" | "loss" | "draw" | null;

interface ChessContextType {
    aiMatchId: string | null;
    moves: MoveEntry[];
    setMoveHistory: (moves: MoveEntry[]) => void;
    undoPlayerMove: () => Promise<void>;
    fen: string;
    error: string | null;
    connectionLost: boolean;
    setFen: (fen: string) => void;
    isLoading: boolean;
    makePlayerMove: (from: string, to: string, promotion?: string) => Promise<boolean>;
    resetGame: () => void;
    lastAiMove: string | null;
    setLastAiMove: (move: string | null) => void;
    evaluation:boolean;
    setEvaluation:(enabled:boolean)=>void;
    isGameOver: boolean;
    gameResult: GameResult;
    dismissGameResult: () => void;
    boardFlipped: boolean;
    toggleBoardFlip: () => void;
    gameType: GameType;
    playerColor: PlayerColor;
    aiOpponent: AiOpponent;
    pvpMatchId: number | null;
    opponentId: string | null;
    setGameSettings: (
        gameType: GameType,
        playerColor: PlayerColor,
        aiOpponent?: AiOpponent,
        multiplayerOptions?: { matchId?: number; opponentId?: string | null; aiMatchId?: string }
    ) => void;
    moveCount: number;
    gameStarted: boolean;
    setGameStarted: (started: boolean) => void;
    isCheckmate: boolean;
    isStalemate: boolean;
    isCheck: boolean;
}

export const ChessContext = createContext<ChessContextType | undefined>(undefined);

export const ChessProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
    const [aiMatchId, setAiMatchId] = useState<string | null>(null);
    const [moves, setMoves] = useState<MoveEntry[]>([]);
    const [error, setError] = useState<string | null>(null);
    const [connectionLost, setConnectionLost] = useState(false);
    const [fen, setFen] = useState<string>("");
    const [isLoading, setIsLoading] = useState(false);
    const [lastAiMove, setLastAiMove] = useState<string | null>(null);
    const [evaluation,setEvaluation]=useState(false);
    const [isGameOver, setIsGameOver] = useState(false);
    const [gameResult, setGameResult] = useState<GameResult>(null);
    const [boardFlipped, setBoardFlipped] = useState(false);
    const [gameType, setGameType] = useState<GameType>(GameType.AI);
    const [playerColor, setPlayerColor] = useState<PlayerColor>(PlayerColor.WHITE);
    const [aiOpponent, setAiOpponent] = useState<AiOpponent>(AiOpponent.DANIBOT);
    const [pvpMatchId, setPvpMatchId] = useState<number | null>(null);
    const [opponentId, setOpponentId] = useState<string | null>(null);
    const [moveCount, setMoveCount] = useState(0);
    const [gameStarted, setGameStarted] = useState(false);
    const [isCheckmate, setIsCheckmate] = useState(false);
    const [isStalemate, setIsStalemate] = useState(false);
    const [isCheck, setIsCheck] = useState(false);

    const resultHandled = useRef(false);
    const requestInFlight = useRef(false);
    const revision = useRef(0);

    const getUserId = (): string | null => {
        try {
            const stored = sessionStorage.getItem("user");
            if (stored) {
                const user = JSON.parse(stored);
                return user.username || user.uuid || null;
            }
            const guestId = localStorage.getItem("guest_matchmaking_player_id");
            if (guestId) {
                return guestId;
            }
        } catch { /* ignore */ }
        return null;
    };

    const recordGameResult = useCallback(async (result: GameResult) => {
        const userId = getUserId();
        if (!userId || !result || userId.startsWith("guest-")) return;
        try {
            if (result === "win") await recordWin(userId);
            else if (result === "loss") await recordLoss(userId);
            else if (result === "draw") await recordDraw(userId);
        } catch (err) {
            console.error("Failed to record game result:", err);
        }
    }, []);

    const determineResult = useCallback((data: {
        is_checkmate?: boolean;
        is_stalemate?: boolean;
        is_insufficient_material?: boolean;
        turn?: string;
    }): GameResult => {
        if (data.is_checkmate) {
            const loserTurn = data.turn;
            if (loserTurn === playerColor) return "loss";
            return "win";
        }
        if (data.is_stalemate || data.is_insufficient_material) {
            return "draw";
        }
        return null;
    }, [playerColor]);

    const makePlayerMove = async (from: string, to: string, promotion?: string): Promise<boolean> => {
        if (requestInFlight.current || isLoading || !gameStarted || isGameOver) return false;
        const move = from + to + (promotion || "");
        const playerId = getPlayerIdentity().playerId;

        revision.current++;
        requestInFlight.current = true;

        setError(null);
        setIsLoading(true);
        try {
            let data = await makeMove(move, {
                matchId: gameType === GameType.PVP ? pvpMatchId : aiMatchId,
                playerId,
                deferAi: gameType === GameType.AI,
            });

            if (data.error) {
                setError(data.error === "Network error" ? "Connection failed. Please try again." : data.error);
                console.warn("Move rejected:", data.error);
                if (data.board) setFen(data.board);
                return false;
            }

            if (data.ai_pending && gameType === GameType.AI) {
                // Publish the accepted player move before starting the AI request.
                setFen(data.board ?? "");
                setMoves(data.moves || []);
                setLastAiMove(null);
                setIsCheck(data.is_check || false);
                data = await requestAiReply({matchId: aiMatchId, playerId});
                if (data.error) {
                    setError("Mutarea ta a fost salvată. Răspunsul AI nu a sosit; poți folosi Undo și reîncerca.");
                    return true;
                }
            }

            setFen(data.board ?? "");
            setMoves(data.moves || []);
            setLastAiMove(data.ai_move ?? null);
            setIsCheck(data.is_check || false);
            setIsCheckmate(data.is_checkmate || false);
            setIsStalemate(data.is_stalemate || false);

            const over = data.is_checkmate || data.is_stalemate || data.is_insufficient_material || false;
            setIsGameOver(over);
            setMoveCount(prev => prev + 1);

            if (over && !resultHandled.current) {
                resultHandled.current = true;
                const result = determineResult(data);
                setGameResult(result);
                await recordGameResult(result);
            }

            return true;
        } catch (err) {
            setError("The move could not be sent. Please try again.");
            console.error("Move error:", err);
            return false;
        } finally {
            requestInFlight.current = false;
            setIsLoading(false);
        }
    };

    const undoPlayerMove = async () => {
        if (gameType !== GameType.AI || requestInFlight.current || isGameOver) return;
        revision.current++;
        requestInFlight.current = true;
        setIsLoading(true);
        setError(null);
        try {
            const data = await undoMove({ matchId: aiMatchId });
            setFen(data.board);
            setMoves(data.moves);
            setLastAiMove(data.last_move);
            setIsCheck(data.is_check);
            setMoveCount(data.moves.filter(move => move.color === playerColor).length);
        } catch (error) {
            setError(error instanceof Error ? error.message : "Could not undo move");
        } finally {
            requestInFlight.current = false;
            setIsLoading(false);
        }
    };

    const resetGame = async () => {
        if (requestInFlight.current) return;
        revision.current++;
        requestInFlight.current = true;
        setError(null);
        setIsLoading(true);
        try {
            const fenResult = await resetBoard({
                matchId: gameType === GameType.PVP ? pvpMatchId : aiMatchId,
            });
            if (!fenResult) {
                setError("The game could not be reset. Your current position has been kept.");
                return;
            }
            resultHandled.current = false;
            setFen(fenResult);
            setLastAiMove(null);
            setIsGameOver(false);
            setGameResult(null);
            setMoves([]);
            setMoveCount(0);
            setIsCheck(false);
            setIsCheckmate(false);
            setIsStalemate(false);
            setGameStarted(false);
            sessionStorage.removeItem("activeGame");
            setPvpMatchId(null);
            setOpponentId(null);
        } catch (err) {
            setError("The game could not be reset. Please try again.");
            console.error("Reset error:", err);
        } finally {
            requestInFlight.current = false;
            setIsLoading(false);
        }
    };

    useEffect(() => {
        if (!gameStarted) {
            return;
        }

        let stopped = false;
        let syncing = false;
        let queued = false;
        let retry: number | undefined;
        const matchId = gameType === GameType.PVP ? pvpMatchId : aiMatchId;

        const syncBoard = async () => {
            if (stopped) return;
            if (syncing) { queued = true; return; }
            if (requestInFlight.current) {
                window.clearTimeout(retry);
                retry = window.setTimeout(syncBoard, 300);
                return;
            }
            syncing = true;
            const startedAt = revision.current;
            let boardState = await getBoard({ matchId, evaluation: evaluation && gameType===GameType.AI }, () => {
                if (stopped || startedAt !== revision.current) return;
                setGameStarted(false);
                setError("Partida nu mai este disponibilă.");
                sessionStorage.removeItem("activeGame");
            });
            if (!stopped && startedAt === revision.current && boardState?.ai_pending && gameType === GameType.AI) {
                const reply = await requestAiReply({ matchId, playerId: getPlayerIdentity().playerId });
                if (!stopped && !reply.error) boardState = await getBoard({ matchId, evaluation: evaluation && gameType===GameType.AI });
            }
            syncing = false;
            if (queued && !stopped) {
                queued = false;
                void syncBoard();
            }
            if (stopped || requestInFlight.current || startedAt !== revision.current) return;
            setConnectionLost(!boardState);
            if (!boardState) return;

            if (boardState.moves?.some(m => m.quality?.category === "pending")) {
                window.clearTimeout(retry);
                retry = window.setTimeout(syncBoard, 1200);
            }
            setFen(boardState.board ?? "");
            setMoves(boardState.moves || []);
            setMoveCount(boardState.moves?.filter(m => m.color === playerColor).length ?? 0);
            setIsCheck(boardState.is_check || false);
            setIsCheckmate(boardState.is_checkmate || false);
            setIsStalemate(boardState.is_stalemate || false);

            const over = boardState.is_checkmate || boardState.is_stalemate || boardState.is_insufficient_material || false;
            setIsGameOver(over);

            if (over && !resultHandled.current) {
                resultHandled.current = true;
                const result = determineResult(boardState);
                setGameResult(result);
            }
        };

        void syncBoard();
        const unsubscribe = watchGame(String(matchId ?? "default"), syncBoard);
        return () => {
            stopped = true;
            if (retry !== undefined) window.clearTimeout(retry);
            unsubscribe();
        };
    }, [gameType, gameStarted, determineResult, pvpMatchId, aiMatchId, playerColor, evaluation]);

    const dismissGameResult = () => {
        setGameResult(null);
    };

    const toggleBoardFlip = () => {
        setBoardFlipped(prev => !prev);
    };

    const setGameSettings = (
        newGameType: GameType,
        newPlayerColor: PlayerColor,
        newAiOpponent?: AiOpponent,
        multiplayerOptions?: { matchId?: number; opponentId?: string | null; aiMatchId?: string }
    ) => {
        resultHandled.current = false;
        setError(null);
        setConnectionLost(false);
        setGameType(newGameType);
        setPlayerColor(newPlayerColor);
        setAiOpponent(newAiOpponent || AiOpponent.DANIBOT);
        setPvpMatchId(multiplayerOptions?.matchId ?? null);
        setAiMatchId(multiplayerOptions?.aiMatchId ?? null);
        setOpponentId(multiplayerOptions?.opponentId ?? null);
        setBoardFlipped(newPlayerColor === PlayerColor.BLACK);
        setMoves([]);
        setMoveCount(0);
        setLastAiMove(null);
        setIsGameOver(false);
        setGameResult(null);
        setIsCheck(false);
        setIsCheckmate(false);
        setIsStalemate(false);
        setGameStarted(true);
        if (multiplayerOptions?.aiMatchId || multiplayerOptions?.matchId != null) {
            sessionStorage.setItem("activeGame", JSON.stringify({
                owner: getPlayerIdentity().playerId, type: newGameType, color: newPlayerColor,
                opponent: newAiOpponent, options: multiplayerOptions
            }));
        }
    };

    useEffect(() => {
        try {
            const saved = JSON.parse(sessionStorage.getItem("activeGame") || "null");
            if (saved && saved.owner === getPlayerIdentity().playerId &&
                (saved.type === GameType.AI ? saved.options.aiMatchId : saved.options.matchId)) {
                setGameSettings(saved.type, saved.color, saved.opponent, saved.options);
                setConnectionLost(true);
            }
        } catch {
            sessionStorage.removeItem("activeGame");
        }
    }, []);

    useEffect(() => {
        if (isGameOver) sessionStorage.removeItem("activeGame");
    }, [isGameOver]);

    return (
        <ChessContext.Provider value={{
            moves,
            setMoveHistory: setMoves,
            undoPlayerMove,
            fen,
            error,
            connectionLost,
            setFen,
            isLoading,
            makePlayerMove,
            resetGame,
            lastAiMove,
            setLastAiMove,
            evaluation,setEvaluation,
            isGameOver,
            gameResult,
            dismissGameResult,
            boardFlipped,
            toggleBoardFlip,
            gameType,
            playerColor,
            aiOpponent,
            aiMatchId,
            pvpMatchId,
            opponentId,
            setGameSettings,
            moveCount,
            gameStarted,
            setGameStarted,
            isCheckmate,
            isStalemate,
            isCheck,
        }}>
            {children}
        </ChessContext.Provider>
    );
};

export const useChess = (): ChessContextType => {
    const context = useContext(ChessContext);
    if (!context) throw new Error("useChess must be used within ChessProvider");
    return context;
};