"use client";
import Link from 'next/link';
import {Layout} from '../components/Layout';
import {useAuth} from '../context/AuthContext';
import styles from '../styles/Study.module.css';
export default function Home(){const {isAuthenticated}=useAuth();return <Layout><div className={styles.page}><h1>Următoarea mutare începe aici.</h1><p>Joacă împotriva unui AI sau a altui jucător, rezolvă puzzle-uri și urmărește partide live.</p><div className={styles.controls}><Link href="/play">♟ {isAuthenticated?'Joacă':'Joacă fără cont'} →</Link><Link href="/puzzles">🧩 Puzzle-uri →</Link><Link href="/watch">📺 Partide live →</Link></div>{!isAuthenticated&&<p>Modul guest nu necesită cont. Pentru profil și statistici personale, <Link href="/login">autentifică-te</Link>.</p>}</div></Layout>;}
