"use client";
import {useEffect, useState} from 'react';
import styles from './ModelSelector.module.css';
const base = process.env.NEXT_PUBLIC_API_BASE || '/api/game';
export const DEFAULT_MODEL = 'miguelV2_best.pth';
type Model = {id:string; name:string; difficulty:string; available:boolean};
export default function ModelSelector({matchId, disabled=false, onChange, onName}: {
    matchId?:string|null; disabled?:boolean;
    onChange?:(model:string,strategy:string)=>void; onName?:(name:string)=>void;
}) {
    const [models,setModels]=useState<Model[]>([]);
    const [model,setModel]=useState(DEFAULT_MODEL);
    const [strategy,setStrategy]=useState('model');
    const [busy,setBusy]=useState(false);
    const [error,setError]=useState('');
    useEffect(()=>{
        let cancelled=false;
        fetch(`${base}/models${matchId?'?matchId='+encodeURIComponent(matchId):''}`)
            .then(r=>{if(!r.ok)throw Error('Nu pot încărca modelele');return r.json();})
            .then(data=>{if(cancelled)return;setModels(data.models);
                const id=matchId?data.activeModel:data.defaultModel;
                const mode=matchId?data.strategy:'model';
                setModel(id);setStrategy(mode);onChange?.(id,mode);
                onName?.(data.models.find((m:Model)=>m.id===id)?.name || id);
            }).catch(e=>{if(!cancelled)setError(e.message);});
        return ()=>{cancelled=true;};
    },[matchId]); // Callbacks report the selection; they do not trigger reloads.
    async function change(id:string, mode:string) {
        setBusy(true);setError('');
        try {
            if(matchId){const r=await fetch(`${base}/models`,{method:'POST',headers:{'Content-Type':'application/json'},
                body:JSON.stringify({matchId,modelId:id,strategy:mode})});
                if(!r.ok){const data=await r.json();throw Error(data.error || 'Schimbarea a eșuat');}}
            setModel(id);setStrategy(mode);onChange?.(id,mode);
            onName?.(models.find(m=>m.id===id)?.name || id);
        }catch(e){setError(e instanceof Error?e.message:'Schimbarea a eșuat');}
        finally{setBusy(false);}
    }
    return <fieldset disabled={disabled||busy||!models.length} className={styles.selector}>
        <legend>Model AI / dificultate</legend>
        <label>Model <select aria-label="Model AI" value={model} onChange={e=>void change(e.target.value,strategy)}>
            {models.map(m=><option key={m.id} value={m.id} disabled={!m.available}>{m.name} — {m.difficulty}{!m.available?' (indisponibil)':''}</option>)}
        </select></label>{' '}
        <label>Strategie <select aria-label="Strategie AI" value={strategy} onChange={e=>void change(model,e.target.value)}>
            <option value="model">Model</option><option value="mcts">MCTS</option>
        </select></label>
        {busy&&<p>Se încarcă modelul…</p>}{error&&<p role="alert">{error}</p>}
    </fieldset>;
}
