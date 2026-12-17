"use client";

import {useEffect, useState} from "react";
import {useAuth} from "../context/AuthContext";
import {getPlayerIdentity} from "../utils/playerIdentity";
import {historyEnabled, setHistoryPreference} from "../utils/review";

export default function HistoryPreferences() {
    const {user, isLoading} = useAuth();
    const [enabled, setEnabled] = useState<boolean>();
    const [status, setStatus] = useState("");
    useEffect(() => {
        if (isLoading) return;
        function refresh() {
            setEnabled(historyEnabled(getPlayerIdentity(false).playerId));
            setStatus("");
        }
        refresh();
        window.addEventListener("storage", refresh);
        return () => window.removeEventListener("storage", refresh);
    }, [user?.uuid, isLoading]);

    function update(allow: boolean) {
        try {
            const owner = getPlayerIdentity(allow).playerId;
            if (owner) setHistoryPreference(owner, allow);
            setEnabled(allow);
            setStatus(allow ? "Salvarea este activă." : "Salvarea este oprită. Istoricul local a fost șters.");
        } catch {
            setStatus("Browserul a blocat modificarea. Verifică setările pentru datele site-ului.");
        }
    }

    return <section id="istoric">
        <h2>Istoricul local al partidelor</h2>
        <p>Dacă îl activezi, poți revedea ultimele 10 partide pe acest dispozitiv.
            Poți juca și analiza partida curentă și cu salvarea oprită.</p>
        <p>Opțiunea se aplică profilului curent din acest browser. Oprirea șterge și partidele salvate anterior pentru acest profil. Rezultatele de pe server rămân neschimbate.</p>
        <button disabled={isLoading || enabled === undefined || enabled} onClick={() => update(true)}>
            {enabled ? "Salvare activă" : "Activează salvarea"}
        </button>
        <button disabled={isLoading || enabled === undefined} onClick={() => update(false)}>Oprește și șterge istoricul</button>
        <p role="status">{status || (enabled === false ? "Salvarea este oprită." : "")}</p>
    </section>;
}
