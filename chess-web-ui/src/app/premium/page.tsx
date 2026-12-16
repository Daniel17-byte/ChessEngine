"use client";
import {useEffect,useState} from "react";
import Link from "next/link";
import {Layout} from "../../components/Layout";
import {useAuth} from "../../context/AuthContext";
import {accountFetch} from "../../api/authApi";
import s from "./Premium.module.css";

type Plan={status:string;until:number;ending:boolean;premium:boolean;canManage:boolean};

export default function Premium(){
    const {user,isLoading}=useAuth();
    const [plan,setPlan]=useState<Plan|null>(null);
    const [enabled,setEnabled]=useState(false);
    const [message,setMessage]=useState("");
    const [busy,setBusy]=useState(false);
    const [purple,setPurple]=useState(true);
    useEffect(()=>{
        if(isLoading)return;
        let active=true,tries=0;
        let timer:number;
        setPlan(null);
        setEnabled(false);
        const redirect=new URLSearchParams(location.search).get("checkout");
        setMessage(redirect==="cancel"?"Ai închis pagina de plată.":"");
        async function refresh(){
            try{
                const status=await fetch("/api/payments/status",{cache:"no-store"});
                if(!status.ok)throw Error();
                const config=await status.json();
                if(!active)return;
                setEnabled(config.premiumConfigured===true);
                if(!user)return;
                const response=await accountFetch("/api/payments/me");
                if(!response.ok)throw Error();
                const current:Plan=await response.json();
                if(!active)return;
                setPlan(current);
                if(redirect==="success"&&!current.premium){
                    setMessage("Așteptăm confirmarea abonamentului de la server.");
                    if(++tries<10)timer=window.setTimeout(refresh,2500);
                    else setMessage("Confirmarea nu a sosit încă. Verifică din nou în câteva minute.");
                }else if(current.premium)setMessage("");
            }catch{if(active)setMessage("Nu am putut verifica abonamentul. Reîncarcă pagina.")}
        }
        void refresh();
        return ()=>{active=false;window.clearTimeout(timer)};
    },[user?.uuid,isLoading]);
    async function open(path:"subscribe"|"portal"){
        if(busy||!enabled)return;
        setBusy(true);
        try{
            const res=await accountFetch("/api/payments/"+path,{method:"POST"});
            if(!res.ok)throw Error();
            const url=new URL((await res.json()).url);
            if(url.protocol!=="https:"||!["checkout.stripe.com","billing.stripe.com"].includes(url.hostname))throw Error();
            location.assign(url.href);
        }catch{setMessage("Nu am putut deschide Stripe. Verifică starea abonamentului înainte de a reîncerca.");setBusy(false)}
    }
    const canStart=plan&&["free","pending","canceled","incomplete_expired"].includes(plan.status);
    return <Layout><div className={s.page}>
        <section>
            <small>CHESS ENGINE · PREMIUM</small>
            <h1>Tabla ta, în culorile tale.</h1>
            <p>Încearcă temele Amethyst și Midnight. Jocul, puzzle-urile și analiza partidelor rămân disponibile gratuit.</p>
            <div className={s.box}>
                <b>{plan?.premium?"Premium activ":enabled?"Abonament de test":"Previzualizare · plăți dezactivate"}</b>
                {plan&&plan.until>0&&<p>{plan.ending?"Anulare programată":"Finalul perioadei"} · {new Date(plan.until*1000).toLocaleDateString("ro-RO")}</p>}
                {plan&&!plan.premium&&!canStart&&<p>Stare Stripe · {plan.status}</p>}
                {enabled&&<p>Mediu Stripe de test. Prețul și frecvența facturării apar înainte de confirmare.</p>}
                {message&&<p role="status">{message}</p>}
                {!isLoading&&!user&&<Link href="/login">Autentifică-te →</Link>}
                {user&&enabled&&canStart&&<button disabled={busy} onClick={()=>open("subscribe")}>{plan.status==="pending"?"Continuă checkout":"Deschide checkout"}</button>}
                {user&&enabled&&plan?.canManage&&<button disabled={busy} onClick={()=>open("portal")}>Gestionează abonamentul</button>}
                {plan?.premium&&<Link href="/play">Alege tema pe tablă →</Link>}
            </div>
        </section>
        <section>
            <div aria-label="Previzualizare temă" className={s.board} style={{background:purple?"repeating-conic-gradient(#86699f 0 25%,#ede4fa 0 50%) 0 0/25% 25%":"repeating-conic-gradient(#354967 0 25%,#b5ccdc 0 50%) 0 0/25% 25%"}}>
                {Array.from("♜♞♝♛♚♝♞♜♟♟♟♟♟♟♟♟"+" ".repeat(32)+"♟♟♟♟♟♟♟♟♜♞♝♛♚♝♞♜").map((piece,i)=><span key={i} style={{color:i<32?"#211e27":"#fff"}}>{piece}</span>)}
            </div>
            <button aria-pressed={purple} onClick={()=>setPurple(true)}>Amethyst</button>
            <button aria-pressed={!purple} onClick={()=>setPurple(false)}>Midnight</button>
        </section>
    </div></Layout>;
}
