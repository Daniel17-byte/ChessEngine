"use client";
import {useEffect,useRef,useState} from "react";
import Link from "next/link";
import {Layout} from "../../components/Layout";
import StudyBoard from "../../components/StudyBoard";
import {useAuth} from "../../context/AuthContext";
import {modes,progress,Progress,Profile,RatedGame} from "../../api/progress";
import s from "./Progress.module.css";

function Stats({profile:p}:{profile:Profile}){
    const values=[1500,...p.history.map(v=>v.rating)];
    if(p.games>100)values.shift();
    const low=Math.min(...values)-10,high=Math.max(...values)+10;
    const points=values.map((v,i)=>[i*320/Math.max(1,values.length-1),90*(high-v)/(high-low)]);
    return <>
        <div className={s.row}><strong>{p.rating}</strong><span>RD {p.rd} · {p.games} rezultate</span></div>
        {p.games>0?<><svg viewBox="-4 -4 328 98" role="img" aria-label="Evoluția ratingului">
            <polyline points={points.map(([x,y])=>x+","+y).join(" ")} fill="none" stroke="#badd84" strokeWidth="2"/>
            {points.map(([x,y],i)=><circle key={i} cx={x} cy={y} r={2.5} fill="#f3f5db"><title>{values[i]}</title></circle>)}
        </svg><div className={s.row}><span>{values[0]} → {p.rating}</span><b>Record {p.peak}</b></div></>:<p>Rating inițial. După primul rezultat vei vedea evoluția aici.</p>}
        <div className={s.row}><span>Victorii consecutive</span><b>{p.streak} · maxim {p.best}</b></div>
        <table><thead><tr><th>Piese</th><th>Victorii</th><th>Remize</th><th>Pierderi</th></tr></thead>
        <tbody>{(["white","black"] as const).map(c=><tr key={c}><td>{c==="white"?"♙ Alb":"♟ Negru"}</td>
            {p.colors[c].map((n,i)=><td key={i}>{n}</td>)}</tr>)}</tbody></table>
        <div className={s.actions}>{p.badges.map(b=><span key={b} className={s.badge}>✦ {b}</span>)}</div>
        <details><summary>Istoric · ultimele 100 de rezultate</summary>
            {p.history.slice().reverse().map((h,i)=><div className={s.row} key={i}><time>{new Date(h.time).toLocaleString("ro-RO")}</time><b>{h.rating}</b></div>)}
        </details>
    </>
}

function Arena({game:g,data,busy,send,stamp}:{game:RatedGame;data:Progress;busy:boolean;send:(a:object)=>void;stamp:number}){
    const [now,setNow]=useState(Date.now);
    const [confirm,setConfirm]=useState(false);
    useEffect(()=>{
        if(g.result)return;
        const timer=window.setInterval(()=>setNow(Date.now()),200);
        return ()=>window.clearInterval(timer);
    },[g.result]);
    const black=g.black===data.me, turn=g.ply%2===0?"w":"b";
    function clock(c:"w"|"b"){
        const left=Math.max(0,Math.ceil(g[c]-(c===turn&&!g.result?Math.max(0,now-stamp)/1000:0)));
        return Math.floor(left/60)+":"+String(left%60).padStart(2,"0");
    }
    const mine=black?"b":"w",other=black?"w":"b";
    return <section className={s.arena}>
        <div className={s.row}><b>{data.players[black?g.white:g.black]}</b><strong>{clock(other)}</strong></div>
        <StudyBoard flipped={black} fen={g.fen} lastMove={g.last} disabled={busy||mine!==turn||!!g.result}
            onMove={move=>send({action:"move",id:g.id,ply:g.ply,move})}/>
        <div className={s.row}><b>Tu · {modes[g.pool]}</b><strong>{clock(mine)}</strong></div>
        {g.result?<h2>Rezultat · {g.result}</h2>:<div className={s.row}>
            <span>{mine===turn?"Rândul tău":"Adversarul mută"}</span>
            {confirm?<><button disabled={busy} onClick={()=>send({action:"resign",id:g.id})}>Confirm abandonul</button>
                <button onClick={()=>setConfirm(false)}>Anulează</button></>:<button onClick={()=>setConfirm(true)}>Abandonează</button>}
        </div>}
    </section>
}

