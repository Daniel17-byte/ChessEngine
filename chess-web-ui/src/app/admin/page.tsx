"use client";

import React, { useEffect, useState } from "react";
import { resumeTraining, getTrainingDatasets, getTrainingRuns, getTrainingStatus, startTraining, stopTraining, getStrategies, connectTrainingSocket, startEloEstimation, stopEloEstimation, getEloStatus, connectEloSocket } from "../../api/adminApi";
import type { TrainingDataset, TrainingRun, TrainingStatus, TrainingStrategy, EloStatus } from "../../api/adminApi";
import { Layout } from "../../components/Layout";
import ModelBenchmark from "../../components/ModelBenchmark";
import ModelManagement from "../../components/ModelManagement";
import TrainingComparison from "../../components/TrainingComparison";
import { monitorStatus } from "../../utils/statusMonitor";
import AdminAccess from "../../components/AdminAccess";
import styles from "../../styles/Admin.module.css";

export default function AdminPage() {
    return <AdminAccess><AdminDashboard /></AdminAccess>;
}

// Parse game details from status message
function parseGameDetails(statusMsg: string) {
    if (!statusMsg) return null;

    try {
        const details: any = {};

        // Parse winner
        if (statusMsg.includes("White Wins")) {
            details.winner = "White";
            details.whiteReward = 10.0;
            details.blackReward = -10.0;
        } else if (statusMsg.includes("Black Wins")) {
            details.winner = "Black";
            details.whiteReward = -10.0;
            details.blackReward = 10.0;
        } else if (statusMsg.includes("Draw")) {
            details.winner = "Draw";
            details.whiteReward = 0.0;
            details.blackReward = 0.0;
        }

        // Parse move count
        const movesMatch = statusMsg.match(/Moves: (\d+)/);
        details.moves = movesMatch ? parseInt(movesMatch[1]) : 0;

        // Parse loss
        const lossMatch = statusMsg.match(/Loss: ([\d.]+)/);
        details.loss = lossMatch ? parseFloat(lossMatch[1]) : 0;

        // Parse epochs
        const epochMatch = statusMsg.match(/Epoch (\d+)\/(\d+)/);
        if (epochMatch) {
            details.epoch = parseInt(epochMatch[1]);
            details.maxEpochs = parseInt(epochMatch[2]);
        }

        return Object.keys(details).length > 0 ? details : null;
    } catch (err) {
        return null;
    }
}

