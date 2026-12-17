import Link from "next/link";
import {Layout} from "../../components/Layout";
import HistoryPreferences from "../../components/HistoryPreferences";
import styles from "../../styles/Policy.module.css";

export const metadata = {title: "Politica privind cookie-urile | Chess Engine"};

export default function CookiesPolicy() {
    return <Layout><article lang="ro" className={styles.page}>
        <time dateTime="2026-12-17">Actualizată la 17 decembrie 2026</time>
        <h1>Politica privind cookie-urile</h1>
        <p>Chess Engine folosește cookie-uri pentru autentificare și spațiul de stocare al browserului pentru a relua jocul. Aplicația nu instalează cookie-uri de publicitate sau de analiză a traficului.</p>
        <HistoryPreferences />
        <h2>Cookie-uri de autentificare</h2>
        <p>Browserul trimite aceste cookie-uri automat la cererile relevante. Ele sunt necesare pentru sesiunile respective și nu pot fi citite de JavaScript.</p>
        <dl>
            <dt>chess_access · 15 minute</dt><dd>Confirmă identitatea contului la cererile către API.</dd>
            <dt>chess_refresh · până la 7 zile</dt><dd>Permite reînnoirea accesului la cont fără reintroducerea parolei.</dd>
            <dt>chess_admin · sesiune de maximum 8 ore</dt><dd>Este folosit pentru accesul la funcțiile de administrare.</dd>
        </dl>
        <h2>Ce mai rămâne în browser</h2>
        <p><strong>În fila curentă (sessionStorage).</strong> Cheile <code>user</code>, <code>activeGame</code> și <code>chat:…</code> păstrează identitatea afișată, partida activă și tokenul privat pentru mutări și chat. În mod obișnuit sunt eliminate când închizi fila.</p>
        <p><strong>Între vizite (localStorage).</strong> Cheia <code>guest_matchmaking_player_id</code> păstrează identitatea invitatului până la ștergerea datelor site-ului. Nu distribui această valoare sau tokenul de joc.</p>
        <p><strong>Istoric opțional.</strong> Cheia <code>reviewOptIn:…</code> memorează activarea, iar <code>reviews:…</code> păstrează local mutările, adversarul, analiza și rezultatele. Nu expiră automat. Pe un dispozitiv comun, șterge istoricul înainte de a pleca. Dacă ai partide dintr-o versiune anterioară, le poți șterge și cu salvarea oprită.</p>
        <h2>Cum gestionezi datele</h2>
        <p>Te poți deconecta din cont sau poți șterge datele site-ului din setările browserului. Ștergerea lor poate întrerupe accesul la partida în curs și resetează identitatea de invitat. Blocarea cookie-urilor necesare poate împiedica autentificarea.</p>
        <p>Dacă accesezi pagina de plată Stripe, acolo se aplică <a href="https://stripe.com/legal/cookies-policy">politica Stripe privind cookie-urile</a>.</p>
        <p>Găsești detalii despre operator, contact și drepturile tale în <Link href="/privacy-policy">politica de confidențialitate</Link>.</p>
    </article></Layout>;
}
