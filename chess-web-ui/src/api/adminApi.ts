import { io } from "socket.io-client";

const ADMIN_API_HOST = process.env.NEXT_PUBLIC_ADMIN_API_HOST || "";
const SOCKET_HOST = process.env.NEXT_PUBLIC_ADMIN_SOCKET_HOST || undefined;
const ADMIN_API_BASE = `${ADMIN_API_HOST}/api/admin`;

export interface TrainingStatus {
    is_training: boolean;
    run_id?: string;
    metrics?: { rows?: number; positions_per_second?: number; validation?: { loss: number; top1: number; top5: number } };
    strategy: string | null;
    epochs: number;
    max_epochs: number;
    games_played: number;
    wins_white: number;
    wins_black: number;
    draws: number;
    loss_value: number;
    accuracy: number;
    start_time: string | null;
    current_status: string;
}

export interface TrainingStrategy {
    id: string;
    name: string;
    description: string;
    recommended_epochs: number;
}

// --- WebSocket for real-time training status ---

export function connectTrainingSocket(
    onStatus: (status: TrainingStatus) => void
): () => void {
    const socket = io(SOCKET_HOST, {
        withCredentials: true,
        transports: ["websocket", "polling"],
        reconnection: true,
        reconnectionDelay: 1000,
    });

    socket.on("connect", () => {
        console.log("🟢 Training WebSocket connected");
    });

    socket.on("training_status", (data: TrainingStatus) => {
        onStatus(data);
    });

    socket.on("disconnect", () => {
        console.log("🔴 Training WebSocket disconnected");
    });

    // Return cleanup function
    return () => {
        socket.disconnect();
    };
}

// --- REST APIs (start, stop, strategies) ---

export const getTrainingStatus = async (): Promise<TrainingStatus | null> => {
    try {
        const res = await fetch(`${ADMIN_API_BASE}/training/status`, {
            signal: AbortSignal.timeout(10000),
            cache: "no-store",
            credentials: "include",
        });
        if (!res.ok) return null;
        return await res.json();
    } catch (error) {
        console.error("Get training status failed:", error);
        return null;
    }
};

export const startTraining = async (
    strategy: string,
    epochs: number,
    max_moves: number = 80,
    white_strategy: string = "model",
    black_strategy: string = "model",
    fen_type: string = "from_scratch",
    csvOptions?: { device?: string; dataset: string; batch_size: number; max_rows: number | null } | { workers: number; worker_threads: number }
): Promise<boolean> => {
    try {
        const res = await fetch(`${ADMIN_API_BASE}/training/start`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify({
                strategy,
                epochs,
                max_moves,
                white_strategy,
                black_strategy,
                fen_type,
                ...csvOptions
            }),
            credentials: "include",
        });
        return res.ok;
    } catch (error) {
        console.error("Start training failed:", error);
        return false;
    }
};

export const stopTraining = async (): Promise<boolean> => {
    try {
        const res = await fetch(`${ADMIN_API_BASE}/training/stop`, {
            method: "POST",
            credentials: "include",
        });
        return res.ok;
    } catch (error) {
        console.error("Stop training failed:", error);
        return false;
    }
};

export const getStrategies = async (): Promise<TrainingStrategy[]> => {
    try {
        const res = await fetch(`${ADMIN_API_BASE}/strategies`, {
            credentials: "include",
        });
        if (!res.ok) return [];
        const data = await res.json();
        return data.strategies || [];
    } catch (error) {
        console.error("Get strategies failed:", error);
        return [];
    }
};

// --- ELO Estimation ---

export interface EloLevelResult {
    wins: number;
    draws: number;
    losses: number;
    win_rate: number | null;
    capped?: number;
    scored_games?: number;
    elo: number;
}

export interface EloStatus {
    is_running: boolean;
    current_level: number;
    max_level: number;
    games_per_level: number;
    current_game: number;
    results: Record<string, EloLevelResult>;
    estimated_elo: number | null;
    status: string;
}

