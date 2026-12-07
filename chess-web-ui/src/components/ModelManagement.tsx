"use client";
import React, { useEffect, useState } from "react";
import { changeModel, getModels, ModelState, TrainingRun } from "../api/adminApi";

export default function ModelManagement({ runs, training }: { runs: TrainingRun[]; training: boolean }) {
    const [models, setModels] = useState<ModelState | null>(null);
    const [run, setRun] = useState("");
    const [variant, setVariant] = useState("best");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [notice, setNotice] = useState<string | null>(null);
    useEffect(() => {
        let cancelled = false;
        getModels().then(data => { if (!cancelled) setModels(data); })
            .catch(err => { if (!cancelled) setError(err.message); });
        return () => { cancelled = true; };
    }, [training]);
    const apply = async (action: "promote" | "rollback") => {
        setBusy(true); setError(null); setNotice(null);
        try {
            setModels(await changeModel(action, run, variant));
            setNotice("Model changed for new games. Existing games keep their current model.");
        } catch (err) { setError(err instanceof Error ? err.message : "Model change failed"); }
        finally { setBusy(false); }
    };
    return <section aria-label="Active model">
        <h2>Active model</h2>
        {models && <p>{models.active ? `Run ${models.active.run_id || "legacy"} · ${models.active.variant} · SHA ${models.active.sha256.slice(0, 12)}` : `Default model: ${models.fallback}`}</p>}
        <p>Promotion checks weight compatibility, not playing strength. Compare evaluations before choosing a candidate.</p>
        <fieldset disabled={busy || training} style={{ border: 0, padding: 0, minWidth: 0 }}>
            <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
                <label style={{ flex: "1 1 240px", minWidth: 0 }}>Completed CSV run
                    <select value={run} onChange={e => setRun(e.target.value)} style={{ display: "block", width: "100%", padding: 8 }}>
                        <option value="">Choose a candidate</option>
                        {runs.filter(r => r.strategy === "csv" && r.status === "completed").map(r => <option key={r.id} value={r.id}>{r.config.dataset} · {r.id.slice(0, 8)}</option>)}
                    </select>
                </label>
                <label>Weights
                    <select value={variant} onChange={e => setVariant(e.target.value)} style={{ display: "block", padding: 8 }}>
                        <option value="best">Best validation</option><option value="final">Final epoch</option>
                    </select>
                </label>
            </div>
            <p style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
                <button disabled={!run || !models} onClick={() => apply("promote")} style={{ padding: 10 }}>Use selected model</button>
                <button disabled={!models?.previous} onClick={() => apply("rollback")} style={{ padding: 10 }}>Restore previous model</button>
            </p>
        </fieldset>
        {training && <p>Finish or stop training before switching models.</p>}
        {error && <p role="alert">{error}</p>}
        {notice && <p role="status">{notice}</p>}
    </section>;
}
