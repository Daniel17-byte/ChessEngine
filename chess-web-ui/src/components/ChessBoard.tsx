"use client";

import React, { useState, useRef, useCallback, useEffect } from "react";
import styles from "./ChessBoard.module.css";
import { useChess } from "../context/ChessContext";

const pieceSymbols: Record<string, string> = {
    P: "♟", N: "♞", B: "♝", R: "♜", Q: "♛", K: "♚",
    p: "♟", n: "♞", b: "♝", r: "♜", q: "♛", k: "♚",
};

const outline:Record<string,string>={K:"♔",Q:"♕",R:"♖",B:"♗",N:"♘",P:"♙"};
function parseFEN(fen: string): string[][] {
    const board: string[][] = [];
    const rows = (fen ?? "").split(" ")[0].split("/");
    for (const row of rows) {
        const cells: string[] = [];
        for (const char of row) {
            if (isNaN(parseInt(char))) {
                cells.push(char);
            } else {
                cells.push(...Array(parseInt(char)).fill(""));
            }
        }
        board.push(cells);
    }
    return board;
}

const PROMOTION_PIECES_WHITE = [
    { symbol: "♕", piece: "q", label: "Queen" },
    { symbol: "♖", piece: "r", label: "Rook" },
    { symbol: "♗", piece: "b", label: "Bishop" },
    { symbol: "♘", piece: "n", label: "Knight" },
];
const PROMOTION_PIECES_BLACK = [
    { symbol: "♛", piece: "q", label: "Queen" },
    { symbol: "♜", piece: "r", label: "Rook" },
    { symbol: "♝", piece: "b", label: "Bishop" },
    { symbol: "♞", piece: "n", label: "Knight" },
];

