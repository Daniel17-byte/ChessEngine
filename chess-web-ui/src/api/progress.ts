import {accountFetch} from "./authApi";
export const modes:Record<string,string>={bullet:"Bullet · 1+0",blitz:"Blitz · 5+0",rapid:"Rapid · 15+0",classical:"Classical · 60+0",puzzles:"Puzzle-uri"};
export type HistoryPoint={rating:number;time:number};
export type Profile={peak:number;rating:number;rd:number;games:number;colors:{white:number[];black:number[]};streak:number;best:number;badges:string[];history:HistoryPoint[]};
export type RatedGame={id:string;white:string;black:string;pool:string;fen:string;ply:number;w:number;b:number;last:string;result:string|null;moves:string};
export type Progress={me:string|null;players:Record<string,string>;friends?:string[];invites?:{sender:string;target:string;kind:string}[];
    profile:Profile|null;game?:RatedGame;leaders:{id:string;name:string;rating:number}[]};
export async function progress(pool:string,player="",action?:object):Promise<Progress>{
    const query=new URLSearchParams({pool,player});
    const signed=!!sessionStorage.getItem("user");
    const send=signed?accountFetch:fetch;
    const response=await send("/api/game/progress/state?"+query,{
        method:action?"POST":"GET",headers:signed?{"X-Chess-Request":"1","Content-Type":"application/json"}:undefined,cache:"no-store",
        body:action?JSON.stringify(action):undefined
    });
    if(!response.ok)throw Error(response.status===409?"Poziția sau invitația s-a schimbat.":response.status===400?"Mutare sau cerere nevalidă.":response.status===401?"Autentifică-te pentru a continua.":"Serviciul de rating nu este disponibil.");
    return response.json();
}
