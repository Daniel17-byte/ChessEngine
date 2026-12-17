"use client";
import BenchmarkSuite from "./BenchmarkSuite";
import styles from "../styles/Admin.module.css";
import { BenchmarkData } from "../api/adminApi";
import React, { useEffect, useState } from "react";
import { benchmarkAction, benchmarkReportUrl, BenchmarkRun, getBenchmarks, TrainingRun } from "../api/adminApi";

export default function ModelBenchmark({ runs, training }: { runs: TrainingRun[]; training: boolean }) {
    const [run, setRun] = useState("");
    const [variant, setVariant] = useState("best");
    const [pairs, setPairs] = useState(4);
    const [mode, setMode] = useState("policy");
    const [simulations, setSimulations] = useState(64);
    const [limit, setLimit] = useState(200);
    const [data, setData] = useState<BenchmarkData>();
    const history = data?.runs.filter((r): r is BenchmarkRun => r.strategy !== "positions-v1") ?? [];
    const [paired, setPaired] = useState(false);
    const [running, setRunning] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [loadError, setLoadError] = useState(false);
    useEffect(() => {
        let cancelled = false;
        const refresh = async () => {
            try {
                const data = await getBenchmarks();
                if (!cancelled) { setData(data); setRunning(data.running); setLoadError(false); }
            } catch { if (!cancelled) setLoadError(true); }
        };
        void refresh();
        const interval = window.setInterval(refresh, 3000);
        return () => { cancelled = true; window.clearInterval(interval); };
    }, []);
    const act = async (action: "start" | "stop") => {
        setBusy(true); setError(null);
        try {
            await benchmarkAction(action, { run_id: run, variant, pairs, max_plies: limit, mode, simulations });
            const data = await getBenchmarks();
            setData(data); setRunning(data.running);
        } catch (err) { setError(err instanceof Error ? err.message : "Benchmark failed"); }
        finally { setBusy(false); }
    };
    return <section className={styles.lab} aria-label="Model benchmark">
        <div className={styles.labHead}><h2>Benchmarks</h2>
            <div className={styles.tabs}>
                <button aria-pressed={!paired} onClick={() => setPaired(false)}>Position tests</button>
                <button aria-pressed={paired} onClick={() => setPaired(true)}>Candidate matches</button>
            </div>
        </div>
        {loadError && <p role="alert">Status unavailable. Retrying…</p>}
        {training && <p>Training or Elo estimation is in progress.</p>}
        {running && <button disabled={busy} onClick={() => act("stop")}>Stop active benchmark</button>}
        {error && <p role="alert">{error}</p>}
        {!paired ? <BenchmarkSuite data={data} disabled={!data || loadError || running || busy || training}
            refresh={async () => { const next = await getBenchmarks(); setData(next); setRunning(next.running); }} /> : <>
        <h2>Candidate vs active model</h2>
        <p>Twelve fixed openings, both colors, equal CPU budgets. Choose policy-only or MCTS with a fixed simulation count. No exploration noise, Elo estimate or automatic promotion.</p>
        <fieldset disabled={busy || running || training} style={{ border: 0, padding: 0, minWidth: 0 }}>
            <label>Completed candidate
                <select value={run} onChange={e => setRun(e.target.value)} style={{ display: "block", width: "100%", padding: 8 }}>
                    <option value="">Select a run</option>
                    {runs.filter(r => r.strategy === "csv" && r.status === "completed").map(r => <option key={r.id} value={r.id}>{r.config.dataset} · {r.id.slice(0, 8)}</option>)}
                </select>
            </label>
            <div style={{ display: "flex", gap: 16, flexWrap: "wrap", margin: "12px 0" }}>
                <label>Weights <select value={variant} onChange={e => setVariant(e.target.value)}><option value="best">Best validation</option><option value="final">Final epoch</option></select></label>
                <label>Opening pairs <select value={pairs} onChange={e => setPairs(Number(e.target.value))}>{[1, 2, 4, 8, 12].map(n => <option key={n} value={n}>{n} ({n * 2} games)</option>)}</select></label>
                <label>Search <select value={mode} onChange={e => setMode(e.target.value)}><option value="policy">Policy only</option><option value="mcts">MCTS</option></select></label>
                {mode === "mcts" && <label>Simulations per move <select value={simulations} onChange={e => setSimulations(Number(e.target.value))}>{[8, 32, 64, 128, 256].map(n => <option key={n} value={n}>{n}</option>)}</select></label>}
                <label>Ply limit <input style={{ width: 80 }} type="number" min="1" max="400" value={limit} onChange={e => setLimit(Number(e.target.value))} /></label>
            </div>
            <button disabled={!run || !Number.isInteger(limit) || limit < 1 || limit > 400} onClick={() => act("start")}>Start benchmark</button>
        </fieldset>
        <p>Games reaching the ply limit are unscored, not counted as draws. Pair intervals resample complete, scored opening pairs (minimum four). They describe this fixed suite only; even a narrow interval does not establish general playing strength. Capped and incomplete pairs are excluded.</p>
        <div style={{ overflowX: "auto" }}><table style={{ width: "100%", textAlign: "left", borderSpacing: 10 }}>
            <thead><tr><th>Candidate</th><th>Status</th><th>W / D / L</th><th>Unscored</th><th>Score*</th><th>Pair score / interval</th><th>Report</th></tr></thead>
            <tbody>{history.map(item => <tr key={item.id}>
                <td>{item.config.run_id.slice(0, 8)} · {item.config.variant}<br /><small>{item.config.mode || "policy"}{item.config.mode === "mcts" ? ` · ${item.config.simulations} simulations` : ""}</small></td>
                <td>{item.status}<br /><small>{item.message}</small></td>
                <td>{item.metrics.win ?? 0} / {item.metrics.draw ?? 0} / {item.metrics.loss ?? 0}</td>
                <td>{item.metrics.capped ?? 0}</td>
                <td>{item.metrics.score == null ? "—" : `${(item.metrics.score * 100).toFixed(1)}%`}</td>
                <td>{item.metrics.pairs ? <>
                    {item.metrics.pairs.mean_score == null ? "—" : `${(item.metrics.pairs.mean_score * 100).toFixed(1)}%`}
                    <br /><small>{item.metrics.pairs.complete_scored_pairs} complete pairs · {item.metrics.pairs.excluded_pairs} excluded</small>
                    <br /><small>{item.metrics.pairs.bootstrap_95 ? `95% bootstrap: ${item.metrics.pairs.bootstrap_95.map(v => (v * 100).toFixed(1)).join("–")}%` : "Interval unavailable"}</small>
                </> : "—"}</td>
                <td><a href={benchmarkReportUrl(item.id)} target="_blank" rel="noreferrer">JSON report</a></td>
            </tr>)}</tbody>
        </table></div>
        <small>*Score on scored games only. Report includes exact weight hashes, starting positions, moves and timing.</small>
    </>}</section>;
}
