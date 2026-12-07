"use client";
import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import { adminSession } from "../api/adminApi";
import { Layout } from "./Layout";

export default function AdminAccess({ children }: { children: ReactNode }) {
    const revision = useRef(0);
    const [authorized, setAuthorized] = useState(false);
    const [checking, setChecking] = useState(true);
    const [key, setKey] = useState("");
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);
    useEffect(() => {
        let stopped = false;
        const check = async () => {
            const startedAt = revision.current;
            try {
                const result = await adminSession("GET");
                if (!stopped && startedAt === revision.current) {
                    setAuthorized(result.authorized);
                    if (result.configured === false) setError("Set CHESS_ADMIN_TOKEN on the AI service before accessing Admin.");
                }
            } catch { if (!stopped && startedAt === revision.current) setError("Admin service unavailable. Check the services and retry."); }
            finally { if (!stopped) setChecking(false); }
        };
        void check();
        const timer = setInterval(check, 60000);
        return () => { stopped = true; clearInterval(timer); };
    }, []);
    const login = async (event: FormEvent) => {
        event.preventDefault(); revision.current++; setBusy(true); setError("");
        try {
            const result = await adminSession("POST", key);
            setAuthorized(result.authorized); setKey("");
        } catch (error) { setError(error instanceof Error ? error.message : "Access failed"); }
        finally { setBusy(false); }
    };
    if (authorized) return <>
        <div style={{ padding: "12px", textAlign: "right" }}>
            <button disabled={busy} onClick={async () => {
                revision.current++; setBusy(true);
                try { await adminSession("DELETE"); setAuthorized(false); }
                catch { setError("Could not end the admin session. Retry."); }
                finally { setBusy(false); }
            }}>Lock Admin</button>
            {error && <p role="alert">{error}</p>}
        </div>{children}
    </>;
    return <Layout><form onSubmit={login} style={{ maxWidth: 480, margin: "40px auto", padding: 24 }}>
        <h1>Administrator access</h1>
        <p>Enter the administrator key configured for this installation. Your regular account does not grant administrator access.</p>
        <label htmlFor="admin-key">Administrator key</label>
        <input id="admin-key" type="password" autoComplete="off" required value={key}
            onChange={event => setKey(event.target.value)} style={{ width: "100%", margin: "12px 0", padding: 10 }} />
        <button disabled={busy || checking || !key}>{checking ? "Checking access…" : busy ? "Checking key…" : "Unlock Admin"}</button>
        {error && <p role="alert">{error}</p>}
    </form></Layout>;
}
