"use client";

import Link from "next/link";
import {useEffect, useState} from "react";
import styles from "../styles/News.module.css";

type Article = {title: string; url: string; source: string; published: string};
type Feed = {articles: Article[]; unavailable: string[]};
const dates = new Intl.DateTimeFormat("ro-RO", {day:"numeric", month:"short", year:"numeric"});

export default function ChessNews({preview = false}: {preview?: boolean}) {
    const [feed, setFeed] = useState<Feed>();
    const [error, setError] = useState(false);
    const [source, setSource] = useState("");
    const [retry, setRetry] = useState(0);

    useEffect(() => {
        const controller = new AbortController();
        async function load() {
            try {
                const response = await fetch("/api/news", {signal: controller.signal, credentials:"omit"});
                if (!response.ok) throw new Error();
                const data: Feed = await response.json();
                if (!data.articles?.length) throw new Error();
                if (!controller.signal.aborted) {
                    setFeed(data);
                    setError(false);
                }
            } catch {
                if (!controller.signal.aborted) setError(true);
            }
        }
        void load();
        const timer = window.setInterval(load, 15 * 60 * 1000);
        return () => { controller.abort(); window.clearInterval(timer); };
    }, [retry]);

    const articles = feed?.articles ?? [];
    const visible = preview ? articles.slice(0, 3) : articles.filter(a => !source || a.source === source);
    const Heading = preview ? "h2" : "h1";
    return <section className={preview ? styles.preview : styles.page} lang="ro" aria-labelledby="news-title">
        <header>
            <div><small>ȘAH INTERNAȚIONAL</small><Heading id="news-title">Știri din lumea șahului</Heading></div>
            {preview && <Link href="/news">Toate știrile →</Link>}
        </header>
        {!preview && <div className={styles.filters} role="group" aria-label="Filtrează după sursă">
            {["", ...new Set(articles.map(a => a.source))].map(name =>
                <button key={name} aria-pressed={source===name} onClick={() => setSource(name)}>{name || "Toate"}</button>)}
        </div>}
        {!feed && !error && <p role="status">Se încarcă știrile…</p>}
        {error ? <p role="status">{feed ? "Actualizarea a eșuat. Vezi ultimele știri încărcate." : "Știrile sunt momentan indisponibile."}
            {" "}<button onClick={()=>{setError(false);setRetry(n=>n+1)}}>Reîncearcă</button></p>
            : !!feed?.unavailable.length && <p role="status">Actualizare indisponibilă pentru {feed.unavailable.join(", ")}.</p>}
        <div className={styles.grid}>
            {visible.map(article => <a key={article.url} href={article.url} target="_blank" rel="noopener noreferrer">
                <div><strong>{article.source}</strong><time dateTime={article.published}>{dates.format(new Date(article.published))}</time></div>
                <span lang="en">{article.title}</span>
                <em>Citește la sursă ↗</em>
            </a>)}
        </div>
    </section>;
}
