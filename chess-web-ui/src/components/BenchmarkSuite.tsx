"use client";
import {useState} from "react";
import {benchmarkPositions, PositionResult, benchmarkAction, benchmarkReportUrl, BenchmarkData, SuiteConfig, SuiteMetrics, SuiteRun} from "../api/adminApi";
import s from "../styles/Admin.module.css";

const suites: Record<string,string> = {
    ponder:"Multi-Ponder · 24", overall:"Overall · 1,610", regression:"Regression · 20", middle:"Middlegame · 1,000",
    recent:"Lichess mistakes", quick:"Quick · 25", conversion:"Conversion · 8", standard:"Standard · 500", critical:"Critical puzzles · 61",
    clocks:"Lichess clocks · 29", full:"Full · 590"
};
const defaults: SuiteConfig = {suite:"quick", model:"miguelV2_best.pth", mode:"model", depth:5, milliseconds:500, simulations:96, judge:14};
function delta(value:number|undefined, old?:number, higher=false, unit="") {
    if (old == null || value == null) return null;
    const d = +(value-old).toFixed(2);
    return <small className={!d ? "" : (d>0)===higher ? s.gain : s.loss}>{d>0?"+":""}{d}{unit} · {!d?"unchanged":(d>0)===higher?"better":"worse"}</small>;
}

function Decisions({run,previous}:{run:SuiteRun; previous?:SuiteRun}) {
    const [rows,show]=useState<(PositionResult & {before?:PositionResult})[]>([]);
    const [loading,setLoading]=useState(false);
    const [failed,setFailed]=useState(false);
    const [filter,change]=useState("all");
    async function load(){
        setLoading(true); setFailed(false);
        try {
            const [current,prior]=await Promise.all([benchmarkPositions(run.id),previous?benchmarkPositions(previous.id):[]]);
            show(current.map((v,i)=>({...v,before:prior[i]?.fen===v.fen?prior[i]:undefined})).sort((a,b)=>b.loss-a.loss));
        } catch {setFailed(true);} finally {setLoading(false);}
    }
    if(!rows.length) return <p><button disabled={loading} onClick={load}>{loading?"Loading…":"Inspect positions"}</button> {failed && "Report unavailable"}</p>;
    const paired=rows.filter(r=>r.before);
    const improved=paired.filter(r=>r.loss<r.before!.loss).length;
    const worse=paired.filter(r=>r.loss>r.before!.loss).length;
    const flags=rows.filter(r=>r.violation);
    const conflicts=flags.filter(r=>r.best===r.move);
    const visible=rows.filter(v=>filter==="all" || (filter==="over" && v.ms>v.budget) ||
        (filter==="rule" && v.violation) || (filter==="conflict" && v.violation && v.best===v.move) || (filter==="mate" && v.allowedMate) ||
        (filter==="changed" && v.initial && v.initial!==v.move) || (filter==="miss" && v.loss>=200) || (v.before && (filter==="better"?v.loss<v.before.loss:filter==="worse" && v.loss>v.before.loss)));
    return <>
        <h3>Positions · {visible.length} / {rows.length}</h3>
        {paired.length>0 && <p>{improved} improved · {worse} regressed · {paired.length-improved-worse} unchanged</p>}
        {flags.length>0 && <p>{flags.length} rule flags · {flags.filter(r=>r.loss>0).length} with measured loss · {conflicts.length} matched Stockfish’s first choice</p>}
        <label>Show <select value={filter} onChange={e=>change(e.target.value)}>
            <option value="all">All positions</option><option value="miss">Blunders</option><option value="over">Over budget</option>
            <option value="rule">Rule flags</option>
            {conflicts.length>0 && <option value="conflict">Rule conflicts with Stockfish</option>}<option value="mate">Allowed mate</option><option value="changed">Changed after review</option>
            {previous && <><option value="better">Improved</option><option value="worse">Regressed</option></>}
        </select></label>
        <div className={s.scrollTable}><table><thead><tr>{["Position","Previous","Played","Stockfish","Loss","Change","Time"].map(h=><th key={h}>{h}</th>)}</tr></thead>
        <tbody>{visible.map((row,i)=><tr key={i}><td><details><summary>{row.category}</summary>{row.game && <a href={"https://lichess.org/"+row.game+"#"+((row.ply??1)-1)} target="_blank" rel="noreferrer">View game ↗ </a>}<code>{row.fen}</code>
                {row.decision && <div>{row.initial??"—"} → {row.move} · {row.decision}
                    {!!row.rootTotal && <div>Root {row.rootSeen}/{row.rootTotal} · replies {row.repliesSeen}/{row.repliesTotal}</div>}
                    {!!row.widths?.length && <div>Review widths {row.widths.join(" → ")}</div>}
                    {Object.entries(row.threats??{}).map(([m,r])=><div key={m}>Threat after {m} · {r}</div>)}
                </div>}
                {row.iterations?.map(([depth,move,value])=><div key={depth}>Depth {depth} · {move} · search score {value}</div>)}</details></td>
            <td>{row.before?.move??"—"}</td><td>{row.move} ({row.score})</td><td>{row.best} ({row.bestScore})</td>
            <td>{row.loss} cp</td><td>{delta(row.loss,row.before?.loss,false," cp")??"—"}</td><td>{row.ms} / {row.budget} ms</td></tr>)}</tbody></table></div>
    </>;
}

