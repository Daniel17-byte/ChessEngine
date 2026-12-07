export const getPlayerIdentity = (): { playerId: string; playerName: string } => {
    try {
        const stored = sessionStorage.getItem("user");
        const user = stored ? JSON.parse(stored) : null;
        const playerId = String(user?.uuid || user?.username || "").trim();
        if (playerId) {
            return { playerId, playerName: String(user.username || playerId).trim() };
        }
    } catch {
        // An invalid saved login must not prevent guest matchmaking.
    }

    const key = "guest_matchmaking_player_id";
    const existing = localStorage.getItem(key);
    const playerId = existing || `guest-${crypto.randomUUID()}`;
    if (!existing) localStorage.setItem(key, playerId);
    return { playerId, playerName: playerId };
};
