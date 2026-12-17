import Link from "next/link";
import styles from "../styles/Policy.module.css";

export default function PolicyLinks() {
    return <nav className={styles.links} aria-label="Date personale">
        <Link href="/privacy-policy">Politica de confidențialitate</Link>
        <Link href="/cookies-policy">Cookie-uri și preferințe</Link>
    </nav>;
}