function Trend({run, history}:{run:SuiteRun; history:SuiteRun[]}) {
    const points = [run];
    while (points.length < 10) {
        const prior = history.find(item => item.id === points[0].previous);
        if (!prior) break;
        points.unshift(prior);
    }
    if (points.length < 2) return null;
    const max = Math.max(1, ...points.map(item => item.metrics.acpl));
    const baseline = points[0].metrics.acpl;
    const percent = baseline > 0 ? 100 * (baseline-run.metrics.acpl)/baseline : null;
    return <section aria-label="Comparable run trend">
        <h3>Mean loss · {points.length} comparable runs</h3>
        <div className={s.trend}>{points.map((item,index)=>
            <div key={item.id} title={new Date(item.started_at).toLocaleString()}>
                <strong>{item.metrics.acpl}</strong>
                <span style={{height: Math.max(2, 72 * item.metrics.acpl/max)}}/>
                <small>{index===points.length-1?"Latest in view":item.id.slice(0,6)}</small>
            </div>)}</div>
        {percent!==null && <p>{percent===0?"Unchanged":Math.abs(percent).toFixed(1)+"% "+(percent>0?"lower":"higher")} mean loss compared with the first run shown. Lower is better.</p>}
    </section>;
}

function Result({run,previous}:{run:SuiteRun; previous?:SuiteRun}) {
    const m=run.metrics, p=previous?.metrics;
    const cards: [keyof SuiteMetrics,string,string,boolean][] = [
        ["acpl","Mean loss ↓"," cp",false],["best","Stockfish agreement ↑","%",true],
        ["blunders","Blunders ↓","",false],["missedMate","Missed mates ↓","",false],
        ["meanMs","Mean time ↓"," ms",false],["p95","P95 time ↓"," ms",false],["over","Over budget ↓","",false]
    ];
    if (m.nearBest!=null) cards.push(["nearBest","Within 25 cp ↑","",true],["medianLoss","Median loss ↓"," cp",false],
        ["lostWins","Winning edges lost ↓","",false],["allowedMate","Allowed mate ↓","",false],
        ["missedCaptures","Missed captures ↓","",false],["severe","Loss ≥ 500 cp ↓","",false]);
    if (m.rootCoverage!=null) cards.push(["rootCoverage","Root coverage ↑","%",true]);
    if (m.repliesCoverage!=null) cards.push(["repliesCoverage","Reply coverage ↑","%",true]);
    if (m.simsPerSecond!=null) cards.push(["simsPerSecond","Simulations / second ↑","",true]);
    if (["conversion","overall","regression"].includes(run.config.suite)) cards.push(["violations","Rule flags","",false]);
    return <>
        <div className={s.labHead}><h3>{suites[run.config.suite]} · {run.config.model} · {run.config.mode}</h3>
            <a href={benchmarkReportUrl(run.id)} target="_blank" rel="noreferrer">JSON report ↗</a></div>
        <small>{new Date(run.started_at).toLocaleString()} · {run.id.slice(0,8)} · {m.judgeName} depth {run.config.judge} · weights {m.weights.slice(0,10)}</small>
        <p>{previous ? <>Compared with {new Date(previous.started_at).toLocaleString()} · {previous.id.slice(0,8)} · {previous.metrics.weights===m.weights?"same weights":"weights changed"}</> :
            "First completed run for these settings and judge. Repeat it to see changes."}</p>
        {m.paired && m.paired.previous===previous?.id && <p><strong>Mean loss · {m.paired.verdict}</strong> · {m.paired.deltaCp} cp
            {" "} (95% bootstrap interval {m.paired.interval.join(" to ")} cp) · {m.paired.improved} improved · {m.paired.regressed} regressed · {m.paired.unchanged} unchanged</p>}
        <div className={s.labGrid}>{cards.map(([key,title,unit,higher])=><div key={key} className={s.labMetric}>{title}
            <strong>{m[key]}{unit}</strong>{delta(m[key],p?.[key],higher,key==="best"?" pp":unit)}</div>)}</div>
        {m.prepared!=null && <p>Top prediction {m.topOne}/{m.done} · prepared {m.prepared}/{m.done} · instant replies {m.instant}
            · {m.reused} cached evaluations
            {m.treeVisits != null && <> · {m.resumed} resumed trees ({m.treeVisits} visits)</>} · {m.ponderMs} ms mean pondering time</p>}
        {m.reviewed!=null && <p>{m.reviewed}/{m.done} tactical reviews · mean depth {m.reviewDepth??"—"} · {m.overrides} changed decisions
            · {m.overrideBest} changed to best · {m.overrideLost} changed away from best · {m.threatCases} confirmed threats
            · {m.tableCases} tablebase hits by position · {m.earlyStops} early stops</p>}
        <p>{m.nodes.toLocaleString()} search nodes · {m.simulations.toLocaleString()} MCTS simulations
            {m.targets>0 && <> · {m.solved}/{m.targets} reference moves {delta(m.solved,p?.solved,true)}</>}
            {m.categories.Lichess && <> · {m.repeated} original Lichess moves repeated {delta(m.repeated,p?.repeated)}</>}</p>
        <div className={s.scrollTable}><table><thead><tr>{["Category","Positions","Mean loss","Change","Best move","Blunders","Reference","P95"].map(h=><th key={h}>{h}</th>)}</tr></thead>
            <tbody>{Object.entries(m.categories).map(([name,v])=><tr key={name}><td>{name}</td><td>{v.done}</td><td>{v.acpl} cp</td>
                <td>{delta(v.acpl,p?.categories[name]?.acpl,false," cp") ?? "—"}</td><td>{v.best}%</td><td>{v.blunders}</td>
                <td>{v.targets ? v.solved+"/"+v.targets : "—"}</td><td>{v.p95} ms</td></tr>)}</tbody></table></div>
        <small>Loss uses Stockfish scores clipped to ±1,000 centipawns. Blunders lose at least 200 cp. Agreement counts exact moves. Lost edges fall from ≥200 to ≤50 cp. Missed captures lose ≥100 cp against a Stockfish capture. Coverage counts visited moves among measured roots or sampled replies. Timing varies with CPU load.</small>
        <Decisions key={run.id} run={run} previous={previous}/>
    </>;
}

