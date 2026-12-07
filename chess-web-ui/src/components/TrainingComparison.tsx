"use client";
import React, { useEffect, useState } from "react";
import { getRunMetrics, MetricPoint, TrainingRun } from "../api/adminApi";

export default function TrainingComparison({ runs }: { runs: TrainingRun[] }) {
    const [first, setFirst] = useState("");
    const [second, setSecond] = useState("");
    const [series, setSeries] = useState<MetricPoint[][]>([[], []]);
    const [error, setError] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);
    useEffect(() => {
        let cancelled = false;
        setLoading(true);
        setError(null);
        Promise.all([first, second].map(id => id ? getRunMetrics(id) : Promise.resolve([])))
            .then(data => { if (!cancelled) setSeries(data); })
            .catch(() => { if (!cancelled) { setError("Could not load metrics. Select the runs again to retry."); setSeries([[], []]); } })
            .finally(() => { if (!cancelled) setLoading(false); });
        return () => { cancelled = true; };
    }, [first, second, runs]);
    const colors = ["#2563eb", "#dc2626"];
    const chart = (metric: "loss" | "top1", title: string) => {
        const data = series.map(points => points.filter(p => p.phase === "validation" && (p.validation?.rows || 0) > 0 && Number.isFinite(p.validation?.[metric]))
            .sort((a, b) => a.epoch - b.epoch).map(p => ({ x: p.epoch, y: p.validation![metric] })));
        const all = data.flat();
        if (!all.length) return <p>No validation measurements yet. A tiny test dataset may have no held-out games.</p>;
        const maxX = Math.max(1, ...all.map(p => p.x));
        const maxY = metric === "top1" ? 100 : Math.max(.001, ...all.map(p => p.y)) * 1.1;
        const x = (v: number) => 52 + (v - 1) / Math.max(1, maxX - 1) * 480;
        const y = (v: number) => 210 - v / maxY * 170;
        return <svg viewBox="0 0 570 250" role="img" aria-label={`${title}, blue run A and red run B`} style={{ width: "100%", maxWidth: 700, background: "#fff", borderRadius: 8 }}>
            <title>{title}</title>
            <path d="M52 30V210H540" fill="none" stroke="#64748b" />
            <text x="8" y="42" fill="#334155" fontSize="12">{maxY.toFixed(1)}</text>
            <text x="28" y="214" fill="#334155" fontSize="12">0</text>
            <text x="52" y="230" fill="#334155" fontSize="12">Epoch 1</text>
            <text x="465" y="230" fill="#334155" fontSize="12">Epoch {maxX}</text>
            {data.map((points, i) => <g key={i}>
                <polyline points={points.map(p => `${x(p.x)},${y(p.y)}`).join(" ")} fill="none" stroke={colors[i]} strokeWidth="2" />
                {points.map(p => <circle key={p.x} cx={x(p.x)} cy={y(p.y)} r="4" fill={colors[i]}><title>{`Run ${i === 0 ? "A" : "B"}, epoch ${p.x}: ${p.y.toFixed(3)}`}</title></circle>)}
            </g>)}
        </svg>;
    };
    return <section aria-label="Compare training runs">
        <h2>Compare CSV runs</h2>
        <p>Compare validation metrics on the same dataset and split. These charts do not measure playing strength.</p>
        <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
            {[first, second].map((value, i) => <label key={i} style={{ color: colors[i], flex: "1 1 240px", minWidth: 0 }}>
                Run {i === 0 ? "A (blue)" : "B (red)"}
                <select value={value} onChange={e => (i === 0 ? setFirst : setSecond)(e.target.value)} style={{ display: "block", width: "100%", padding: 8 }}>
                    <option value="">Select a run</option>
                    {runs.filter(r => r.strategy === "csv").map(r => <option key={r.id} value={r.id}>{r.config.dataset} · {new Date(r.started_at).toLocaleString()} · {r.id.slice(0, 8)}</option>)}
                </select>
            </label>)}
        </div>
        {error && <p role="alert">{error}</p>}
        {loading ? <p role="status">Loading metrics…</p> : (first || second) ? <>
            <h3>Validation loss — lower is better</h3>{chart("loss", "Validation loss")}
            <h3>Validation top-1 accuracy (%)</h3>{chart("top1", "Validation top-1 accuracy")}
        </> : <p>Select one or two runs to inspect their validation curves.</p>}
    </section>;
}
