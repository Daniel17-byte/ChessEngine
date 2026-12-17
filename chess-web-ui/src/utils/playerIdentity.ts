let memoryGuestId: string | undefined;

export const getPlayerIdentity = (create = true): { playerId: string; playerName: string } => {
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
    let existing: string | null = null;
    try { existing = localStorage.getItem(key); } catch { /* Storage may be disabled. */ }
    if (!existing && !memoryGuestId && !create) return { playerId: "", playerName: "Guest" };
    // getRandomValues also works on plain HTTP LAN origins, unlike randomUUID.
    const playerId = existing || memoryGuestId || `guest-${crypto.randomUUID?.() || Array.from(
        crypto.getRandomValues(new Uint8Array(16)),
        byte => byte.toString(16).padStart(2, '0'),
    ).join('')}`;
    memoryGuestId = playerId;
    if (!existing) {
        try { localStorage.setItem(key, playerId); } catch { /* Keep this tab's identity. */ }
    }
    return { playerId, playerName: `Guest ${playerId.slice(-6)}` };
};
