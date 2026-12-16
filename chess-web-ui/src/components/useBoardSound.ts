import {useEffect,useRef} from "react";
import type {MoveEntry} from "../api/chessApi";

export function useBoardSound(moves:MoveEntry[],enabled:boolean){
    const audio=useRef<AudioContext|null>(null);
    const previous=useRef(0);
    useEffect(()=>{
        if(!enabled)return;
        function unlock(){
            if(!window.AudioContext)return;
            audio.current??=new AudioContext();
            void audio.current.resume();
        }
        window.addEventListener("pointerdown",unlock);
        return ()=>{window.removeEventListener("pointerdown",unlock);void audio.current?.close();audio.current=null};
    },[enabled]);
    useEffect(()=>{
        const from=previous.current;
        previous.current=moves.length;
        const ctx=audio.current;
        if(!enabled||!ctx||moves.length-from>2)return;
        moves.slice(from).forEach(({san},j)=>{
            const notes=san.includes("#")?[660,494,330]:san.includes("=")?[440,660,880]:
                san.includes("+")?[690,920]:san.includes("x")?[170,110]:[280];
            notes.forEach((hz,i)=>{
                const at=ctx.currentTime+j*.32+i*.09;
                const osc=ctx.createOscillator(),gain=ctx.createGain();
                osc.type="triangle";
                osc.frequency.value=hz;
                gain.gain.setValueAtTime(.12,at);
                gain.gain.exponentialRampToValueAtTime(.001,at+.13);
                osc.connect(gain).connect(ctx.destination);
                osc.start(at);osc.stop(at+.14);
            });
        });
    },[moves,enabled]);
}
