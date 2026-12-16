import {useEffect,useState} from "react";
import {getPlayerIdentity} from "../utils/playerIdentity";
import {studyRequest} from "../api/studyApi";
import s from "./Review.module.css";

type Messages={messages:{color:string;time:number;text:string}[]};
export default function MatchChat({id}:{id:number}){
    const [items,setItems]=useState<Messages["messages"]>([]);
    const [text,setText]=useState("");
    const [error,setError]=useState("");
    const [busy,setBusy]=useState(false);
    const [open,setOpen]=useState(false);
    const request=(message?:string)=>studyRequest<Messages>("chat",{matchId:id,playerId:getPlayerIdentity().playerId,
        token:sessionStorage.getItem("chat:"+id),message});
    useEffect(()=>{
        if(!open||busy)return;
        let active=true;
        let timer:number;
        async function refresh(){
            try{
                const data=await request();
                if(active)setItems(data.messages);
            }catch{if(active)setError("Chat indisponibil.")}
            if(active)timer=window.setTimeout(refresh,2500);
        }
        void refresh();
        return ()=>{active=false;window.clearTimeout(timer)};
    },[open,id,busy]);
    return <details onToggle={e=>setOpen(e.currentTarget.open)} style={{padding:"12px 18px"}}>
        <summary>Chat · adversar</summary>
        <div style={{maxHeight:180,overflowY:"auto",overflowWrap:"anywhere"}} aria-live="polite">
            {items.slice().reverse().map(m=><p key={m.time}><b>{m.color==="white"?"Alb":"Negru"}</b> {m.text}</p>)}
        </div>
        <form className={s.buttons} onSubmit={async e=>{
            e.preventDefault();
            if(busy||!text.trim())return;
            setBusy(true);
            try{setItems((await request(text)).messages);setText("");setError("")}
            catch{setError("Mesaj netrimis. Reîncearcă peste o secundă.")}
            finally{setBusy(false)}
        }}>
            <input maxLength={240} disabled={busy} placeholder="Mesaj" aria-label="Mesaj" value={text} onChange={e=>setText(e.target.value)}/>
            <button disabled={busy}>Trimite</button>
        </form>{error}
    </details>
}
