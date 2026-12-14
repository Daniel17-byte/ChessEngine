"use client";
import Link from 'next/link';
import {Layout} from '../components/Layout';
import {useAuth} from '../context/AuthContext';
import styles from './Home.module.css';
export default function Home(){
 const {isAuthenticated}=useAuth();
 return <Layout><div className={styles.home}>
  <section className={styles.hero}>
   <div><span className={styles.eyebrow}>TABLA TA. URMĂTOAREA PROVOCARE.</span>
    <h1>Fiecare mutare<br/>începe cu o idee.</h1>
    <p>Găsește-ți adversarul, antrenează-ți intuiția și descoperă cum joacă modelele noastre AI.</p>
    <Link className={styles.primary} href="/play">{isAuthenticated?'Începe o partidă':'Joacă fără cont'} <span aria-hidden="true">↗</span></Link>
    <small>Patru modele AI · Model sau MCTS · Joc împotriva altor jucători</small>
   </div>
   <div className={styles.art} aria-hidden="true"><div className={styles.chessPattern}/><span>♞</span><div className={styles.note}>O poziție. Nenumărate posibilități.</div></div>
  </section>
  <section className={styles.cards} aria-label="Alege cum vrei să joci">
   <Link href="/play" className={styles.card}><span className={styles.icon} aria-hidden="true">♟</span><span className={styles.tag}>JOACĂ</span><h2>Adversarul potrivit.</h2><p>De la DaniBot la Miguel V2. Alege dificultatea și construiește-ți următoarea victorie.</p><strong>Alege o partidă →</strong></Link>
   <Link href="/puzzles" className={styles.card}><span className={styles.icon} aria-hidden="true">♘</span><span className={styles.tag}>ANTRENEAZĂ-TE</span><h2>Găsește continuarea.</h2><p>Puzzle-uri pe nivelul tău, indicii când ai nevoie și răspunsuri automate ale adversarului.</p><strong>Rezolvă un puzzle →</strong></Link>
   <Link href="/watch" className={styles.card}><span className={styles.icon} aria-hidden="true">◉</span><span className={styles.tag}>URMĂREȘTE</span><h2>Șah în desfășurare.</h2><p>Compară modelele AI între ele sau cu Stockfish și urmărește partidele active dintre jucători.</p><strong>Deschide partidele live →</strong></Link>
  </section>
  {!isAuthenticated&&<p className={styles.account}>Poți începe imediat, fără cont. <Link href="/login">Autentifică-te</Link> pentru profil și statistici personale.</p>}
 </div></Layout>;
}
