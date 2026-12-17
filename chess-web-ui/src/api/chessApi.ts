export interface MoveEntry { uci: string; san: string; color: "white" | "black"; before_fen?: string; fen?: string; is_check?: boolean; quality?: { category: "book" | "blunder" | "good" | "brilliant" | "average" | "pending" | "unavailable"; loss_cp?: number; white_cp?:number; before_cp?:number; best?:{uci:string;san:string;fen:string;is_check:boolean} } }
const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "/api/game";

export interface GameRequestContext {
    matchId?: number | string | null;
    playerId?: string | null;
    ticket?: string;
    deferAi?: boolean;
    evaluation?: boolean;
    modelId?: string;
    opening?: string;
    bookMoves?: number;
}

const withMatchIdQuery = (path: string, context?: GameRequestContext): string => {
    if (!context?.matchId) {
        return `${API_BASE}/${path}`;
    }

    const matchId = encodeURIComponent(String(context.matchId));
    return `${API_BASE}/${path}?matchId=${matchId}`;
};

export const setPlayerColor = async (color: "white" | "black", context?: GameRequestContext): Promise<boolean> => {
    try {
        const res = await fetch(`${API_BASE}/set_player_color`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify({
                color,
                matchId: context?.matchId,
                playerId: context?.playerId,
            }),
        });
        return res.ok;
    } catch {
        return false;
    }
};

export const getBoard = async (context?: GameRequestContext, onMissing?: () => void): Promise<{
    moves?: MoveEntry[];
    last_move?: string | null;
    board: string;
    turn: "white" | "black";
    ai_pending?: boolean;
    is_check: boolean;
    is_checkmate: boolean;
    is_stalemate: boolean;
    is_insufficient_material: boolean;
} | null> => {
    try {
        const res = await fetch(withMatchIdQuery("get_board", context)+(context?.evaluation && context.matchId ? "&evaluation=1":""));
        if (res.status === 404) onMissing?.();
        if (!res.ok) return null;
        return await res.json();
    } catch {
        return null;
    }
};

export const makeMove = async (
    move: string,
    context?: GameRequestContext
): Promise<{
    moves?: MoveEntry[];
    last_move?: string | null;
    board?: string;
    ai_move?: string;
    ai_pending?: boolean;
    turn?: "white" | "black";
    is_check?: boolean;
    is_checkmate?: boolean;
    is_stalemate?: boolean;
    is_insufficient_material?: boolean;
    error?: string;
}> => {
    try {
        const res = await fetch(`${API_BASE}/make_move`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify({
                move,
                token: context?.matchId && !context.deferAi
                    ? sessionStorage.getItem("chat:" + context.matchId) : undefined,
                deferAi: context?.deferAi,
                matchId: context?.matchId,
                playerId: context?.playerId,
            }),
        });

        const data = await res.json();
        if (!res.ok) {
            return {
                error: data?.error || "Unknown error",
                board: data?.board,
            };
        }

        return data;
    } catch {
        return { error: "Network error" };
    }
};

export const resetBoard = async (context?: GameRequestContext): Promise<string | null> => {
    try {
        const res = await fetch(`${API_BASE}/reset`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify({ matchId: context?.matchId }),
        });
        if (!res.ok) return null;
        const data = await res.json();
        return data.board;
    } catch {
        return null;
    }
};

export const startNewGame = async (
    gameType: "ai" | "pvp",
    playerColor: "white" | "black",
    aiStrategy: string = "model",
    context?: GameRequestContext
): Promise<{
    success: boolean;
    chatToken?:string;
    moves?: MoveEntry[];
    last_move?: string | null;
    board?: string;
    ai_move?: string;
    turn?: string;
}> => {
    try {
        const res = await fetch(`${API_BASE}/start_new_game`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify({
                gameType,
                ticket: context?.ticket,
                playerColor,
                aiStrategy,
                modelId: context?.modelId,
                opening: context?.opening,
                bookMoves: context?.bookMoves,
                matchId: context?.matchId,
                playerId: context?.playerId,
            }),
        });
        if (!res.ok) return { success: false };
        const data = await res.json();
        return { success: true, ...data };
    } catch {
        return { success: false };
    }
};

export async function undoMove(context?: GameRequestContext) {
    const response = await fetch(`${API_BASE}/undo`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ matchId: context?.matchId }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not undo move");
    return data as { board: string; moves: MoveEntry[]; last_move: string | null; is_check: boolean };
}

export const requestAiReply = async (context: GameRequestContext): ReturnType<typeof makeMove> => {
    try {
        const response = await fetch(`${API_BASE}/ai_reply`, {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({matchId: context.matchId, playerId: context.playerId}),
        });
        const data = await response.json();
        return response.ok ? data : {error: data.error || "AI reply failed", board: data.board};
    } catch { return {error: "Network error"}; }
};
