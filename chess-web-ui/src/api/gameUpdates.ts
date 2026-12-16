import { io } from "socket.io-client";

// Only notifications cross the socket. The gateway remains the source of board data.
export function watchGame(id: string, refresh: () => void, fallbackMs = 1200) {
    const socket = io("/games", { autoConnect: false, transports: ["websocket"] });
    let timer: number;
    function poll(ms: number) {
        window.clearInterval(timer);
        timer = window.setInterval(refresh, ms);
    }
    poll(fallbackMs);
    socket.on("connect", () => {
        socket.emit("subscribe", id, (accepted: boolean) => {
            if (accepted && socket.connected) {
                poll(15000);
                refresh();
            }
        });
    });
    socket.on("board_changed", refresh);
    socket.on("disconnect", () => poll(fallbackMs));
    socket.connect();
    return () => {
        socket.removeAllListeners();
        socket.disconnect();
        window.clearInterval(timer);
    };
}
