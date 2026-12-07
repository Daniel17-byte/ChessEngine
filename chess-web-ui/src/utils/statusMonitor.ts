/** Poll without overlap; a socket event wins over an older in-flight request. */
export function monitorStatus<T>(
    fetchStatus: () => Promise<T | null>,
    subscribe: (receive: (status: T) => void) => () => void,
    receive: (status: T) => void,
    availability: (available: boolean) => void,
    interval = 3000,
): () => void {
    let stopped = false;
    let revision = 0;
    let timer: ReturnType<typeof setTimeout>;
    const disconnect = subscribe(status => {
        if (stopped) return;
        revision++;
        receive(status);
        availability(true);
    });
    const poll = async () => {
        const before = revision;
        let status: T | null = null;
        try { status = await fetchStatus(); } catch { /* Retry on the next poll. */ }
        if (stopped) return;
        if (revision === before) {
            if (status !== null) receive(status);
            availability(status !== null);
        }
        timer = setTimeout(poll, interval);
    };
    void poll();
    return () => { stopped = true; clearTimeout(timer); disconnect(); };
}
