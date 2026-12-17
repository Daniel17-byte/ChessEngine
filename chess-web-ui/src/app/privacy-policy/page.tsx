import Link from "next/link";
import {Layout} from "../../components/Layout";
import styles from "../../styles/Policy.module.css";

export const metadata = {title: "Politica de confidențialitate | Chess Engine"};
export const dynamic = "force-dynamic";

export default function PrivacyPolicy() {
    const operator = process.env.PRIVACY_OPERATOR?.trim();
    const email = process.env.PRIVACY_EMAIL?.trim();
    const contact = email && /^[^\s@?&#]+@[^\s@?&#]+\.[^\s@?&#]+$/.test(email) ? email : null;

    return <Layout><article lang="ro" className={styles.page}>
        <time dateTime="2026-12-17">Actualizată la 17 decembrie 2026</time>
        <h1>Politica de confidențialitate</h1>
        <p>Poți juca șah fără cont. Pentru a te recunoaște în timpul partidei, Chess Engine folosește un identificator de invitat. Dacă îți creezi un cont, putem asocia rezultatele și progresul cu profilul tău.</p>
        <section>
            <h2>Cine îți gestionează datele</h2>
            <p>{operator || "Administratorul acestei instanțe Chess Engine"}</p>
            {contact && <p>Contact pentru date personale <a href={"mailto:" + contact}>{contact}</a></p>}
            {(!operator || !contact) && <p>Document în pregătire. Datele de identificare și contact ale operatorului sunt incomplete.</p>}
        </section>

        <h2>Ce date folosim și de ce</h2>
        <p><strong>Cont și acces.</strong> Folosim numele de utilizator, e-mailul, identificatorul contului și o versiune protejată a parolei pentru înregistrare și autentificare. Fără aceste date poți continua ca invitat.</p>
        <p><strong>Joc și progres.</strong> Pentru a găsi adversari, a relua partide și a calcula ratingul, folosim identificatori, mutări, timpi de joc, rezultate, răspunsuri la puzzle-uri și interacțiuni precum invitațiile și prieteniile. Motorul analizează pozițiile și poate clasifica mutările.</p>
        <p><strong>Securitate.</strong> Pentru a limita abuzurile și a diagnostica erorile, serverele pot înregistra adresa IP, ora, ruta accesată, informații despre browser și starea cererii.</p>
        <p><strong>Premium.</strong> Dacă plățile sunt activate și alegi un produs, trimitem către Stripe referința contului și informații despre comandă. Introduci datele cardului pe pagina Stripe. Chess Engine păstrează referințe de plată și starea abonamentului. Consultă <a href="https://stripe.com/ro/privacy">politica Stripe</a>.</p>

        <h2>Temeiurile prelucrării</h2>
        <p>Furnizarea contului, jocului și serviciilor solicitate se bazează pe executarea contractului. Protejarea serviciului și prevenirea abuzurilor țin de interesul legitim al operatorului. Pentru evidențele impuse de lege se aplică obligațiile legale. Salvarea opțională a istoricului local se bazează pe acordul tău, pe care îl poți retrage din <Link href="/cookies-policy#istoric">preferințe</Link>.</p>

        <h2>Cine poate vedea informațiile</h2>
        <p>Alți jucători pot vedea numele public, ratingul, statisticile și pozițiile din partidele transmise live. Mesajele din chat sunt destinate participanților. Evită să incluzi în ele informații personale sensibile.</p>
        <p>Administratorii și furnizorii de infrastructură pot avea acces tehnic la date. Dacă sunt folosite servicii externe, inclusiv Stripe, datele pot fi prelucrate în afara Spațiului Economic European. Poți solicita operatorului detalii despre destinații și garanțiile aplicabile.</p>

        <h2>Cât timp păstrăm datele</h2>
        <p>Copiile pentru reluarea partidelor din Redis expiră la 7 zile după ultima salvare. Chatul păstrează în memorie cel mult 50 de mesaje pe partidă. Istoricul de rating, conturile și rezultatele sunt separate de aceste copii și nu au o ștergere automată configurată în aplicație.</p>
        <p>Durata păstrării jurnalelor și a copiilor de siguranță depinde de găzduire. Evidențele de plată pot fi păstrate pe perioada cerută de lege. Pentru datele de pe dispozitiv consultă <Link href="/cookies-policy">politica privind cookie-urile</Link>.</p>

        <h2>Ce drepturi ai</h2>
        <p>În condițiile prevăzute de lege, poți cere acces, rectificare, ștergere, restricționare sau portabilitate și te poți opune prelucrării bazate pe interes legitim. Retragerea acordului nu afectează prelucrarea anterioară.</p>
        <p>Contactează operatorul și indică profilul vizat, fără a trimite parola sau coduri de sesiune. Poți depune o plângere la autoritatea competentă, inclusiv la <a href="https://www.dataprotection.ro/">ANSPDCP</a> în România.</p>
    </article></Layout>;
}