export default function ProgressPage(){
    const {user,isLoading}=useAuth();
    const [pool,setPool]=useState("blitz"),[player,setPlayer]=useState(""),[query,setQuery]=useState("");
    const [data,setData]=useState<Progress|null>(null),[busy,setBusy]=useState(false);
    const [stamp,setStamp]=useState(0),[error,setError]=useState("");
    const generation=useRef(0);
    useEffect(()=>{setData(null)},[user?.uuid]);
    useEffect(()=>{
        const params=new URLSearchParams(location.search);
        setPlayer(params.get("player")||"");
        const mode=params.get("pool");
        if(mode&&Object.hasOwn(modes,mode))setPool(mode);
    },[]);
    useEffect(()=>{
        if(isLoading||busy)return;
        const id=++generation.current;
        let timer:number;
        async function refresh(){
            let delay=6000;
            try{
                const state=await progress(pool,player);
                if(id!==generation.current)return;
                setData(state);setStamp(Date.now());
                if(state.game&&!state.game.result)delay=900;
            }catch(e){if(id===generation.current)setError(String(e))}
            if(id===generation.current)timer=window.setTimeout(refresh,delay);
        }
        void refresh();
        return ()=>{generation.current++;window.clearTimeout(timer)};
    },[pool,player,busy,isLoading,user?.uuid]);
    async function send(action:object){
        if(busy)return;
        generation.current++;
        setBusy(true);setError("");
        try{
            const next=await progress(pool,player,action);
            setStamp(Date.now());setData(next);
        }catch(e){setError(String(e))}
        finally{setBusy(false)}
    }
    function select(id:string,mode=pool){
        if(busy)return;
        setPlayer(id);setPool(mode);setError("");
        history.replaceState(null,"","/progress?"+new URLSearchParams({player:id,pool:mode}));
    }
    const me=data?.me,target=player||me;
    const friend=target&&data?.friends?.includes(target);
    const active=!!data?.game&&!data.game.result;
    const noChallenge=busy||pool==="puzzles"||active;
    return <Layout><div className={s.page}>
        <header><span>GLICKO-2 · ARENĂ</span><h1>Rating și progres</h1>
            <p>Partide cotate între conturi. Culorile se aleg aleatoriu, iar ceasul pornește la acceptare. Invitațiile de joc expiră în 5 minute.</p>
        </header>
        <div className={s.actions}>{Object.entries(modes).map(([k,v])=><button key={k} disabled={busy} aria-pressed={pool===k} onClick={()=>select(player,k)}>{v}</button>)}</div>
        {error&&<p role="alert">{error}</p>}
        {!me&&!isLoading&&<Link href="/login">Autentifică-te pentru prieteni și provocări →</Link>}
        {data&&<div className={s.grid}>
            <div>
                {data.game&&active&&<Arena key={data.game.id} game={data.game} data={data} busy={busy} send={send} stamp={stamp}/>}
                {data.game&&!active&&<details><summary>Ultima partidă · {modes[data.game.pool]} · {data.game.result}</summary>
                    <Arena key={data.game.id} game={data.game} data={data} busy={busy} send={send} stamp={stamp}/></details>}
                {target&&<section><div className={s.row}><h2>{data.players[target]||"Profil indisponibil"}</h2>
                    {me&&me!==target&&<button onClick={()=>select("")}>Profilul meu</button>}</div>
                    {data.profile&&<Stats profile={data.profile}/>}
                    {me&&me!==target&&data.players[target]&&<div className={s.actions}>
                        <button disabled={busy} onClick={()=>send({action:friend?"remove":"invite",target,pool:"friend"})}>{friend?"Elimină din prieteni":"+ Prieten"}</button>
                        <button disabled={noChallenge} onClick={()=>send({action:"invite",target,pool})}>Provoacă · {modes[pool]}</button>
                    </div>}
                    {me&&<Link href={"/progress?player="+me+"&pool="+pool}>Link public către profilul meu ↗</Link>}
                </section>}
                {me&&<section><h2>Invitații și prieteni</h2>
                    {!data.invites?.length&&<p>Nu ai invitații deschise.</p>}
                    {data.invites?.map(inv=>{
                        const incoming=inv.target===me,id=incoming?inv.sender:inv.target;
                        const act=(action:string)=>send({action,target:id,pool:inv.kind});
                        return <div key={inv.sender+inv.target+inv.kind} className={s.row}>
                            <span>{incoming?"De la":"Către"} {data.players[id]} · {modes[inv.kind]||"Prietenie"}</span>
                            {incoming&&<button disabled={busy} onClick={()=>act("accept")}>Acceptă</button>}
                            <button disabled={busy} onClick={()=>act(incoming?"decline":"cancel")}>{incoming?"Refuză":"Retrage"}</button>
                        </div>
                    })}
                    <div className={s.actions}>{data.friends?.map(id=><button key={id} onClick={()=>select(id)}>{data.players[id]}</button>)}</div>
                    <input type="search" placeholder="Caută în arenă" value={query} onChange={e=>setQuery(e.target.value)}/>
                    <div className={s.actions}>{Object.entries(data.players).filter(([id,name])=>id!==me&&name.toLowerCase().includes(query.toLowerCase())).slice(0,12)
                        .map(([id,name])=><button key={id} onClick={()=>select(id)}>{name}</button>)}</div>
                </section>}
            </div>
            <section><h2>Clasament global</h2><p>{modes[pool]} · Top 100</p>
                {!data.leaders.length&&<p>Încă nu sunt rezultate în această categorie.</p>}
                {data.leaders.map((l,i)=><button className={s.rank} key={l.id} onClick={()=>select(l.id)}><span>{i+1}. {l.name}</span><b>{l.rating}</b></button>)}
                <p>Rating inițial 1500. RD indică incertitudinea ratingului. Partidele libere și cele contra AI nu modifică ratingul.</p>
                <Link href="/puzzles">Rezolvă puzzle-uri →</Link>
            </section>
        </div>}
    </div></Layout>
}
