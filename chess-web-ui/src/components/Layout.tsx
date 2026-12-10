"use client";
import React,{useState} from 'react';
import Link from 'next/link';
import {useAuth} from '../context/AuthContext';
import {useRouter} from 'next/navigation';
import styles from '../styles/Layout.module.css';
export const Layout:React.FC<{children:React.ReactNode}>=({children})=>{
 const {logout,isAuthenticated}=useAuth();const router=useRouter();const [open,setOpen]=useState(false);
 const links=(mobile=false)=><><Link href="/play" className={mobile?styles.mobileLink:styles.link}>{isAuthenticated?'♟ Joacă':'♟ Joacă fără cont'}</Link><Link href="/puzzles" className={mobile?styles.mobileLink:styles.link}>🧩 Puzzle-uri</Link><Link href="/watch" className={mobile?styles.mobileLink:styles.link}>📺 Live</Link>{isAuthenticated?<><Link href="/leaderboard" className={mobile?styles.mobileLink:styles.link}>Clasament</Link><Link href="/profile" className={mobile?styles.mobileLink:styles.link}>Profil</Link><Link href="/admin" className={mobile?styles.mobileLink:styles.link}>Admin</Link><button className={styles.logoutBtn} onClick={()=>{logout();setOpen(false);router.push('/');}}>Logout</button></>:<><Link href="/login" className={mobile?styles.mobileLink:styles.link}>Login</Link><Link href="/register" className={mobile?styles.mobileLink:styles.link}>Cont nou</Link></>}</>;
 return <div className={styles.container}><nav className={styles.navbar}><div className={styles.navContent}><Link href="/" className={styles.logo}>♟ Chess Engine</Link><div className={styles.navLinks}>{links()}</div><button aria-label="Meniu" aria-expanded={open} className={styles.mobileMenuBtn} onClick={()=>setOpen(!open)}>☰</button></div>{open&&<div className={styles.mobileMenu}>{links(true)}</div>}</nav><main className={styles.main}>{children}</main><footer className={styles.footer}><p>Chess Engine · Joacă, învață și urmărește partide.</p></footer></div>;
};