function AdminDashboard() {
    const [benchmark, setBenchmark] = useState(false);
    const [strategies, setStrategies] = useState<TrainingStrategy[]>([]);
    const [selectedStrategy, setSelectedStrategy] = useState<string>("mirror_match");
    const [epochs, setEpochs] = useState<number>(100);
    const [maxMoves, setMaxMoves] = useState<number>(80);
    const [whiteStrategy, setWhiteStrategy] = useState<string>("model");
    const [blackStrategy, setBlackStrategy] = useState<string>("model");
    const [fenType, setFenType] = useState<string>("from_scratch");
    const [trainingStatus, setTrainingStatus] = useState<TrainingStatus | null>(null);
    const [isLoading, setIsLoading] = useState(true);
    const [loadAttempt, setLoadAttempt] = useState(0);
    const [error, setError] = useState<string | null>(null);
    const [gameDetails, setGameDetails] = useState<any>(null);

    const [datasets, setDatasets] = useState<TrainingDataset[]>([]);
    const [dataset, setDataset] = useState("");
    const [trainingDevice, setTrainingDevice] = useState("auto");
    const [mirrorWorkers, setMirrorWorkers] = useState(0);
    const [workerThreads, setWorkerThreads] = useState(1);
    const [batchSize, setBatchSize] = useState(64);
    const [quickRun, setQuickRun] = useState(true);
    const [runs, setRuns] = useState<TrainingRun[]>([]);
    const [historyError, setHistoryError] = useState<string | null>(null);
    const [submitting, setSubmitting] = useState(false);
    const [trainingAvailable, setTrainingAvailable] = useState(false);
    const [eloAvailable, setEloAvailable] = useState(false);
    const [eloSubmitting, setEloSubmitting] = useState(false);

    useEffect(() => {
        let stopped = false;
        getTrainingDatasets().then(items => {
            if (stopped) return;
            setDatasets(items);
            setDataset(items.find(item => item.has_result && item.has_game_id)?.name || items[0]?.name || "");
        }).catch(() => { if (!stopped) setError("Could not load CSV datasets."); });
        const refresh = async () => {
            try {
                const history = await getTrainingRuns();
                if (!stopped) { setRuns(history); setHistoryError(null); }
            } catch { if (!stopped) setHistoryError("Training history is unavailable. Retrying…"); }
        };
        void refresh();
        const interval = window.setInterval(refresh, 5000);
        return () => { stopped = true; window.clearInterval(interval); };
    }, [loadAttempt]);

    // ELO estimation state
    const [eloStatus, setEloStatus] = useState<EloStatus | null>(null);
    const [eloGamesPerLevel, setEloGamesPerLevel] = useState<number>(20);
    const [eloMaxLevel, setEloMaxLevel] = useState<number>(10);

    // Retry configuration loading without a full page reload.
    useEffect(() => {
        let stopped = false;
        const loadStrategies = async () => {
            setIsLoading(true);
            setError(null);
            try {
                const data = await getStrategies();
                if (stopped) return;
                if (data && data.length > 0) {
                    setStrategies(data);
                    setSelectedStrategy(data[0].id);
                    setEpochs(data[0].recommended_epochs);
                } else {
                    setError("Training strategies could not be loaded. Check the services and retry.");
                }
            } catch (err) {
                if (stopped) return;
                console.error("Failed to load strategies:", err);
                setError("Could not load training strategies. Check that the gateway and AI service are available, then reload this page.");
            } finally {
                if (!stopped) setIsLoading(false);
            }
        };
        void loadStrategies();
        return () => { stopped = true; };
    }, [loadAttempt]);

    // REST remains available when the direct WebSocket connection is interrupted.
    useEffect(() => monitorStatus(getTrainingStatus, connectTrainingSocket, status => {
        setTrainingStatus(status);
        setGameDetails(parseGameDetails(status.current_status));
    }, setTrainingAvailable), []);

    useEffect(() => monitorStatus(getEloStatus, connectEloSocket,
        setEloStatus, setEloAvailable), []);

    const handleEloAction = async (action: "start" | "stop") => {
        setEloSubmitting(true);
        setError(null);
        try {
            const success = action === "start"
                ? await startEloEstimation(eloGamesPerLevel, eloMaxLevel)
                : await stopEloEstimation();
            if (!success) setError("ELO request failed. Check the connection and try again.");
            const status = await getEloStatus();
            setEloAvailable(status !== null);
            if (status) setEloStatus(status);
        } catch (err) {
            setError(err instanceof Error ? err.message : "ELO request failed");
        } finally { setEloSubmitting(false); }
    };

    const handleStartTraining = async () => {
        setError(null);
        setSubmitting(true);
        const success = await startTraining(
            selectedStrategy,
            epochs,
            maxMoves,
            selectedStrategy === "mirror_match" ? whiteStrategy : "model",
            selectedStrategy === "mirror_match" ? blackStrategy : "model",
            selectedStrategy === "mirror_match" ? fenType : "from_scratch",
            selectedStrategy === "csv" ? { dataset, device: trainingDevice, batch_size: batchSize, max_rows: quickRun ? 512 : null } : selectedStrategy === "mirror_match" ? { workers: mirrorWorkers, worker_threads: workerThreads } : undefined
        );
        setSubmitting(false);
        if (success) {
            const status = await getTrainingStatus();
            setTrainingStatus(status);
        } else {
            setError("Training request failed. Check the connection and selected settings.");
        }
    };

    const handleResumeTraining = async (id: string) => {
        setSubmitting(true);
        setError(null);
        try {
            await resumeTraining(id);
            setTrainingStatus(await getTrainingStatus());
            setRuns(await getTrainingRuns());
        } catch (err) {
            setError(err instanceof Error ? err.message : "Could not resume training");
        } finally { setSubmitting(false); }
    };

    const handleStopTraining = async () => {
        setError(null);
        setSubmitting(true);
        const success = await stopTraining();
        setSubmitting(false);
        if (success) {
            const status = await getTrainingStatus();
            setTrainingStatus(status);
        } else {
            setError("Training request failed. Check the connection and selected settings.");
        }
    };

    const selectedStrategyData = strategies.find(s => s.id === selectedStrategy);
    const progress = trainingStatus?.max_epochs ? (trainingStatus.epochs / trainingStatus.max_epochs) * 100 : 0;

    return (
        <>
            <Layout>
                <div className={styles.container}>
                    <h1 className={styles.title}>Admin panel</h1>
                    <nav className={styles.tabs} aria-label="Admin sections">
                        <button aria-pressed={!benchmark} onClick={() => setBenchmark(false)}>Training & models</button>
                        <button aria-pressed={benchmark} onClick={() => setBenchmark(true)}>Benchmarks</button>
                    </nav>
                    {benchmark ? <ModelBenchmark runs={runs} training={Boolean(trainingStatus?.is_training || eloStatus?.is_running)} /> : <>

                    {(!trainingAvailable || !eloAvailable) && (
                        <div className={styles.errorBanner} role="status">
                            {!trainingAvailable && <p>Training status unavailable. Displayed values may be outdated. Reconnecting automatically…</p>}
                            {!eloAvailable && <p>ELO status unavailable. Reconnecting automatically…</p>}
                        </div>
                    )}

                    {error && (
                        <div className={styles.errorBanner}>
                            <strong>❌ Error:</strong> {error}
                            <button type="button" className={styles.btn} disabled={isLoading}
                                onClick={() => setLoadAttempt(attempt => attempt + 1)}>
                                Retry loading configuration
                            </button>
                        </div>
                    )}

                    <div className={styles.grid}>
                        {/* Left Column - Training Configuration */}
                        <div className={styles.configPanel}>
                            <h2 className={styles.sectionTitle}>🎯 Training Configuration</h2>

                            {isLoading ? (
                                <div className={styles.loading}>Loading strategies...</div>
                            ) : (
                                <div className={styles.configForm}>
                                    {/* Strategy Selection */}
                                    <div className={styles.formGroup}>
                                        <label className={styles.label}>Select Training Strategy</label>
                                        <select
                                            value={selectedStrategy}
                                            onChange={(e) => {
                                                setSelectedStrategy(e.target.value);
                                                const strategy = strategies.find(s => s.id === e.target.value);
                                                if (strategy) setEpochs(strategy.recommended_epochs);
                                            }}
                                            disabled={trainingStatus?.is_training}
                                            className={styles.select}
                                        >
                                            {strategies.map(s => (
                                                <option key={s.id} value={s.id}>
                                                    {s.name} - {s.description}
                                                </option>
                                            ))}
                                        </select>
                                    </div>

                                    {/* Strategy Description */}
                                    {selectedStrategyData && (
                                        <div className={styles.description}>
                                            <h3>{selectedStrategyData.name}</h3>
                                            <p>{selectedStrategyData.description}</p>
                                            <p className={styles.recommended}>
                                                Recommended epochs: {selectedStrategyData.recommended_epochs}
                                            </p>
                                        </div>
                                    )}

                                    {selectedStrategy === "csv" && (
                                        <fieldset disabled={trainingStatus?.is_training || submitting} style={{ border: 0, padding: 0, minWidth: 0 }}>
                                            <label className={styles.label} htmlFor="csv-dataset">CSV dataset</label>
                                            <select id="csv-dataset" className={styles.select} value={dataset} onChange={e => setDataset(e.target.value)}>
                                                {!datasets.length && <option value="">No compatible datasets found</option>}
                                                {datasets.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}
                                            </select>
                                            {dataset && <p>{datasets.find(item => item.name === dataset)?.has_result ? "Value training enabled." : "No Result column: policy training only."} {datasets.find(item => item.name === dataset)?.has_prepared_split ? "Prepared train/validation split. Test rows are excluded." : datasets.find(item => item.name === dataset)?.has_game_id ? "Stable game split available." : "Legacy split: regenerate with GameId for reliable validation."}</p>}
                                            <label className={styles.label} htmlFor="csv-batch">Batch size</label>
                                            <input id="csv-batch" className={styles.input} type="number" min="1" max="2048" value={batchSize} onChange={e => setBatchSize(Number(e.target.value))} />
                                            <label htmlFor="training-device">Training device</label>
                                            <select id="training-device" className={styles.select} value={trainingDevice} onChange={e => setTrainingDevice(e.target.value)}><option value="auto">Automatic</option><option value="cpu">CPU (compatible)</option><option value="mps">Apple Metal (MPS)</option><option value="cuda">NVIDIA CUDA</option></select>
                                            <label><input type="checkbox" checked={quickRun} onChange={e => setQuickRun(e.target.checked)} /> Quick check: up to 512 training rows per epoch</label>
                                            <p>Creates a new candidate model. The model used for play stays unchanged.</p>
                                        </fieldset>
                                    )}

                                    {/* Epochs Input */}
                                    <div className={styles.formGroup}>
                                        <label className={styles.label}>Number of Epochs</label>
                                        <input
                                            type="number"
                                            min="1"
                                            max="1000"
                                            value={epochs}
                                            onChange={(e) => setEpochs(Math.max(1, parseInt(e.target.value) || 1))}
                                            disabled={trainingStatus?.is_training}
                                            className={styles.input}
                                        />
                                    </div>

                                    {selectedStrategy === "mirror_match" && (
                                        <div className={styles.formGroup}>
                                            <label className={styles.label} htmlFor="mirror-workers">Parallel games (0 = automatic)</label>
                                            <input id="mirror-workers" className={styles.input} type="number" min="0" max="128" value={mirrorWorkers} disabled={trainingStatus?.is_training} onChange={e => setMirrorWorkers(Math.min(128, Math.max(0, Math.trunc(Number(e.target.value) || 0))))} />
                                            <label className={styles.label} htmlFor="mirror-threads">CPU threads per game</label>
                                            <input id="mirror-threads" className={styles.input} type="number" min="1" max="32" value={workerThreads} disabled={trainingStatus?.is_training} onChange={e => setWorkerThreads(Math.min(32, Math.max(1, Math.trunc(Number(e.target.value) || 1))))} />
                                            <p>Automatic uses the CPU capacity available to the server. Start with 1 thread per game; Docker uses the CPUs allocated to Docker Desktop.</p>
                                        </div>
                                    )}

                                    {/* Maximum plies (half-moves) Input - only for Mirror Match */}
                                    {selectedStrategy === "mirror_match" && (
                                    <div className={styles.formGroup}>
                                        <label className={styles.label}>Maximum plies (half-moves) Per Game</label>
                                        <input
                                            type="number"
                                            min="10"
                                            max="500"
                                            value={maxMoves}
                                            onChange={(e) => setMaxMoves(Math.max(10, parseInt(e.target.value) || 80))}
                                            disabled={trainingStatus?.is_training}
                                            className={styles.input}
                                        />
                                    </div>
                                    )}

                                    {/* White Strategy Selection (only for Mirror Match) */}
                                    {selectedStrategy === "mirror_match" && (
                                        <div className={styles.formGroup}>
                                            <label className={styles.label}>White Strategy</label>
                                            <select
                                                value={whiteStrategy}
                                                onChange={(e) => setWhiteStrategy(e.target.value)}
                                                disabled={trainingStatus?.is_training}
                                                className={styles.select}
                                            >
                                                <option value="model">🧠 Danibot</option>


                                            </select>
                                        </div>
                                    )}

                                    {/* Black Strategy Selection (only for Mirror Match) */}
                                    {selectedStrategy === "mirror_match" && (
                                        <div className={styles.formGroup}>
                                            <label className={styles.label}>Black Strategy</label>
                                            <select
                                                value={blackStrategy}
                                                onChange={(e) => setBlackStrategy(e.target.value)}
                                                disabled={trainingStatus?.is_training}
                                                className={styles.select}
                                            >
                                                <option value="model">🧠 Danibot</option>


                                            </select>
                                        </div>
                                    )}

                                    {/* FEN Type Selection (only for Mirror Match) */}
                                    {selectedStrategy === "mirror_match" && (
                                        <div className={styles.formGroup}>
                                            <label className={styles.label}>Training Positions</label>
                                            <select
                                                value={fenType}
                                                onChange={(e) => setFenType(e.target.value)}
                                                disabled={trainingStatus?.is_training}
                                                className={styles.select}
                                            >
                                                <option value="from_scratch">♟️ From Scratch (Standard Start)</option>



                                            </select>
                                        </div>
                                    )}

                                    {/* Control Buttons */}
                                    <div className={styles.buttonGroup}>
                                        <button
                                            onClick={handleStartTraining}
                                            disabled={eloStatus?.is_running || !trainingAvailable || !strategies.length || trainingStatus?.is_training || isLoading || submitting || (selectedStrategy === "csv" && (!dataset || !Number.isInteger(batchSize) || batchSize < 1 || batchSize > 2048))}
                                            className={`${styles.btn} ${styles.startBtn}`}
                                        >
                                            ▶️ Start Training
                                        </button>
                                        <button
                                            onClick={handleStopTraining}
                                            disabled={submitting || !trainingStatus?.is_training}
                                            className={`${styles.btn} ${styles.stopBtn}`}
                                        >
                                            ⏹️ Stop Training
                                        </button>
                                    </div>
                                </div>
                            )}
                        </div>

                        {/* Right Column - Training Status */}
                        <div className={styles.statusPanel}>
                            <h2 className={styles.sectionTitle}>📊 Training Status</h2>

                            {trainingStatus ? (
                                <div className={styles.statusContent}>
                                    {/* Status Badge */}
                                    <div className={`${styles.badge} ${trainingStatus.is_training ? styles.active : styles.inactive}`}>
                                        {trainingStatus.is_training ? "🔴 TRAINING" : "⚪ IDLE"}
                                    </div>

                                    {/* Current Status */}
                                    <div className={styles.statusItem}>
                                        <span className={styles.label}>Status:</span>
                                        <span className={styles.value}>{trainingStatus.current_status}</span>
                                    </div>

                                    {/* Progress Bar */}
                                    {trainingStatus.is_training && (
                                        <div className={styles.progressContainer}>
                                            <div className={styles.progressLabel}>
                                                Epoch {trainingStatus.epochs} / {trainingStatus.max_epochs}
                                            </div>
                                            <div className={styles.progressBar}>
                                                <div
                                                    className={styles.progressFill}
                                                    style={{ width: `${progress}%` }}
                                                />
                                            </div>
                                            <div className={styles.progressPercent}>{progress.toFixed(1)}%</div>
                                        </div>
                                    )}

                                    {/* Stats Grid */}
                                    <div className={styles.statsGrid}>
                                        <div className={styles.statItem}>
                                            <div className={styles.statLabel}>Games Played</div>
                                            <div className={styles.statValue}>{trainingStatus.games_played}</div>
                                        </div>
                                        <div className={styles.statItem}>
                                            <div className={styles.statLabel}>Loss Value</div>
                                            <div className={styles.statValue}>{trainingStatus.loss_value.toFixed(4)}</div>
                                        </div>
                                        <div className={styles.statItem}>
                                            <div className={styles.statLabel}>Accuracy</div>
                                            <div className={styles.statValue}>{trainingStatus.accuracy?.toFixed(1) ?? "0.0"}%</div>
                                        </div>
                                        <div className={styles.statItem}>
                                            <div className={styles.statLabel}>White Wins</div>
                                            <div className={styles.statValue}>{trainingStatus.wins_white}</div>
                                        </div>
                                        <div className={styles.statItem}>
                                            <div className={styles.statLabel}>Black Wins</div>
                                            <div className={styles.statValue}>{trainingStatus.wins_black}</div>
                                        </div>
                                        <div className={styles.statItem}>
                                            <div className={styles.statLabel}>Draws</div>
                                            <div className={styles.statValue}>{trainingStatus.draws}</div>
                                        </div>
                                        <div className={styles.statItem}>
                                            <div className={styles.statLabel}>Strategy</div>
                                            <div className={styles.statValue}>{trainingStatus.strategy || "N/A"}</div>
                                        </div>
                                    </div>

                                    {/* Game Result Details */}
                                    {trainingStatus.is_training && gameDetails?.winner && (
                                        <div className={styles.gameResultContainer}>
                                            <h3 className={styles.gameResultTitle}>🎯 Latest Game Result</h3>
                                            <div className={styles.gameResultContent}>
                                                {gameDetails.winner === "White" && (
                                                    <div className={styles.winnerCard}>
                                                        <div className={styles.winnerBadge}>🏳️ WHITE WINS</div>
                                                        <div className={styles.gameMetrics}>
                                                            <div className={styles.metricRow}>
                                                                <span>Moves:</span>
                                                                <span className={styles.metricValue}>{gameDetails.moves}</span>
                                                            </div>
                                                            <div className={styles.metricRow}>
                                                                <span>Loss:</span>
                                                                <span className={styles.metricValue}>{gameDetails.loss.toFixed(4)}</span>
                                                            </div>
                                                        </div>
                                                        <div className={styles.rewardRow}>
                                                            <span className={styles.playerLabel}>⚪ White Reward:</span>
                                                            <span className={`${styles.reward} ${styles.positive}`}>+10.00</span>
                                                        </div>
                                                        <div className={styles.rewardRow}>
                                                            <span className={styles.playerLabel}>⚫ Black Reward:</span>
                                                            <span className={`${styles.reward} ${styles.negative}`}>-10.00</span>
                                                        </div>
                                                    </div>
                                                )}
                                                {gameDetails.winner === "Black" && (
                                                    <div className={styles.winnerCard}>
                                                        <div className={`${styles.winnerBadge} ${styles.blackWins}`}>🏳️ BLACK WINS</div>
                                                        <div className={styles.gameMetrics}>
                                                            <div className={styles.metricRow}>
                                                                <span>Moves:</span>
                                                                <span className={styles.metricValue}>{gameDetails.moves}</span>
                                                            </div>
                                                            <div className={styles.metricRow}>
                                                                <span>Loss:</span>
                                                                <span className={styles.metricValue}>{gameDetails.loss.toFixed(4)}</span>
                                                            </div>
                                                        </div>
                                                        <div className={styles.rewardRow}>
                                                            <span className={styles.playerLabel}>⚪ White Reward:</span>
                                                            <span className={`${styles.reward} ${styles.negative}`}>-10.00</span>
                                                        </div>
                                                        <div className={styles.rewardRow}>
                                                            <span className={styles.playerLabel}>⚫ Black Reward:</span>
                                                            <span className={`${styles.reward} ${styles.positive}`}>+10.00</span>
                                                        </div>
                                                    </div>
                                                )}
                                                {gameDetails.winner === "Draw" && (
                                                    <div className={styles.winnerCard}>
                                                        <div className={`${styles.winnerBadge} ${styles.draw}`}>🤝 DRAW</div>
                                                        <div className={styles.gameMetrics}>
                                                            <div className={styles.metricRow}>
                                                                <span>Moves:</span>
                                                                <span className={styles.metricValue}>{gameDetails.moves}</span>
                                                            </div>
                                                            <div className={styles.metricRow}>
                                                                <span>Loss:</span>
                                                                <span className={styles.metricValue}>{gameDetails.loss.toFixed(4)}</span>
                                                            </div>
                                                        </div>
                                                        <div className={styles.rewardRow}>
                                                            <span className={styles.playerLabel}>⚪ White Reward:</span>
                                                            <span className={styles.reward}>±0.00</span>
                                                        </div>
                                                        <div className={styles.rewardRow}>
                                                            <span className={styles.playerLabel}>⚫ Black Reward:</span>
                                                            <span className={styles.reward}>±0.00</span>
                                                        </div>
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    )}
                                </div>
                            ) : (
                                <div className={styles.loading}>Loading status...</div>
                            )}
                        </div>
                    </div>

                    {/* ELO Estimation Section */}
                    <div className={styles.section}>
                        <h2 className={styles.sectionTitle}>🧠 Danibot ELO Estimate (Heuristic)</h2>
                        <div className={styles.card}>
                            <p>Score uses completed games only: wins plus half the draws. Games reaching the move limit are unfinished and excluded. This estimate is heuristic, not a calibrated rating.</p>
                            <div className={styles.formRow} style={{ display: "flex", gap: "1rem", alignItems: "flex-end", flexWrap: "wrap" }}>
                                <div className={styles.formGroup} style={{ flex: 1, minWidth: "120px" }}>
                                    <label className={styles.label}>Games per Level</label>
                                    <input
                                        type="number"
                                        min="2"
                                        max="100"
                                        value={eloGamesPerLevel}
                                        onChange={(e) => setEloGamesPerLevel(Math.min(100, Math.max(2, parseInt(e.target.value) || 20)))}
                                        disabled={eloStatus?.is_running}
                                        className={styles.input}
                                    />
                                </div>
                                <div className={styles.formGroup} style={{ flex: 1, minWidth: "120px" }}>
                                    <label className={styles.label}>Max Stockfish Level</label>
                                    <input
                                        type="number"
                                        min="1"
                                        max="20"
                                        value={eloMaxLevel}
                                        onChange={(e) => setEloMaxLevel(Math.min(20, Math.max(1, parseInt(e.target.value) || 10)))}
                                        disabled={eloStatus?.is_running}
                                        className={styles.input}
                                    />
                                </div>
                                <div style={{ flex: 1, minWidth: "120px", display: "flex", alignItems: "flex-end" }}>
                                    {!eloStatus?.is_running ? (
                                        <button onClick={() => handleEloAction("start")} disabled={!eloAvailable || eloSubmitting || trainingStatus?.is_training} className={`${styles.btn} ${styles.startBtn}`} style={{ width: "100%", margin: 0 }}>
                                            🧪 Estimate ELO
                                        </button>
                                    ) : (
                                        <button onClick={() => handleEloAction("stop")} disabled={eloSubmitting} className={`${styles.btn} ${styles.stopBtn}`} style={{ width: "100%", margin: 0 }}>
                                            ⏹ Stop Estimation
                                        </button>
                                    )}
                                </div>
                            </div>

                            {/* ELO Status */}
                            {eloStatus && eloStatus.status !== "idle" && (
                                <div style={{ marginTop: "1rem" }}>
                                    <p className={styles.statusText} style={{ marginBottom: "0.5rem" }}>
                                        {eloStatus.status}
                                    </p>

                                    {/* Estimated ELO Badge */}
                                    {eloStatus.estimated_elo && (
                                        <div style={{
                                            background: "linear-gradient(135deg, #667eea 0%, #764ba2 100%)",
                                            color: "white",
                                            padding: "1rem 1.5rem",
                                            borderRadius: "12px",
                                            textAlign: "center",
                                            marginBottom: "1rem",
                                            fontSize: "1.2rem",
                                            fontWeight: "bold"
                                        }}>
                                            🧠 Heuristic ELO: {eloStatus.estimated_elo}
                                        </div>
                                    )}

                                    {/* Results Table */}
                                    {Object.keys(eloStatus.results).length > 0 && (
                                        <div style={{ overflowX: "auto" }}>
                                            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.85rem" }}>
                                                <thead>
                                                    <tr style={{ borderBottom: "2px solid #444" }}>
                                                        <th style={{ padding: "6px 8px", textAlign: "left" }}>Level</th>
                                                        <th style={{ padding: "6px 8px", textAlign: "center" }}>ELO</th>
                                                        <th style={{ padding: "6px 8px", textAlign: "center" }}>W</th>
                                                        <th style={{ padding: "6px 8px", textAlign: "center" }}>D</th>
                                                        <th style={{ padding: "6px 8px", textAlign: "center" }}>L</th>
                                                        <th style={{ padding: "6px 8px", textAlign: "center" }}>Unfinished</th>
                                                        <th style={{ padding: "6px 8px", textAlign: "left" }}>Score</th>
                                                    </tr>
                                                </thead>
                                                <tbody>
                                                    {Object.entries(eloStatus.results)
                                                        .sort(([a], [b]) => parseInt(a) - parseInt(b))
                                                        .map(([level, data]) => {
                                                            const wr = data.win_rate === null ? null : data.win_rate * 100;
                                                            const barWidth = Math.round(wr ?? 0);
                                                            const barColor = (wr ?? 0) >= 50 ? "#4ade80" : (wr ?? 0) >= 25 ? "#facc15" : "#f87171";
                                                            return (
                                                                <tr key={level} style={{ borderBottom: "1px solid #333" }}>
                                                                    <td style={{ padding: "6px 8px" }}>L{level}</td>
                                                                    <td style={{ padding: "6px 8px", textAlign: "center" }}>~{data.elo}</td>
                                                                    <td style={{ padding: "6px 8px", textAlign: "center", color: "#4ade80" }}>{data.wins}</td>
                                                                    <td style={{ padding: "6px 8px", textAlign: "center", color: "#94a3b8" }}>{data.draws}</td>
                                                                    <td style={{ padding: "6px 8px", textAlign: "center", color: "#f87171" }}>{data.losses}</td>
                                                                    <td style={{ padding: "6px 8px", textAlign: "center" }}>{data.capped ?? 0}</td>
                                                                    <td style={{ padding: "6px 8px" }}>
                                                                        <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
                                                                            <div style={{
                                                                                width: "80px", height: "10px",
                                                                                background: "#333", borderRadius: "5px", overflow: "hidden"
                                                                            }}>
                                                                                <div style={{
                                                                                    width: `${barWidth}%`, height: "100%",
                                                                                    background: barColor, borderRadius: "5px"
                                                                                }} />
                                                                            </div>
                                                                            <span>{wr === null ? "No completed games" : `${wr.toFixed(0)}%`}</span>
                                                                        </div>
                                                                    </td>
                                                                </tr>
                                                            );
                                                        })}
                                                </tbody>
                                            </table>
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                    </div>

                    <section className={styles.infoSection} aria-label="Training history">
                        <h2 className={styles.sectionTitle}>Training history</h2>
                        {historyError && <p role="alert">{historyError}</p>}
                        {!runs.length && !historyError && <p>No recorded runs yet.</p>}
                        <div style={{ overflowX: "auto" }}>
                            <table style={{ width: "100%", textAlign: "left", borderSpacing: "12px" }}>
                                <thead><tr><th>Started</th><th>Strategy / dataset</th><th>Status</th><th>Validation</th><th>Details</th></tr></thead>
                                <tbody>{runs.map(run => <tr key={run.id}>
                                    <td>{new Date(run.started_at).toLocaleString()}</td>
                                    <td>{run.strategy}<br />{run.config.dataset || "—"}</td>
                                    <td>{run.status}</td>
                                    <td>{run.metrics.validation ? `Loss ${run.metrics.validation.loss.toFixed(4)} · Top-1 ${run.metrics.validation.top1.toFixed(1)}%` : "—"}</td>
                                    <td>{run.message || "In progress"}<br /><small>Run {run.id}</small>
                                        {run.strategy === "csv" && ["stopped", "failed", "interrupted"].includes(run.status) && <div><button
                                            disabled={eloStatus?.is_running || !trainingAvailable || submitting || trainingStatus?.is_training}
                                            onClick={() => handleResumeTraining(run.id)} className={styles.btn}>Resume checkpoint</button></div>}
                                    </td>
                                </tr>)}</tbody>
                            </table>
                        </div>
                    </section>


                    <div className={styles.infoSection}><ModelManagement runs={runs} training={Boolean(trainingStatus?.is_training)} /></div>
                    <div className={styles.infoSection}><TrainingComparison runs={runs} /></div>

                    {/* Info Section */}
                    <div className={styles.infoSection}>
                        <h2 className={styles.sectionTitle}>ℹ️ About Training Strategies</h2>
                        <div className={styles.infoGrid}>
                            <div className={styles.infoCard}>
                                <h3>🔄 Mirror Match</h3>
                                <p>Two identical models play against each other. Great for general improvement and avoiding overfitting.</p>
                            </div>
                            <div className={styles.infoCard}>
                                <h3>♞ Stockfish Trainer</h3>
                                <p>Model learns by playing against Stockfish engine. Best for learning strong tactical patterns.</p>
                            </div>
                            <div className={styles.infoCard}>
                                <h3>🎓 Archive Alpha</h3>
                                <p>Model learns from a database of real games (Lichess). Trains on thousands of human positions — the most data-efficient strategy.</p>
                            </div>
                        </div>
                    </div>
                    </>}
                </div>
            </Layout>
        </>
    );
}
