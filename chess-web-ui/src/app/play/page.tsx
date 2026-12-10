"use client";
import { ChessProvider } from "../../context/ChessContext";
import { Layout } from "../../components/Layout";
import PlayContent from "../../components/PlayWorkspace";
export default function PlayPage() {
    return <Layout><ChessProvider><PlayContent /></ChessProvider></Layout>;
}
