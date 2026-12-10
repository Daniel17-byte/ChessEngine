const base=process.env.NEXT_PUBLIC_API_BASE||'/api/game';
export async function studyRequest<T>(path:string,body?:unknown):Promise<T>{
 const response=await fetch(`${base}/${path}`,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const data=await response.json();
 if(!response.ok)throw new Error(data.error||'Cererea nu a reușit');return data;
}
export interface Puzzle {token:string;puzzleId:string;board:string;rating:number;themes:string[];color:'white'|'black';solved:boolean;last_move:string;source:string;correct?:boolean}
export interface LiveMatch {id:string;kind:'ai'|'pvp';white:string;black:string;status:string;plies:number}
export interface LiveBoard {id:string;board:string;white:string;black:string;status:string;finished:boolean;result:string;error?:string;moves:{uci:string;san:string;color:string}[]}
