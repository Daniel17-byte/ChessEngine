"use client";
import Link from "next/link";
import {useEffect,useState} from "react";
import {Layout} from "../components/Layout";
import {useAuth} from "../context/AuthContext";
import {progress,Progress} from "../api/progress";
import {getBoard} from "../api/chessApi";
import {getAllStats,GameStat,getPlayerStats} from "../api/statsApi";
import {studyRequest,LiveMatch} from "../api/studyApi";
import {getPlayerIdentity} from "../utils/playerIdentity";
import {saveReviews, recent,RecordGame,opening} from "../utils/review";
import ChessNews from "../components/ChessNews";
import GameReview from "../components/GameReview";
import styles from "./Home.module.css";

export default function Home(){
    const {user,isLoading}=useAuth();
    const [rated,setRated]=useState<Progress|null>(null);
    const [stats,setStats]=useState<GameStat|null>(null);
    const [live,setLive]=useState<LiveMatch[]>([]);
    const [leaders,setLeaders]=useState<GameStat[]>([]);
    const [games,setGames]=useState<RecordGame[]>([]);
    const [review,setReview]=useState<RecordGame|null>(null);
    useEffect(()=>{
        if(isLoading)return;
        let active=true;
        setReview(null);
        setGames(recent(getPlayerIdentity(false).playerId));
        setStats(null);
        setRated(null);
        if(user)void progress("blitz").then(r=>{if(active)setRated(r)}).catch(()=>{});
        if(user)void getPlayerStats(user.username).then(data=>{if(active)setStats(data)});
        void getAllStats().then(data=>{if(active)setLeaders(data.filter(p=>p.totalGames>0)
            .sort((a,b)=>b.wins-a.wins||b.winRate-a.winRate||a.losses-b.losses).slice(0,5))});
        const refresh=()=>studyRequest<{matches:LiveMatch[]}>("live").then(data=>{
            if(active)setLive(data.matches.filter(m=>m.status==="playing").sort((a,b)=>b.plies-a.plies).slice(0,3));
        }).catch(()=>{if(active)setLive([])});
        void refresh();
        const timer=window.setInterval(refresh,20000);
        return ()=>{active=false;window.clearInterval(timer)};
    },[user,isLoading]);
    const [analysisError,setAnalysisError]=useState(false);
    useEffect(()=>{
        setAnalysisError(false);
        if(!review?.moves.some(m=>m.quality?.category==="pending"))return;
        const current=review;
        const owner=getPlayerIdentity().playerId;
        let active=true;
        const timer=window.setTimeout(async()=>{
            const board=await getBoard({matchId:current.id});
            if(!active)return;
            if(!board?.moves || board.moves.length!==current.moves.length ||
                board.moves.some((m,i)=>m.uci!==current.moves[i].uci)){
                setAnalysisError(true);
                return;
            }
            const updated={...current,moves:board.moves};
            setReview(updated);
            const saved=recent(owner).map(g=>g.id===updated.id?updated:g);
            setGames(saved);
            try{saveReviews(owner,saved)}catch{/* storage disabled */}
        },1500);
        return ()=>{active=false;window.clearTimeout(timer)};
    },[review]);
    if(review)return <Layout><div className={styles.home}><button className={styles.primary} onClick={()=>setReview(null)}>← Dashboard</button>
        {analysisError&&<p role="status">Nu am putut relua analiza. Sunt afișate doar evaluările salvate.</p>}
        <GameReview game={review} offline={analysisError}/></div></Layout>;
    return <Layout><div className={styles.home}>
        <section className={styles.hero}>
            <div><span className={styles.eyebrow}>CHESS ENGINE · {user?"PROFIL":"GUEST"}</span>
                <h1>{user?"Salut, "+user.username+"!":"E rândul tău."}</h1>
                <p>{stats?stats.totalGames+" partide · "+stats.wins+" victorii · "+stats.draws+" remize · "+stats.losses+" înfrângeri":"Joacă împotriva unui model AI sau găsește un adversar online."}</p>
                {rated?.profile&&<p>Blitz · <b>{rated.profile.rating}</b> {rated.profile.games?(" · "+(rated.profile.rating-1500>=0?"+":"")+(rated.profile.rating-1500)+" de la debut"):" · provizoriu"}</p>}
                <Link className={styles.primary} href="/play?new=1">Partidă rapidă ↗</Link>
                <Link className={styles.secondary} href="/play">Deschide tabla →</Link>
                <div><Link href="/progress" className={styles.secondary}>{rated?.game&&!rated.game.result?"Reia partida cotată": "Arenă · Rating și prieteni"} {rated?.invites?.filter(i=>i.target===rated.me).length||""} →</Link></div>
            </div>
            <Link href="/puzzles?daily=1" className={styles.daily}>
                <span className={styles.tag}>PUZZLE-UL ZILEI</span>
                <div aria-hidden="true">♞</div><strong>Găsește continuarea →</strong>
            </Link>
        </section>
        <section className={styles.cards}>
            <article className={styles.card}>
                <span className={styles.tag}>PE ACEST DISPOZITIV</span><h2>Partide recente</h2>
                {!games.length&&<p>Aici apar partidele încheiate cu salvarea activă. <Link href="/cookies-policy#istoric"><u>Preferințe de salvare</u></Link></p>}
                {games.map(g=><button key={g.id} className={styles.row} onClick={()=>setReview(g)}>
                    <b>{g.opponent} · {g.result}</b><small>{opening(g.moves)} · {new Date(g.date).toLocaleDateString("ro-RO")}</small>
                </button>)}
                <Link href="/puzzles"><strong>Toate puzzle-urile →</strong></Link>
            </article>
            <article className={styles.card}><span className={styles.tag}>ACUM</span><h2>Recomandate live</h2>
                {!live.length&&<p>Nu sunt partide disponibile acum. Poți porni un duel între două modele.</p>}
                {live.map(m=><Link className={styles.row} key={m.id} href={"/watch?id="+encodeURIComponent(m.id)}>
                    <b>{m.white} vs {m.black}</b><small>{m.kind.toUpperCase()} · {m.plies} mutări individuale</small>
                </Link>)}
                <Link href="/watch"><strong>Deschide arena →</strong></Link>
            </article>
            <article className={styles.card}><span className={styles.tag}>DUPĂ VICTORII</span><h2>Clasament</h2>
                {!leaders.length&&<p>Clasamentul nu este disponibil momentan.</p>}
                {leaders.map((p,i)=><div className={styles.row} key={p.userId}><b>{i+1}. {p.userId}</b>
                    <small>{p.wins} victorii · {(100*p.winRate).toFixed(1)}%</small></div>)}
                <Link href="/leaderboard"><strong>Clasament complet →</strong></Link>
            </article>
        </section>
        <ChessNews preview />
        {!user&&<p className={styles.account}>Joci fără cont. <Link href="/login">Autentifică-te</Link> pentru statistici personale.</p>}
    </div></Layout>
}