async function requestEloAction(action: "start" | "stop", input?: { games_per_level: number; max_level: number }): Promise<boolean> {
    const response = await fetch(`${ADMIN_API_BASE}/elo/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input || {}),
        credentials: "include",
    });
    if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || "ELO request failed. Check the connection and try again.");
    }
    return true;
}

export const startEloEstimation = (gamesPerLevel = 20, maxLevel = 10): Promise<boolean> =>
    requestEloAction("start", { games_per_level: gamesPerLevel, max_level: maxLevel });

export const stopEloEstimation = (): Promise<boolean> => requestEloAction("stop");

export const getEloStatus = async (): Promise<EloStatus | null> => {
    try {
        const res = await fetch(`${ADMIN_API_BASE}/elo/status`, {
            signal: AbortSignal.timeout(10000),
            cache: "no-store",
            credentials: "include",
        });
        if (!res.ok) return null;
        return await res.json();
    } catch (error) {
        console.error("Get ELO status failed:", error);
        return null;
    }
};

export function connectEloSocket(onStatus: (status: EloStatus) => void): () => void {
    const socket = io(SOCKET_HOST, {
            withCredentials: true,
        transports: ["websocket", "polling"],
            reconnection: true,
            reconnectionDelay: 1000,
        });

    socket.on("elo_status", (data: EloStatus) => {
        onStatus(data);
    });

    return () => {
        socket.disconnect();
    };
}


export interface TrainingDataset { name: string; has_result: boolean; has_game_id: boolean; has_prepared_split?: boolean; bytes: number }
export interface TrainingRun {
    id: string; strategy: string; status: string; started_at: string; finished_at: string | null;
    config: { epochs: number; dataset?: string }; message?: string;
    metrics: NonNullable<TrainingStatus["metrics"]>;
}
export async function getTrainingDatasets(): Promise<TrainingDataset[]> {
    const response = await fetch(`${ADMIN_API_BASE}/training/datasets`, { credentials: "include" });
    if (!response.ok) throw new Error("Could not load training datasets");
    return (await response.json()).datasets;
}
export async function getTrainingRuns(): Promise<TrainingRun[]> {
    const response = await fetch(`${ADMIN_API_BASE}/training/runs`, { credentials: "include" });
    if (!response.ok) throw new Error("Could not load training history");
    return (await response.json()).runs;
}

export interface MetricPoint {
    phase: string; epoch: number; rows?: number; loss?: number; top1?: number;
    validation?: { rows: number; loss: number; top1: number; top5: number };
}
export async function getRunMetrics(id: string): Promise<MetricPoint[]> {
    const response = await fetch(`${ADMIN_API_BASE}/training/runs/${encodeURIComponent(id)}/metrics`, { credentials: "include" });
    if (!response.ok) throw new Error("Could not load run metrics");
    return (await response.json()).series;
}
export async function resumeTraining(id: string): Promise<void> {
    const response = await fetch(`${ADMIN_API_BASE}/training/runs/${encodeURIComponent(id)}/resume`, { method: "POST", credentials: "include" });
    if (!response.ok) {
        const data = await response.json();
        throw new Error(data.error || "Could not resume training");
    }
}

export interface RegisteredModel { sha256: string; run_id: string | null; variant: string; registered_at: string }
export interface ModelState { active: RegisteredModel | null; previous: RegisteredModel | null; fallback: string | null }
export async function getModels(): Promise<ModelState> {
    const res = await fetch(`${ADMIN_API_BASE}/models`, { credentials: "include" });
    if (!res.ok) throw new Error("Could not load the active model");
    return res.json();
}
export async function changeModel(action: "promote" | "rollback", run_id?: string, variant?: string): Promise<ModelState> {
    const res = await fetch(`${ADMIN_API_BASE}/models/${action}`, {
        method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ run_id, variant }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not change the model");
    return data;
}

export type SuiteConfig = {suite: string; mode: string; model: string; depth: number; judge: number; milliseconds: number; simulations: number};
export type SuiteMetrics = {
    topOne?:number; prepared?:number; instant?:number; reused?:number; resumed?:number; treeVisits?:number; ponderMs?:number;
    nearBest?:number; severe?:number; allowedMate?:number; lostWins?:number; missedCaptures?:number; medianLoss?:number;
    rootCoverage?:number; repliesCoverage?:number; reviewed?:number; reviewDepth?:number; simsPerSecond?:number;
    overrides?:number; overrideBest?:number; overrideLost?:number; threatCases?:number; tableCases?:number; earlyStops?:number;
    done: number; acpl: number; best: number; blunders: number; meanMs: number; p95: number; over: number;
    violations: number; solved: number; targets: number; repeated: number; missedMate: number; nodes: number; simulations: number;
};
export type SuiteRun = {
    id: string; started_at: string; status: string; strategy: "positions-v1"; message?: string; previous?: string;
    config: SuiteConfig & {total: number};
    metrics: SuiteMetrics & {paired?:{previous:string;verdict:string;deltaCp:number;interval:number[];improved:number;regressed:number;unchanged:number}; categories: Record<string, SuiteMetrics>; weights: string; judgeName: string; suiteHash: string};
};
export type BenchmarkData = {recentCount?:number; running: boolean; models: {id:string; name:string; available:boolean}[]; runs: (SuiteRun | BenchmarkRun)[]};
export interface BenchmarkRun {
    strategy: "paired-policy-v1" | "paired-search-v2";
    id: string; status: string; started_at: string; message?: string;
    config: { run_id: string; variant: string; pairs: number; max_plies: number; mode?: string; simulations?: number };
    metrics: { win?: number; draw?: number; loss?: number; capped?: number; score?: number | null; pairs?: { complete_scored_pairs: number; excluded_pairs: number; mean_score: number | null; bootstrap_95: [number, number] | null } };
}
export async function getBenchmarks(): Promise<BenchmarkData> {
    const res = await fetch(`${ADMIN_API_BASE}/benchmarks`, { credentials: "include" });
    if (!res.ok) throw new Error("Could not load benchmarks");
    return res.json();
}
export async function benchmarkAction(action: "start" | "stop", input?: (SuiteConfig & {kind:"positions-v1"}) | { run_id: string; variant: string; pairs: number; max_plies: number; mode: string; simulations: number }): Promise<void> {
    const res = await fetch(`${ADMIN_API_BASE}/benchmarks/${action}`, {
        method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify(input || {}),
    });
    if (!res.ok) { const data = await res.json(); throw new Error(data.error || "Benchmark request failed"); }
}
export const benchmarkReportUrl = (id: string) => `${ADMIN_API_BASE}/benchmarks/${encodeURIComponent(id)}/report`;

async function readJsonOrText(response: Response): Promise<any> {
    const raw = await response.text();
    if (!raw) return {};
    try {
        return JSON.parse(raw);
    } catch {
        return { error: raw };
    }
}

export async function adminSession(method: "GET" | "POST" | "DELETE", token?: string): Promise<{ authorized: boolean; configured?: boolean }> {
    const response = await fetch(`${ADMIN_API_BASE}/session`, {
        method, credentials: "include", cache: "no-store", signal: AbortSignal.timeout(10000),
        ...(method === "POST" ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token }) } : {}),
    });
    const data = await readJsonOrText(response);
    if (!response.ok) throw new Error(data.error || "Admin access failed");
    if (typeof data.authorized !== "boolean") throw new Error("Admin service returned an unexpected response");
    return data;
}

export type PositionResult = {
    initial?:string; decision?:string; widths?:number[]; rootSeen?:number; rootTotal?:number; repliesSeen?:number;
    repliesTotal?:number; threats?:Record<string,string>; violation?:boolean; allowedMate?:boolean;
    category:string; iterations?:[number,string,number][]; game?:string; ply?:number; fen:string; move:string; best:string; loss:number; ms:number;
    budget:number; solution:string|null; score:string; bestScore:string;
};
export async function benchmarkPositions(id:string):Promise<PositionResult[]> {
    const response=await fetch(benchmarkReportUrl(id), {credentials:"include"});
    if(!response.ok) throw new Error("Report unavailable");
    return (await response.json()).cases;
}