const ChessBoard: React.FC<{ outlinePieces?:boolean; reviewPosition?: { fen: string; lastMove?: string; isCheck?: boolean } }> = ({ reviewPosition,outlinePieces }) => {
    const { moves, lastAiMove, fen: liveFen, makePlayerMove, isLoading, boardFlipped, gameStarted, isCheck: liveCheck, playerColor, isGameOver, connectionLost } = useChess();
    const fen = reviewPosition?.fen ?? liveFen;
    const isCheck = reviewPosition ? reviewPosition.isCheck : liveCheck;
    const lastMove = reviewPosition ? reviewPosition.lastMove : moves.at(-1)?.uci || lastAiMove;
    const board = fen ? parseFEN(fen) : Array(8).fill(null).map(() => Array(8).fill(""));
    const [selected, setSelected] = useState<{ row: number; col: number } | null>(null);
    const [dragging, setDragging] = useState<{ row: number; col: number } | null>(null);
    const [dragPos, setDragPos] = useState<{ x: number; y: number } | null>(null);
    const [pendingPromotion, setPendingPromotion] = useState<{ from: string; to: string; col: number; isWhite: boolean } | null>(null);
    const canMove = !reviewPosition && gameStarted && !isLoading && !isGameOver && !connectionLost &&
        fen.split(" ")[1] === (playerColor === "white" ? "w" : "b");
    const isOwnPiece = (piece: string) => Boolean(piece) &&
        (piece === piece.toUpperCase()) === (playerColor === "white");
    useEffect(() => {
        setSelected(null);
        setDragging(null);
        setDragPos(null);
        setPendingPromotion(null);
    }, [fen, boardFlipped, gameStarted, Boolean(reviewPosition)]);
    const start=useRef<number|null>(null);
    const [marks,setMarks]=useState<string[]>([]);
    useEffect(()=>{setMarks([]);start.current=null},[fen,boardFlipped]);
    const boardRef = useRef<HTMLDivElement>(null);

    const getSquareName = (row: number, col: number) => {
        const actualRow = boardFlipped ? 7 - row : row;
        const actualCol = boardFlipped ? 7 - col : col;
        const file = "abcdefgh"[actualCol];
        const rank = 8 - actualRow;
        return `${file}${rank}`;
    };

    const getBoardDisplay = () => {
        if (boardFlipped) {
            return board.map(row => [...row].reverse()).reverse();
        }
        return board;
    };

    const getCellColor = (rowIndex: number, colIndex: number) => {
        const actualRow = boardFlipped ? 7 - rowIndex : rowIndex;
        const actualCol = boardFlipped ? 7 - colIndex : colIndex;
        return (actualRow + actualCol) % 2 === 0 ? styles.light : styles.dark;
    };

    const getSquareFromPoint = useCallback((clientX: number, clientY: number): { row: number; col: number } | null => {
        if (!boardRef.current) return null;
        const rect = boardRef.current.getBoundingClientRect();
        const cellSize = rect.width / 8;
        const col = Math.floor((clientX - rect.left) / cellSize);
        const row = Math.floor((clientY - rect.top) / cellSize);
        if (row < 0 || row > 7 || col < 0 || col > 7) return null;
        return { row, col };
    }, []);

    const isKingInCheck = (piece: string): boolean => {
        if (!isCheck) return false;
        const fenTurn = fen?.split(" ")[1];
        const isWhiteTurn = fenTurn === "w";
        if (isWhiteTurn && piece === "K") return true;
        if (!isWhiteTurn && piece === "k") return true;
        return false;
    };

    // Check if a move is a pawn promotion
    const isPromotionMove = (fromSquare: string, toSquare: string): boolean => {
        const displayBoard = getBoardDisplay();
        // Find the piece at the from square
        const fromFile = fromSquare.charCodeAt(0) - 97; // a=0, b=1, ...
        const fromRank = parseInt(fromSquare[1]);       // 1-8
        const actualFromRow = 8 - fromRank;
        const actualFromCol = fromFile;
        const displayFromRow = boardFlipped ? 7 - actualFromRow : actualFromRow;
        const displayFromCol = boardFlipped ? 7 - actualFromCol : actualFromCol;

        const piece = displayBoard[displayFromRow]?.[displayFromCol];
        if (!piece) return false;

        const toRank = parseInt(toSquare[1]);
        const isPawn = piece === "P" || piece === "p";
        const isWhitePawn = piece === "P";

        return isPawn && ((isWhitePawn && toRank === 8) || (!isWhitePawn && toRank === 1));
    };

    const attemptMove = async (from: string, to: string, displayCol: number) => {
        if (!canMove) return;
        if (isPromotionMove(from, to)) {
            const isWhite = playerColor === "white";
            setPendingPromotion({ from, to, col: displayCol, isWhite });
        } else {
            await makePlayerMove(from, to);
        }
    };

    const handlePromotionChoice = async (piece: string) => {
        if (!pendingPromotion || !canMove) return;
        await makePlayerMove(pendingPromotion.from, pendingPromotion.to, piece);
        setPendingPromotion(null);
        setSelected(null);
    };

    const cancelPromotion = () => {
        setPendingPromotion(null);
        setSelected(null);
    };

    // ---- Click to move ----
    const handleClick = async (row: number, col: number) => {
        if (!canMove || dragging || pendingPromotion) return;
        const displayBoard = getBoardDisplay();

        if (!selected) {
            if (isOwnPiece(displayBoard[row][col])) setSelected({ row, col });
        } else {
            if (selected.row === row && selected.col === col) {
                setSelected(null);
                return;
            }
            const clickedPiece = displayBoard[row][col];
            const selectedPiece = displayBoard[selected.row][selected.col];
            const isSameColor = clickedPiece !== "" && selectedPiece !== "" &&
                (clickedPiece === clickedPiece.toUpperCase()) === (selectedPiece === selectedPiece.toUpperCase());
            if (isSameColor) {
                setSelected({ row, col });
                return;
            }
            const from = getSquareName(selected.row, selected.col);
            const to = getSquareName(row, col);
            await attemptMove(from, to, col);
            if (!isPromotionMove(from, to)) setSelected(null);
        }
    };

    // ---- Drag & drop ----
    const handlePointerDown = (e: React.PointerEvent, row: number, col: number) => {
        if(e.button===2){
            start.current=row*8+col;
            e.currentTarget.setPointerCapture(e.pointerId);
            return;
        }
        setMarks([]);
        if (!canMove || pendingPromotion) return;
        const displayBoard = getBoardDisplay();
        if (!isOwnPiece(displayBoard[row][col])) return;

        setDragging({ row, col });
        setDragPos({ x: e.clientX, y: e.clientY });
        (e.target as HTMLElement).setPointerCapture(e.pointerId);
    };

    const handlePointerMove = (e: React.PointerEvent) => {
        if (!dragging) return;
        setDragPos({ x: e.clientX, y: e.clientY });
    };

    const handlePointerUp = async (e: React.PointerEvent) => {
        if(start.current!==null){
            const pos=getSquareFromPoint(e.clientX,e.clientY);
            if(pos){
                const mark=start.current+"-"+(pos.row*8+pos.col);
                setMarks(old=>old.includes(mark)?old.filter(x=>x!==mark):[...old,mark]);
            }
            start.current=null;
            return;
        }
        if (!dragging) return;

        const target = getSquareFromPoint(e.clientX, e.clientY);
        if (target && (target.row !== dragging.row || target.col !== dragging.col)) {
            const from = getSquareName(dragging.row, dragging.col);
            const to = getSquareName(target.row, target.col);
            await attemptMove(from, to, target.col);
            if (!isPromotionMove(from, to)) setSelected(null);
        }

        setDragging(null);
        setDragPos(null);
    };

    const displayBoard = getBoardDisplay();

    // Render the dragged piece floating under the cursor
    const renderDragPiece = () => {
        if (!dragging || !dragPos) return null;
        const piece = displayBoard[dragging.row][dragging.col];
        if (!piece) return null;
        const isWhitePiece = piece === piece.toUpperCase();
        return (
            <div
                className={styles.dragPiece}
                style={{
                    left: dragPos.x,
                    top: dragPos.y,
                    color: isWhitePiece ? "#fff" : "#000",
                    textShadow: isWhitePiece
                        ? "1px 1px 0 #000, -1px 1px 0 #000, 1px -1px 0 #000, -1px -1px 0 #000"
                        : "1px 1px 0 rgba(255,255,255,0.4)",
                }}
            >
                {(outlinePieces && outline[piece]) || pieceSymbols[piece]}
            </div>
        );
    };

    // Render promotion picker overlay on the board
    const renderPromotionPicker = () => {
        if (!pendingPromotion) return null;
        const pieces = pendingPromotion.isWhite ? PROMOTION_PIECES_WHITE : PROMOTION_PIECES_BLACK;
        // Show picker on top (white promoting) or bottom (black promoting) of the target column
        const promoteAtTop = pendingPromotion.isWhite ? !boardFlipped : boardFlipped;

        return (
            <>
                <div className={styles.promotionOverlay} onClick={cancelPromotion} />
                <div
                    className={styles.promotionPicker}
                    style={{
                        left: `${pendingPromotion.col * 12.5}%`,
                        [promoteAtTop ? "top" : "bottom"]: "0",
                    }}
                >
                    {pieces.map((p) => (
                        <div
                            key={p.piece}
                            className={styles.promotionOption}
                            onClick={() => handlePromotionChoice(p.piece)}
                            title={p.label}
                        >
                            <span style={{
                                color: pendingPromotion.isWhite ? "#fff" : "#000",
                                textShadow: pendingPromotion.isWhite
                                    ? "1px 1px 0 #000, -1px 1px 0 #000, 1px -1px 0 #000, -1px -1px 0 #000"
                                    : "1px 1px 0 rgba(255,255,255,0.3)",
                            }}>
                                {p.symbol}
                            </span>
                        </div>
                    ))}
                </div>
            </>
        );
    };

    return (
        <>
            <div
                className={styles.board}
                ref={boardRef}
                onContextMenu={e=>e.preventDefault()}
                onPointerMove={handlePointerMove}
                onPointerUp={handlePointerUp}
                onPointerCancel={() => { start.current=null; setDragging(null); setDragPos(null); setSelected(null); }}
            >
                {displayBoard.map((row, rowIndex) => (
                    <div className={styles.row} key={rowIndex}>
                        {row.map((cell, colIndex) => {
                            const square = getSquareName(rowIndex, colIndex);
                            const isSelected = selected?.row === rowIndex && selected?.col === colIndex;
                            const isDragSource = dragging?.row === rowIndex && dragging?.col === colIndex;
                            const isWhitePiece = cell === cell.toUpperCase() && cell !== "";
                            const kingCheck = cell !== "" && isKingInCheck(cell);

                            return (
                                <div
                                    key={square}
                                    data-square={square}
                                    title={square}
                                    className={`${styles.cell} ${getCellColor(rowIndex, colIndex)} ${lastMove && (square === lastMove.slice(0, 2) || square === lastMove.slice(2, 4)) ? styles.lastMove : ""} ${isSelected ? styles.selected : ""} ${kingCheck ? styles.inCheck : ""}`}
                                    onClick={() => handleClick(rowIndex, colIndex)}
                                    onPointerDown={(e) => handlePointerDown(e, rowIndex, colIndex)}
                                >
                                    <span
                                        className={`${styles.piece} ${isDragSource ? styles.dragSource : ""}`}
                                        style={{
                                            color: isWhitePiece ? "#fff" : "#000",
                                            textShadow: isWhitePiece
                                                ? "1px 1px 0 #000, -1px 1px 0 #000, 1px -1px 0 #000, -1px -1px 0 #000"
                                                : "none",
                                        }}
                                    >
                                        {(outlinePieces && outline[cell]) || pieceSymbols[cell] || ""}
                                    </span>

                                    {rowIndex === 7 && (
                                        <span className={styles.fileLabel}>
                                            {boardFlipped ? "hgfedcba"[colIndex] : "abcdefgh"[colIndex]}
                                        </span>
                                    )}
                                    {colIndex === 0 && (
                                        <span className={styles.rankLabel}>
                                            {boardFlipped ? rowIndex + 1 : 8 - rowIndex}
                                        </span>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                ))}

                <svg aria-hidden="true" viewBox="0 0 8 8" style={{position:"absolute",inset:0,pointerEvents:"none",width:"100%",zIndex:3}}>
                    <defs><marker id="arrow-tip" markerWidth="3" markerHeight="3" refX="2.6" refY="1.5" orient="auto"><path d="M0 0L3 1.5L0 3Z" fill="#ff9b23"/></marker></defs>
                    {marks.map(mark=>{
                        const [a,b]=mark.split("-").map(Number);
                        return a===b?<rect key={mark} x={a%8} y={Math.floor(a/8)} width={1} height={1} fill="#e04337" opacity=".56"/>:
                        <line key={mark} x1={a%8+.5} y1={Math.floor(a/8)+.5} x2={b%8+.5} y2={Math.floor(b/8)+.5} stroke="#ff9b23" strokeWidth=".17" opacity=".86" markerEnd="url(#arrow-tip)"/>
                    })}
                </svg>
                {/* Promotion picker on the board */}
                {renderPromotionPicker()}
            </div>
            {renderDragPiece()}
        </>
    );
};

export default ChessBoard;

