const PIECE_VALUES: Record<string, number> = { p: 1, n: 3, b: 3, r: 5, q: 9, k: 0 };

/** Net material on the current board, from White's perspective.
 * Reading FEN keeps captures, promotions and undo in sync with the server.
 */
export function materialBalance(fen: string): number {
    let balance = 0;
    for (const piece of fen.split(" ")[0]) {
        const value = PIECE_VALUES[piece.toLowerCase()] ?? 0;
        balance += piece === piece.toUpperCase() ? value : -value;
    }
    return balance;
}