export default function BenchmarkSuite({data,disabled,refresh}:{data?:BenchmarkData;disabled:boolean;refresh:()=>Promise<void>}) {
    const [config,set]=useState(defaults);
    const [selected,select]=useState("");
    const [busy,wait]=useState(false);
    const [error,setError]=useState("");
    const runs=data?.runs.filter((r):r is SuiteRun=>r.strategy==="positions-v1") ?? [];
    const current=runs.find(r=>r.status==="running");
    const complete=runs.filter(r=>r.status==="completed" && r.metrics.done===r.config.total);
    const shown=complete.find(r=>r.id===selected) ?? complete[0];
    const start=async()=>{
        wait(true); setError("");
        try {await benchmarkAction("start",{...config,kind:"positions-v1"}); select(""); await refresh();}
        catch(e){setError(e instanceof Error?e.message:"Could not start");}
        finally{wait(false);}
    };
    function number(key:keyof SuiteConfig,label:string,choices:number[]){
        return <label>{label}<select value={config[key]} onChange={e=>set({...config,[key]:Number(e.target.value)})}>{choices.map(n=><option key={n}>{n}</option>)}</select></label>;
    }
    return <>
        <p>Evaluate production models on fixed positions. Full covers openings, positional play, tactics, defense, endgames, sacrifices, quiet moves, promotions, mates and real Lichess clocks.</p>
        {config.suite==="ponder" && <p>Replay 24 actual opponent moves. Up to 7 seconds of pondering per case, measured separately from response time.</p>}
        {config.suite==="overall" && <p>20 regression checks, 590 fixed positions and 1,000 middlegames. Large budgets can take hours. Start with Regression for a short run.</p>}
        {config.mode==="mcts" && config.milliseconds<2000 && <p>For tactical review, allow at least 2,000 ms. Short budgets mainly measure the tree search.</p>}
        {config.suite==="recent" && <p>Up to 100 recent verified mistakes from finished games. Only identical snapshots are compared.</p>}
        {config.suite==="conversion" && <p>Checks three decisions from melsh_bot vs Miguel V2, four queen safety variants and a forced queen sacrifice. Rule flags track specific moves independently of Stockfish agreement.</p>}
        <fieldset className={s.labGrid} disabled={disabled||busy}>
            <label>Suite<select value={config.suite} onChange={e=>set({...config,suite:e.target.value,mode:e.target.value==="ponder"?"mcts":config.mode})}>{Object.entries(suites).map(([k,v])=><option key={k} value={k} disabled={k==="recent"&&!data?.recentCount}>{v}{k==="recent"?" · "+(data?.recentCount??0):""}</option>)}</select></label>
            <label>Model<select value={config.model} onChange={e=>set({...config,model:e.target.value})}>{data?.models.map(m=><option disabled={!m.available} key={m.id} value={m.id}>{m.name}</option>)}</select></label>
            <label>Strategy<select disabled={config.suite==="ponder"} value={config.mode} onChange={e=>set({...config,mode:e.target.value, simulations:e.target.value==="hybrid"?Math.min(96,config.simulations):config.simulations})}>{["policy","model","mcts","hybrid"].map(v=><option key={v} value={v}>{v}</option>)}</select></label>
            {config.mode!=="policy" && number("depth","Base depth",[3,5,7])}
            {config.suite!=="clocks" && number("milliseconds","Budget (ms)",[150,500,1000,2000,4000])}
            {["mcts","hybrid"].includes(config.mode) && number("simulations","Simulation cap",config.mode==="hybrid"?[32,96]:[32,96,256,512,2048,12000])}
            {number("judge","Stockfish depth",[10,14,18])}
            <button className={s.primary} disabled={!data?.models.some(m=>m.id===config.model&&m.available)} onClick={start}>Run benchmark</button>
        </fieldset>
        <small>CPU · 2 model threads · 1 Stockfish thread. Lichess positions use recorded clocks. Policy uses one inference. No training or promotion.</small>
        {error && <p role="alert">{error}</p>}
        {current && <div role="status"><p>{current.config.model} · {current.metrics.done??0} / {current.config.total} positions</p>
            <progress value={current.metrics.done??0} max={current.config.total}/></div>}
        <h2>{selected?"Selected run":"Last completed run"}</h2>
        {shown ? <><Result run={shown} previous={complete.find(r=>r.id===shown.previous)}/><Trend run={shown} history={complete}/></> : <p>{data?"Run a quick test to establish a baseline.":"Loading history…"}</p>}
        <h3>Run history</h3>
        {runs[0]?.status==="failed" && <p role="alert">{runs[0].message}</p>}
        <div className={s.scrollTable}><table><thead><tr>{["Started","Model","Suite","Search","Status","Loss","Actions"].map(h=><th key={h}>{h}</th>)}</tr></thead>
            <tbody>{runs.map(r=><tr key={r.id}><td>{new Date(r.started_at).toLocaleString()}</td><td>{r.config.model}</td><td>{suites[r.config.suite]}</td>
                <td>{r.config.mode} · d{r.config.depth} · {r.config.suite==="clocks"?"clock":r.config.milliseconds+"ms"} · SF{r.config.judge}</td>
                <td title={r.message}>{r.status} · {r.metrics.done??0}/{r.config.total}</td><td>{r.metrics.acpl??"—"}</td>
                <td>{r.status==="completed" && <button onClick={()=>select(r===complete[0]?"":r.id)}>View</button>} <button onClick={()=>set(r.config)}>Reuse settings</button>
                    {!!r.metrics.done && <> <a href={benchmarkReportUrl(r.id)} target="_blank" rel="noreferrer">JSON</a></>}</td></tr>)}</tbody></table></div>
    </>;
}
