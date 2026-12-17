import type { MoveEntry } from "../api/chessApi";

export type RecordGame = {id:string; opponent:string; color:string; moves:MoveEntry[]; date:number; result:string};
export function historyEnabled(owner: string) {
    try {
        return !!owner && localStorage.getItem("reviewOptIn:" + owner) === "1";
    } catch { return false; }
}

export function setHistoryPreference(owner: string, allow: boolean) {
    if (allow) localStorage.setItem("reviewOptIn:" + owner, "1");
    else {
        localStorage.removeItem("reviewOptIn:" + owner);
        localStorage.removeItem("reviews:" + owner);
    }
}

export function saveReviews(owner: string, games: RecordGame[]) {
    if (historyEnabled(owner)) localStorage.setItem("reviews:" + owner, JSON.stringify(games.slice(0, 10)));
}

export function recent(owner:string):RecordGame[] {
    if (!historyEnabled(owner)) return [];
    try {
        const games = JSON.parse(localStorage.getItem("reviews:"+owner) || "[]");
        return Array.isArray(games) ? games : [];
    } catch { return []; }
}

export function accuracy(moves:MoveEntry[], color:string) {
    const scores = moves.filter(m=>m.color===color).flatMap(m=>{
        const loss = m.quality?.loss_cp;
        return loss === undefined ? [] : [100*Math.exp(-loss/300)];
    });
    return scores.length ? (scores.reduce((a,b)=>a+b,0)/scores.length).toFixed(1)+"%" : "—";
}

export function opening(moves:MoveEntry[]) {
    const line = moves.map(m=>m.san).join(" ")+" ";
    const names:Record<string,string> = {
        "e4 e5 Nf3 Nc6 Bb5":"Spaniolă", "e4 e5 Nf3 Nc6 Bc4":"Italiană",
        "e4 e5 Nf3 Nc6 d4":"Scoțiană", "e4 e5 Nf3 Nf6":"Petrov",
        "e4 c5":"Siciliană", "e4 e6":"Franceză", "e4 c6":"Caro-Kann",
        "e4 d5":"Scandinavă", "d4 d5 c4":"Gambitul damei", "d4 Nf6 c4 g6":"Indiană a regelui",
        "d4 Nf6 c4 e6 Nc3 Bb4":"Nimzo-indiană", "c4":"Engleză", "Nf3":"Réti",
        "e4 e5":"Joc deschis", "d4 d5":"Joc închis", "e4":"Pionul regelui", "d4":"Pionul damei"
    };
    return Object.entries(names).find(([prefix])=>line.startsWith(prefix+" "))?.[1] || "Deschidere neidentificată";
}

export function pgn(game:RecordGame) {
    const name=game.opponent.replace(/[\x00-\x1f"\\]/g," ");
    const date=new Date(game.date).toISOString().slice(0,10).replaceAll("-",".");
    const headers={Event:"Chess Engine",Site:"?",Date:date,Round:"?",White:game.color==="white"?"Player":name,
        Black:game.color==="black"?"Player":name,Result:game.result};
    return Object.entries(headers).map(([k,v])=>'['+k+' "' + v + '"]').join("\n")+"\n\n"+
        game.moves.map((m,i)=>(i%2===0?(i/2+1)+". ":"")+m.san).join(" ")+" "+game.result+"\n";
}

export function download(text:string,name:string){
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob([text],{type:"text/plain;charset=utf-8"}));
    link.download=name;
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),1000);
}
